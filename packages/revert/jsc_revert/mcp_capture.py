#!/usr/bin/env python3
"""
jsc_revert.mcp_capture — subprocess CLI for the earlier toolkit's MCP server (Node) to call.

Closes Codex-R5-P0-2 Route B per plan-v5 Closure 4 (with Codex-R5-P1-5 fix:
post-capture failures must be visible to caller).

That MCP server (Node, kept in the earlier toolkit's repository per
mcp-server-discipline.md) shells out to this CLI for write-tool snapshots:

  Node side:
    spawnSync('python3', ['-m', 'jsc_revert.mcp_capture',
                          '--operation', 'apex_run_pre'],
              { input: JSON.stringify(payload), timeout: 25000, encoding: 'utf8' })

  Python side (this CLI):
    Reads JSON payload from stdin → routes to the matching capture handler →
    prints JSON result to stdout. Returns exit 0 on success, exit 1 on
    handler failure. Bridge spec at packages/revert/jsc_revert_bridge.reference.js.

Operations supported (Phase I.3 scope):
  --operation apex_run_pre        snapshot before anonymous Apex run
  --operation apex_run_post       capture after-state + finalize manifest
  --operation apex_run_failed     mark snapshot failed; preserve evidence
  --operation deploy_pre          snapshot before deploy_metadata MCP call
  --operation deploy_post         finalize manifest after successful deploy
  --operation deploy_failed       mark snapshot failed
  --version                       print version + exit (used by bridge startup check)

Phase I.4 will replace the stub handlers with full snapshot machinery from
the jsc_revert package (org_sequence, snapshot_pre, manifest, etc.).
For Phase I.3 the handlers persist a minimal stub manifest to confirm the
bridge round-trip works empirically.
"""

from __future__ import annotations
from jsc_common.workspace import state_dir

import argparse
import hashlib
import json
import re
import sys
import time
import uuid
from pathlib import Path

from . import __version__, bundle, evidence_json
from .org_sequence import _lease_edit


VALID_OPERATIONS = (
    "apex_run_pre", "apex_run_post", "apex_run_failed",
    "deploy_pre", "deploy_post", "deploy_failed",
)

DEFAULT_REVERT_DIR = None  # compatibility symbol; defaults resolve at call time

# snapshot_id is generated internally as uuid4().hex[:16] for *_pre ops, but the
# *_post / *_failed ops take it from the caller (Node bridge) payload. A
# malicious/buggy payload with snapshot_id='../../etc/x' would escape the revert
# dir via `base / safe_org / snapshot_id` (MCP-PATH-TRAVERSAL, full-repo TAA
# 2026-05-31). Restrict to the hex/uuid shape we actually mint.
_SNAPSHOT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def _stub_manifest_dir(target_org: str, snapshot_id: str, *, new: bool = False) -> Path:
    """Phase I.3 stub: write under <selected-client>/state/revert/<org>/<snap>/.
    Phase I.4 will use the full org_id_short-keyed structure.

    Both path segments are sanitized so a caller-supplied snapshot_id (the
    *_post / *_failed handlers read it from the bridge payload) cannot traverse
    out of the revert root."""
    if not isinstance(snapshot_id, str) or not _SNAPSHOT_ID_RE.fullmatch(snapshot_id):
        raise ValueError("invalid snapshot_id")
    if not isinstance(target_org, str) or not target_org.strip():
        raise ValueError("invalid target_org")
    base = state_dir("revert", legacy_env="JSC_REVERT_DIR")
    base.mkdir(parents=True, exist_ok=True, mode=0o700)
    safe_org = "".join(c if c.isalnum() or c == "-" else "_" for c in target_org)
    snap_dir = base / safe_org / snapshot_id
    for part in (snap_dir.parent, snap_dir, snap_dir / "manifest.json"):
        if part.is_symlink() or (part.exists() and bundle.is_link(part)):
            raise ValueError("Unexpected link in snapshot path")
    snap_dir.parent.mkdir(exist_ok=True, mode=0o700)
    snap_dir.mkdir(exist_ok=not new, mode=0o700)
    return snap_dir


