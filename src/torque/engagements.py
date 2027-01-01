"""Engagements: a client or an internal initiative, tracked the same way.

Clients keep their existing folder and records. Initiatives live in
initiatives/<slug>/ with a binding.json (identity, kind, repositories) and a
state/engagement.json (title, owner, lifecycle). Client-only powers (org,
consent, approvals, connected mode, verify-deploy) are refused for initiatives.
"""
from __future__ import annotations

from datetime import date
import getpass
import json
import re
from pathlib import Path
from uuid import uuid4

from . import workspace as ws

KINDS = ("client", "initiative")
FOLDERS = {"client": "clients", "initiative": "initiatives"}
LIFECYCLE = ("active", "paused", "closed", "archived")
_SHARED = frozenset({"sessions", "changes", "context", "handoff"})
CAPABILITIES = {
    "client": _SHARED | {"org", "consent", "approvals", "connected", "verify_deploy"},
    "initiative": _SHARED,
}
PRIVATE_RULE = "/initiatives/"
_ISO_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


def require(kind: str, capability: str) -> None:
    if kind not in CAPABILITIES:
        raise ws.WorkspaceError(f"unknown engagement kind: {kind}")
    if capability not in CAPABILITIES[kind]:
        raise ws.WorkspaceError(f"{capability.replace('_', ' ')} is for clients only; an {kind} cannot use it")


def _actor() -> str:
    try:
        return getpass.getuser()
    except Exception:  # No login name available (containers); record that honestly.
        return "unknown"


def ensure_private_rule(root: Path) -> None:
    """Keep initiatives out of git in a workspace whose .gitignore lists private paths."""
    ignore = ws._inside(root, root / ".gitignore")
    if not ignore.exists():
        return
    lines = ws._ignore_rules(ignore)
    if "*" in lines or PRIVATE_RULE in lines:
        return
    ws._append_ignore(ignore, [PRIVATE_RULE])


def add_initiative(workspace: str | Path, name: str, owner: str | None = None) -> Path:
    root, _ = ws.load_workspace(workspace)
    ws.require_writable(root)
    slug = ws.new_slug(name)
    if owner is not None and (not owner.strip() or any(c in owner for c in "\r\n\0")):
        raise ws.WorkspaceError("owner must be nonempty and on one line")
    with ws._client_creation_lock(root):
        ws.require_writable(root)
        ensure_private_rule(root)
        parent = ws._inside(root, root / "initiatives")
        parent.mkdir(mode=0o700, exist_ok=True)
        folder = ws._inside(root, parent / slug)
        if folder.exists():
            raise ws.WorkspaceError(f"initiative slug already exists: {slug}; no existing data was replaced")
        with ws._registration_stage(root, slug) as pending:
            for directory in ("sessions", "changes", "artifacts", "context", "config", "state"):
                (pending / directory).mkdir(mode=0o700)
            now = ws._now()
            ws._write_json(pending / "binding.json", {"schema": "torque.binding/1", "id": str(uuid4()),
                                                      "kind": "initiative", "slug": slug, "repositories": []})
            ws._write_json(pending / "state" / "engagement.json", {
                "schema": "torque.engagement/1", "name": name.strip(), "owner": owner.strip() if owner else None,
                "state": "active", "created_at": now,
                "history": [{"state": "active", "at": now, "by": _actor()}]})
            ws.atomic_write_new(pending / "context.md", f"# {name.strip()}\n\n"
                                "Record this initiative's goal, scope, decisions, owners and open questions "
                                "here. Keep credentials out of these notes.\n")
            if folder.exists():
                raise ws.WorkspaceError(f"initiative slug already exists: {slug}; no existing data was replaced")
            pending.rename(folder)
    return folder


