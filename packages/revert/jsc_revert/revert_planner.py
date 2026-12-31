"""revert_planner.py — generate revert command per snapshot operation_type.

Closes plan-v5 Closure 6 (revert_executor must transmit parent_snapshot_id).
For each op_type, returns the wrapper invocation that reverts the snapshot.
"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

from jsc_common.console import print_text
from . import manifest as mf, org_detect, revert_capabilities, stale_detector
from .update_fields import record_target_matches, restore_assignments, selected_before_values
from .metadata_scope import MetadataScopeError, failed_retrieve, recovery_files


def preview(snapshot_id: str, target_org: str) -> int:
    """Print revert plan for snapshot WITHOUT executing. Returns 0 / 1."""
    org = org_detect.resolve_org(target_org)
    if org is None:
        print(org_detect.unresolved(target_org), file=sys.stderr)
        return 1
    try:
        snap_dir, m = mf.load_by_id(org.org_id_short, org.alias, snapshot_id)
    except (FileNotFoundError, ValueError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1

    if m.get("org", {}).get("org_id_18", "")[:15] != org.org_id_short:
        print("error: snapshot belongs to a different org than the explicit target", file=sys.stderr)
        return 1
    m = {**m, "org": {**m["org"], "alias": target_org}}

    print(f"\n=== Revert preview for snapshot {snapshot_id} ===")
    print(f"  operation_type:        {m['operation_type']}")
    print(f"  captured_at:           {m.get('captured_at') or '?'}")
    print_text(f"  org:                   {m['org']['alias']} ({m['org']['org_id_18']}, "
               f"type={org.detected_org_type}, IsSandbox={org.is_sandbox})")
    print(f"  snapshot_status:       {m.get('snapshot_status') or '?'}")
    print(f"  parent_snapshot_id:    {m.get('parent_snapshot_id') or 'none'}")
    if m.get("invoking_intent"):
        print("  invoking_intent:       recorded in the private manifest")

    # Re-derive rather than trust the stored value. Snapshots written before
    # the capture-aware gate landed carry automatic_revertible: true for
    # deploys that captured nothing (Codex R2-IMP-05), and a stored `true` is
    # exactly the claim that must not be taken on faith. Recomputing from the
    # persisted payload is cheap and pure. If the two disagree, say so out loud
    # rather than silently substituting — a snapshot whose stored promise was
    # wrong is information the operator wants.
    stored = (m.get("revert_capabilities") or {}).get("automatic_revertible")
    if type(stored) is not bool and stored not in (None, revert_capabilities.REVERTIBLE_BEST_EFFORT):
        stored = "unrecognized"
    rc = revert_capabilities.effective_capabilities(m)
    if rc.get("metadata_notice"):
        print_text(f"  {rc['metadata_notice']}")
    metadata_plan = None
    if m["operation_type"] == "deploy_metadata" and rc.get("automatic_revertible"):
        metadata_plan = build_revert_command(m, snap_dir)
        if metadata_plan is None:
            rc = {"automatic_revertible": False, "manual_recovery_path":
                  "Check the saved retrieve result and source files before restoring any metadata."}
    if (m["operation_type"] == "data_record_create" and rc.get("automatic_revertible")
            and not creation_result_matches(snap_dir, m)):
        rc = {"automatic_revertible": False, "manual_recovery_path":
              f"Check underlying-result.json before deleting record {m['payload']['record_id']}. "
              "The saved reply does not confirm its creation."}
    if rc.get("automatic_revertible") != stored:
        print_text(f"\n  ⚠️  stored revert_capabilities disagree with a fresh evaluation:")
        print(f"       stored: {stored}   recomputed: {rc.get('automatic_revertible')}")
        print("       Using the recomputed value.")

    print(f"\n  automatic_revertible:  {rc.get('automatic_revertible')}")
    if rc.get("manual_recovery_path"):
        print_text(f"  manual_recovery_path:  {rc['manual_recovery_path']}")
    if rc.get("side_effects_warning"):
        print(f"  side_effects_warning:")
        for w in rc["side_effects_warning"]:
            print_text(f"    - {w}")

    if rc.get("no_deploy_targets"):
        return 0
    if rc.get("automatic_revertible") is False:
        print_text(f"\n  ⚠️  This operation is NOT automatically revertible.")
        print(f"     Use the manual recovery guidance above. `torque recover run` will refuse.")
        return 0

    # Build the revert command
    revert_cmd = metadata_plan or build_revert_command(m, snap_dir)
    if revert_cmd is None:
        print(f"\n  No revert plan defined for operation_type {m['operation_type']}.")
        return 0

    if m["operation_type"] in ("data_record_update", "data_record_create"):
        may_force, problem = stale_detector.record_changes(m, target_org)
        if problem:
            print(f"  {problem[0].upper()}{problem[1:]}.")
            print(f"  `torque recover run` will refuse{' without --force' if may_force else ''}.")
            if m["operation_type"] == "data_record_create":
                return 0

    print_text(f"\n  To undo: torque recover run {snapshot_id} --org {target_org}  (and the --workspace and --client you used here)")
    print_text(f"  It runs: {display_command(revert_cmd)}")
    if m["operation_type"] == "deploy_metadata":
        print("  Do not run that second line yourself: only `torque recover run` first looks for changes made since the deploy.")

    from .revert_executor import NOTHING_TO_UNDO, still_filled
    blank = still_filled(m)
    if blank:
        print(f"  Not undone: {', '.join(blank)}, blank before the change. Clear by hand in Salesforce.")
    if m.get("snapshot_status") in NOTHING_TO_UNDO:
        print(f"  This snapshot is marked {m['snapshot_status']}: `torque recover run` will refuse without --force.")
    # Drift check for metadata operations
    if m["operation_type"] == "deploy_metadata":
        print(f"\n  Checking drift...")
        drift = stale_detector.classify_metadata_drift(snap_dir, m, target_org)
        if drift:
            summary = stale_detector.summary(drift)
            print(f"  Drift summary:")
            for state, count in summary.items():
                if count:
                    print(f"    {state}: {count}")
            if stale_detector.is_blocking(drift):
                print_text(f"  ⚠️  {summary['absent']} absent + {summary['renamed_unknown']} renamed_unknown components.")
                partial = rc.get("automatic_revertible") == revert_capabilities.REVERTIBLE_BEST_EFFORT
                modifier = "even with" if stale_detector.is_unknown(drift, require_present=partial) else "without"
                print(f"     Revert will REFUSE {modifier} --force.")
        else:
            print(f"  (no metadata components in snapshot to check)")

    return 0


def display_command(command: list[str]) -> str:
    """Keep the before-image and free-text reason out of ordinary output."""
    return " ".join("[withheld]" if i and command[i - 1] in ("--values", "--invoking-intent")
                    else word for i, word in enumerate(command))


def _jsc_bin() -> str:
    """Return this interpreter's sibling console script, or an empty fallback signal."""
    candidate = Path(sys.executable).parent / "jsc"
    if candidate.is_file():
        return str(candidate)
    return ""  # No arbitrary PATH executable fallback; use this interpreter below.


