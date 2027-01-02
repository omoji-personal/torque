"""`torque check deployed`: what a deploy left in the org, read-only.

Retrieves the same components into a fresh private temporary folder and compares them with the submitted
source; reads flow activation through the flow definition (the advisory package's route); reads which
permission sets grant each new field (FieldPermissions) and whether each validation rule is active.
Every Salesforce CLI call names --target-org, goes through Torque's launcher with an argument list, and
only retrieves or queries: nothing in the org changes. `sf org display` is never called.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import tempfile

from jsc_common.coverage import closing_line

from . import compare, rules, scope as scopes
from .components import find_project, read_tree
from .config import ConfigError
from .deploy_result import ResultError, _first_object, plain_name
from .gaps import error_line, gap, line as gap_line
from .rules_access import needs_grant

try:  # the shared launcher finds sf where Windows installs it as a batch file
    from jsc_common.tools import run as run_tool
except ImportError:  # pragma: no cover
    run_tool = subprocess.run

LABEL = ("proven against a stubbed CLI and a mutation corpus; re-run live on 2026-11-14 on a Developer Edition org "
         "for the positive case and four negative cases (a changed formula, a revoked grant, a permission set entry "
         "removed by a deploy, a grant in the org that the file does not name); not yet run against a sandbox or a "
         "production org")
STATUSES = ("same", "unexplained-additions", "partly-compared", "different", "could-not-compare", "not-in-org")
RETRIEVABLE = {"CustomField", "CustomObject", "ValidationRule", "RecordType", "Flow", "PermissionSet",
               "PermissionSetGroup", "CustomPermission", "Profile", "FlexiPage", "Layout", "CustomMetadata",
               "ApexClass", "ApexTrigger"}
NOT_FOUND = re.compile(r"Entity of type '(\w+)' named '([^']+)' cannot be found")
CHUNK = 100
RETRIEVE_TIMEOUT = 900


class InputError(ValueError):
    pass


def _reason(proc) -> str:
    try:
        from jsc_advisory.sf import first_reason
    except ImportError:  # pragma: no cover
        return (proc.stderr or proc.stdout or "no output").strip()[:220]
    return first_reason(proc.stderr or "", proc.stdout or "")


def retrieve(alias: str, members: list[str], folder: str) -> tuple[set, list[str], int, dict, dict]:
    """Only a successful batch supplies evidence, including its own set of profile references."""
    missing, errors, ok = set(), [], 0
    returned, included = {}, {}
    for i in range(0, len(members), CHUNK):
        batch = members[i:i + CHUNK]
        dest = os.path.join(folder, f"batch-{i}")
        try:
            os.mkdir(dest)
        except OSError as exc:
            errors.append(f"Could not create a retrieve folder: {exc}")
            continue
        argv = ["sf", "project", "retrieve", "start", "--target-org", alias, "--target-metadata-dir", dest,
                "--unzip", "--json"]
        for m in batch:
            argv += ["--metadata", m]
        try:
            proc = run_tool(argv, capture_output=True, text=True, timeout=RETRIEVE_TIMEOUT, cwd=folder)
        except (subprocess.TimeoutExpired, OSError) as exc:
            errors.append(f"sf project retrieve start: {type(exc).__name__}")
            continue
        issues = []
        try:
            payload, _ = _first_object(proc.stdout or "", issues=issues)
        except ResultError as exc:
            errors.append(str(exc))
            continue
        result = payload.get("result") if isinstance(payload, dict) else None
        if proc.returncode != 0 or not isinstance(result, dict):
            message = payload.get("message") if isinstance(payload, dict) else None
            errors.append(" ".join(str(message or _reason(proc)).split())[:240])
            continue
        if (issues or str(payload.get("status")) != "0" or result.get("done") is not True
                or result.get("success") is not True or result.get("status") != "Succeeded"):
            errors.append("The CLI did not return a single completed successful retrieve.")
            continue
        messages = result.get("messages") or []
        if not isinstance(messages, list):
            messages = [messages]
        absent = set()
        for msg in messages:
            m = NOT_FOUND.search(str(msg.get("problem") if isinstance(msg, dict) else msg))
            if m:
                # the message can hold the escaped name (a Layout with a slash)
                absent.update((m.group(1), name) for name in (m.group(2).lower(), plain_name(m.group(2))))
        requested = {(t, n.lower()) for t, _, n in (m.partition(":") for m in batch)}
        visible = requested - absent
        try:
            items = read_tree([dest], keep_objects=True)
        except OSError as exc:
            errors.append(f"Could not read a retrieve folder: {exc}")
            continue
        missing.update(requested & absent)
        ok += 1
        for item in items:
            if item.key not in visible:
                continue
            if item.key in returned:
                # Two different source files for this component cannot be compared by picking one.
                returned[item.key] = None
                errors.append("The retrieve returned multiple definitions of a requested component.")
                continue
            returned[item.key] = item
            included[item.key] = visible
    return missing, errors, ok, returned, included


def _client():
    from jsc_advisory.sf import SfClient
    return SfClient()


def _namespace(ns: str) -> str:
    from jsc_advisory.sf import soql_literal
    return f"NamespacePrefix = '{soql_literal(ns)}'" if ns else "NamespacePrefix = null"


def referenced(comps) -> set[str]:
    """The components a profile's access entries name, as retrieve members. A profile retrieve returns an access
    entry only for a component in the same request, so these are retrieved with it (a permission set retrieve
    returns all its entries). A Task or Event field is retrieved as the Activity field that defines it."""
    out = set()
    for c in comps:
        if c.type not in compare.MERGE_TYPES or c.node is None:
            continue
        for e in c.node.children:
            key_tag, typ = compare.ACCESS_SECTIONS.get(e.tag, ("", None))
            key = e.value(key_tag) if typ else ""
            if not key:
                continue
            obj, dot, rest = key.partition(".")
            if typ == "CustomField" and dot and obj.lower() in ("task", "event"):
                key = "Activity." + rest
            out.add(f"{typ}:{compare.component_name(typ, key)}")
    return out


def compared_version(f: dict | None) -> tuple[str, str | None]:
    """(which flow version the retrieve's copy is, why the comparison does not prove the deploy or None)."""
    f = f or {}
    latest, active = f.get("latest_version"), f.get("active_version")
    if (type(latest) is not int or latest < 1
            or (active is not None and (type(active) is not int or not 1 <= active <= latest))
            or f.get("latest_is_active") is not (active == latest)):
        reason = None
        if f and f.get("status") not in ("NOT_FOUND", "UNKNOWN"):
            reason = "the active and latest versions could not be confirmed together"
        return "the version the retrieve returned (the org's versions could not be confirmed)", reason
    if active == latest:
        return f"version {latest}, the latest and the active one", None
    if active is None:
        if f.get("status") in ("INACTIVE", "PARTIALLY_OBSERVED_INACTIVE"):
            return f"the latest version {latest} (no version is active)", None
        return ("the retrieved version (number unknown)",
                "the latest version is not confirmed active. The retrieve may describe a different version")
    return (f"one of version {active} (active) and version {latest} (latest)",
            f"the org's latest version {latest} is not the active one ({active}), and a retrieve returns one "
            "version without saying which, so this comparison may describe the active version rather than the "
            "one the deploy created")


def flow_state(client, alias: str, comp, namespace: str = "") -> dict:
    from jsc_advisory.flow import verify_flow
    from jsc_advisory.sf import Unknown, records, soql_literal
    out = {"name": comp.name, "source_status": comp.node.value("status") if comp.node is not None else ""}
    try:
        report = verify_flow(client, alias, comp.name)
    except (Unknown, ValueError) as exc:
        return {**out, "status": "UNKNOWN", "message": f"could not read the flow definition: {exc}"}
    tooling = report["sources"].get("tooling_flow_definition", {})
    out.update(status=report["status"], undetermined=report["undetermined"])
    active_id, latest_id = tooling.get("active_version_id"), tooling.get("latest_version_id")
    out.update(active_version=None, latest_version=None, latest_is_active=None)
    try:
        rows = records(client.query(alias, "SELECT DeveloperName, ActiveVersion.VersionNumber, "
                                    "LatestVersion.VersionNumber FROM FlowDefinition WHERE DeveloperName = "
                                    f"'{soql_literal(comp.name)}' AND {_namespace(namespace)}", tooling=True))
        if not rows and report["status"] == "NOT_FOUND":
            return {**out, "message": "the org has no flow with this name"}
        name = rows[0].get("DeveloperName") if len(rows) == 1 else None
        if name is None or str(name).casefold() != comp.name.casefold():
            raise Unknown("expected one matching Flow definition")
        row = rows[0]

        def number(key):
            if key == "ActiveVersion" and key in row and row[key] is None:
                return None
            value = row[key].get("VersionNumber") if isinstance(row.get(key), dict) else None
            if type(value) is not int or value < 1:
                raise Unknown(f"missing or invalid {key} number")
            return value

        active, latest = number("ActiveVersion"), number("LatestVersion")
        out.update(active_version=active, latest_version=latest)
        if report["status"] not in ("ACTIVE", "INACTIVE") or latest_id is None:
            raise Unknown("activation readings disagree or are incomplete")
        if ((active is None) != (active_id is None) or (active == latest) != (active_id == latest_id)
                or (active is not None and active > latest)):
            raise Unknown("the version IDs and numbers disagree")
    except Unknown as exc:
        out["undetermined"].append(f"version numbers: {exc}")
        return {**out, "message": f"cannot confirm the active and latest versions: {exc}"}
    if active is None:
        out.update(latest_is_active=False, message=f"no version is active; the latest is version {latest}")
    elif active == latest:
        out.update(latest_is_active=True, message=f"the latest version {latest} is the active one")
    else:
        out.update(latest_is_active=False, message=f"the latest version {latest} is not the active one; "
                                                   f"the org runs version {active}")
    if out.get("latest_is_active") is False and out["source_status"] == "Active":
        out["message"] += " (the file asked for Active)"
    return out


def _field_names(name: str) -> list[str]:
    obj, _, fld = name.partition(".")
    return [name, f"Task.{fld}", f"Event.{fld}"] if obj.lower() == "activity" else [name]


def field_access(client, alias: str, fields: list, as_sets: list[str]) -> list[dict]:
    from jsc_advisory.sf import Unknown, records, soql_literal
    out = []
    for i in range(0, len(fields), 50):
        chunk = fields[i:i + 50]
        # an Activity field is granted on Task and Event (FieldPermissions rows name those)
        names = ", ".join(sorted({f"'{soql_literal(k)}'" for c in chunk for k in _field_names(c.name)}))
        try:
            rows = records(client.query(alias, "SELECT Field, Parent.Name, Parent.IsOwnedByProfile, "
                                        "Parent.Profile.Name, PermissionsRead, PermissionsEdit FROM FieldPermissions "
                                        f"WHERE Field IN ({names})"))
            requested = {k.lower() for c in chunk for k in _field_names(c.name)}
            if any(not isinstance(r.get("Field"), str) or r["Field"].lower() not in requested for r in rows):
                raise Unknown("a row does not identify a requested field")
        except Unknown as exc:
            out += [{"name": c.name, "rows": None, "message": f"could not read FieldPermissions: {exc}"} for c in chunk]
            continue
        for c in chunk:
            keys = {k.lower() for k in _field_names(c.name)}
            matches = [r for r in rows if r["Field"].lower() in keys]
            mine = [r for r in matches if r.get("PermissionsRead") or r.get("PermissionsEdit")]
            uncertain = any(type(r.get(k)) is not bool for r in matches for k in ("PermissionsRead", "PermissionsEdit"))
            sets, profiles = [], []
            grants = {}
            unclassified = {}
            for r in sorted(mine, key=lambda row: str(row.get("Field"))):
                parent = r.get("Parent")
                if not isinstance(parent, dict) or type(r.get("PermissionsEdit")) is not bool:
                    uncertain = True
                    continue
                grant = "read and edit" if r.get("PermissionsEdit") else "read"
                owner = parent.get("IsOwnedByProfile")
                profile = parent.get("Profile")
                name = profile.get("Name") if owner is True and isinstance(profile, dict) else parent.get("Name")
                if not isinstance(name, str) or not name.strip():
                    uncertain = True
                    continue
                obj = r["Field"].partition(".")[0]
                if type(owner) is not bool:
                    # Keep observed Task/Event levels without claiming who owns them.
                    uncertain = True
                    unclassified.setdefault(name.lower(), []).append(f"{obj} {grant}")
                elif owner:
                    profiles.append({"profile": name, "access": grant})
                else:
                    sets.append({"permission_set": name, "access": grant})
                    grants.setdefault(name, set()).add((obj, grant))
            if uncertain:
                named = {n: "unknown" + (f" (owner unclear: {', '.join(unclassified[n.lower()])})"
                                         if n.lower() in unclassified else "") for n in as_sets}
                out.append({"name": c.name, "rows": None, "message": "could not read complete FieldPermissions",
                            "as_permission_sets": named})
                continue
            by_name = {}
            for name, rows_for_set in grants.items():
                levels = {level for _, level in rows_for_set}
                by_name[name] = (next(iter(levels)) if len(levels) == 1 else
                                 ", ".join(f"{obj} {level}" for obj, level in sorted(rows_for_set)))
            lookup = {str(name).lower(): value for name, value in by_name.items()}
            named = {n: lookup.get(n.lower(), "none") for n in as_sets}
            if not mine:
                message = "no permission set or profile grants it: only users who see all data can see it"
            elif not sets:
                message = "granted only through profiles"
            else:
                message = "granted by " + ", ".join(f"{name} ({access})" for name, access in by_name.items())
            if any(v == "none" for v in named.values()):
                message += "; not granted by " + ", ".join(k for k, v in named.items() if v == "none")
            out.append({"name": c.name, "rows": len(mine), "permission_sets": sets, "profiles": profiles,
                        "as_permission_sets": named, "message": message})
    return out


def rule_states(client, alias: str, comps: list, namespace: str = "") -> list[dict]:
    from jsc_advisory.sf import Unknown, records, soql_literal
    if not comps:
        return []
    names = ", ".join(sorted({f"'{soql_literal(c.name.split('.', 1)[1])}'" for c in comps}))
    try:
        rows = records(client.query(alias, "SELECT ValidationName, Active, EntityDefinition.QualifiedApiName "
                                    f"FROM ValidationRule WHERE ValidationName IN ({names}) AND "
                                    f"{_namespace(namespace)}", tooling=True))
        states = {}
        for row in rows:
            entity = row.get("EntityDefinition")
            obj = entity.get("QualifiedApiName") if isinstance(entity, dict) else None
            name = row.get("ValidationName")
            if not all(isinstance(value, str) and value.strip() for value in (obj, name)):
                raise Unknown("a validation rule has no readable object or name")
            key, active = (obj.lower(), name.lower()), row.get("Active")
            if type(active) is not bool or states.get(key, active) is not active:
                active = None
            states[key] = active
    except Unknown as exc:
        return [{"name": c.name, "active": None, "message": f"could not read: {exc}"} for c in comps]
    out = []
    for c in comps:
        obj, rule = c.name.split(".", 1)
        key = obj.lower(), rule.lower()
        if key not in states:
            out.append({"name": c.name, "active": None, "message": "not found in the org"})
        elif states[key] is None:
            out.append({"name": c.name, "active": None, "message": "could not read a consistent Active flag"})
        else:
            active = states[key]
            out.append({"name": c.name, "active": active, "message": "active" if active else "inactive"})
    return out


def _api_note(project, comps) -> str | None:
    """Below API 40.0 a permission set retrieve returned only entries about components in the same request."""
    try:
        version = float(project.source_api_version or "")
    except ValueError:
        return None
    if version >= 40 or not any(c.type == "PermissionSet" for c in comps):
        return None
    return (f"the project's sourceApiVersion {project.source_api_version} is below 40.0: a permission set retrieve "
            "may then return only entries about components in the same request, so entries only the org has may "
            "not be seen")


def _unread(flows: list[dict], access: list[dict], vrules: list[dict]) -> dict[tuple[str, str], str]:
    """The components whose state or access the org did not give, each with the message that says so."""
    return ({("Flow", f["name"]): f["message"] for f in flows
             if f.get("latest_is_active") is None and f.get("status") != "NOT_FOUND"}
            | {("CustomField", a["name"]): a["message"] for a in access if a.get("rows") is None}
            | {("ValidationRule", r["name"]): r["message"] for r in vrules if r["message"].startswith("could not read")})


def _gaps(comps, rows: list[dict], unread: dict[tuple[str, str], str], sc) -> list[dict]:
    """What this command compares and could not read, here or in the org. A difference, a component the org does not
    have and a type this command does not compare are answers, not gaps; so is a flow whose latest version is known
    not to be the active one."""
    broken = [f"{c.type}:{c.name}" for c in comps if c.error] + sc.unreadable
    out = []
    for row in rows:
        if row["comparison"] == "not-in-org" or f"{row['type']}:{row['name']}" in broken:
            continue
        why = unread.get((row["type"], row["name"]))
        if (not why and row["comparison"] == "could-not-compare" and row["type"] in RETRIEVABLE
                and "compared_version" not in row):
            why = row.get("reason") or "; ".join(row["differences"][:1])
        if why:
            out.append(gap(f"{row['type']}:{row['name']}", why.rstrip("."),
                           "Run the check again with a login that can read it, or look at it in the org."))
    return (out + [gap(name, scopes.UNREADABLE, "Correct the file, then check again.") for name in broken]
            + [gap(name, scopes.NO_FILE, "Check the name, and give the folder that holds its file with --source-dir.")
               for name in sc.missing])


def _not_settled(rows: list[dict], unread: dict[tuple[str, str], str]) -> list[tuple[str, str]]:
    """The components whose comparison, or whose state or access in the org, is unknown in whole or in part."""
    out = []
    for row in rows:
        why = None
        if row["comparison"] == "could-not-compare":
            why = "could not be compared"
        elif row["comparison"] == "partly-compared" or row["not_compared_entries"]:
            why = "compared only in part"
        elif (row["type"], row["name"]) in unread and row["comparison"] != "not-in-org":
            why = "its state or access in the org could not be read"
        if why:
            out.append((f"{row['type']}:{row['name']}", why))
    return out


def check(target_org: str, *, changed_from: str | None = None, source_dir: str | None = None,
          only: list[str] | None = None, as_permission_sets: list[str] | None = None) -> dict:
    if not target_org or target_org.startswith("-"):
        raise InputError("--target-org needs the org alias or username")
    if not (changed_from or source_dir or only):
        raise InputError("say what was deployed: --changed-from RESULT.json, --source-dir DIR or --only Type:Name")
    paths = [source_dir or "."]
    if not os.path.isdir(paths[0]):
        raise InputError(f"--source-dir {paths[0]} is not a folder")
    try:
        project = find_project(paths)
        if changed_from:
            sc = scopes.changed_from(paths, changed_from)
        elif only:
            sc = scopes.only(paths, only)
        else:
            sc = scopes.everything_under(paths)
    except (ResultError, scopes.ScopeError, ConfigError, OSError) as exc:
        raise InputError(str(exc)) from None
    failed = [c for c in sc.in_scope if c.status == "failed"]
    comps = [c for c in sc.in_scope if c.status != "failed"]
    members = sorted({f"{c.type}:{c.name}" for c in comps if c.type in RETRIEVABLE})
    extra = sorted(referenced(comps) - set(members)) if members else []
    try:
        folder = tempfile.mkdtemp(prefix="torque-deployed-")
    except OSError as exc:
        raise InputError(f"Could not create the temporary retrieve folder: {exc}") from None
    folder_note = "a fresh private temporary folder, removed afterwards"
    cleanup_error = None
    try:
        if members:
            missing, errors, ok, org_side, included = retrieve(target_org, members + extra, folder)
        else:
            missing, errors, ok, org_side, included = set(), [], 0, {}, {}
    finally:
        try:
            shutil.rmtree(folder)
        except OSError:
            cleanup_error = f"Could not finish removing the private retrieve folder. Check {folder}."
            folder_note = f"cleanup incomplete at {folder}"
    if cleanup_error:
        errors.append(cleanup_error)
    rows = []
    for c in comps:
        row = {"type": c.type, "name": c.name, "status": c.status, "differences": [], "not_compared_entries": 0,
               "unexplained_additions": [], "known_server_additions": 0, "other_org_entries": 0}
        if c.type not in RETRIEVABLE:
            row.update(comparison="could-not-compare", reason=f"{c.type} is not compared by this command")
        elif c.key in org_side and org_side[c.key] is None:
            row.update(comparison="could-not-compare", reason="multiple definitions in the retrieve")
        elif c.key in org_side:
            o = compare.compare(c, org_side[c.key], included[c.key])
            row.update(comparison=o.status, differences=o.differences, not_compared_entries=o.not_compared,
                       unexplained_additions=o.unexplained, known_server_additions=len(o.known_additions),
                       other_org_entries=o.other_entries)
        elif c.key in missing:
            row.update(comparison="not-in-org", reason="the org reports it cannot be found")
        elif errors and not ok:
            row.update(comparison="could-not-compare", reason=f"the retrieve failed: {errors[0]}")
        else:
            row.update(comparison="could-not-compare", reason="the retrieve returned no file for it")
        rows.append(row)
    client = _client()
    ctx = rules.build_context(project, sc.everything, comps, sc.grant_scope, None)
    flows = [flow_state(client, target_org, c, project.namespace) for c in comps if c.type == "Flow"]
    by_flow = {f["name"].lower(): f for f in flows}
    for row in rows:
        if row["type"] == "Flow" and row["comparison"] not in ("not-in-org", "could-not-compare"):
            row["compared_version"], caveat = compared_version(by_flow.get(row["name"].lower()))
            if caveat:
                row["reason"] = f"{caveat} (against that copy: {row['comparison']})"
                row["comparison"] = "could-not-compare"
    fields = [c for c in comps if c.type == "CustomField" and c.status in ("new", "changed", "unknown") and needs_grant(c, ctx)]
    access = field_access(client, target_org, fields, list(as_permission_sets or []))
    vrules = rule_states(client, target_org, [c for c in comps if c.type == "ValidationRule"], project.namespace)
    attempted = bool(members or flows or access or vrules)
    reached = None if not attempted else ok > 0 or any(f.get("status") not in (None, "UNKNOWN") for f in flows) or any(
        a.get("rows") is not None for a in access) or any("could not read" not in r["message"] for r in vrules)
    counts = {k: sum(1 for r in rows if r["comparison"] == k) for k in STATUSES}
    others = ([(f"{c.type}:{c.name}", "failed to deploy") for c in failed]
              + sc.left_out(ruleless="this command does not compare this type"))
    unread = _unread(flows, access, vrules)
    left = _not_settled(rows, unread) + others
    gaps = _gaps(comps, rows, unread, sc)
    total = len(rows) + len(others)
    return {
        "schema_version": 1, "command": "torque check deployed", "label": LABEL, "target_org": target_org,
        "scope": {"mode": sc.mode, "source": sc.source, "components": len(comps),
                  "failed_in_result": [f"{c.type}:{c.name}" for c in failed], "not_found_locally": sc.not_found,
                  "unsupported": dict(sc.unsupported), "deleted": sc.deleted, "unchanged": sc.unchanged},
        "retrieve": {"members": len(members), "referenced_members": len(extra), "calls_succeeded": ok,
                     "errors": errors,
                     "folder": folder_note},
        "components": rows, "flows": flows, "fields": access, "validation_rules": vrules,
        "totals": {**counts, "flows_latest_not_active": sum(1 for f in flows if f.get("latest_is_active") is False),
                   "fields_without_grants": sum(1 for a in access if a.get("rows") == 0),
                   "inactive_validation_rules": sum(1 for r in vrules if r["active"] is False)},
        "complete": bool(reached) and not gaps,
        "gaps": gaps,
        "org_reached": reached,
        "read_attempted": attempted,
        "api_version_note": _api_note(project, comps),
        "meaning": MEANING,
        "not_checked": ["permission set assignments and what a user really sees (a grant entry is not a user's "
                        "access; test as that user)",
                        "whether the change does what the requirement asks (business acceptance)",
                        "components of types this command does not compare"],
        "coverage": {"in_change": total, "checked": total - len(left),
                     "not_checked": [{"name": name, "why": reason} for name, reason in left],
                     "line": closing_line(total, left, *sc.noun_place)},
    }


MEANING = {
    "same": "everything the file specifies is in the org unchanged, and the org copy has nothing else but default "
            "values, the properties Salesforce is known to add on save, or, for a profile, access entries the file "
            "does not name (containment under these rules, not byte equality; a profile's entries about "
            "components outside the retrieve cannot be seen)",
    "unexplained-additions": "everything the file specifies is in the org unchanged, and the org copy also has "
                             "properties Torque cannot explain: look at them",
    "partly-compared": "what could be compared is as submitted, but some of a profile's access entries could "
                       "not be: their components were not in the retrieve",
    "different": "something submitted is missing or changed in the org, the org has content where the deploy "
                 "replaces the definition, or the file revokes access the org still grants",
}


def text(rep: dict) -> str:
    t = rep["totals"]
    lines = [f"torque check deployed: org {rep['target_org']} ({rep['label']}).",
             f"Scope: {rep['scope']['components']} component(s) ({rep['scope']['mode']}"
             + (f" {rep['scope']['source']}" if rep["scope"]["source"] else "") + ").",
             f"Requested {rep['retrieve']['members']} component(s) in {rep['retrieve']['folder']}: "
             f"{t['same']} same, {t['unexplained-additions']} as submitted plus content only the org has (look at "
             f"it), {t['partly-compared']} partly compared, {t['different']} different, {t['could-not-compare']} "
             "could not compare, "
             f"{t['not-in-org']} not in the org."]
    if rep["org_reached"] is None:
        lines[2:] = ["No comparable components were selected. No org read attempted."]
    for e in rep["retrieve"]["errors"]:
        lines.append(f"Retrieve error: {e}")
    if rep.get("api_version_note"):
        lines.append(f"Note: {rep['api_version_note']}.")
    for item in rep["scope"]["not_found_locally"]:
        lines.append(f"Not found in local source: {item['type']}:{item['name']}")
    for item in rep["scope"]["deleted"]:
        lines.append(f"Deletion not checked: {item['type']}:{item['name']}")
    for kind, count in rep["scope"]["unsupported"].items():
        lines.append(f"Unsupported type: {kind} ({count})")
    if rep["scope"]["unchanged"]:
        lines.append(f"Unchanged, skipped: {rep['scope']['unchanged']}")
    for c in rep["scope"]["failed_in_result"]:
        lines.append(f"Not deployed (failed in the result): {c}")
    for r in rep["components"]:
        tail = "; ".join(r["differences"][:6]) or r.get("reason", "")
        more = f" (+{len(r['differences']) - 6} more)" if len(r["differences"]) > 6 else ""
        skipped = (f" ({r['not_compared_entries']} entries not compared: their components were not in this "
                   "retrieve)" if r["not_compared_entries"] else "")
        if r.get("compared_version"):
            skipped += f" [compared with {r['compared_version']}]"
        only = r.get("unexplained_additions") or []
        shown = r["comparison"]
        if shown == "unexplained-additions":
            shown = "as submitted, plus content only the org has (look at it)"
            tail = ", ".join(only[:6]) + (f" (+{len(only) - 6} more)" if len(only) > 6 else "")
            more = ""
        notes = []
        n = r.get("known_server_additions") or 0
        if n:
            notes.append(f"{n} propert{'y' if n == 1 else 'ies'} Salesforce is known to add on save")
        n = r.get("other_org_entries") or 0
        if n:
            notes.append(f"{n} access entr{'y' if n == 1 else 'ies'} the file does not name, which a profile "
                         "deploy leaves as they are")
        also = f" (the org copy also has {' and '.join(notes)})" if notes else ""
        lines.append(f"  {r['type']} {r['name']}: {shown}" + (f": {tail}{more}" if tail else "") + also + skipped)
    if rep["flows"]:
        lines.append("Flow activation:")
        lines += [f"  {f['name']}: {f['message']}" for f in rep["flows"]]
    if rep["fields"]:
        lines.append("Field access in the org (FieldPermissions):")
        lines += [f"  {a['name']}: {a['message']}" for a in rep["fields"]]
    if rep["validation_rules"]:
        lines.append("Validation rules:")
        lines += [f"  {r['name']}: {r['message']}" for r in rep["validation_rules"]]
    lines.append(f"Totals: {t['different']} different, {t['unexplained-additions']} with content only the org has, "
                 f"{t['not-in-org']} not in the org, {t['could-not-compare']} not "
                 f"compared, {t['flows_latest_not_active']} flow(s) whose latest version is not active, "
                 f"{t['fields_without_grants']} new field(s) with no grant, {t['inactive_validation_rules']} inactive "
                 f"validation rule(s). Not checked: {'; '.join(rep['not_checked'])}.")
    lines.append(f"\"same\" means {rep['meaning']['same']}.")
    lines.append(rep["coverage"]["line"])
    if rep["gaps"]:
        lines.append(gap_line(rep["gaps"]))
    return "\n".join(lines)


def register(actions) -> None:
    p = actions.add_parser(
        "deployed", help=f"compare what a deploy left in the org with the submitted source ({LABEL})",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description=(
            "After a deploy: retrieve the same components into a fresh private temporary folder and compare them\n"
            "with the submitted source (same, different with the element that differs, unexplained-additions when\n"
            "the org copy also has properties Torque cannot explain, could not compare, not in the org; \"same\" is\n"
            "containment under the rules in docs/checks.md, not byte equality); report whether each flow's latest\n"
            "version is the active one; which permission sets grant\n"
            "each new field in the org (and whether each --as-permission-set does); whether each validation rule\n"
            "is active. Read-only: it retrieves and queries through the Salesforce CLI with --target-org on every\n"
            f"call and changes nothing in the org. Status: {LABEL}.\n\n"
            "Exit 0 when everything was read, whatever the comparison found; 2 for unusable or empty scope, also a\n"
            "deploy that is not finished; 3 when no read succeeded or something in the change could not be read: a\n"
            "component the retrieve did not return, a flow's active version, field access, a validation rule's state,\n"
            "or a component with no local file. The report names it."))
    p.add_argument("--target-org", required=True, dest="target_org")
    what = p.add_mutually_exclusive_group()
    what.add_argument("--changed-from", metavar="RESULT.json", help="the saved deploy result; Created and Changed "
                                                                     "components are compared")
    what.add_argument("--only", metavar="Type:Name", action="append", help="compare only this component (repeatable)")
    p.add_argument("--source-dir", metavar="DIR", help="the submitted source (default: the current folder); alone, "
                                                        "everything under it is compared")
    p.add_argument("--as-permission-set", metavar="NAME", action="append", default=[], dest="as_permission_sets",
                   help="also report whether this permission set grants each new field (repeatable)")
    p.add_argument("--json", action="store_true")


def run(parsed, out, err) -> int:
    try:
        rep = check(parsed.target_org, changed_from=parsed.changed_from, source_dir=parsed.source_dir,
                    only=parsed.only, as_permission_sets=parsed.as_permission_sets)
    except InputError as exc:
        err.write(f"torque check deployed: {exc}\n")
        return 2
    out.write((json.dumps(rep, indent=2, ensure_ascii=False) if parsed.json else text(rep)) + "\n")
    if rep["org_reached"] is None:
        err.write("torque check deployed: no comparable scope. Check the local source and selected components.\n")
        return 2
    if not rep["org_reached"]:
        err.write("torque check deployed: no successful read confirmed"
                  + (f" ({rep['retrieve']['errors'][0]})" if rep["retrieve"]["errors"] else "")
                  + ". Check the retrieve errors and CLI login before retrying.\n")
        return 3
    if rep["gaps"]:
        err.write(f"torque check deployed: {error_line(rep['gaps'])}\n")
        return 3
    return 0