def load_initiative(workspace: str | Path, name: str) -> tuple[Path, dict, dict]:
    root, firm = ws.load_workspace(workspace)
    slug = ws.slug_for(name)
    folder = ws._inside(root, root / "initiatives" / slug)
    missing = (f'no initiative "{name.strip()}" in the workspace at {root} (no initiatives/{slug}/binding.json). '
               "List the initiatives with "
               + ws.command_text(["torque", "initiative", "list", "--workspace", str(root)])
               + ", or create this one with "
               + ws.command_text(["torque", "initiative", "add", name.strip(), "--workspace", str(root)]) + ".")
    binding = ws._read_json(ws._inside(root, folder / "binding.json"), missing)
    if (binding.get("schema") != "torque.binding/1" or binding.get("kind") != "initiative"
            or not isinstance(binding.get("id"), str) or not binding["id"].strip()
            or binding.get("slug") != slug or not isinstance(binding.get("repositories"), list)):
        raise ws.WorkspaceError(f"invalid initiative binding: {folder / 'binding.json'}")
    state = _read_state(folder)
    ws._check_spelling(name, state["name"])
    config = {"kind": "initiative", "slug": slug, "name": state["name"], "id": binding.get("id"),
              "owner": state.get("owner"), "state": state["state"], "history": state["history"],
              "repositories": binding["repositories"], "created_at": state.get("created_at")}
    return folder, firm, config


def _read_state(folder: Path) -> dict:
    path = ws._inside(folder, folder / "state" / "engagement.json")
    state = ws._read_json(path)
    history = state.get("history")
    owner = state.get("owner")
    if (state.get("schema") != "torque.engagement/1"
            or not isinstance(state.get("name"), str) or not state["name"].strip()
            or ws.slug_for(state["name"]) != folder.name
            or (owner is not None and not isinstance(owner, str))
            or not ws._session_timestamp(state.get("created_at"))
            or not isinstance(history, list) or not history
            or any(not isinstance(item, dict) or item.get("state") not in LIFECYCLE
                   or not ws._session_timestamp(item.get("at")) or not isinstance(item.get("by"), str)
                   for item in history)
            or history[-1]["state"] != state.get("state")):
        raise ws.WorkspaceError(f"invalid initiative state: {path}")
    return state


def list_engagements(workspace: str | Path, kind: str | None = None) -> list[dict]:
    if kind is not None and kind not in KINDS:
        raise ws.WorkspaceError(f"unknown engagement kind: {kind}")
    root, _ = ws.load_workspace(workspace)
    rows = []
    if kind in (None, "client"):
        rows += [{"kind": "client", "slug": c["slug"], "name": c["name"], "state": "active", "owner": None}
                 for c in ws.list_clients(root)]
    if kind in (None, "initiative"):
        parent = ws._inside(root, root / "initiatives")
        if parent.exists() and not parent.is_dir():
            raise ws.WorkspaceError("initiatives is not a directory")
        if parent.is_dir():
            for child in sorted(parent.iterdir()):
                ws._inside(root, child)
                if child.is_dir() and ws._inside(root, child / "binding.json").exists():
                    config = load_initiative(root, ws._registered_slug(child))[2]
                    rows.append({"kind": "initiative", "slug": config["slug"], "name": config["name"],
                                 "state": config["state"], "owner": config["owner"]})
    return rows


def set_state(workspace: str | Path, name: str, state: str, *, reason: str | None = None,
              review_date: str | None = None, outcome: str | None = None) -> dict:
    if state not in LIFECYCLE:
        raise ws.WorkspaceError(f"unknown lifecycle state: {state}")
    if state == "paused" and not (reason and reason.strip()):
        raise ws.WorkspaceError("pausing needs a reason")
    if state == "closed" and not (outcome and outcome.strip()):
        raise ws.WorkspaceError("closing needs an outcome")
    if review_date:
        try:
            valid = bool(_ISO_DATE.fullmatch(review_date.strip())) and bool(date.fromisoformat(review_date.strip()))
        except ValueError:
            valid = False
        if not valid:
            raise ws.WorkspaceError("the review date must be an ISO 8601 date (YYYY-MM-DD)")
    folder, _, _ = load_initiative(workspace, name)
    ws.require_writable(folder.parent.parent)
    # Use the existing cross-process lock for initiative publication as well as
    # lifecycle updates. Atomic replacement alone does not protect a read/modify/write.
    with ws._client_creation_lock(folder.parent.parent):
        ws.require_writable(folder.parent.parent)
        path = ws._inside(folder, folder / "state" / "engagement.json")
        record = _read_state(folder)
        entry = {"state": state, "at": ws._now(), "by": _actor()}
        for key, value in (("reason", reason), ("review_date", review_date), ("outcome", outcome)):
            if value:
                entry[key] = value.strip()
        record["state"] = state
        record["history"] = [*record["history"], entry]
        ws._atomic_replace_text(path, json.dumps(record, indent=2, ensure_ascii=False) + "\n")
        return load_initiative(workspace, name)[2]
