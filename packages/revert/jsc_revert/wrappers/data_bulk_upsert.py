"""jsc data upsert bulk wrapper — sf data upsert bulk with external-id-keyed pre-snapshot.

Phase I.4-extended-2 (v7.17.0). Bulk upsert: best-effort revertibility. Insert
path → delete-by-id; update path → reviewed replay CSV. The wrapper queries
existing rows by external-id BEFORE the bulk and retains their typed before-state.
"""

from __future__ import annotations

import argparse
import csv
import re
import sys
import time
from pathlib import Path

from . import _common as c
from . import _bulk_csv
from .. import evidence_json
from jsc_common.soql import soql_literal


def run(args: argparse.Namespace) -> int:
    wrapper_command = (
        f"jsc data upsert bulk -o {args.target_org} --sobject {args.sobject} "
        f"--external-id {args.external_id} --file {args.file}"
    )
    ctx = c.WrapperContext(
        operation_type="data_bulk_upsert",
        target_org=args.target_org,
        wrapper_command=wrapper_command,
    )
    rc = ctx.resolve_org()
    if rc: return rc
    rc = ctx.acquire_org_lock()
    if rc: return rc

    try:
        ctx.init_snapshot_dir()
        t0 = time.monotonic()
        input_path = c.snapshot_bulk_csv(ctx, Path(args.file))
        if input_path is None:
            return c.EXIT_PRESNAP_FAILED_PROD if ctx.org.is_production else c.EXIT_PRESNAP_FAILED_SANDBOX

        try:
            ext_values, fields = _parse_bulk_csv_ext_id(input_path, args.external_id)
        except (ValueError, OSError, csv.Error) as exc:
            ctx.manifest['snapshot_status'] = 'failed'
            ctx.update_phase('pre_snapshot', status='failed', error=str(exc))
            ctx.save()
            print(f'error: before-state capture failed: {exc}', file=sys.stderr)
            return c.EXIT_PRESNAP_FAILED_PROD if ctx.org.is_production else c.EXIT_PRESNAP_FAILED_SANDBOX
        before_csv_path = ctx.snap_dir / "before.csv"
        missing = set()
        # Codex-R2-P1-03: tagged pre-query — distinguish clean-no-match from
        # query error so production fails closed on error.
        pre_status, before_count = _query_by_ext_ids_tagged(
            args.target_org, args.sobject, args.external_id, ext_values, fields, before_csv_path, missing=missing
        )
        ctx.manifest["payload"] = {
            "object_api_name": args.sobject,
            "external_id_field": args.external_id,
            "input_file": str(Path(args.file)),
            "input_row_count": len(ext_values),
            "blank_key_insert_count": sum(not value.strip() for value in ext_values),
            "before_csv": str(before_csv_path) if before_count else None,
            "before_json": str(before_csv_path.with_suffix('.json')) if before_count else None,
            "replay_csv": str(before_csv_path.with_name('replay.csv')) if before_count else None,
            "before_record_count": before_count,
            "pre_query_status": pre_status,  # "ok" | "no_match" | "error"
            "upsert_mode": "mixed",  # insert+update combined
            "fields_captured": fields,
            "bulk_job_id": None,
        }
        ctx.set_revert_capabilities()
        ctx.update_phase("pre_snapshot",
            status="failed" if pre_status == "error" else "complete",
            duration_seconds=round(time.monotonic() - t0, 2))
        if pre_status == "error":
            keyed = len(ext_values) - ctx.manifest["payload"]["blank_key_insert_count"]
            rc = c.incomplete_before(ctx, before_count, keyed, missing or fields)
            if rc:
                return rc
        ctx.save()

        t0 = time.monotonic()
        wait_min = getattr(args, "wait", 30)
        timeout_s = wait_min * 60 + 60
        rc = c.assert_lock_safe_or_opt_in(timeout_s)
        if rc:
            return rc
        cmd = ["sf", "data", "upsert", "bulk",
               "--target-org", args.target_org,
               "--sobject", args.sobject,
               "--external-id", args.external_id,
               "--file", str(input_path),
               "--line-ending", c.csv_line_ending(input_path),
               "--wait", str(wait_min),
               "--json"]
        exit_code, stdout, stderr = c.run_sf_subprocess(cmd, timeout_seconds=timeout_s)
        duration = round(time.monotonic() - t0, 2)
        c.bundle.atomic_write_text(ctx.snap_dir / "underlying-result.json", stdout)
        c.bundle.atomic_write_json(ctx.snap_dir / "underlying-command.json",
            {"command": cmd, "exit_code": exit_code, "stdout": stdout, "stderr": stderr})
        sf_json = c.parse_sf_json_safely(stdout)
        snap_status, wrapper_exit, job_id = c.record_bulk_submission(ctx, sf_json, exit_code)
        ctx.manifest["payload"]["bulk_job_id"] = job_id
        ctx.manifest["snapshot_status"] = snap_status
        ctx.update_phase("underlying_command",
            status=snap_status, exit_code=exit_code, duration_seconds=duration,
            raw_artifact_paths=[str(ctx.snap_dir / "underlying-result.json")])
        if snap_status == "pending_finalize_required" and job_id:
            c.auto_enqueue_if_pending(ctx, snap_status, job_id)
        problem = None
        if snap_status in ("complete", "applied_partial") and job_id:
            success_csv = ctx.snap_dir / "after_success.csv"
            copied = _fetch_bulk_results(args.target_org, job_id, success_csv)
            problem = check_results(ctx.manifest["payload"], success_csv, copied, snap_status == "complete")
        if problem:
            print(f"warning: {problem}", file=sys.stderr)
            ctx.update_phase("post_finalize", status="partial", error=problem)
        else:
            ctx.update_phase("post_finalize", status="complete", duration_seconds=0.0)
        if pre_status == "error" and snap_status == "complete":
            return c.finish_record_capture(ctx, snap_status, before_ok=False, after_ok=True)
        if problem and snap_status == "complete":
            return c.finish_record_capture(ctx, snap_status, before_ok=True, after_ok=False)
        ctx.save()
        return wrapper_exit
    except c.RecordReadInterrupted:
        return c.interrupted_record(ctx)
    finally:
        ctx.release_lock()


