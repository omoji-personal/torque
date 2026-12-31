"""revert_executor.py — execute revert from snapshot.

Closes plan-v5 Closure 6 (parent_snapshot_id transmission). Per Gemini-R4-P1-1
fix: does NOT mint TTL token (PreToolUse hooks fire on Claude `<Bash>` calls,
not Python subprocess.run). Subprocess invocation of wrappers naturally bypasses
deploy_gate (different command pattern: `jsc deploy` vs `sf project deploy`).

Recovery holds the org lease across verification and execution. Unknown state
blocks recovery; --force overrides only demonstrated drift, a record update that
was never read back, and a snapshot marked failed or abandoned.
"""

from __future__ import annotations

import os
import json
import subprocess
import sys
from pathlib import Path

from . import manifest as mf, org_detect, revert_capabilities, revert_planner, stale_detector
from .update_fields import restore_assignments, selected_before_values


EXIT_SUCCESS = 0
EXIT_SUCCEEDED_PARTIAL = 21
EXIT_POST_FINALIZE_FAILED = 30
EXIT_NOT_REVERTIBLE = 51
EXIT_STALE_BLOCKED = 50
EXIT_ORG_RESOLUTION_FAILED = 1
EXIT_SNAPSHOT_NOT_FOUND = 1

# Snapshot states in which the change itself did not happen or was given up.
NOTHING_TO_UNDO = {"failed": "the change it belongs to did not go through", "abandoned": "someone discarded it"}


def execution_timeout(command: list[str]) -> int:
    """Allow a metadata child's upload, report wait and local capture overhead."""
    configured = int(os.environ.get('JSC_REVERT_EXECUTE_TIMEOUT_S', '1800'))
    prefix = len(revert_planner._jsc_command())
    if command[prefix:prefix + 1] == ['deploy']:
        wait = int(command[command.index('--wait') + 1]) if '--wait' in command else 33
        return max(configured, 1800 + wait * 60 + 600 + 300)
    return configured


def _append_forensic_chain(revert_cmd: list[str], snapshot_id: str, reason: str | None) -> list[str]:
    """Append the forensic revert-chain flags every snapshot wrapper accepts.

    Idempotent: skips any flag already present (deploy_metadata's planner output
    pre-includes them). Factored out so the executor->CLI seam is unit-testable
    (audit 2026-06-09 TEST-1 — the seam that let REVERT-1 ship was uncovered).
    """
    cmd = list(revert_cmd)
    if "--parent-snapshot-id" not in cmd:
        cmd += ["--parent-snapshot-id", snapshot_id]
    if "--invoking-intent" not in cmd:
        cmd += ["--invoking-intent", reason or f"revert-of {snapshot_id}"]
    if "--operation-type" not in cmd:
        cmd += ["--operation-type", "revert"]
    return cmd


def _direct_interpreter(command: list[str], env: dict, *, windows: bool = os.name == "nt") -> list[str]:
    """The command with this interpreter started directly.

    In a Windows virtual environment python.exe is a launcher that starts the
    real interpreter as its own child. The wrapper would then not see this
    process as its parent and would refuse the recovery lease. Start the real
    interpreter, told which environment it serves, the way multiprocessing does.
    """
    base = getattr(sys, "_base_executable", None)
    if windows and base and command[:1] == [sys.executable] and base != sys.executable:
        env["__PYVENV_LAUNCHER__"] = sys.executable
        return [base, *command[1:]]
    return command