def handle_apex_run_pre(payload: dict) -> dict:
    """Capture pre-run state for an anonymous Apex execution.

    Phase I.3 stub: persist payload + generate snapshot_id. Phase I.4 will
    add real per-touched-object row counts + max LastModifiedDate.
    """
    target_org = payload.get("target_org") or payload.get("targetOrg")
    apex_code = payload.get("apex_code", "")
    if not target_org:
        raise ValueError("apex_run_pre payload missing target_org / targetOrg")

    snapshot_id = uuid.uuid4().hex[:16]
    snap_dir = _stub_manifest_dir(target_org, snapshot_id, new=True)
    apex_sha = hashlib.sha256(apex_code.encode()).hexdigest()

    manifest = {
        "schema_version": 4,
        "snapshot_id": snapshot_id,
        "captured_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "snapshot_status": "pre_only",  # post hasn't run yet
        "operation_type": "apex_run",
        "wrapper_command": f"mcp:execute_anonymous_apex --target-org {target_org}",
        "phase": "pre",
        "phase_i3_stub": True,
        "payload": {
            "apex_input_sha256": "sha256:" + apex_sha,
            "apex_input_length_chars": len(apex_code),
            "target_org": target_org,
            "touched_objects_declared": payload.get("touched_objects", []),
            "touch_method": "declared" if payload.get("touched_objects") else "unknown",
        },
    }
    bundle.atomic_write_text(snap_dir / "apex_input.apex", apex_code)
    bundle.atomic_write_json(snap_dir / "manifest.json", manifest)
    return {"snapshot_id": snapshot_id, "status": "pre_only", "manifest_dir": str(snap_dir)}


def _finalize(path: Path, original: bytes, manifest: dict, target_org: str, snapshot_id: str, operation: str) -> None:
    # Two aliases can have the same folder spelling. Check the original identity
    # and claim the pending state only once, even with simultaneous callbacks.
    with _lease_edit(path):
        if bundle.is_link(path) or path.read_bytes() != original:
            raise ValueError("Pending snapshot changed while saving")
        current = evidence_json.loads(original.decode("utf-8-sig"))
        for record in (manifest, current):
            if (record.get("snapshot_id") != snapshot_id or record.get("operation_type") != operation
                    or record.get("phase_i3_stub") is not True
                    or record["payload"].get("target_org") != target_org):
                raise ValueError("Callback does not match this bridge snapshot")
        if current.get("snapshot_status") != "pre_only" or current.get("phase") != "pre":
            raise ValueError("Bridge snapshot is no longer pending")
        if operation == "apex_run":
            source = path.with_name("apex_input.apex")
            if bundle.is_link(source):
                raise ValueError("Linked Apex source")
            data = source.read_bytes()
            # Older Windows captures wrote text with native line endings.
            candidates = (data, data.replace(b"\r\n", b"\n"))
            if current["payload"].get("apex_input_sha256") not in {
                    "sha256:" + hashlib.sha256(raw).hexdigest() for raw in candidates}:
                raise ValueError("Saved Apex source changed")
        bundle.atomic_write_json(path, manifest)


def handle_apex_run_post(payload: dict) -> dict:
    """Finalize a previously-pre-snapshotted apex run with after-state."""
    snapshot_id = payload.get("snapshot_id")
    target_org = payload.get("target_org") or payload.get("targetOrg")
    if not snapshot_id or not target_org:
        raise ValueError("apex_run_post requires snapshot_id + target_org")

    snap_dir = _stub_manifest_dir(target_org, snapshot_id)
    manifest_path = snap_dir / "manifest.json"
    if not manifest_path.exists():
        raise FileNotFoundError(f"no pre-manifest at {manifest_path}; cannot finalize")

    original = manifest_path.read_bytes()
    manifest = evidence_json.loads(original.decode("utf-8-sig"))
    result = payload.get("result") if isinstance(payload.get("result"), dict) else {}
    complete = result.get("success") is True and result.get("compiled") is True and not result.get("exceptionMessage")
    manifest["snapshot_status"] = manifest["phase"] = "complete" if complete else "partial"
    manifest["finalized_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    manifest["payload"]["result_summary"] = {
        "success": result.get("success"),
        "compiled": result.get("compiled"),
        "exception_message": result.get("exceptionMessage"),
    }
    _finalize(manifest_path, original, manifest, target_org, snapshot_id, "apex_run")
    return {"snapshot_id": snapshot_id, "status": manifest["snapshot_status"], "manifest_dir": str(snap_dir)}


