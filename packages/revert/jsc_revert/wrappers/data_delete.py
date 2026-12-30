"""jsc data delete wrapper — sf data delete record with full pre-delete row capture."""

from __future__ import annotations

import argparse
import sys
import time

from . import _common as c
from .data_create import _get_record as _read_row
from ..stale_detector import creation_digest


def _get_record(target_org, sobject, record_id, *, tooling=False):
    """An ID confirms identity but cannot back up a record being deleted."""
    row = _read_row(target_org, sobject, record_id, tooling=tooling)
    fields = {key.lower() for key in row or {}}
    if not fields - {"id", "attributes"} or len(fields) != len(row):
        return None
    return row


def run(args: argparse.Namespace) -> int:
    wrapper_command = (
        f"jsc data delete -o {args.target_org} --sobject {args.sobject} "
        f"--record-id {args.record_id}"
    )
    if args.use_tooling_api:
        wrapper_command += " --use-tooling-api"

    op = getattr(args, "operation_type", None) or "data_record_delete"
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

        # CRITICAL: must capture full row BEFORE delete (it's gone after)
        t0 = time.monotonic()
        try:
            before_row = _get_record(args.target_org, args.sobject, args.record_id,
                                     **({"tooling": True} if args.use_tooling_api else {}))
        except (c.IncompleteSubprocessOutput, c.RecordReadInterrupted):
            if op != "revert":
                raise
            before_row = None
        if op == "revert" and (not before_row or creation_digest(before_row) != ctx.creation_digest):
            problem = (f"Undo stopped. Record {args.record_id} changed or could not be verified again. "
                       "Check the record and preview the undo again before deleting it.")
            ctx.manifest.update(snapshot_status="failed", mutation_succeeded=False)
            ctx.update_phase("pre_snapshot", status="failed", error=problem)
            ctx.save()
            print(problem, file=sys.stderr)
            return c.EXIT_STALE_REVERT_BLOCKED
        if before_row is None:
            print(f"error: cannot pre-snapshot record {args.record_id} (no unambiguous field values returned)",
                  file=sys.stderr)
            ctx.manifest["snapshot_status"] = "failed"
            ctx.update_phase("pre_snapshot", status="failed", error="No matching record was captured.")
            ctx.save()
            return c.EXIT_PRESNAP_FAILED_PROD

        ctx.manifest["payload"] = {
            "object_api_name": args.sobject,
            "record_id": args.record_id,
            "external_id_field": None,
            "before_row": before_row,
            "after_row": None,
            "delete_mode": "tooling" if args.use_tooling_api else "soft",
            "fields_captured": list(before_row.keys()),
        }
        ctx.set_revert_capabilities()
        ctx.update_phase("pre_snapshot",
            status="complete", duration_seconds=round(time.monotonic() - t0, 2),
        )
        ctx.save()

        # ── Underlying ────────────────────────────────────────────────────
        t0 = time.monotonic()
        cmd = ["sf", "data", "delete", "record",
               "--target-org", args.target_org,
               "--sobject", args.sobject,
               "--record-id", args.record_id, "--json"]
        if args.use_tooling_api:
            cmd.append("--use-tooling-api")
        exit_code, stdout, stderr = c.run_sf_subprocess(cmd)
        duration = round(time.monotonic() - t0, 2)
        result_path = ctx.snap_dir / "underlying-result.json"
        c.bundle.atomic_write_text(result_path, stdout)
        interrupted = c.interrupted_record(ctx, exit_code, stderr, duration)
        if interrupted is not None:
            return interrupted

        data = c.parse_sf_json_safely(stdout)
        result = c.success_result(data) or {}
        if exit_code or result.get("success") is False:
            snapshot_status = "failed"
        elif c.record_succeeded(data, args.record_id):
            snapshot_status = "complete"
        else:
            snapshot_status = "partial"
        ctx.manifest["snapshot_status"] = snapshot_status
        ctx.update_phase("underlying_command",
            status=snapshot_status, exit_code=exit_code, duration_seconds=duration,
            raw_artifact_paths=[str(ctx.snap_dir / "underlying-result.json")],
        )
        ctx.update_phase("post_finalize", status="partial" if snapshot_status == "partial" else "complete",
                         duration_seconds=0.0)
        return c.finish_record_capture(ctx, snapshot_status, before_ok=True, after_ok=True)

    except (KeyboardInterrupt, c.RecordReadInterrupted):
        return c.interrupted_record(ctx)
    finally:
        ctx.release_lock()
