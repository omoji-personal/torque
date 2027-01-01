"""jsc apex run wrapper — sf apex run with snapshot.

Apex_run is automatic_revertible=False per revert_capabilities; this wrapper
captures best-effort evidence (apex source, debug log id, per-touched-object
row counts) for manual recovery only.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from pathlib import Path

from . import _common as c


def run(args: argparse.Namespace) -> int:
    apex_path = Path(args.apex_file)
    try:
        apex_code = apex_path.read_bytes()
        apex_code.decode("utf-8")
    except (OSError, UnicodeError):
        print(f"error: cannot read Apex file as UTF-8: {apex_path}", file=sys.stderr)
        return c.EXIT_PRESNAP_FAILED_PROD

    wrapper_command = f"jsc apex run -o {args.target_org} -f {args.apex_file}"
    if args.touches: wrapper_command += f" --touches {args.touches}"

    ctx = c.WrapperContext(
        operation_type="apex_run",
        target_org=args.target_org,
        wrapper_command=wrapper_command,
    )

    rc = ctx.resolve_org()
    if rc: return rc

    rc = ctx.acquire_org_lock()
    if rc: return rc

    try:
        ctx.init_snapshot_dir()
        touched_declared = [t.strip() for t in (args.touches or "").split(",") if t.strip()]
        ctx.manifest["payload"] = {
            "apex_input_path": str(apex_path),
            "apex_input_sha256": "sha256:" + hashlib.sha256(apex_code).hexdigest(),
            "anonymous_id": None,
            "debug_log_id": None,
            "touched_objects_declared": touched_declared,
            "touched_objects_inferred_from_log": [],
            "touch_method": "declared" if touched_declared else "unknown",
            "before_state_per_object": {},
            "after_state_per_object": {},
        }
        ctx.set_revert_capabilities()

        # ── Loud pre-run warning for non-revertible operation ─────────────
        print(
            f"Apex run against {'PRODUCTION ' if ctx.org.is_production else ''}org {ctx.org.alias}. "
            "This operation is NOT automatically revertible. Snapshot captures "
            "best-effort evidence for manual recovery only. For data changes, prefer "
            "torque data or a staged bulk load with before-state and readback.", file=sys.stderr,
        )

        # Persist apex source for forensics
        saved_input = ctx.snap_dir / "apex_input.apex"
        c.bundle.atomic_write_bytes(saved_input, apex_code)

        # ── Phase 1: pre-state per declared touched objects ────────────────
        t0 = time.monotonic()
        for obj in touched_declared:
            count, max_lmd = _query_object_state(args.target_org, obj)
            ctx.manifest["payload"]["before_state_per_object"][obj] = {
                "row_count": count, "max_lastModifiedDate": max_lmd,
            }
        before_ok = all(row["row_count"] >= 0 for row in ctx.manifest["payload"]["before_state_per_object"].values())
        ctx.update_phase("pre_snapshot",
            status="complete" if before_ok else "partial",
            duration_seconds=round(time.monotonic() - t0, 2),
            raw_artifact_paths=[],
        )
        ctx.save()

        # ── Phase 2: invoke sf apex run ────────────────────────────────────
        t0 = time.monotonic()
        exit_code, stdout, stderr = c.run_sf_subprocess(
            ["sf", "apex", "run", "--target-org", args.target_org, "--file", str(saved_input), "--json"],
            timeout_seconds=600,
        )
        duration = round(time.monotonic() - t0, 2)
        sf_json = c.parse_sf_json_safely(stdout)

        r = {}
        if isinstance(sf_json, dict):
            r = sf_json.get('result') or sf_json.get('data') or {}
            if not isinstance(r, dict):
                r = {}
            ctx.manifest["payload"]["anonymous_id"] = r.get("id")
            ctx.manifest["payload"]["debug_log_id"] = r.get('debugLogId')
            ctx.manifest['payload']['exception_message'] = r.get('exceptionMessage') or r.get('compileProblem')
            if isinstance(r.get('logs'), str):
                c.bundle.atomic_write_bytes(ctx.snap_dir / 'apex.log', r['logs'].encode('utf-8'))
                ctx.manifest['payload']['debug_log_path'] = str(ctx.snap_dir / 'apex.log')
        if c._interrupted(exit_code, stderr):
            snapshot_status = "partial"
        elif exit_code != 0 or r.get("success") is False or r.get("compiled") is False:
            snapshot_status = "failed"
            c.print_sf_failure(sf_json, stderr)
        elif (r.get("success") is True and r.get("compiled", True) is True
              and type(sf_json.get("status", 0)) is int and sf_json.get("status", 0) == 0
              and not r.get("exceptionMessage") and not r.get("compileProblem")):
            snapshot_status = "complete"
        else:
            snapshot_status = "partial"

        c.bundle.atomic_write_text(ctx.snap_dir / "underlying-result.json", stdout)
        ctx.manifest["snapshot_status"] = "partial" if snapshot_status == "complete" else snapshot_status
        ctx.update_phase("underlying_command",
            status=snapshot_status, exit_code=exit_code, duration_seconds=duration,
            raw_artifact_paths=[str(ctx.snap_dir / "underlying-result.json")],
        )

        ctx.save()
        # ── Phase 3: post-state ────────────────────────────────────────────
        t0 = time.monotonic()
        for obj in touched_declared:
            count, max_lmd = _query_object_state(args.target_org, obj)
            ctx.manifest["payload"]["after_state_per_object"][obj] = {
                "row_count": count, "max_lastModifiedDate": max_lmd,
            }
        after_ok = all(row["row_count"] >= 0 for row in ctx.manifest["payload"]["after_state_per_object"].values())
        ctx.update_phase("post_finalize",
            status="complete" if after_ok else "partial", duration_seconds=round(time.monotonic() - t0, 2),
        )
        return c.finish_record_capture(ctx, snapshot_status, before_ok=before_ok, after_ok=after_ok)

    except KeyboardInterrupt:
        return c.interrupted_record(ctx)
    finally:
        ctx.release_lock()


def _query_object_state(target_org: str, sobject: str) -> tuple[int, str]:
    """Best-effort: get (row_count, max_lastModifiedDate) for an sobject."""
    cmd = ["sf", "data", "query", "--target-org", target_org,
           "--query", f"SELECT COUNT(Id), MAX(LastModifiedDate) FROM {sobject}",
           "--json"]
    code, stdout, _ = c.run_sf_subprocess(cmd, timeout_seconds=30)
    if code != 0:
        return -1, ""
    data = c.parse_sf_json_safely(stdout)
    result = data.get("result") if isinstance(data, dict) else None
    if (not isinstance(result, dict) or type(data.get("status", 0)) is not int or data.get("status", 0)
            or result.get("done") is not True or type(result.get("totalSize")) is not int
            or result["totalSize"] != 1):
        return -1, ""
    records = result.get("records")
    if isinstance(records, list) and len(records) == 1 and isinstance(records[0], dict):
        count, modified = records[0].get("expr0"), records[0].get("expr1")
        if type(count) is int and count >= 0 and (count == 0 or isinstance(modified, str) and modified.strip()):
            return count, modified or ""
    return -1, ""
