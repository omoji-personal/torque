"""The client's written agreement to connected (stage 2) work, recorded by the
consultant at a real terminal. In a connected workspace the gate refuses org
access for a client without an active, signed-off record."""
from __future__ import annotations

from datetime import date
import hashlib
import json
import os
from pathlib import Path
import re
from uuid import uuid4

from . import workspace as ws

SCHEMA = "torque.consent/1"
# A record that holds a guarded class. A Torque from before guarded reads does not
# know this schema and refuses org access for the client.
SCHEMA_GUARDED = "torque.consent/2"
SCHEMAS = (SCHEMA, SCHEMA_GUARDED)
FILE = "consent.json"
EVIDENCE_DIR = "consent-evidence"
DATA_CLASSES = ("metadata", "records", "debug_logs", "local_artifacts")
# Classes for guarded reads (docs/guarded-reads.md). They are agreed per org, in an
# approved org's `extra_data`, never in the client's list.
GUARDED_CLASSES = ("counts", "config_records", "test_records")
ORG_DATA_CLASSES = DATA_CLASSES + GUARDED_CLASSES
STATUSES = ("pending", "active", "suspended")
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}\Z")
# How long one Salesforce CLI call may take while consent is recorded (measured on Windows: 5 to 9 seconds
# warm, more on a cold start, which the usual ten seconds did not cover).
_RESOLVE_SECONDS = 60


def _require_operator(presence, confirm=None) -> None:
    """A person at a real terminal outside the session, who types back a code (the
    code is skipped only when a caller injects its own presence check)."""
    injected = presence is not None
    if presence is None:
        from .presence import operator_present as presence
    check = presence()
    if not check.ok:
        raise ws.WorkspaceError(f"consent is recorded by the consultant at a real terminal: {check.reason}")
    if confirm is not None or not injected:
        if confirm is None:
            from .presence import confirm_code as confirm
        if not confirm():
            raise ws.WorkspaceError("the confirmation code did not match; nothing was changed")


def _actor(workspace, presence, confirm, delegated, model_id, env, ancestors, getuid, root_owner=None):
    """(the delegated actor or None). The presence path is a15's, unchanged: it
    calls `_require_operator` exactly as before. The delegated path proves the
    caller is the workspace's named setup delegate (`delegation.delegated_actor`,
    an OS-account proof, not presence) and needs tier 2 already active (the
    default `require_tier2=True`: consent steps assume `ws.set_ai_access` already
    switched the workspace to connected, tier 2). `root_owner` is an injectable
    override for tests that cannot create a second real OS account."""
    if delegated:
        from . import delegation
        return delegation.delegated_actor(workspace, "setup", model_id=model_id, getuid=getuid, env=env,
                                          ancestors=ancestors, root_owner=root_owner)
    _require_operator(presence, confirm)
    return None


def _path(workspace, client) -> tuple[Path, Path]:
    """The client's consent.json path. This reads workspace.json again here, by
    plain path (ws.load_client -> ws.load_workspace), only to resolve the
    workspace root and confirm the client folder exists. On the delegated
    path this runs after `_actor` has already proven the caller's identity and
    tier 2 from delegation.py's protected, single-descriptor read
    (delegation.delegated_actor / _delegated_actor_and_config); nothing here is
    authorized from this second read, it only locates a path."""
    folder, _, _ = ws.load_client(workspace, client)
    return folder, ws._inside(folder, folder / FILE)


def load_consent(workspace, client) -> dict | None:
    _, path = _path(workspace, client)
    try:
        path.stat()
    except FileNotFoundError:
        return None
    item = ws._read_json(path)
    if item.get("schema") not in SCHEMAS:
        raise ws.WorkspaceError(f"invalid consent record: {path}")
    return item


def _resolver():
    """The org resolver for recording consent. The owner runs this at a terminal and would rather
    wait than be told the org is not authenticated: on Windows the Salesforce CLI can take longer
    than the resolver's usual ten seconds for one call when it starts cold."""
    from functools import partial
    from jsc_revert.org_detect import resolve_org
    return partial(resolve_org, timeout_seconds=_RESOLVE_SECONDS)


def _user() -> str:
    from jsc_revert.intent_marker import _current_user_name
    return _current_user_name()


def _save(path: Path, item: dict, *, delegated: bool = False) -> None:
    text = json.dumps(item, indent=2, ensure_ascii=False) + "\n"
    if path.exists():
        ws._atomic_replace_text(path, text, private=True)
    else:
        ws._write_json(path, item, private=True)
    if os.name != "nt":
        # F12: the a15 owner path keeps 0600 (unchanged). A setup delegate's own
        # uid writes 0644 instead, so the different account the gate and hooks
        # later run as can read it; the harness chowns it to root afterward.
        path.chmod(0o644 if delegated else 0o600)


