"""jsc data update wrapper — sf data update record with before/after row capture."""

from __future__ import annotations

import argparse
import json
import sys
import time

from . import _common as c
from ..update_fields import parse_update_fields, read_as_sf


def run(args: argparse.Namespace) -> int:
    wrapper_command = (
        f"jsc data update -o {args.target_org} --sobject {args.sobject} "
        f"--record-id {args.record_id} --values '{args.values}'"
    )
    op = getattr(args, "operation_type", None) or "data_record_update"
    invoking_intent = None
    if getattr(args, "invoking_intent", None):
        invoking_intent = {"kind": "user-direct", "reason": args.invoking_intent, "token_fingerprint": None}
    if op == "revert" and getattr(args, "parent_snapshot_id", None):
        invoking_intent = {"kind": "revert-of", "reason": f"revert-of {args.parent_snapshot_id}", "token_fingerprint": None}
    ctx = c.WrapperContext(
        operation_type=op,
        target_org=args.target_org,
        wrapper_command=wrapper_command,
        invoking_intent=invoking_intent,
        parent_snapshot_id=getattr(args, "parent_snapshot_id", None),
    )
    rc = ctx.resolve_org()
    if rc: return rc
    rc = ctx.acquire_org_lock()
    if rc: return rc

    try:
        ctx.init_snapshot_dir()

        # Pre: query current row state
        t0 = time.monotonic()
        before_row = _query_record(args.target_org, args.sobject, args.record_id)
        ctx.manifest["payload"] = {
            "object_api_name": args.sobject,
            "record_id": args.record_id,
            "external_id_field": None,
            "before_row": before_row,
            "after_row": None,
            "delete_mode": "not_applicable",
            "fields_captured": list(before_row.keys()) if before_row else [],
            "fields_updated": parse_update_fields(args.values),
        }
        ctx.set_revert_capabilities()
        ctx.update_phase("pre_snapshot",
            status="complete" if before_row is not None else "failed",
            duration_seconds=round(time.monotonic() - t0, 2),
        )
        ctx.save()

        if before_row is None and ctx.org.is_production:
            print(f"error: pre-snapshot failed (could not query record); aborting prod write", file=sys.stderr)
            ctx.manifest["snapshot_status"] = "failed"
            ctx.save()
            return c.EXIT_PRESNAP_FAILED_PROD

        # ── Underlying ────────────────────────────────────────────────────
        t0 = time.monotonic()
        cmd = ["sf", "data", "update", "record",
               "--target-org", args.target_org,
               "--sobject", args.sobject,
               "--record-id", args.record_id,
               "--values", args.values, "--json"]
        exit_code, stdout, stderr = c.run_sf_subprocess(cmd)
        duration = round(time.monotonic() - t0, 2)
        c.bundle.atomic_write_text(ctx.snap_dir / "underlying-result.json", stdout)
        interrupted = c.interrupted_record(ctx, exit_code, stderr, duration)
        if interrupted is not None:
            return interrupted

        data = c.parse_sf_json_safely(stdout)
        result = data.get("result") if isinstance(data, dict) else None
        succeeded = exit_code == 0 and isinstance(result, dict) and result.get("success") is True
        snapshot_status = "complete" if succeeded else "failed" if exit_code > 0 else "partial"
        ctx.manifest["snapshot_status"] = snapshot_status
        ctx.update_phase("underlying_command",
            status=snapshot_status, exit_code=exit_code, duration_seconds=duration,
            raw_artifact_paths=[str(ctx.snap_dir / "underlying-result.json")],
        )

        # Post: re-query record
        t0 = time.monotonic()
        after_row = _query_record(args.target_org, args.sobject, args.record_id)
        ctx.manifest["payload"]["after_row"] = after_row
        if snapshot_status == "failed" and before_row is not None and _may_be_written(
                ctx.manifest["payload"]["fields_updated"], before_row, after_row):
            snapshot_status = "partial"     # the CLI can end with an error after Salesforce wrote the record
        ctx.update_phase("post_finalize",
            status="complete" if after_row is not None else "failed",
            duration_seconds=round(time.monotonic() - t0, 2),
        )
        code = c.finish_record_capture(ctx, snapshot_status, before_ok=before_row is not None,
                                       after_ok=after_row is not None)
        if code == c.EXIT_SUCCESS and op == "revert":
            # The CLI's success says the write was accepted, not that the record kept it.
            lost = _not_kept(read_as_sf(args.values) or {}, after_row)
            if lost:
                print(f"Undo written, but the record does not hold the old value of {', '.join(lost)}. Something in "
                      "the org (a flow, a trigger) may have changed it again; check the record before you go on.",
                      file=sys.stderr)
                return c.EXIT_SUCCEEDED_PARTIAL
        return code

    except (KeyboardInterrupt, c.RecordReadInterrupted):
        return c.interrupted_record(ctx)
    finally:
        ctx.release_lock()


def _may_be_written(fields: list[str] | None, before: dict, after: dict | None) -> bool:
    """After an error: the record cannot be read, or one of the fields to write holds another value than before."""
    if after is None:
        return True
    old, new = ({str(key).lower(): value for key, value in row.items()} for row in (before, after))
    return any(old.get(field.lower()) != new.get(field.lower()) for field in fields or old)


def _not_kept(written: dict, row: dict) -> list[str]:
    """The fields whose value in the re-read record is not the one written, by name only."""
    now = {key.lower(): value for key, value in row.items() if isinstance(key, str)}

    def same(sent, got) -> bool:
        if isinstance(got, (int, float)) and not isinstance(got, bool) and isinstance(sent, str):
            try:
                return float(sent) == float(got)
            except ValueError:
                return False
        return sent == got or (sent == "" and got is None)
    return sorted(field for field, sent in written.items()
                  if field.lower() not in now or not same(sent, now[field.lower()]))


def _query_record(target_org: str, sobject: str, record_id: str) -> dict | None:
    """Query a single record by ID. Returns dict of fields or None on failure."""
    cmd = ["sf", "data", "get", "record",
           "--target-org", target_org,
           "--sobject", sobject,
           "--record-id", record_id, "--json"]
    code, stdout, stderr = c.run_sf_subprocess(cmd, timeout_seconds=30)
    c.check_record_read(code, stderr)
    if code != 0:
        return None
    try:
        data = json.loads(stdout)
        result = data.get("result")
        if (data.get("status", 0) == 0 and isinstance(result, dict)
                and isinstance(result.get("Id"), str) and result["Id"][:15] == record_id[:15]):
            return result
        return None
    except (ValueError, TypeError, AttributeError):
        return None
