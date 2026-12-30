"""Single-record atomic upsert through Salesforce's sObject Collections API.

The external ID is always part of the one-record request. A pre-query captures
before-state only; it never decides whether to create or update. Recovery remains
manual because automation and concurrent remote edits cannot be rolled back here.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time

from . import _common as c
from jsc_common.soql import soql_literal
from .data_update import _query_record
from .. import evidence_json
from ..update_fields import captures_values, parse_assignments

PRE_FOUND = "found"
PRE_NOT_FOUND = "not_found"
PRE_ERROR = "error"
_FIELD = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")
_RECORD_ID = re.compile(r"[A-Za-z0-9]{15}(?:[A-Za-z0-9]{3})?\Z")


def _parse_values(values: str) -> dict[str, str]:
    """Parse quoted assignments once, without expansion or command execution."""
    result, names = {}, {}
    assignments = parse_assignments(values) if values.strip() else []
    if assignments is None:
        raise ValueError("--values contains malformed Field=Value assignments")
    for field, value in assignments:
        if field.lower() in {"id", "attributes"}:
            raise ValueError("--values requires writable Field=Value assignments")
        previous = names.get(field.lower())
        if previous is not None and result[previous] != value:
            raise ValueError(f"Conflicting assignments for {field}")
        names[field.lower()] = previous or field
        result[previous or field] = value
    return result


def _sf_value(value: str):
    """Preserve the CLI's boolean and JSON relationship-value conversions."""
    if "{" in value and "}" in value:
        try:
            return evidence_json.loads(value)
        except json.JSONDecodeError:
            pass  # Plain text can contain braces.
        except ValueError:
            raise ValueError("Invalid or ambiguous JSON in --values") from None
    if value.strip().lower() in {"true", "false"}:
        return value.strip().lower() == "true"
    return value


def _merge_external_id(spec: str, values: dict[str, str]) -> tuple[str, str]:
    field, equals, value = spec.partition("=")
    field = field.strip()
    if not _FIELD.fullmatch(field) or field.lower() in {"id", "attributes"}:
        raise ValueError("--external-id requires an external-ID field name")
    existing = next((key for key in values if key.lower() == field.lower()), None)
    if not equals:
        value = values.get(existing) if existing else None
    if value is None or not value.strip():
        raise ValueError("The external ID must have a nonempty value")
    if existing is not None:
        if values[existing] != value:
            raise ValueError("--external-id conflicts with --values")
        del values[existing]
    values[field] = value
    return field, value


def run(args: argparse.Namespace) -> int:
    try:
        if not _FIELD.fullmatch(args.sobject):
            raise ValueError("Invalid sObject API name")
        values = _parse_values(args.values)
        field, value = _merge_external_id(args.external_id, values)
        record = {key: _sf_value(item) for key, item in values.items() if key != field}
        record[field] = value  # The external-ID assignment is a literal key.
    except ValueError as exc:
        print(f"error: {exc}; nothing was run", file=sys.stderr)
        return 2
    ctx = c.WrapperContext(operation_type="data_record_upsert", target_org=args.target_org,
                           wrapper_command=f"jsc data upsert -o {args.target_org} --sobject {args.sobject} "
                           f"--external-id {args.external_id} --values '{args.values}'")
    rc = ctx.resolve_org()
    if rc: return rc
    rc = ctx.acquire_org_lock()
    if rc: return rc
    try:
        ctx.init_snapshot_dir()
        t0 = time.monotonic()
        pre_result, before_row, before_id = _query_by_external_id_tagged(
            args.target_org, args.sobject, field, value, record)
        ctx.manifest["payload"] = {
            "object_api_name": args.sobject, "external_id_field": field, "external_id_value": value,
            "pre_query_result": pre_result, "before_row": before_row, "before_record_id": before_id,
            "after_row": None, "after_record_id": None, "upsert_mode": None,
            "fields_captured": list(before_row) if before_row else [],
        }
        ctx.set_revert_capabilities()
        ctx.update_phase("pre_snapshot", status="failed" if pre_result == PRE_ERROR else "complete",
                         duration_seconds=round(time.monotonic() - t0, 2))
        if pre_result == PRE_ERROR:
            missing = [name for name, item in record.items() if not captures_values(before_row, {name: item})]
            # Without the lookup nobody can say whether this would insert or update.
            return c.incomplete_before(ctx, 0, 1, missing, every_org=True)
        ctx.save()

        request = ctx.snap_dir / "upsert-request.json"
        c.bundle.atomic_write_json(request, {"allOrNone": True, "records": [
            {"attributes": {"type": args.sobject}, **record}]})
        cmd = ["sf", "api", "request", "rest",
               f"/services/data/v66.0/composite/sobjects/{args.sobject}/{field}",
               "--target-org", args.target_org, "--method", "PATCH",
               "--header", "Content-Type: application/json", "--body", "@" + str(request), "--json"]
        t0 = time.monotonic()
        code, stdout, stderr = c.run_sf_subprocess(cmd, timeout_seconds=60)
        raw_path = ctx.snap_dir / "underlying-result.json"
        envelope = c.parse_sf_json_safely(stdout)
        response = envelope.get("result") if isinstance(envelope, dict) else None
        if isinstance(response, dict) and "headers" in response:
            response.pop("headers")
            stdout = json.dumps(envelope)
        c.bundle.atomic_write_text(raw_path, stdout)
        duration = round(time.monotonic() - t0, 2)
        interrupted = c.interrupted_record(ctx, code, stderr, duration)
        if interrupted is not None:
            return interrupted
        result = _upsert_result(stdout)
        succeeded = (code == 0 and result is not None and result.get("success") is True
                     and result.get("errors", []) == [])
        status = "complete" if succeeded else "failed" if code > 0 or (result and result.get("success") is False) else "partial"
        ctx.update_phase("underlying_command", status=status, exit_code=code,
                         duration_seconds=duration, raw_artifact_paths=[str(raw_path)])
        after_id = result.get("id") if succeeded else None
        if not isinstance(after_id, str) or not _RECORD_ID.fullmatch(after_id):
            after_id = None
        ctx.manifest["payload"].update(after_record_id=after_id,
            upsert_mode=("insert" if result.get("created") else "update") if succeeded and type(result.get("created")) is bool else None)
        ctx.manifest["snapshot_status"] = "partial"
        ctx.save()
        after_row = _query_record_by_id(args.target_org, args.sobject, after_id) if after_id else None
        ctx.manifest["payload"]["after_row"] = after_row
        if after_id and (type(result.get("created")) is not bool
                         or (before_id and before_id[:15] != after_id[:15])
                         or (pre_result == PRE_FOUND and result.get("created") is True)
                         or (pre_result == PRE_NOT_FOUND and result.get("created") is False)):
            ctx.update_phase("post_finalize", status="partial",
                             error="Cannot confirm the upsert mode and matching before-state.")
            return c.finish_record_capture(ctx, status, before_ok=False, after_ok=False)
        after_ok = captures_values(after_row, record)
        ctx.update_phase("post_finalize", status="complete" if after_ok else "failed")
        return c.finish_record_capture(ctx, status, before_ok=True, after_ok=after_ok)
    except (KeyboardInterrupt, c.RecordReadInterrupted):
        return c.interrupted_record(ctx)
    finally:
        ctx.release_lock()