def _valid_day(day: object) -> bool:
    if not isinstance(day, str) or not _DATE.fullmatch(day):
        return False
    # Earlier writers allowed all decimal digits. Check the calendar without rewriting the record.
    try:
        date(*map(int, day.split("-")))
    except ValueError:
        return False
    return True


def record_consent(workspace, client, agreed_on: str, evidence, data_allowed: list[str], orgs: list[str],
                   suspend_contacts: list[str], presence=None, resolve=None, *, delegated: bool = False,
                   model_id: str | None = None, env=None, ancestors=None, getuid=None, root_owner=None,
                   org_data: dict | None = None) -> dict:
    """Record (or replace) the agreement. A new record is pending until a second
    reviewer signs off. `delegated=True`: the workspace's setup delegate is
    recording this in place of the consultant at a real terminal; the record
    gains `recorded_by_actor` (the delegate's identity and kind). `org_data`
    maps an approved org's alias to the classes agreed for that org beyond the
    client's list (records for a sandbox, say); the guarded classes go only there."""
    ws.require_writable(workspace)
    if model_id is not None and not delegated:
        raise ws.WorkspaceError("--model-id applies only to a delegated call (pass --delegated too)")
    actor = _actor(workspace, presence, None, delegated, model_id, env, ancestors, getuid, root_owner)
    if not _valid_day(agreed_on) or not agreed_on.isascii():
        raise ws.WorkspaceError("agreed_on must be a real date, YYYY-MM-DD")
    unknown = [c for c in data_allowed if c not in DATA_CLASSES]
    if unknown or not data_allowed:
        raise ws.WorkspaceError(f"unknown data class: {', '.join(unknown) or 'none given'} "
                                f"(choose from {', '.join(DATA_CLASSES)})")
    if not orgs:
        raise ws.WorkspaceError("list at least one approved org alias")
    org_data = _checked_org_data(workspace, org_data, orgs, data_allowed, delegated)
    resolve = resolve or _resolver()
    approved = []
    for alias in dict.fromkeys(orgs):
        info = resolve(alias)
        if info is None:
            from .gate_connected import ORG_IDENTITY_QUERY
            raise ws.WorkspaceError(f"could not resolve org alias {alias!r}: the Salesforce CLI did not confirm "
                                    f"it (not authenticated, or no answer within {_RESOLVE_SECONDS} seconds for "
                                    f"one call). Check it with `{ORG_IDENTITY_QUERY.replace('ALIAS', alias)}`, "
                                    "which prints no credential, then run this again")
        entry = {"alias": alias, "org_id_18": info.org_id_18, "kind": info.detected_org_type}
        instance = getattr(info, "instance_url", None)
        if isinstance(instance, str) and instance:
            entry["instance_url"] = instance
        if alias in org_data:
            entry["extra_data"] = org_data[alias]
        approved.append(entry)
    folder, path = _path(workspace, client)
    try:
        source = Path(evidence).expanduser().resolve()
    except (OSError, RuntimeError) as exc:
        raise ws.WorkspaceError("cannot locate the agreement file") from exc
    if ws.foreign_engagement(folder, source):
        raise ws.WorkspaceError("the agreement belongs to a different client or initiative")
    if not source.is_file():
        raise ws.WorkspaceError(f"agreement file does not exist: {source}")
    if not source.stat().st_size:
        raise ws.WorkspaceError("the agreement file is empty")
    target_dir = ws._inside(folder, folder / EVIDENCE_DIR)
    target_dir.mkdir(mode=0o700, exist_ok=True)
    target = ws._inside(folder, target_dir / (uuid4().hex + ws.copy_suffix(source)))
    ws.copy_private(source, target)
    guarded = any(c in GUARDED_CLASSES for classes in org_data.values() for c in classes)
    item = {"schema": SCHEMA_GUARDED if guarded else SCHEMA, "client": ws.slug_for(client), "status": "pending",
            "agreed_on": agreed_on,
            "evidence": {"path": target.relative_to(folder).as_posix(),
                         "sha256": hashlib.sha256(target.read_bytes()).hexdigest()},
            "data_allowed": list(dict.fromkeys(data_allowed)), "approved_orgs": approved,
            "suspend_contacts": [c.strip() for c in suspend_contacts if c and c.strip()],
            "reviewer": None, "recorded_by": _user(), "recorded_at": ws._now()}
    if actor is not None:
        item["recorded_by"] = actor.account
        item["recorded_by_actor"] = actor.as_dict()
    with ws._folder_lock(folder):
        _save(path, item, delegated=delegated)
    return item


