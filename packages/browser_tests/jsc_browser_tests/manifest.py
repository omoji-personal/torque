"""Private run diagnostics with credential redaction and a bounded audit log.

Flow evidence can include client data. This is not a public export or a PII
anonymizer; keep manifests in the selected private workspace.
"""
from __future__ import annotations
from jsc_common.workspace import state_dir

import json
import os
from pathlib import Path
from dataclasses import asdict
from .diagnostics import redact

DEFAULT_AUDIT_LOG = None  # defaults resolved at call time

# Schema-bounded audit fields — anything else (incl. PII / raw payloads) is dropped.
_AUDIT_FIELDS = ("iso", "flow", "profile", "status", "score", "target_org", "action")


def write(path, cells, score, audit_entries, audit_log=None, extra=None) -> dict:
    """Write private run-manifest.json to `path` and append
    schema-bounded audit entries to the operator-private audit log (mode 0o600).
    `audit_log` overrides the default location (used by tests). Returns the manifest dict.
    """
    manifest = {
        "score": score,
        "cells": [
            {
                "flow": c.flow_name,
                "profile": c.profile,
                # Which variation of the flow this cell ran, its identity in the matrix and
                # the folder (inside the run folder) that holds only this cell's evidence.
                "variation": getattr(c, "variation", ""),
                "cell_id": getattr(c, "cell_id", ""),
                "artifact_dir": getattr(c, "artifact_dir", ""),
                "status": c.overall_status,
                "error": c.error,
                "steps": [asdict(step) for step in c.steps],
                "side_effects": c.side_effects,
                "test_record_ids": _test_ids(c),
            }
            for c in cells
        ],
    }
    if extra:
        manifest.update(extra)
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    manifest = redact(manifest)
    from .login import write_private
    write_private(p, json.dumps(manifest, indent=2))
    _append_audit(audit_entries, Path(audit_log) if audit_log else state_dir("audit-logs") / "browser-suite.log")
    return manifest


def _test_ids(cell) -> list:
    rows = (cell.side_effects or {}).get("rows", [])
    if not isinstance(rows, (list, tuple)):
        return []
    return [r.get("Id") for r in rows if isinstance(r, dict) and r.get("Id")]


def _bounded(entry: dict) -> dict:
    return redact({k: entry.get(k) for k in _AUDIT_FIELDS if k in entry})


def _append_audit(audit_entries, log_path: Path) -> None:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    if not audit_entries:
        return
    from torque.workspace import _file_lock
    if log_path.is_symlink() or (log_path.exists() and not log_path.is_file()):
        raise ValueError("The browser audit log must be a regular file")
    with _file_lock(log_path.with_name(log_path.name + ".lock")):
        flags = os.O_CREAT | os.O_APPEND | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(log_path, flags | getattr(os, "O_BINARY", 0), 0o600)
        with os.fdopen(fd, "a+b") as log:
            os.chmod(log_path, 0o600)
            if log.seek(0, os.SEEK_END):
                log.seek(-1, os.SEEK_END)
                if log.read(1) != b"\n":
                    log.write(b"\n")
            for e in audit_entries:
                log.write((json.dumps(_bounded(e)) + "\n").encode())