_ID = re.compile(r"[A-Za-z0-9]{15}(?:[A-Za-z0-9]{3})?")


def check_results(payload: dict, success_csv: Path, copied: bool, complete: bool) -> str | None:
    """Only updates need a before-image. A partially applied job may leave some backups unused."""
    if not copied:
        return "No successful results file to verify bulk upsert record IDs against the backup."
    payload["after_success_csv"] = str(success_csv)
    unknown = "Cannot verify bulk upsert record IDs. Check the job results and backup before recovery."
    mismatch = "Bulk upsert record IDs do not match the backup. Review the results before replaying it."
    try:
        saved = set()
        if any(type(payload.get(key)) is not int for key in ("before_record_count", "input_row_count")):
            return unknown
        if payload["before_json"]:
            before = evidence_json.loads(success_csv.with_name("before.json").read_text(encoding="utf-8"))
            if not isinstance(before["records"], list) or len(before["records"]) != payload["before_record_count"]:
                return unknown
            for row in before["records"]:
                rid = row["Id"]
                if not isinstance(rid, str) or not _ID.fullmatch(rid):
                    return unknown
                saved.add(rid[:15])
        if len(saved) != payload["before_record_count"]:
            return unknown
        seen = set()
        with success_csv.open(encoding="utf-8-sig", newline="") as stream:
            reader = csv.DictReader(stream, strict=True)
            headers = {name.lower(): name for name in reader.fieldnames or []}
            if len(headers) != len(reader.fieldnames or []):
                return unknown
            for row in reader:
                rid = row[headers.get("sf__id") or headers["id"]]
                created = row[headers["sf__created"]]
                if (None in row or None in row.values() or not rid or not _ID.fullmatch(rid) or rid[:15] in seen
                        or not created or created.lower() not in ("true", "false")):
                    return unknown
                seen.add(rid[:15])
                if (created.lower() == "false") != (rid[:15] in saved):
                    return mismatch
        if not seen or (complete and len(seen) != payload["input_row_count"]):
            return unknown
        if complete and not saved <= seen:
            return mismatch
        if payload.get("pre_query_status") != ("ok" if saved else "no_match"):
            return unknown
    except (OSError, ValueError, KeyError, TypeError, csv.Error):
        return unknown
    return None


def _fetch_bulk_results(target_org: str, job_id: str, out_path: Path) -> bool:
    """Codex-R1-P1-06 + Codex-R2-P1-02: fetch sf data bulk results.

    Installed sf CLI returns `result.successFilePath` and `result.failedFilePath`
    on JobComplete (not `result.filesWritten` as the v7.17.0-initial draft assumed).
    Returns True on success, False on any failure (best-effort).
    """
    cmd = ["sf", "data", "bulk", "results", "--job-id", job_id,
           "--target-org", target_org, "--json"]
    code, stdout, _ = c.run_sf_subprocess(cmd, timeout_seconds=120, cwd=str(out_path.parent))
    data = c.parse_sf_json_safely(stdout)
    return copy_results(data, code, job_id, out_path)


