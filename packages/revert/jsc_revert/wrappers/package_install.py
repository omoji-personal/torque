"""jsc package install wrapper — sf package install with version capture.

Phase I.4-extended-2 (v7.17.0). Package install is NON-REVERTIBLE per
revert_capabilities — uninstall is a separate operation that may not be
available for managed packages. The wrapper captures package version
metadata for forensic record only.
"""

from __future__ import annotations

import argparse
import time

from . import _common as c


def run(args: argparse.Namespace) -> int:
    package_id = args.package
    wait_min = getattr(args, "wait", 30)
    wrapper_command = f"jsc package install -o {args.target_org} --package {package_id}"
    ctx = c.WrapperContext(
        operation_type="package_install",
        target_org=args.target_org,
        wrapper_command=wrapper_command,
    )
    rc = ctx.resolve_org()
    if rc: return rc
    rc = ctx.acquire_org_lock()
    if rc: return rc

    try:
        ctx.init_snapshot_dir()

        # Pre: query installed package list BEFORE install for diff
        t0 = time.monotonic()
        before_packages = c.installed_packages(args.target_org)
        ctx.manifest["payload"] = {
            "package_id": package_id,
            "before_installed_count": len(before_packages) if before_packages is not None else None,
            "before_installed_packages": before_packages,
            "after_installed_count": None,
            "after_installed_packages": None,
            "newly_installed": None,
        }
        ctx.set_revert_capabilities()  # always False for package_install
        ctx.update_phase("pre_snapshot", status="complete" if before_packages is not None else "failed",
            duration_seconds=round(time.monotonic() - t0, 2))
        ctx.save()

        t0 = time.monotonic()
        timeout_s = wait_min * 60 + 60
        rc = c.assert_lock_safe_or_opt_in(timeout_s)
        if rc:
            return rc
        cmd = ["sf", "package", "install",
               "--target-org", args.target_org,
               "--package", package_id,
               "--wait", str(wait_min),
               "--no-prompt", "--json"]
        exit_code, stdout, stderr = c.run_sf_subprocess(cmd, timeout_seconds=timeout_s)
        duration = round(time.monotonic() - t0, 2)
        c.bundle.atomic_write_text(ctx.snap_dir / "underlying-result.json", stdout)

        request_id, request_status, snapshot_status = c.package_request(stdout, exit_code)
        ctx.manifest["snapshot_status"] = snapshot_status
        ctx.manifest["payload"]["install_request_id"] = request_id
        ctx.manifest["payload"]["install_request_status"] = request_status
        ctx.update_phase("underlying_command",
            status=snapshot_status, exit_code=exit_code, duration_seconds=duration,
            raw_artifact_paths=[str(ctx.snap_dir / "underlying-result.json")])
        if snapshot_status == "pending_finalize_required":
            ctx.update_phase("post_finalize", status="deferred")
            ctx.save()
            if request_id:
                c.auto_enqueue_if_pending(ctx, snapshot_status, request_id)
                ctx.save()
            return c.EXIT_IN_PROGRESS
        if snapshot_status == "complete":
            ctx.manifest["snapshot_status"] = "partial"
            ctx.manifest["mutation_succeeded"] = True
        ctx.save()

        # Post: re-query installed packages, diff
        t0 = time.monotonic()
        after_packages = c.installed_packages(args.target_org)
        ctx.manifest["snapshot_status"] = snapshot_status
        payload = ctx.manifest["payload"]
        if after_packages is not None:
            payload["after_installed_count"] = len(after_packages)
            payload["after_installed_packages"] = after_packages
        payload["newly_installed"] = c.package_difference(after_packages, before_packages)
        ctx.update_phase("post_finalize", status="complete" if after_packages is not None else "failed",
            duration_seconds=round(time.monotonic() - t0, 2))
        if snapshot_status == "complete" and payload["newly_installed"] is None:
            return c.finish_record_capture(ctx, snapshot_status, before_ok=before_packages is not None, after_ok=False)
        ctx.save()
        return c._outcome_exit(snapshot_status)
    finally:
        ctx.release_lock()