def _checked_org_data(workspace, org_data, orgs, data_allowed, delegated: bool) -> dict:
    """The per-org classes as given, checked: each alias is an approved org, each
    class is known, and a guarded class is recorded only by the consultant, while
    guarded reads are on, for an org that also has metadata."""
    if org_data is None:
        return {}
    if not isinstance(org_data, dict):
        raise ws.WorkspaceError("org data is given as ALIAS=class,class")
    out = {}
    for alias, classes in org_data.items():
        if alias not in orgs:
            raise ws.WorkspaceError(f"--org-data names {alias!r}, which is not one of the approved orgs")
        if not isinstance(classes, (list, tuple)) or not classes or any(c not in ORG_DATA_CLASSES for c in classes):
            raise ws.WorkspaceError(f"unknown data class for {alias} (choose from {', '.join(ORG_DATA_CLASSES)})")
        out[alias] = list(dict.fromkeys(classes))
        if not set(out[alias]) & set(GUARDED_CLASSES):
            continue
        if delegated:
            raise ws.WorkspaceError("a guarded data class is recorded by the consultant at a real terminal")
        if not ws.guarded_reads_on(ws.load_workspace(workspace)[1]):
            raise ws.WorkspaceError("guarded reads are off for this workspace; the owner turns them on with "
                                    "`torque workspace guarded-reads on --path W`")
        if "metadata" not in set(data_allowed) | set(out[alias]):
            raise ws.WorkspaceError(f"a guarded data class needs metadata for the same org ({alias})")
    return out


def _update(workspace, client, presence, change, *, delegated: bool = False, model_id: str | None = None,
           env=None, ancestors=None, getuid=None, root_owner=None) -> dict:
    ws.require_writable(workspace)
    folder, path = _path(workspace, client)
    # Looked at before the code is asked for: with nothing to change, the consultant types nothing.
    # A delegated call is first refused or allowed for who is calling (agent session, tier 2, delegate).
    if not delegated and not path.exists():
        raise ws.WorkspaceError("no consent record; run torque client consent record first")
    actor = _actor(workspace, presence, None, delegated, model_id, env, ancestors, getuid, root_owner)
    with ws._folder_lock(folder):
        item = load_consent(workspace, client)
        if item is None:
            raise ws.WorkspaceError("no consent record; run torque client consent record first")
        if item.get("client") != ws.slug_for(client):
            raise ws.WorkspaceError("the consent record belongs to another client")
        change(item, actor)
        _save(path, item, delegated=delegated)
    return item


def sign_off(workspace, client, reviewer: str, presence=None, *, delegated: bool = False,
            model_id: str | None = None, env=None, ancestors=None, getuid=None, root_owner=None) -> dict:
    """The second reviewer's sign-off. It activates a pending record; it does
    not lift a suspension (record the agreement again for that). `delegated=True`:
    the workspace's setup delegate signs off in place of the consultant; the
    reviewer entry gains `signed_off_by` (the delegate's identity and kind)."""
    ws.require_writable(workspace)
    if model_id is not None and not delegated:
        raise ws.WorkspaceError("--model-id applies only to a delegated call (pass --delegated too)")
    if not isinstance(reviewer, str) or not reviewer.strip():
        raise ws.WorkspaceError("name the second reviewer")

    warnings = []

    def apply(item, actor):
        warnings.extend(agreement_problems(ws.load_client(workspace, client)[0], item))
        item["reviewer"] = {"name": reviewer.strip(), "signed_off_at": ws._now(),
                            **({"signed_off_by": actor.as_dict()} if actor else {})}
        if item.get("status") == "pending":
            item["status"] = "active"
    item = _update(workspace, client, presence, apply, delegated=delegated, model_id=model_id, env=env,
                   ancestors=ancestors, getuid=getuid, root_owner=root_owner)
    # Diagnostics describe this inspection only, never the saved consent record.
    item.pop("problems", None)
    if warnings:
        item["problems"] = warnings
    return item


def suspend(workspace, client, presence=None) -> dict:
    def apply(item, actor):
        item["status"] = "suspended"
        item["suspended_at"] = ws._now()
    return _update(workspace, client, presence, apply)


def _orgs(consent: dict | None) -> list[dict]:
    orgs = consent.get("approved_orgs") if isinstance(consent, dict) else None
    if not isinstance(orgs, list):
        return []
    return [o for o in orgs if isinstance(o, dict) and isinstance(o.get("alias"), str)
            and isinstance(o.get("org_id_18"), str) and isinstance(o.get("kind"), str)]


def _signed_off(reviewer) -> bool:
    if not isinstance(reviewer, dict) or not isinstance(reviewer.get("name"), str) or not reviewer["name"].strip():
        return False
    return ws._session_timestamp(reviewer.get("signed_off_at"))