def _jsc_command() -> list[str]:
    console = _jsc_bin()
    return [console] if console else [sys.executable, "-m", "jsc_revert.cli"]


def creation_result_matches(snap_dir: Path | None, manifest: dict) -> bool:
    """Older snapshots can lack a separate reply. Never ignore a contradictory one."""
    if snap_dir is None:
        return True
    from .wrappers._common import parse_sf_json_safely, success_result
    path = snap_dir / "underlying-result.json"
    try:
        try:
            path.lstat()
        except FileNotFoundError:
            phase = manifest.get("phases", {}).get("underlying_command", {})
            paths = phase.get("raw_artifact_paths", [])
            return isinstance(paths, list) and not any(str(p).endswith(path.name) for p in paths)
        if mf.bundle.is_link(path) or not path.is_file():
            return False
        reply = success_result(parse_sf_json_safely(path.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return False
    if not reply or reply.get("success", True) is not True or reply.get("errors", []) != []:
        return False
    returned = reply.get("id")
    target = manifest["payload"]["record_id"]
    return returned == target or (isinstance(returned, str) and {len(returned), len(target)} == {15, 18}
                                  and returned.isascii() and returned.isalnum() and returned[:15] == target[:15])


def build_revert_command(manifest: dict, snap_dir: Path) -> list[str] | None:
    """Build the wrapper command to revert a snapshot. Returns None if no plan exists."""
    op = manifest["operation_type"]
    payload = manifest.get("payload", {})
    target_org = manifest["org"]["alias"]
    parent_snap_id = manifest["snapshot_id"]
    if not record_target_matches(op, payload, manifest.get("wrapper_command")):
        return None

    if op == "deploy_metadata":
        if failed_retrieve(manifest):
            return None
        try:
            capability = revert_capabilities.effective_capabilities(manifest)["automatic_revertible"]
            source_files = recovery_files(payload, snap_dir, partial=capability == revert_capabilities.REVERTIBLE_BEST_EFFORT)
        except MetadataScopeError as exc:
            print(f"error: metadata recovery scope: {exc}", file=sys.stderr)
            return None
        if not source_files:
            return None
        return [*_jsc_command(), "deploy", "-o", target_org,
                *[arg for path in source_files for arg in ("--source-dir", str(path))],
                # On an org that tracks source changes, the change being undone is itself a conflict for the new
                # temporary project a restore runs from. The drift check has compared the org with the state right
                # after that deploy, so a later change by someone else has already stopped the restore.
                "--ignore-conflicts",
                "--parent-snapshot-id", parent_snap_id,
                "--operation-type", "revert",
                "--invoking-intent", f"revert-of {parent_snap_id}"]

    if op == "data_record_update":
        if not payload.get("before_row") or not payload.get("record_id"):
            return None
        # A full before-image includes readonly/formula/system fields and unrelated
        # editable fields. Restore only the fields explicitly sent in the update.
        selected = selected_before_values(payload, manifest.get("wrapper_command"))
        if selected is None:
            return None
        # A field that was blank before (SEC-9) or whose old value has no safe spelling is not guessed at: a token
        # like '#N/A' would be written as text. The executor names the blank ones after the undo; one that cannot be
        # written makes the whole undo a manual one.
        restore = restore_assignments(selected)
        if restore.unwritable or not restore.assignments:
            return None
        return [*_jsc_command(), "data", "update", "-o", target_org,
                "--sobject", payload["object_api_name"],
                "--record-id", payload["record_id"],
                "--values", " ".join(restore.assignments)]

    if op == "data_record_create":
        if not creation_result_matches(snap_dir, manifest):
            print(f"Recovery stopped. Check underlying-result.json before deleting record {payload['record_id']}. "
                  "The saved reply does not confirm its creation.",
                  file=sys.stderr)
            return None
        return [*_jsc_command(), "data", "delete", "-o", target_org,
                "--sobject", payload["object_api_name"],
                "--record-id", payload["record_id"]]

    if op == "data_record_delete":
        if payload.get("delete_mode") != "soft" or "--use-tooling-api" in str(manifest.get("wrapper_command", "")).split():
            return None  # Only confirmed soft data deletes have an undelete plan.
        if not payload.get("before_row") or not payload.get("record_id"):
            return None
        # Soft-deleted record: undelete via the dedicated `jsc data undelete`
        # wrapper (B4). There is no `sf data undelete record`; the wrapper runs
        # anonymous Apex `undelete [SELECT Id FROM <obj> WHERE Id = :rid ALL ROWS]`
        # through the same snapshot/lock path. Carry revert-chain args (mirrors
        # the deploy_metadata case) so the executor's forensic chain links back.
        return [*_jsc_command(), "data", "undelete", "-o", target_org,
                "--sobject", payload["object_api_name"],
                "--record-id", payload["record_id"],
                "--parent-snapshot-id", parent_snap_id,
                "--operation-type", "revert",
                "--invoking-intent", f"revert-of {parent_snap_id}"]

    # Other ops: no plan in this Phase I.4-extended scope
    return None