def execute_revert(
    snapshot_id: str,
    target_org: str,
    force_ack: bool = False,
    reason: str | None = None,
) -> int:
    """Execute a revert. Returns wrapper exit code or EXIT_* sentinel."""
    org = org_detect.resolve_org(target_org)
    if org is None:
        print(org_detect.unresolved(target_org), file=sys.stderr)
        from .wrappers._common import release_after_resolution_failure
        release_after_resolution_failure(target_org)
        return EXIT_ORG_RESOLUTION_FAILED

    try:
        snap_dir, snap = mf.load_by_id(org.org_id_short, org.alias, snapshot_id)
    except (FileNotFoundError, ValueError) as e:
        print(f"error: {e}", file=sys.stderr)
        return EXIT_SNAPSHOT_NOT_FOUND

    # The resolved explicit target controls execution, including renamed aliases.
    if snap.get("org", {}).get("org_id_18", "")[:15] != org.org_id_short:
        print("error: snapshot belongs to a different org than the explicit target", file=sys.stderr)
        return EXIT_ORG_RESOLUTION_FAILED
    snap = {**snap, "org": {**snap["org"], "alias": target_org}}

    # Connected mode: this run needs the approval the gate just consumed for it, for
    # this org ID; the wrapper it starts is told which approval that was.
    from .wrappers._common import connected_approval
    approved_rc, approved = connected_approval(target_org, org.org_id_18)
    if approved_rc:
        return approved_rc

    # Refuse non-revertible operations unless force-acked.
    # Re-derived, NOT read from the manifest: this is the gate that decides
    # whether a revert actually runs, so a stale stored `true` from a snapshot
    # written before the capture-aware deploy gate must not be able to open it.
    # Preview and `revert-show` go through the same helper so the three cannot
    # drift into disagreeing about the same snapshot.
    rc = revert_capabilities.effective_capabilities(snap)
    if rc.get("metadata_notice"):
        print(rc["metadata_notice"], file=sys.stderr)
    if rc.get("no_deploy_targets") and snap.get("snapshot_status") == "complete":
        if rc.get("manual_recovery_path"):
            print(rc["manual_recovery_path"], file=sys.stderr)
            return EXIT_SUCCEEDED_PARTIAL
        return EXIT_SUCCESS
    if rc.get("automatic_revertible") is False:
        if not force_ack:
            print(f"\nThis snapshot's operation_type ({snap['operation_type']}) is NOT "
                  f"automatically revertible.", file=sys.stderr)
            if rc.get("manual_recovery_path"):
                print(f"\nManual recovery guidance:\n  {rc['manual_recovery_path']}", file=sys.stderr)
            if revert_capabilities.has_metadata_guidance(snap):
                return EXIT_NOT_REVERTIBLE
            print(f"\nTo force a best-effort attempt anyway, re-run with --force "
                  f"(NOT recommended for production).", file=sys.stderr)
            return EXIT_NOT_REVERTIBLE
        print(f"warning: --force overriding automatic_revertible=False; this is best-effort only.",
              file=sys.stderr)

    if snap.get("snapshot_status") in NOTHING_TO_UNDO:
        print(f"This snapshot is marked {snap['snapshot_status']}: {NOTHING_TO_UNDO[snap['snapshot_status']]}. An undo "
              "would only write old values over what is there now.", file=sys.stderr)
        if not force_ack:
            print("Nothing was run. --force overrides this.", file=sys.stderr)
            return EXIT_NOT_REVERTIBLE

    # Build the revert command
    revert_cmd = revert_planner.build_revert_command(snap, snap_dir)
    if revert_cmd is None:
        print(f"error: no revert plan available for operation_type {snap['operation_type']}",
              file=sys.stderr)
        if rc.get("manual_recovery_path"):
            print(f"\nManual recovery guidance:\n  {rc['manual_recovery_path']}", file=sys.stderr)
        return EXIT_NOT_REVERTIBLE

    # Add forensic chain: parent_snapshot_id + invoking_intent + operation_type=revert.
    # All snapshot-creating wrappers now accept these (cli._add_revert_chain_args);
    # the deploy wrapper pre-includes them so the append stays idempotent
    # (audit 2026-06-09 REVERT-1 — data update/create/delete previously rejected them).
    if approved is not None:
        # Connected mode: the run must restore the approved snapshot, from the approved
        # folder, with exactly the operation the consultant saw at grant.
        from torque.approval import recovery_problem
        problem = recovery_problem(approved, snap_dir, revert_cmd)
        if problem:
            print(f"error: connected mode: {problem}; nothing was run", file=sys.stderr)
            return EXIT_ORG_RESOLUTION_FAILED

    from .wrappers._common import WrapperContext
    lease = WrapperContext(operation_type="revert", target_org=target_org,
                           wrapper_command="recovery verification and execution")
    lease.org = org
    lease.snapshot_id = snapshot_id
    code = lease.acquire_org_lock()
    if code:
        return code
    try:
        try:
            path, current = mf.load_by_id(org.org_id_short, org.alias, snapshot_id)
        except (OSError, ValueError):
            print("Recovery stopped. The snapshot is no longer readable.", file=sys.stderr)
            return EXIT_STALE_BLOCKED
        current = {**current, "org": {**current["org"], "alias": target_org}}
        if path != snap_dir or current != snap:
            print("Recovery stopped. The snapshot changed. Preview it again.", file=sys.stderr)
            return EXIT_STALE_BLOCKED
        return _execute_locked(snap_dir, snap, target_org, snapshot_id, force_ack, reason, approved, lease, revert_cmd)
    finally:
        lease.release_lock()