def copy_results(data, code, job_id: str, out_path: Path) -> bool:
    """Take only a results file from this job's private directory."""
    result = _bulk_csv.success_result(data)
    if (code != 0 or result is None
            or c.classify_bulk_status(data, code, expected_job_id=job_id)[2] is None):
        return False
    success_path = result.get("successFilePath") or result.get("success_file_path")
    if not isinstance(success_path, str) or not success_path:
        return False
    try:
        src = Path(success_path)
        if not src.is_absolute():
            src = out_path.parent / src
        if src.is_symlink() or not src.resolve().is_relative_to(out_path.parent.resolve()):
            return False
        if src.is_file():
            c.bundle.atomic_write_bytes(out_path, src.read_bytes())
            return True
    except (OSError, ValueError):
        pass
    return False


def _parse_bulk_csv_ext_id(path: Path, ext_field: str) -> tuple[list[str], list[str]]:
    return _bulk_csv.parse_identifiers(path, ext_field, allow_blank=True)


PAGE_SIZE = 200


def _query_by_ext_ids_tagged(target_org: str, sobject: str, ext_field: str,
                              ext_values: list[str], fields: list[str], out_path: Path, *,
                              missing: set[str] | None = None
                              ) -> tuple[str, int]:
    """Codex-R2-P1-03: tagged pre-query for bulk upsert.

    Returns (status, count) where status is one of:
      "ok"       — query succeeded; matched existing rows written to out_path
      "no_match" — query succeeded; zero matching rows (legitimate all-insert)
      "error"    — query failed (CLI non-zero exit or malformed JSON) on ANY chunk
    """
    ext_values = [value for value in ext_values if value.strip()]
    if not ext_values or not fields:
        return ("error", 0)
    field_list = ",".join(_bulk_csv.capture_fields(fields))
    found: dict[str, dict] = {}
    unexpected = False
    by_id = ext_field.lower() == "id"
    # Salesforce can match an external ID in any case. A non-exact spelling
    # must identify one key across the whole request, even across batches.
    spelled: dict[str, str | None] = {}
    if not by_id:
        for value in ext_values:
            folded = value.lower()
            if spelled.setdefault(folded, value) != value:
                spelled[folded] = None
    for chunk_start in range(0, len(ext_values), PAGE_SIZE):
        chunk = ext_values[chunk_start:chunk_start + PAGE_SIZE]
        val_list = ",".join(f"'{soql_literal(v)}'" for v in chunk)
        query = f"SELECT {field_list} FROM {sobject} WHERE {ext_field} IN ({val_list})"
        cmd = ["sf", "data", "query", "--target-org", target_org,
               "--query", query, "--json"]
        stdout = c.query_before(cmd, timeout_seconds=180)
        requested = {value[:15] if by_id else value for value in chunk}
        chunk_records = _bulk_csv.query_records(stdout, sobject=sobject, upsert_keys=len(requested)) if stdout else None
        if chunk_records is None:
            unexpected = True
            break
        matched = set()
        for row in chunk_records:
            keys = [value for name, value in row.items() if name.lower() == ext_field.lower()]
            key = keys[0] if len(keys) == 1 else None
            rid = row.get("Id")
            if not isinstance(rid, str) or not _ID.fullmatch(rid) or type(key) not in (str, int, float):
                unexpected = True
                continue
            lookup_key = rid[:15] if by_id else str(key)
            if lookup_key not in requested and not by_id:
                lookup_key = spelled.get(lookup_key.lower())
            if lookup_key not in requested:
                unexpected = True
                continue
            if lookup_key in matched or found.setdefault(rid[:15], row) != row:
                unexpected = True
            matched.add(lookup_key)
        # A supplied Salesforce Id identifies an update. Only a blank Id
        # (filtered above) or an unmatched external key can mean insert.
        if by_id and matched != requested:
            unexpected = True
    if not found:
        return ("error" if unexpected else "no_match", 0)
    count = _bulk_csv.write_capture(out_path, fields, list(found.values()), missing=missing)
    return ("error" if unexpected or count != len(found) else "ok", count)