def handle_apex_run_failed(payload: dict) -> dict:
    """Mark a snapshot failed; preserve pre-state for manual recovery.

    Codex-R6-P1-5 fix: fail closed if no pre-manifest exists. Previously
    silently returned success for unknown snapshot_id, masking integration
    bugs (Node bridge calling failed-handler with wrong/stale snapshot_id).
    Caller MUST receive an error so the operator sees post-capture failure.
    """
    snapshot_id = payload.get("snapshot_id")
    target_org = payload.get("target_org") or payload.get("targetOrg")
    if not snapshot_id or not target_org:
        raise ValueError("apex_run_failed requires snapshot_id + target_org")

    snap_dir = _stub_manifest_dir(target_org, snapshot_id)
    manifest_path = snap_dir / "manifest.json"
    if not manifest_path.exists():
        # Create a partial-manifest "orphan failure" record so operator has
        # SOME evidence the failed-handler was called for this snapshot_id,
        # then raise so the caller knows finalization failed.
        orphan = {
            "schema_version": 4, "snapshot_id": snapshot_id,
            "captured_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "snapshot_status": "orphan_failure",
            "operation_type": "apex_run",
            "phase": "failed_without_pre_manifest",
            "phase_i3_stub": True,
            "payload": {
                "target_org": target_org,
                "error_message": payload.get("error", ""),
                "warning": "apex_run_failed called for snapshot_id with no pre-manifest; "
                           "integration bug — caller passed unknown/stale snapshot_id",
            },
        }
        with _lease_edit(manifest_path):
            if not manifest_path.exists():
                bundle.atomic_write_json(manifest_path, orphan)
        raise FileNotFoundError(
            f"apex_run_failed: no pre-manifest for snapshot_id={snapshot_id!r}. "
            f"Orphan failure manifest persisted at {manifest_path} for forensics. "
            f"Caller likely passed a wrong/stale snapshot_id."
        )
    original = manifest_path.read_bytes()
    manifest = evidence_json.loads(original.decode("utf-8-sig"))
    manifest["snapshot_status"] = "failed"
    manifest["phase"] = "failed"
    manifest["failed_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    manifest["payload"]["error_message"] = payload.get("error", "")
    _finalize(manifest_path, original, manifest, target_org, snapshot_id, "apex_run")
    return {"snapshot_id": snapshot_id, "status": "failed", "manifest_dir": str(snap_dir)}


def handle_deploy_pre(payload: dict) -> dict:
    """Stub: snapshot before deploy_metadata MCP call."""
    target_org = payload.get("target_org") or payload.get("targetOrg")
    if not target_org:
        raise ValueError("deploy_pre payload missing target_org / targetOrg")
    snapshot_id = uuid.uuid4().hex[:16]
    snap_dir = _stub_manifest_dir(target_org, snapshot_id, new=True)
    manifest = {
        "schema_version": 4, "snapshot_id": snapshot_id,
        "captured_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "snapshot_status": "pre_only",
        "operation_type": "deploy_metadata",
        "wrapper_command": f"mcp:deploy_metadata --target-org {target_org}",
        "phase": "pre", "phase_i3_stub": True,
        "payload": {
            "target_org": target_org,
            "selectors": {
                "metadata_args": payload.get("metadata", []),
                "manifest_paths": payload.get("manifest", []),
                "source_dirs": payload.get("source_dir", []),
            },
        },
    }
    bundle.atomic_write_json(snap_dir / "manifest.json", manifest)
    return {"snapshot_id": snapshot_id, "status": "pre_only", "manifest_dir": str(snap_dir)}


def handle_deploy_post(payload: dict) -> dict:
    snapshot_id = payload.get("snapshot_id")
    target_org = payload.get("target_org") or payload.get("targetOrg")
    if not snapshot_id or not target_org:
        raise ValueError("deploy_post requires snapshot_id + target_org")
    snap_dir = _stub_manifest_dir(target_org, snapshot_id)
    manifest_path = snap_dir / "manifest.json"
    if not manifest_path.exists():
        raise FileNotFoundError(f"no pre-manifest at {manifest_path}")
    original = manifest_path.read_bytes()
    manifest = evidence_json.loads(original.decode("utf-8-sig"))
    complete = payload.get("status") == "Succeeded" or (type(payload.get("status")) is int and payload["status"] == 0)
    manifest["snapshot_status"] = manifest["phase"] = "complete" if complete else "partial"
    manifest["finalized_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    manifest["payload"]["deploy_id"] = payload.get("deploy_id")
    manifest["payload"]["deploy_status_code"] = payload.get("status")
    _finalize(manifest_path, original, manifest, target_org, snapshot_id, "deploy_metadata")
    return {"snapshot_id": snapshot_id, "status": manifest["snapshot_status"], "manifest_dir": str(snap_dir)}


def handle_deploy_failed(payload: dict) -> dict:
    """Mark a deploy snapshot failed. Codex-R6-P1-5 fix: fail closed if no pre-manifest."""
    snapshot_id = payload.get("snapshot_id")
    target_org = payload.get("target_org") or payload.get("targetOrg")
    if not snapshot_id or not target_org:
        raise ValueError("deploy_failed requires snapshot_id + target_org")
    snap_dir = _stub_manifest_dir(target_org, snapshot_id)
    manifest_path = snap_dir / "manifest.json"
    if not manifest_path.exists():
        orphan = {
            "schema_version": 4, "snapshot_id": snapshot_id,
            "captured_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "snapshot_status": "orphan_failure",
            "operation_type": "deploy_metadata",
            "phase": "failed_without_pre_manifest",
            "phase_i3_stub": True,
            "payload": {
                "target_org": target_org,
                "error_message": payload.get("error", ""),
                "warning": "deploy_failed called for snapshot_id with no pre-manifest; "
                           "integration bug — caller passed unknown/stale snapshot_id",
            },
        }
        with _lease_edit(manifest_path):
            if not manifest_path.exists():
                bundle.atomic_write_json(manifest_path, orphan)
        raise FileNotFoundError(
            f"deploy_failed: no pre-manifest for snapshot_id={snapshot_id!r}. "
            f"Orphan failure manifest persisted at {manifest_path} for forensics."
        )
    original = manifest_path.read_bytes()
    manifest = evidence_json.loads(original.decode("utf-8-sig"))
    manifest["snapshot_status"] = "failed"
    manifest["phase"] = "failed"
    manifest["failed_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    manifest["payload"]["error_message"] = payload.get("error", "")
    _finalize(manifest_path, original, manifest, target_org, snapshot_id, "deploy_metadata")
    return {"snapshot_id": snapshot_id, "status": "failed", "manifest_dir": str(snap_dir)}


HANDLERS = {
    "apex_run_pre": handle_apex_run_pre,
    "apex_run_post": handle_apex_run_post,
    "apex_run_failed": handle_apex_run_failed,
    "deploy_pre": handle_deploy_pre,
    "deploy_post": handle_deploy_post,
    "deploy_failed": handle_deploy_failed,
}


def main() -> int:
    parser = argparse.ArgumentParser(description="MCP server Route B bridge")
    parser.add_argument("--operation", choices=VALID_OPERATIONS,
                        help="snapshot operation to perform")
    parser.add_argument("--version", action="store_true",
                        help="print version + exit (used by bridge startup check)")
    args = parser.parse_args()

    if args.version:
        print(f"jsc_revert.mcp_capture {__version__}")
        return 0

    if not args.operation:
        sys.stderr.write("error: --operation required (or --version)\n")
        return 1

    try:
        stream = getattr(sys.stdin, "buffer", None)
        raw = stream.read().decode("utf-8") if stream is not None else sys.stdin.read()
        if not raw.strip():
            sys.stderr.write("error: empty stdin payload\n")
            return 1
        payload = evidence_json.loads(raw)
    except ValueError as e:
        sys.stderr.write(f"error: invalid JSON on stdin: {e}\n")
        return 1

    handler = HANDLERS[args.operation]
    try:
        result = handler(payload)
    except Exception as e:
        sys.stderr.write(f"error: {args.operation} failed ({type(e).__name__}). "
                         "Check target_org, snapshot_id and the saved capture.\n")
        return 1

    print(json.dumps(result))
    return 1 if result.get("status") == "partial" else 0


if __name__ == "__main__":
    sys.exit(main())
