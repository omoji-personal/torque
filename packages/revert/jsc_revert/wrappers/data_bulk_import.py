"""jsc data import bulk wrapper — sf data import bulk with CSV-row pre-snapshot.

Phase I.4-extended-2 (v7.17.0). Bulk import inserts N rows from a CSV. Best-
effort revert: capture post-insert IDs from sf JSON output; revert is bulk-delete
of those IDs.
"""

from __future__ import annotations

import argparse
import csv
import re
import sys
import time
from pathlib import Path

from . import _common as c
from .data_bulk_upsert import _fetch_bulk_results


def run(args: argparse.Namespace) -> int:
    wrapper_command = (
        f"jsc data import bulk -o {args.target_org} --sobject {args.sobject} "
        f"--file {args.file}"
    )
    ctx = c.WrapperContext(
        operation_type="data_bulk_import",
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

        count = _csv_row_count(input_path)
        if not count:
            message = "No import submitted. Check the CSV header, encoding and row lengths."
            ctx.manifest["snapshot_status"] = "failed"
            ctx.update_phase("pre_snapshot", status="failed", error=message)
            ctx.save()
            print(message, file=sys.stderr)
            return c.EXIT_PRESNAP_FAILED_PROD
        ctx.manifest["payload"] = {
            "object_api_name": args.sobject,
            "input_file": str(Path(args.file)),
            "input_snapshot_path": str(input_path),
            "input_row_count": count,
            "inserted_record_ids": [],
            "bulk_job_id": None,
        }
        ctx.set_revert_capabilities()
        ctx.update_phase("pre_snapshot", status="complete",
            duration_seconds=round(time.monotonic() - t0, 2))
        ctx.save()

        t0 = time.monotonic()
        wait_min = getattr(args, "wait", 30)
        timeout_s = wait_min * 60 + 60
        rc = c.assert_lock_safe_or_opt_in(timeout_s)
        if rc:
            return rc
        cmd = ["sf", "data", "import", "bulk",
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
        snap_status, wrapper_exit, job_id = c.record_bulk_submission(ctx, sf_json, exit_code)
        ctx.manifest["payload"]["bulk_job_id"] = job_id
        ctx.manifest["snapshot_status"] = snap_status
        ctx.update_phase("underlying_command",
            status=snap_status, exit_code=exit_code, duration_seconds=duration,
            raw_artifact_paths=[str(ctx.snap_dir / "underlying-result.json"),
                                str(input_path)])
        if snap_status == "pending_finalize_required" and job_id:
            c.auto_enqueue_if_pending(ctx, snap_status, job_id)
        # Codex-R1-P1-06: fetch inserted IDs via bulk results
        if snap_status in ("complete", "applied_partial") and job_id:
            success_csv = ctx.snap_dir / "after_success.csv"
            copied = _fetch_bulk_results(args.target_org, job_id, success_csv)
            problem = check_results(ctx.manifest["payload"], success_csv, copied, snap_status == "complete")
            if problem:
                print(problem, file=sys.stderr)
                ctx.update_phase("post_finalize", status="partial", error=problem)
                if snap_status == "complete":
                    return c.finish_record_capture(ctx, snap_status, before_ok=True, after_ok=False)
                ctx.save()
                return wrapper_exit
        ctx.update_phase("post_finalize", status="complete", duration_seconds=0.0)
        ctx.save()
        return wrapper_exit
    finally:
        ctx.release_lock()


def check_results(payload, path, copied, complete):
    count = payload.get("input_row_count")
    ids = _ids_from_success_csv(path) if copied else []
    if type(count) is not int or not ids or len(ids) > count or (complete and len(ids) != count):
        payload["inserted_record_ids"] = []
        return "Could not verify the inserted IDs. Check the exact job results before any deletion."
    payload.update(after_success_csv=str(path), inserted_record_ids=ids)


def _ids_from_success_csv(csv_path: Path) -> list[str]:
    """Accept unique inserted IDs from both current and legacy reports."""
    try:
        with csv_path.open(encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f, strict=True)
            headers = {key.lower(): key for key in reader.fieldnames or []}
            if len(headers) != len(reader.fieldnames or []):
                return []
            ids = []
            for row in reader:
                rid = row[headers.get("sf__id") or headers["id"]]
                if (None in row or None in row.values() or not re.fullmatch(r"[A-Za-z0-9]{15}(?:[A-Za-z0-9]{3})?", rid)
                        or ("sf__created" in headers and row[headers["sf__created"]].lower() != "true")):
                    return []
                ids.append(rid)
            return ids if len({rid[:15] for rid in ids}) == len(ids) else []
    except (OSError, ValueError, csv.Error, KeyError):
        return []


def _csv_row_count(path: Path) -> int | None:
    try:
        with path.open(encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f, strict=True)
            names = reader.fieldnames or []
            if any(not name.strip() for name in names) or len(set(map(str.lower, names))) != len(names):
                return None
            count = 0
            for row in reader:
                if None in row or None in row.values():
                    return None
                count += 1
            return count
    except (OSError, ValueError, csv.Error):
        return None
