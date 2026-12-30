"""jsc data update bulk wrapper — sf data update bulk with before-row CSV capture.

Phase I.4-extended-2 (v7.17.0). Bulk update: query the before-state of every
record-id in the input CSV BEFORE the bulk run. Preserve typed before-state and
a review CSV; manual recovery uses the separate null-restoring replay CSV.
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
from jsc_common.soql import soql_literal


def run(args: argparse.Namespace) -> int:
    wrapper_command = (
        f"jsc data update bulk -o {args.target_org} --sobject {args.sobject} "
        f"--file {args.file}"
    )
    ctx = c.WrapperContext(
        operation_type="data_bulk_update",
        target_org=args.target_org,
        wrapper_command=wrapper_command,
    )
    rc = ctx.resolve_org()
    if rc: return rc
    rc = ctx.acquire_org_lock()
    if rc: return rc

    try:
        ctx.init_snapshot_dir()

        # Pre: parse input CSV → extract record IDs → bulk-query before-state
        t0 = time.monotonic()
        input_path = c.snapshot_bulk_csv(ctx, Path(args.file))
        if input_path is None:
            return c.EXIT_PRESNAP_FAILED_PROD if ctx.org.is_production else c.EXIT_PRESNAP_FAILED_SANDBOX

        try:
            record_ids, fields = _parse_bulk_csv(input_path)
        except (ValueError, OSError, csv.Error) as exc:
            ctx.manifest['snapshot_status'] = 'failed'
            ctx.update_phase('pre_snapshot', status='failed', error=str(exc))
            ctx.save()
            print(f'error: before-state capture failed: {exc}', file=sys.stderr)
            return c.EXIT_PRESNAP_FAILED_PROD if ctx.org.is_production else c.EXIT_PRESNAP_FAILED_SANDBOX
        before_csv_path = ctx.snap_dir / "before.csv"
        missing = set()
        before_count = _bulk_query_before(
            args.target_org, args.sobject, record_ids, fields, before_csv_path, missing=missing
        )
        ctx.manifest["payload"] = {
            "object_api_name": args.sobject,
            "input_file": str(Path(args.file)),
            "input_record_count": len(record_ids),
            "before_csv": str(before_csv_path) if before_count else None,
            "before_json": str(before_csv_path.with_suffix('.json')) if before_count else None,
            "replay_csv": str(before_csv_path.with_name('replay.csv')) if before_count else None,
            "before_record_count": before_count,
            "fields_captured": fields,
            "bulk_job_id": None,
        }
        ctx.set_revert_capabilities()
        ctx.update_phase("pre_snapshot",
            status="failed" if not before_count else "partial" if before_count < len(record_ids) else "complete",
            duration_seconds=round(time.monotonic() - t0, 2),
        )
        if before_count < len(record_ids):
            rc = c.incomplete_before(ctx, before_count, len(record_ids), missing or fields)
            if rc:
                return rc
        ctx.save()

        # ── Underlying ────────────────────────────────────────────────────
        t0 = time.monotonic()
        wait_min = getattr(args, "wait", 30)
        timeout_s = wait_min * 60 + 60
        rc = c.assert_lock_safe_or_opt_in(timeout_s)
        if rc:
            return rc
        cmd = ["sf", "data", "update", "bulk",
               "--target-org", args.target_org,
               "--sobject", args.sobject,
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

        # Codex-R1-P1-04: bulk-specific classifier (not deploy classifier)
        snap_status, wrapper_exit, job_id = c.record_bulk_submission(ctx, sf_json, exit_code)
        ctx.manifest["payload"]["bulk_job_id"] = job_id
        ctx.manifest["snapshot_status"] = snap_status
        ctx.update_phase("underlying_command",
            status=snap_status, exit_code=exit_code, duration_seconds=duration,
            raw_artifact_paths=[str(ctx.snap_dir / "underlying-result.json")],
        )

        # Codex-R1-P1-02: auto-enqueue if pending
        if snap_status == "pending_finalize_required" and job_id:
            c.auto_enqueue_if_pending(ctx, snap_status, job_id)

        # Post: no further query (bulk job IDs are the durable handle)
        ctx.update_phase("post_finalize",
            status="complete",
            duration_seconds=0.0,
        )
        if snap_status == "complete" and before_count < len(record_ids):
            return c.finish_record_capture(ctx, snap_status, before_ok=False, after_ok=True)
        ctx.save()

        return wrapper_exit

    except c.RecordReadInterrupted:
        return c.interrupted_record(ctx)
    finally:
        ctx.release_lock()


def _parse_bulk_csv(path: Path) -> tuple[list[str], list[str]]:
    """Parse a bulk-update CSV; return (record_ids, all_field_names)."""
    return _bulk_csv.parse_identifiers(path, 'Id')


PAGE_SIZE = 200  # SOQL IN clause safe size; well under 1000-element platform limit


def _bulk_query_before(
    target_org: str, sobject: str, record_ids: list[str],
    fields: list[str], out_path: Path, *, missing: set[str] | None = None,
) -> int:
    """Read by page and count only verified rows. Production requires every input Id."""
    if not record_ids or not fields:
        return 0
    field_list = ",".join(_bulk_csv.capture_fields(fields))
    all_records: list[dict] = []
    for chunk_start in range(0, len(record_ids), PAGE_SIZE):
        chunk = record_ids[chunk_start:chunk_start + PAGE_SIZE]
        id_list = ",".join(f"'{soql_literal(i)}'" for i in chunk)
        query = f"SELECT {field_list} FROM {sobject} WHERE Id IN ({id_list})"
        cmd = ["sf", "data", "query",
               "--target-org", target_org,
               "--query", query, "--json"]
        stdout = c.query_before(cmd, timeout_seconds=180)
        chunk_records = _bulk_csv.query_records(stdout, sobject=sobject) if stdout else None
        if chunk_records is None:
            break
        # Count each requested record once. The caller compares the count with the
        # input: production stops when it is short, a sandbox keeps what was found.
        wanted = {rid[:15] for rid in chunk}
        found = {}
        for row in chunk_records:
            rid = row.get("Id")
            if isinstance(rid, str) and re.fullmatch(r"[A-Za-z0-9]{15}(?:[A-Za-z0-9]{3})?", rid) and rid[:15] in wanted:
                if found.setdefault(rid[:15], row) != row:
                    return 0
        all_records.extend(found.values())
    if not all_records:
        return 0
    return _bulk_csv.write_capture(out_path, fields, all_records, missing=missing)