def _upsert_result(stdout: str) -> dict | None:
    try:
        response = c.success_result(c.parse_sf_json_safely(stdout))
        if response is None or type(response.get("statusCode")) is not int or response["statusCode"] != 200:
            return None
        body = response.get("body")
        if isinstance(body, str):
            body = c.parse_sf_json_safely(body)
        if isinstance(body, list) and len(body) == 1 and isinstance(body[0], dict):
            return body[0]
    except (ValueError, KeyError, TypeError, AttributeError):
        pass
    return None


def _query_by_external_id_tagged(target_org, sobject, field, value, submitted=None):
    if not isinstance(field, str) or not _FIELD.fullmatch(field) or not _FIELD.fullmatch(sobject) or value is None:
        return PRE_ERROR, None, None
    safe_value = soql_literal(value)
    command = ["sf", "data", "query", "--target-org", target_org, "--query",
               f"SELECT FIELDS(ALL) FROM {sobject} WHERE {field}='{safe_value}' LIMIT 2", "--json"]
    stdout = c.query_before(command, timeout_seconds=30)
    if stdout is None:
        return PRE_ERROR, None, None
    try:
        result = c.read_result(c.parse_sf_json_safely(stdout))
        records = result["records"]
        if (result.get("nextRecordsUrl") or result.get("done") is not True
                or not isinstance(records, list) or type(result.get("totalSize")) is not int
                or result["totalSize"] != len(records) or len(records) > 1):
            return PRE_ERROR, None, None
        if not records:
            return PRE_NOT_FOUND, None, None
        row = records[0]
        rid = row.get("Id")
        if not c.matches_object(row, sobject):
            return PRE_ERROR, None, None
        keys = [v for k, v in row.items() if k.lower() == field.lower()]
        if (not isinstance(rid, str) or not _RECORD_ID.fullmatch(rid) or len(keys) != 1
                # Salesforce matches an external ID in any case unless its field is case-sensitive.
                or type(keys[0]) not in (str, int, float) or str(keys[0]).lower() != str(value).lower()):
            return PRE_ERROR, None, None
        # Keep a matching but incomplete row for review and column diagnostics.
        return (PRE_FOUND if captures_values(row, submitted or {}) else PRE_ERROR), row, rid
    except (ValueError, KeyError, TypeError, AttributeError):
        return PRE_ERROR, None, None


def _query_record_by_id(target_org: str, sobject: str, record_id: str) -> dict | None:
    return _query_record(target_org, sobject, record_id)
