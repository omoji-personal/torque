"""Assign a permission set and preserve the command outcome for manual recovery.

Current Salesforce CLI successes identify usernames and permission-set names,
not assignment IDs. Capture valid PSA IDs when supplied; never invent them or
claim an automatic recovery plan.
"""

from __future__ import annotations

import argparse
import shlex
import re
import sys
import time

from . import _common as c
from . import _assignment_capture as capture


def _assignment_result(stdout: str, *, kind='psa', prefix='0Pa') -> dict:
    """Normalize supported result shapes without trusting arbitrary IDs as PSA IDs."""
    unknown = {f"created_{kind}_ids": [], "assignment_success_count": None,
               "assignment_failure_count": None, f"{kind}_id_capture_status": "unrecognized_response"}
    envelope = c.parse_sf_json_safely(stdout)
    if not isinstance(envelope, dict):
        return unknown
    result = envelope.get("result")
    if isinstance(result, list):
        successes = result
        failures = []
    elif isinstance(result, dict) and isinstance(result.get("successes"), list):
        successes = result["successes"]
        failures = result.get("failures", [])
        if not isinstance(failures, list):
            return unknown
    else:
        return unknown
    ids = []
    ids_returned = 0
    unsuccessful = 0
    uncertain = type(envelope.get("status", 0)) is not int or envelope.get("status", 0) != 0
    unconfirmed = 0
    for row in successes:
        if not isinstance(row, dict) or type(row.get("success", True)) is not bool:
            unconfirmed += 1
            continue
        if row.get("success") is False or row.get("errors"):
            unsuccessful += 1
            continue
        value = row.get("value")
        candidate = value.get("id") if isinstance(value, dict) else None
        if candidate is None:
            candidate = row.get("id")
        if isinstance(candidate, str) and re.fullmatch(prefix + r'[A-Za-z0-9]{12}(?:[A-Za-z0-9]{3})?', candidate):
            ids_returned += 1
            if candidate not in ids:
                ids.append(candidate)
        elif not (row.get("success") is True or (isinstance(value, str) and value.strip())):
            unconfirmed += 1
    success_count = len(successes) - unsuccessful - unconfirmed
    capture_status = "not_returned"
    if ids_returned:
        capture_status = "captured" if ids_returned == success_count else "partial"
    evidence = {f"created_{kind}_ids": ids, "assignment_success_count": success_count,
            "assignment_response_uncertain": uncertain or bool(unconfirmed),
            "assignment_failure_count": len(failures) + unsuccessful,
            f"{kind}_id_capture_status": capture_status}
    return evidence


def run(args: argparse.Namespace) -> int:
    def values(value):
        return value if isinstance(value, list) else [value] if value else []

    perm_set = values(args.perm_set_name)
    on_behalf_of = values(getattr(args, "on_behalf_of", None)) + values(getattr(args, "on_user", None))
    options = [token for name in perm_set for token in ("--name", name)]
    options += [token for user in on_behalf_of for token in ("--on-behalf-of", user)]
    wrapper_command = shlex.join(["jsc", "org", "assign", "permset", "-o", args.target_org] + options)
    ctx = c.WrapperContext(
        operation_type="org_assign_permset",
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
        ctx.manifest["payload"] = {
            "perm_set_name": perm_set,
            "on_behalf_of": on_behalf_of,
            "created_psa_ids": [],
        }
        ctx.set_revert_capabilities()
        query = capture.assignment_query(ctx.org, perm_set, on_behalf_of)
        before = capture.read_ids(args.target_org, query, '0Pa')
        ctx.manifest['payload']['assignment_before_ids'] = list(before.values()) if before is not None else None
        ctx.update_phase("pre_snapshot", status="complete" if before is not None else "partial",
            duration_seconds=round(time.monotonic() - t0, 2))
        ctx.save()

        t0 = time.monotonic()
        cmd = ["sf", "org", "assign", "permset",
               "--target-org", args.target_org, "--json"] + options
        exit_code, stdout, stderr = c.run_sf_subprocess(cmd, timeout_seconds=60)
        duration = round(time.monotonic() - t0, 2)
        c.bundle.atomic_write_text(ctx.snap_dir / "underlying-result.json", stdout)

        evidence = _assignment_result(stdout)
        ctx.manifest["payload"].update(evidence)
        after = capture.read_ids(args.target_org, query, '0Pa')
        capture.record_difference(ctx.manifest['payload'], before, after, 'psa')
        evidence = ctx.manifest['payload']
        snapshot_status, wrapper_exit = capture.outcome(evidence, exit_code, stderr)
        ctx.set_revert_capabilities()
        captured = evidence["psa_id_capture_status"] == "captured"
        if not captured:
            print("warning: assignment ID capture is incomplete; preserve the command result and identify the exact newly created assignment before manual recovery.", file=sys.stderr)

        ctx.manifest["snapshot_status"] = snapshot_status
        ctx.update_phase("underlying_command",
            status=snapshot_status, exit_code=exit_code, duration_seconds=duration,
            raw_artifact_paths=[str(ctx.snap_dir / "underlying-result.json")])
        ctx.update_phase("post_finalize", status="complete" if captured else "partial", duration_seconds=0.0,
                         psa_id_capture_status=evidence["psa_id_capture_status"])
        ctx.save()
        return wrapper_exit
    finally:
        ctx.release_lock()
