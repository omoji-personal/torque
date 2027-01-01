"""jsc deploy resume — sf project deploy resume (poll/finalize an async deploy).

Phase I.4-extended-2 (v7.17.0). Resume polls a still-running deploy by job id.
It does NOT change what was deployed — only finalizes pending state. The
operation_type is `deploy_metadata` so revert routes to the same redeploy
path as the original deploy. The wrapper just captures the resumed status.
"""

from __future__ import annotations

import argparse
import time

from . import _common as c
from ..job_outcomes import deployed_components


def run(args: argparse.Namespace) -> int:
    job_id = args.job_id
    wait_min = getattr(args, "wait", 33)
    wrapper_command = f"jsc deploy resume -o {args.target_org} --job-id {job_id}"
    ctx = c.WrapperContext(
        operation_type="deploy_metadata",
        target_org=args.target_org,
        wrapper_command=wrapper_command,
    )
    rc = ctx.resolve_org(earlier_deploy=job_id)
    if rc: return rc
    rc = ctx.acquire_org_lock()
    if rc: return rc

    try:
        ctx.init_snapshot_dir()
        t0 = time.monotonic()
        report = c.deployment_report(args.target_org, job_id)
        ctx.manifest["payload"] = {
            "deploy_id": job_id,
            "deploy_mode": "resume",
            "before_status": report.get("status", "unknown"),
            "after_status": None,
        }
        ctx.set_revert_capabilities()
        ctx.update_phase("pre_snapshot",
            status="partial" if ctx.manifest["payload"]["before_status"] == "unknown" else "complete",
            duration_seconds=round(time.monotonic() - t0, 2))
        ctx.save()

        t0 = time.monotonic()
        timeout_s = wait_min * 60 + 60
        rc = c.assert_lock_safe_or_opt_in(timeout_s)
        if rc:
            return rc
        cmd = ["sf", "project", "deploy", "resume",
               "--target-org", args.target_org,
               "--job-id", job_id,
               "--wait", str(wait_min), "--json"]
        exit_code, stdout, stderr = c.run_sf_subprocess(cmd, timeout_seconds=timeout_s)
        duration = round(time.monotonic() - t0, 2)
        c.bundle.atomic_write_text(ctx.snap_dir / "underlying-result.json", stdout)
        sf_json = c.parse_sf_json_safely(stdout)
        snap_status, wrapper_exit = c.classify_deploy_status(sf_json, exit_code, expected_job_id=job_id)
        ctx.manifest["snapshot_status"] = snap_status
        ctx.manifest["payload"]["after_status"] = snap_status
        if snap_status == "complete":
            ctx.manifest["payload"]["deployed_components"] = deployed_components(sf_json, earlier=report)
        ctx.update_phase("underlying_command",
            status=snap_status, exit_code=exit_code, duration_seconds=duration,
            raw_artifact_paths=[str(ctx.snap_dir / "underlying-result.json")])
        # Codex-R1-P1-02: auto-enqueue if still pending
        if snap_status == "pending_finalize_required":
            ctx.save()
            c.auto_enqueue_if_pending(ctx, snap_status, job_id)
        ctx.update_phase("post_finalize", status="complete", duration_seconds=0.0)
        ctx.save()
        return wrapper_exit
    finally:
        ctx.release_lock()