COPY_CHANGED = "the stored agreement copy differs from its recorded hash"


def agreement_problems(folder: Path, item: dict | None) -> list[str]:
    """Local inspection only. Connected access does not require the reader to hold the private copy.
    Only COPY_CHANGED speaks against the consent; the others say what could not be looked at."""
    if item is None:
        return []
    problems = []
    if not ws._session_timestamp(item.get("recorded_at")):
        problems.append("the agreement recording time (recorded_at) is missing or invalid")
    evidence = item.get("evidence")
    if not isinstance(evidence, dict):
        return problems + ["the stored agreement reference is missing or invalid"]
    relative, digest = evidence.get("path"), evidence.get("sha256")
    if (not ws._relative_reference(relative) or relative.split("/")[:-1] != [EVIDENCE_DIR]
            or ":" in relative):
        return problems + ["the stored agreement copy has an invalid path"]
    if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
        return problems + ["the recorded agreement hash is missing or invalid"]
    try:
        copy = ws._inside(folder, folder / relative)
        if ws._file_hash(copy) != digest:
            problems.append(COPY_CHANGED)
    except FileNotFoundError:
        problems.append("the stored agreement copy is missing")
    except (OSError, ValueError, RuntimeError):
        problems.append("the stored agreement copy could not be checked")
    return problems


def consent_problems(consent: dict | None, client: str | None = None) -> list[str]:
    """Why this record does not permit org access; empty when it does. With `client`
    (a slug), the record must be that client's."""
    if consent is None:
        return ["no consent record"]
    problems = []
    if consent.get("schema") not in SCHEMAS:
        problems.append("the consent record has an unknown schema")
    if client is not None and consent.get("client") != client:
        problems.append("the consent record belongs to another client")
    if not _valid_day(consent.get("agreed_on")):
        problems.append("agreed_on must be a real date, YYYY-MM-DD")
    status = consent.get("status")
    if status == "suspended":
        problems.append("consent is suspended")
    if not _signed_off(consent.get("reviewer")):
        problems.append("no second-reviewer sign-off")
    elif status != "active" and status != "suspended":
        problems.append(f"consent status is {status!r}")
    orgs = consent.get("approved_orgs")
    entries = _orgs(consent)
    if not isinstance(orgs, list) or not orgs or len(entries) != len(orgs):
        problems.append("no approved orgs" if not orgs else "the approved org list is malformed")
    ids = {}
    for org in entries:
        alias, org_id = org["alias"], org["org_id_18"]
        if not alias.strip() or not org["kind"].strip():
            problems.append("an approved org has a blank alias or kind")
        if not re.fullmatch(r"[A-Za-z0-9]{15}(?:[A-Za-z0-9]{3})?", org_id):
            problems.append(f"the org ID for {alias!r} must be 15 or 18 letters and digits")
        if ids.setdefault(alias, org_id) != org_id:
            problems.append(f"alias {alias!r} has different org IDs")
    data = consent.get("data_allowed")
    extras = [o["extra_data"] for o in orgs if isinstance(o, dict) and "extra_data" in o] if isinstance(orgs, list) else []
    if not isinstance(data, list) or any(c not in DATA_CLASSES for c in data) \
            or any(not isinstance(e, list) or any(c not in ORG_DATA_CLASSES for c in e) for e in extras):
        problems.append("the data classes are malformed")
    elif not data and not any(extras):
        problems.append("no data class was agreed for the client or any org")
    else:
        guarded = [e for e in extras if set(e) & set(GUARDED_CLASSES)]
        if guarded and consent.get("schema") == SCHEMA:
            # Written by hand: record_consent gives such a record the schema an older Torque refuses.
            problems.append("a guarded data class needs the newer consent format")
        if any("metadata" not in set(data) | set(e) for e in guarded):
            problems.append("a guarded data class needs metadata for the same org")
    return problems


def approved_org(consent: dict | None, alias: str | None) -> dict | None:
    if not alias:
        return None
    return next((o for o in _orgs(consent) if o["alias"] == alias), None)


def data_allowed(consent: dict | None, alias: str | None = None) -> set[str]:
    """The data classes the agreement covers: the client's list, and with `alias` also
    the classes agreed for that one org (its `extra_data`)."""
    data = consent.get("data_allowed") if isinstance(consent, dict) else None
    allowed = {c for c in data if c in DATA_CLASSES} if isinstance(data, list) else set()
    extra = (approved_org(consent, alias) or {}).get("extra_data") if alias else None
    if isinstance(extra, list):
        allowed |= {c for c in extra if c in ORG_DATA_CLASSES}
    return allowed