def _execute_locked(snap_dir, snap, target_org, snapshot_id, force_ack, reason, approved, lease, revert_cmd):
    from .wrappers._common import APPROVED_PARENT_ENV, REVERT_LEASE_ENV, _interrupted
    lease_checks = {}
    if snap["operation_type"] in ("data_record_update", "data_record_create"):
        may_force, problem = stale_detector.record_changes(snap, target_org, lease_checks=lease_checks)
        if problem:
            print(f"Undo {'warning' if may_force and force_ack else 'stopped'}: {problem}.", file=sys.stderr)
            if not may_force:
                return EXIT_STALE_BLOCKED
            if not force_ack:
                print("Nothing was written. Use --force to undo anyway.", file=sys.stderr)
                return EXIT_STALE_BLOCKED
    if snap["operation_type"] == "data_record_create" and not revert_planner.creation_result_matches(snap_dir, snap):
        print(f"Recovery stopped. Check underlying-result.json again before deleting record "
              f"{snap['payload']['record_id']}.", file=sys.stderr)
        return EXIT_STALE_BLOCKED
    # Drift check for metadata
    left = ""
    if snap["operation_type"] == "deploy_metadata":
        from .metadata_scope import deployment_scope
        scope = deployment_scope(snap["payload"])
        left = revert_capabilities.metadata_left(scope.records, scope.uncertain, scope.uncovered)
        if left:
            print(f"Not undone: {left}", file=sys.stderr)
        print(f"checking drift on {target_org}...", file=sys.stderr)
        drift = stale_detector.classify_metadata_drift(snap_dir, snap, target_org)
        summary = stale_detector.summary(drift)
        print(f"drift summary: {summary}", file=sys.stderr)
        if stale_detector.is_unknown(drift, require_present=bool(left)):
            print("Recovery blocked. Current or post-deployment state is missing or unknown. --force cannot bypass verification.",
                  file=sys.stderr)
            return EXIT_STALE_BLOCKED
        if stale_detector.is_blocking(drift) and not force_ack:
            print("Recovery blocked: verified drift; review the changes and use --force to override.", file=sys.stderr)
            return EXIT_STALE_BLOCKED

        # The live retrieval may take minutes. Verify the selected files and their hashes again.
        if revert_planner.build_revert_command(snap, snap_dir) != revert_cmd:
            print("Recovery stopped. The saved metadata changed during verification.", file=sys.stderr)
            return EXIT_STALE_BLOCKED

    revert_cmd = _append_forensic_chain(revert_cmd, snapshot_id, reason)
    if approved is not None:
        # Name the one wrapper command this approval covers; the child accepts only it.
        from torque.approval import authorize_child
        prefix = len(revert_planner._jsc_command())
        workspace_root, client_slug = approved["_scope"]
        authorize_child(workspace_root, client_slug, approved["id"], revert_cmd[prefix:])

    print(f"\nExecuting revert: {revert_planner.display_command(revert_cmd)}\n", file=sys.stderr)

    # Per Gemini-R4-P1-1: NO token minting here. PreToolUse hooks fire on
    # Claude <Bash> calls only; this subprocess invocation never triggers
    # any hook. Deploy_gate.py does NOT match `jsc deploy` (only matches
    # `sf project deploy`), so wrapper invocations bypass naturally.
    #
    # Per audit codex-R3-P1-20 + gemini-R4: enforce subprocess discipline.
    # Close stdin (DEVNULL) so a malformed revert tool can't hang on read;
    # capture stdout/stderr; apply a generous timeout for revert operations.
    REVERT_TIMEOUT_S = execution_timeout(revert_cmd)
    try:
        # The private pipe below is read as UTF-8, even when the terminal uses another code page.
        child_env = dict(os.environ, PYTHONIOENCODING="utf-8")
        child_env.pop(APPROVED_PARENT_ENV, None)
        if approved is not None:
            child_env[APPROVED_PARENT_ENV] = approved["id"]
        lease.ensure_ownership()
        child_env[REVERT_LEASE_ENV] = json.dumps({
            "org_id": lease.org.org_id_short, "owner_token": lease.lock_state["owner_token"],
            "parent_pid": os.getpid(), "snapshot_id": snapshot_id, **lease_checks})
        proc = subprocess.run(
            _direct_interpreter(revert_cmd, child_env),
            env=child_env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True, encoding="utf-8", errors="strict",
            timeout=REVERT_TIMEOUT_S,
        )
    except KeyboardInterrupt:
        proc = None
    except subprocess.TimeoutExpired:
        print(f"REVERT TIMEOUT after {REVERT_TIMEOUT_S}s. Outcome unknown. "
              "Inspect the target before retrying.", file=sys.stderr)
        return -1
    except UnicodeDecodeError as exc:
        from . import bundle
        bundle.atomic_write_bytes(snap_dir / "recovery-invalid-utf8.bin", exc.object)
        print("Recovery output was not valid UTF-8; outcome unknown. Inspect the target before retrying.", file=sys.stderr)
        return 30
    except FileNotFoundError as exc:
        print(f"REVERT command not found: {exc}", file=sys.stderr)
        return -2
    if proc is None or _interrupted(proc.returncode, proc.stderr):
        print("Recovery interrupted. Outcome unknown. Inspect the target before retrying.", file=sys.stderr)
        return EXIT_POST_FINALIZE_FAILED
    lease.ensure_ownership()
    if proc.stdout:
        print(proc.stdout)
    if proc.stderr:
        print(proc.stderr, file=sys.stderr)
    sent = {EXIT_SUCCESS: "written", EXIT_SUCCEEDED_PARTIAL: "written", EXIT_POST_FINALIZE_FAILED: "sent"}
    if left:
        prefix = f"Undo {sent[proc.returncode]}, except for " if proc.returncode in sent else "Not undone: "
        print(prefix + left, file=sys.stderr)
        return proc.returncode or EXIT_SUCCEEDED_PARTIAL
    blank = still_filled(snap) if proc.returncode in sent else []
    if blank:
        print(f"Undo {sent[proc.returncode]}, except for {', '.join(blank)}: blank before the change, and the CLI "
              "cannot clear a field this way. Clear by hand in Salesforce.", file=sys.stderr)
        return proc.returncode or EXIT_SUCCEEDED_PARTIAL
    return proc.returncode


def still_filled(snap: dict) -> list[str]:
    """The fields an update filled that were blank before: its undo does not clear them."""
    if snap["operation_type"] != "data_record_update":
        return []
    payload = snap["payload"]
    selected = selected_before_values(payload, snap.get("wrapper_command")) or {}
    after = {str(k).lower(): v for k, v in (payload.get("after_row") or {}).items()}
    return [field for field in restore_assignments(selected).blank if after.get(field.lower(), "unknown") not in (None, "")]
