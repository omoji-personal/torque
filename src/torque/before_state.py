"""An independent before-state for a production approval: captured by its own
recorded step before the request, never the snapshot a wrapper takes inside the
approved write. Stored in the change's evidence with a hash per file."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from uuid import uuid4

from . import argv_flags, changes, workspace as ws
import re

# The file that holds a component's content in a retrieve, in source format and in
# metadata (--target-metadata-dir) format. A path must end with one of these (a
# folder form, ending "/", must contain a file). A -meta.xml companion alone does
# not cover source such as Apex. A child (field, rule) is covered by its own file
# or by its parent object's file.
# Each entry owns its recovery alternatives, source mapping and payload binding.
# Completeness requirements (for example Apex companions) remain explicit.
METADATA_LAYOUTS = {}


def _layout(kind, alternatives, source=(), binding=()):
    METADATA_LAYOUTS[kind] = (alternatives, source, binding)


for _kind, _folder, _suffix in (
    ("Flow", "flows", "flow"), ("Layout", "layouts", "layout"),
    ("FlexiPage", "flexipages", "flexipage"), ("PermissionSet", "permissionsets", "permissionset"),
    ("CustomMetadata", "customMetadata", "md"), ("PermissionSetGroup", "permissionsetgroups", "permissionsetgroup"),
    ("Profile", "profiles", "profile"), ("QuickAction", "quickActions", "quickAction"),
    ("GlobalValueSet", "globalValueSets", "globalValueSet"), ("StandardValueSet", "standardValueSets", "standardValueSet"),
    ("CustomTab", "tabs", "tab"), ("CustomApplication", "applications", "app"),
    ("CustomPermission", "customPermissions", "customPermission"),
):
    _layout(_kind, (f"{_folder}/{{name}}.{_suffix}-meta.xml", f"{_folder}/{{name}}.{_suffix}"),
            ((rf"(?:^|/){_folder}/([^/]+)\.{_suffix}(?:-meta\.xml)?$", _kind + ":{0}"),))

for _kind, _folder, _suffix in (
    ("ApexClass", "classes", "cls"), ("ApexTrigger", "triggers", "trigger"),
    ("ApexPage", "pages", "page"), ("ApexComponent", "components", "component"),
):
    _layout(_kind, ((f"{_folder}/{{name}}.{_suffix}", f"{_folder}/{{name}}.{_suffix}-meta.xml"),),
            ((rf"(?:^|/){_folder}/([^/]+)\.{_suffix}(?:-meta\.xml)?$", _kind + ":{0}"),))

for _kind, _folder, _suffix in (
    ("CustomField", "fields", "field"), ("ValidationRule", "validationRules", "validationRule"),
    ("RecordType", "recordTypes", "recordType"), ("ListView", "listViews", "listView"),
    ("CompactLayout", "compactLayouts", "compactLayout"), ("FieldSet", "fieldSets", "fieldSet"),
    ("WebLink", "webLinks", "webLink"), ("BusinessProcess", "businessProcesses", "businessProcess"),
    ("Index", "indexes", "index"),
):
    _layout(_kind, (f"objects/{{parent}}/{_folder}/{{child}}.{_suffix}-meta.xml", "objects/{parent}.object"),
            ((rf"(?:^|/)objects/([^/]+)/{_folder}/([^/]+)\.{_suffix}-meta\.xml$", _kind + ":{0}.{1}"),),
            (("/objects/{parent}/", "/objects/{parent}.") if _kind in
             ("CompactLayout", "FieldSet", "WebLink", "BusinessProcess", "Index") else
             (f"/objects/{{parent}}/{_folder}/{{child}}.", "/objects/{parent}.")))

for _parent_kind, _children, _folder, _suffix in (
    ("Workflow", ("WorkflowRule", "WorkflowFieldUpdate", "WorkflowAlert", "WorkflowOutboundMessage", "WorkflowTask"), "workflows", "workflow"),
    ("SharingRules", ("SharingCriteriaRule", "SharingOwnerRule"), "sharingRules", "sharingRules"),
    ("AssignmentRules", ("AssignmentRule",), "assignmentRules", "assignmentRules"),
    ("AutoResponseRules", ("AutoResponseRule",), "autoResponseRules", "autoResponseRules"),
    ("EscalationRules", ("EscalationRule",), "escalationRules", "escalationRules"),
    ("MatchingRules", ("MatchingRule",), "matchingRules", "matchingRule"),
):
    _layout(_parent_kind, (f"{_folder}/{{name}}.{_suffix}-meta.xml", f"{_folder}/{{name}}.{_suffix}"),
            ((rf"(?:^|/){_folder}/([^/]+)\.{_suffix}(?:-meta\.xml)?$", _parent_kind + ":{0}"),),
            (f"/{_folder}/{{name}}.{_suffix}",))
    for _child_kind in _children:
        _layout(_child_kind, (f"{_folder}/{{parent}}.{_suffix}-meta.xml", f"{_folder}/{{parent}}.{_suffix}"),
                binding=(f"/{_folder}/{{parent}}.{_suffix}",))

_layout("CustomObject", ("objects/{name}/{name}.object-meta.xml", "objects/{name}.object"),
        ((r"(?:^|/)objects/([^/]+)/[^/]+\.object-meta\.xml$", "CustomObject:{0}"),),
        ("/objects/{name}/", "/objects/{name}."))
_layout("LightningComponentBundle", (("lwc/{name}/{name}.js", "lwc/{name}/{name}.js-meta.xml"),),
        ((r"(?:^|/)lwc/([^/]+)/", "LightningComponentBundle:{0}"),), ("/lwc/{name}/",))
_layout("AuraDefinitionBundle", tuple("aura/{name}/{name}." + suffix for suffix in ("cmp", "app", "evt", "intf", "tokens")),
        ((r"(?:^|/)aura/([^/]+)/", "AuraDefinitionBundle:{0}"),), ("/aura/{name}/",))
_layout("StaticResource", (("staticresources/{name}.resource-meta.xml", "staticresources/{name}.resource"),
                           ("staticresources/{name}.resource-meta.xml", "staticresources/{name}/")),
        binding=("/staticresources/{name}.", "/staticresources/{name}/"))
for _kind in ("CustomLabel", "CustomLabels"):
    _layout(_kind, ("labels/CustomLabels.labels-meta.xml", "labels/CustomLabels.labels"),
            binding=("/labels/",))
_layout("Record", ("records/{record}",))
# These keep their existing generic recovery matching and broader file bindings.
for _kind, _binding in (
    ("ExperienceBundle", ("/experiences/{name}/", "/experiences/{name}.")),
    ("Document", ("/documents/{name}",)), ("EmailTemplate", ("/email/{name}.", "/email/{name}/")),
):
    _layout(_kind, None, binding=_binding)

TYPE_NEEDLES = {kind: layout[0] for kind, layout in METADATA_LAYOUTS.items() if layout[0] is not None}
SOURCE_PATTERNS = tuple(pattern for layout in METADATA_LAYOUTS.values() for pattern in layout[1])
CONTAINER_NEEDLES = {kind: layout[2] for kind, layout in METADATA_LAYOUTS.items() if layout[2]}
SOURCE_DIR_FLAGS = ("-d", "--source-dir", "--sourcepath", "-p")
DESTRUCTIVE_FLAGS = ("--pre-destructive-changes", "--post-destructive-changes", "--predestructivechanges",
                     "--postdestructivechanges")


_KINDS = {kind.casefold(): kind for kind in (*METADATA_LAYOUTS, "File", "Agent", "DigitalExperience", "BotVersion")}


def proper_kind(kind: str) -> str:
    """A metadata type in its own spelling: the CLI takes `customlabel` for `CustomLabel`."""
    return _KINDS.get(kind.strip().casefold(), kind.strip())


def payload_needles(component: str) -> list[str]:
    """Path fragments of the local files a component is deployed from."""
    kind, _, name = component.partition(":")
    kind = proper_kind(kind)
    component = f"{kind}:{name}"
    parent, _, child = name.partition(".")
    # The CLI sends every version of a bot with any of them, and a permission set can be a folder of parts.
    if kind in ("BotVersion", "PermissionSet"):
        folder = f"/bots/{parent}" if kind == "BotVersion" else f"/permissionsets/{name}"
        return [folder + "/", folder + "."]
    if kind in CONTAINER_NEEDLES:
        return [n.format(name=name, parent=parent, child=child) for n in CONTAINER_NEEDLES[kind]]
    return ["/" + n for n in _needles(component)] + ["/" + name.split(".")[-1] + "."]
DEPLOY_WALK_CAP = 20000
METADATA_FLAGS = ("-m", "--metadata")
MANIFEST_FLAGS = ("-x", "--manifest")
MAX_MANIFEST_BYTES = 2 * 1024 * 1024


def _digest(files: list[dict]) -> str:
    text = "".join(f"{f['path']}\0{f['sha256']}\n" for f in sorted(files, key=lambda f: f["path"]))
    return hashlib.sha256(text.encode()).hexdigest()


def _file_sha(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


# Windows refuses a file path of 260 characters or more, and a folder path of 248
# or more, unless long paths are enabled on the PC.
_WINDOWS_FILE_LIMIT, _WINDOWS_FOLDER_LIMIT = 259, 247


def _long_paths_enabled() -> bool:
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\FileSystem") as key:
            return winreg.QueryValueEx(key, "LongPathsEnabled")[0] == 1
    except (ImportError, OSError):
        return False


def path_limit_problem(source_dir: Path, target: Path, limited: bool | None = None) -> str:
    """Why the tree under source_dir cannot be copied to target on this PC, or "".
    Retrieved metadata is deep (objects/NAME/fields/NAME.field-meta.xml) and the
    evidence folder adds to it, so a copy can pass Windows' path limit half way."""
    if limited is None:
        limited = os.name == "nt" and not _long_paths_enabled()
    if not limited:
        return ""
    base = ws.windows_length(target) + 1
    worst = base - 1 - _WINDOWS_FOLDER_LIMIT
    for parent, dirs, files in _walk(source_dir):
        for names, limit in ((dirs, _WINDOWS_FOLDER_LIMIT), (files, _WINDOWS_FILE_LIMIT)):
            for name in names:
                worst = max(worst, base + ws.windows_length((parent / name).relative_to(source_dir)) - limit)
    if worst <= 0:
        return ""
    return (f"the before-state would pass Windows' path limit by {worst} character(s): its files go under "
            f"{target}, and long paths are not enabled on this PC. Nothing was stored. Use a shorter workspace "
            "path, or have long paths enabled in Windows (LongPathsEnabled)")


def _store(workspace, client, change_id, source_dir: Path, job: str | None, how: str,
           org_alias: str | None = None, org_id_18: str | None = None) -> dict:
    root, record = changes.load_change(workspace, client, change_id)
    evidence = ws._inside(root, root / "evidence")
    target = ws._inside(root, evidence / ("before-" + uuid4().hex))
    problem = path_limit_problem(source_dir, target)
    if problem:
        raise ws.WorkspaceError(problem)
    evidence.mkdir(mode=0o700, exist_ok=True)
    # Give only a complete, inventoried copy its final name. Keep the staging
    # name shorter than the destination for the Windows path limit above.
    pending = evidence / (".copy-" + uuid4().hex)
    pending.mkdir(mode=0o700)
    try:
        shutil.copytree(source_dir, pending, symlinks=True, copy_function=ws.copy_private,
                        ignore=_reject_links, dirs_exist_ok=True)
        files = []
        for path in sorted(_files(pending), key=lambda p: p.relative_to(pending).as_posix()):
            name = target / path.relative_to(pending)
            files.append({"path": name.relative_to(root).as_posix(), "sha256": _file_sha(path)})
        if not files:
            raise ws.WorkspaceError("the before-state has no files")
        pending.rename(target)
    finally:
        if pending.exists():
            shutil.rmtree(pending)
    event = changes._append(root, record, {"kind": changes.BEFORE_STATE_KIND, "summary": f"before-state by {how}",
                                           "basis": "torque_before_state",
                                           "path": target.relative_to(root).as_posix(),
                                           "files": files, "sha256": _digest(files), "job": job,
                                           "org_alias": org_alias, "org_id_18": org_id_18})
    return _summary(event)


def _summary(event: dict) -> dict:
    return {"event_id": event["id"], "path": event["path"], "sha256": event["sha256"], "files": event["files"],
            "captured_at": event["created_at"], "job": event.get("job"), "how": event.get("summary"),
            "org_alias": event.get("org_alias"), "org_id_18": event.get("org_id_18")}


def _export_records(path: Path, sobject: str | None) -> list[dict]:
    """Records in a JSON export (sf data query --json, sf data export tree, or a list of
    records with attributes.type) or a CSV export (with `sobject` naming the object)."""
    records: list[dict] = []
    if path.suffix.lower() == ".json":
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=ws._unique_json_object)
        except (OSError, ValueError, RecursionError) as exc:
            raise ws.WorkspaceError(f"cannot read JSON export {path.name}") from exc
        record_list = bool(sobject)
        if isinstance(data, dict):
            result = data.get("result", data)
            if "records" not in data and not (isinstance(result, dict) and "records" in result):
                if "status" in data and ("result" in data or "message" in data):
                    raise ws.WorkspaceError(f"JSON answer has no record list in {path.name}")
                return []  # Other JSON files in a retrieve are not record exports.
            status = data.get("status", 0)
            if (type(status) is not int or status != 0 or not isinstance(result, dict)
                    or (result is not data and "records" in data) or not isinstance(result.get("records"), list)
                    or result.get("done", True) is not True
                    or ("totalSize" in result and (type(result["totalSize"]) is not int
                                                  or result["totalSize"] != len(result["records"])))):
                raise ws.WorkspaceError(f"incomplete or conflicting JSON export {path.name}")
            data = result["records"]
            record_list = True
        for row in data if isinstance(data, list) else []:
            if not isinstance(row, dict):
                if record_list:
                    raise ws.WorkspaceError(f"invalid record in JSON export {path.name}")
                continue
            if "Id" in row and "id" in row and row["Id"] != row["id"]:
                raise ws.WorkspaceError(f"conflicting record IDs in JSON export {path.name}")
            kind = (row.get("attributes") or {}).get("type") if isinstance(row.get("attributes"), dict) else None
            kind = kind or sobject
            record_id = row.get("Id") or row.get("id")
            if isinstance(kind, str) and isinstance(record_id, str) and kind and record_id:
                records.append({"type": kind, "id": record_id, "fields": row})
    elif path.suffix.lower() == ".csv" and sobject:
        import csv
        try:
            with path.open(newline="", encoding="utf-8-sig") as handle:
                reader = csv.DictReader(handle, strict=True)
                fields = [name.casefold() for name in reader.fieldnames or []]
                if not fields or len(set(fields)) != len(fields) or any(not name.strip() for name in fields):
                    raise ws.WorkspaceError(f"invalid or duplicate CSV columns in {path.name}")
                for row in reader:
                    if None in row or None in row.values():
                        raise ws.WorkspaceError(f"wrong number of CSV fields in {path.name} at line {reader.line_num}")
                    record_id = row.get("Id") or row.get("ID") or row.get("id")
                    if record_id:
                        records.append({"type": sobject, "id": record_id, "fields": dict(row)})
        except (OSError, UnicodeError, csv.Error) as exc:
            raise ws.WorkspaceError(f"cannot read CSV export {path.name}") from exc
    return records


def _save_record(target: Path, record: dict) -> None:
    # Python 3.14 reads and writes deeper JSON than older versions can read back.
    level, depth = [record], 0
    while level := [child for item in level if isinstance(item, (dict, list))
                    for child in (item.values() if isinstance(item, dict) else item)]:
        depth += 1
        if depth > 512:
            raise ws.WorkspaceError("record cannot be saved as JSON: nested too deeply")
    try:
        text = json.dumps(record, indent=2, allow_nan=False)
    except (ValueError, RecursionError) as exc:
        raise ws.WorkspaceError("record cannot be saved as JSON") from exc
    try:
        with target.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(text)
    except FileExistsError as exc:
        if (target.is_symlink()
                or target.read_bytes().removeprefix(b"\xef\xbb\xbf").replace(b"\r\n", b"\n") != text.encode("utf-8")):
            raise ws.WorkspaceError(f"two records would use the same file: {target.name}") from exc


def _reject_links(directory, names):
    # copytree(symlinks=True) still descends into Windows junctions, and copying
    # even a regular symlink can require privileges. Check before the copy.
    parent = Path(directory)
    for name in names:
        if ws.is_link(parent / name):
            raise ws.WorkspaceError(f"a before-state must not contain links: {name}")
    return set()


def _walk(folder: Path):
    """Walk the entire private copy without following links or skipping unreadable folders."""
    def unreadable(exc):
        raise exc

    for parent, dirs, files in os.walk(folder, onerror=unreadable):
        _reject_links(parent, dirs + files)
        yield Path(parent), dirs, files


def _files(folder: Path):
    for parent, _, files in _walk(folder):
        for name in files:
            yield parent / name


def _normalize_exports(folder: Path, sobject: str | None) -> None:
    """Write each exported record as records/Object__Id.json, the form coverage reads,
    next to the original export files."""
    # Finish checking the whole tree, including records/, before writing there.
    exports = [p for p in _files(folder) if p.suffix.lower() in (".json", ".csv")
               and "records" not in p.relative_to(folder).parts[:1]]
    for export in exports:
        for record in _export_records(export, sobject):
            if not str(record["type"]).replace("_", "").isalnum() or not str(record["id"]).isalnum():
                continue
            target = folder / "records" / _record_file(record["type"], record["id"])
            target.parent.mkdir(exist_ok=True)
            _save_record(target, record["fields"])


def import_before_state(workspace, client, change_id, source, sobject: str | None = None) -> dict:
    """Copy an earlier retrieve (a folder) or a record export (a JSON or CSV file, or a
    folder of them) into the change's evidence. Exported records are also stored as
    records/Object__Id.json, so the grant can check them against a record write (a CSV
    export needs `sobject`). The org it came from is not verified."""
    ws.require_writable(workspace)
    source = Path(source).expanduser().absolute()
    if ws.is_link(source) or not (source.is_dir() or source.is_file()):
        raise ws.WorkspaceError(f"before-state must be a folder or a file (not a link): {source}")
    folder, _, _ = ws.load_client(workspace, client)
    resolved = source.resolve()
    root = folder.parent.parent
    containers = (root, *root.parents, *(root / name for name in ws.ENGAGEMENT_FOLDERS))
    if ws.foreign_engagement(folder, resolved) or (
            resolved.is_dir() and any(p.exists() and resolved.samefile(p) for p in containers)):
        raise ws.WorkspaceError("the before-state may include a different client or initiative")
    if sobject is not None and not sobject.replace("_", "").isalnum():
        raise ws.WorkspaceError(f"not an object name: {sobject!r}")

    def check_directory(directory, names):
        # copytree calls this before entering each folder, including nested workspaces.
        path = Path(directory)
        if path.name.casefold() in ws.ENGAGEMENT_FOLDERS and (path.parent / ws.CONFIG).is_file():
            raise ws.WorkspaceError("the before-state may include a different client or initiative")
        return _reject_links(path, names)

    with tempfile.TemporaryDirectory(prefix="torque-before-") as tmp:
        staging = Path(tmp) / "import"
        if resolved.is_file():
            staging.mkdir()
            shutil.copyfile(resolved, staging / resolved.name)
        else:
            shutil.copytree(resolved, staging, symlinks=True, ignore=check_directory)
        _normalize_exports(staging, sobject)
        return _store(workspace, client, change_id, staging, None, "import")


def _sf_json(run, cmd: list[str], timeout: int) -> dict:
    if run is None:
        # The shared launcher finds sf where Windows installs it as a batch file.
        from jsc_common.tools import run
    try:
        done = run(cmd, capture_output=True, text=True, timeout=timeout)
        data = json.loads(done.stdout or "{}", object_pairs_hook=ws._unique_json_object)
    except (OSError, subprocess.SubprocessError, ValueError, RecursionError) as exc:
        raise ws.WorkspaceError(f"{' '.join(cmd[:4])} failed, no before-state recorded ({type(exc).__name__})") from exc
    if (done.returncode != 0 or not isinstance(data, dict)
            or type(data.get("status")) is not int or data["status"] != 0):
        raise ws.WorkspaceError(f"{' '.join(cmd[:4])} failed or returned invalid status "
                                f"(exit {done.returncode}), no before-state recorded")
    return data


def capture_metadata(workspace, client, change_id, org, components: list[str], run=None,
                     org_id_18: str | None = None) -> dict:
    """Retrieve the named components now, as their own recorded step."""
    ws.require_writable(workspace)
    if not components:
        raise ws.WorkspaceError("name at least one component (Type:Name)")
    with tempfile.TemporaryDirectory(prefix="torque-before-") as tmp:
        cmd = ["sf", "project", "retrieve", "start", "--target-org", org, "--target-metadata-dir", tmp,
               "--unzip", "--json"]
        for component in components:
            cmd += ["--metadata", component]
        data = _sf_json(run, cmd, 600)
        result = data.get("result") if isinstance(data.get("result"), dict) else {}
        # Retain the compact job-ID response. Never contradict an explicit
        # completion flag or use files from a failed or unfinished retrieve.
        job = result.get("id")
        if (result.get("done", True) is not True or result.get("success", True) is not True
                or result.get("status", "Succeeded") != "Succeeded"
                or not ((isinstance(job, str) and job.strip()) or
                        (result.get("done") is True and result.get("success") is True))):
            raise ws.WorkspaceError("retrieve did not confirm success, no before-state recorded")
        for archive in Path(tmp).glob("*.zip"):
            archive.unlink()
        return _store(workspace, client, change_id, Path(tmp), job, "retrieve", org, org_id_18)


def _record_file(sobject: str, record_id: str) -> str:
    return f"{sobject}__{record_id}.json"


def capture_records(workspace, client, change_id, org, records: list[str], run=None,
                    org_id_18: str | None = None) -> dict:
    """Read each record now (Object:Id), as its own recorded step."""
    ws.require_writable(workspace)
    if not records:
        raise ws.WorkspaceError("name at least one record (Object:Id)")
    with tempfile.TemporaryDirectory(prefix="torque-before-") as tmp:
        folder = Path(tmp) / "records"
        folder.mkdir()
        for item in records:
            sobject, _, record_id = item.partition(":")
            if not sobject.replace("_", "").isalnum() or not record_id.isalnum():
                raise ws.WorkspaceError(f"record must be Object:Id, got {item!r}")
            data = _sf_json(run, ["sf", "data", "get", "record", "--sobject", sobject, "--record-id", record_id,
                                  "--target-org", org, "--json"], 120)
            record = data.get("result")
            found = record.get("Id") if isinstance(record, dict) else None
            attributes = record.get("attributes", {}) if isinstance(record, dict) else {}
            kind = attributes.get("type", sobject) if isinstance(attributes, dict) else None
            if not isinstance(kind, str) or kind.casefold() != sobject.casefold():
                raise ws.WorkspaceError("the record has the wrong object type. No backup was saved.")
            if not isinstance(found, str) or (found != record_id and not (
                    {len(found), len(record_id)} == {15, 18} and found[:15] == record_id[:15])):
                raise ws.WorkspaceError(f"the answer did not contain the requested record {item}. No backup was saved.")
            _save_record(folder / _record_file(sobject, record_id), record)
        return _store(workspace, client, change_id, Path(tmp), None, "record read", org, org_id_18)


def _manifest_components(path: Path) -> list[str]:
    try:
        if not stat.S_ISREG(path.stat().st_mode):
            raise ws.WorkspaceError(f"manifest is not a regular file: {path}")
        if path.stat().st_size > MAX_MANIFEST_BYTES:
            raise ws.WorkspaceError(f"manifest is too large to read: {path}")
        tree = ET.fromstring(path.read_bytes())
    except (OSError, ET.ParseError, ValueError, LookupError) as exc:
        raise ws.WorkspaceError(f"cannot read manifest {path}") from exc
    if tree.tag not in ("Package", "{http://soap.sforce.com/2006/04/metadata}Package"):
        raise ws.WorkspaceError(f"expected a Package manifest: {path}")
    out = []
    for types in tree:
        if types.tag.split("}")[-1] != "types":
            continue
        names = [(c.text or "").strip() for c in types if c.tag.split("}")[-1] == "name"]
        members = [(m.text or "").strip() for m in types if m.tag.split("}")[-1] == "members"]
        if len(names) != 1 or not names[0] or not members or not all(members):
            raise ws.WorkspaceError(f"missing or ambiguous type or member in manifest {path}")
        out += [f"{names[0]}:{member}" for member in members]
    return out


def component_for_path(relative: str) -> str:
    """The component a source-format file belongs to; File:<path> when unknown."""
    for pattern, template in SOURCE_PATTERNS:
        match = re.search(pattern, relative)
        if match:
            return template.format(*match.groups())
    return "File:" + relative


def _source_components(root: Path, cwd: Path | None = None) -> list[str]:
    def component(path):
        try:
            relative = Path(os.path.relpath(path, cwd)) if cwd is not None else path
        except ValueError:  # Windows paths on different drives have no relative form.
            relative = path
        return component_for_path(relative.as_posix())

    if root.is_file():
        return [component(root)]
    out, seen = [], 0
    def unreadable(exc):
        raise ws.WorkspaceError(f"cannot read source folder {exc.filename or root}") from exc

    for folder, dirs, files in os.walk(root, onerror=unreadable):
        dirs[:] = sorted(d for d in dirs if not ws.is_link(Path(folder, d)))
        for name in sorted(files):
            seen += 1
            if seen > DEPLOY_WALK_CAP:
                raise ws.WorkspaceError(f"{root} holds more than {DEPLOY_WALK_CAP} files; deploy a narrower folder")
            path = Path(folder) / name
            out.append(component(path))
    return out


def destructive_components(argv: list[str], cwd: Path) -> list[str]:
    """Components a deploy deletes, from its pre- and post-destructive manifests."""
    out: list[str] = []
    for value in argv_flags.values(argv, DESTRUCTIVE_FLAGS, legacy=argv_flags.is_legacy(argv)):
        out += _manifest_components(Path(cwd) / value)
    return list(dict.fromkeys(out))


def deploy_components(argv: list[str], cwd: Path) -> list[str]:
    """Components a deploy sends, named with --metadata, a manifest or a source folder
    (not the ones it deletes: see destructive_components)."""
    legacy = argv_flags.is_legacy(argv)
    out: list[str] = list(argv_flags.values(argv, METADATA_FLAGS, legacy=legacy))
    for value in argv_flags.values(argv, MANIFEST_FLAGS, legacy=legacy):
        out += _manifest_components(Path(cwd) / value)
    source_flags = SOURCE_DIR_FLAGS if legacy or "deploy" in argv[:4] else ("-d", "--source-dir")
    for value in argv_flags.values(argv, source_flags, legacy=legacy):
        out += _source_components(Path(cwd) / value, cwd)
    return list(dict.fromkeys(out))


# Upsert's -i identifies an external-ID field. Neither spelling supplies a record ID.
RECORD_WRITES = (("data", "update", "record"), ("data", "delete", "record"))


def write_components(argv: list[str], cwd: Path) -> list[str]:
    """What a write changes, when Torque can list it: deploy components, or one
    record (Record:Object:Id). Empty means it cannot be listed (anonymous Apex, bulk
    loads, a deploy with no selector), so only a written recovery path covers it."""
    words = [w for w in argv[1:] if not w.startswith("-")][:3]
    if tuple(words) in RECORD_WRITES:
        sobject = argv_flags.values(argv, ("-s", "--sobject"))
        record_id = argv_flags.values(argv, ("-i", "--record-id"))
        return [f"Record:{sobject[0]}:{record_id[0]}"] if sobject and record_id else []
    if any(tok in ("deploy", "force:source:deploy", "force:mdapi:deploy") for tok in argv[1:4]):
        return list(dict.fromkeys(deploy_components(argv, cwd) + destructive_components(argv, cwd)))
    return []


def _needles(component: str) -> list[str]:
    kind, _, name = component.partition(":")
    kind = proper_kind(kind)
    patterns = TYPE_NEEDLES.get(kind)
    if not name or "*" in name:
        return []
    if kind == "File":
        return [name.rsplit("/", 1)[-1]]
    if patterns is None:
        return [name + ".", name + "/"]
    parent, _, child = name.partition(".")
    sobject, _, record_id = name.partition(":")
    flat = [n for p in patterns for n in (p if isinstance(p, tuple) else (p,))]
    return [p.format(name=name, parent=parent, child=child, record=_record_file(sobject, record_id))
            for p in flat]


def _holds(path: str, needle: str) -> bool:
    path = "/" + path
    if needle.endswith("/"):
        return "/" + needle in path
    if needle.endswith("."):
        return ("/" + needle) in path
    return path.endswith("/" + needle)


def _alternatives(component: str) -> list[tuple[str, ...]]:
    """Each way a before-state can hold a component: a set of files that must all be present."""
    kind, _, name = component.partition(":")
    kind = proper_kind(kind)
    patterns = TYPE_NEEDLES.get(kind)
    if patterns is None or not name or "*" in name:
        return [(n,) for n in _needles(component)]
    parent, _, child = name.partition(".")
    sobject, _, record_id = name.partition(":")
    values = dict(name=name, parent=parent, child=child, record=_record_file(sobject, record_id))
    return [tuple(p.format(**values) for p in (pattern if isinstance(pattern, tuple) else (pattern,)))
            for pattern in patterns]


def coverage(components: list[str], before: dict) -> list[str]:
    """Components the before-state cannot restore (a wildcard is never covered): each
    needs every file its recovery uses, such as Apex source with its -meta.xml, or a
    Lightning component's JavaScript with its -meta.xml."""
    paths = [f["path"] for f in before.get("files", [])]
    return [c for c in components
            if not any(all(any(_holds(p, n) for p in paths) for n in group) for group in _alternatives(c))]


def load_before_state(workspace, client, change_id, event_id, verify: bool = True) -> dict:
    """The recorded before-state; with verify, every file must still match its hash."""
    item = changes.get_change(workspace, client, change_id)
    event = next((e for e in item["events"] if e["id"] == event_id and e["kind"] == changes.BEFORE_STATE_KIND),
                 None)
    if event is None:
        raise ws.WorkspaceError(f"no before-state {event_id} in {change_id}")
    if verify:
        root = Path(item["change_root"])
        if not event["files"] or _digest(event["files"]) != event["sha256"]:
            raise ws.WorkspaceError("the before-state file list changed or is empty")
        folder = changes._evidence_path(event["path"])
        if len(folder.parts) < 2:
            raise ws.WorkspaceError("invalid before-state folder")
        for entry in event["files"]:
            if folder not in changes._evidence_path(entry["path"]).parents:
                raise ws.WorkspaceError("the before-state folder does not match its files")
            path = ws._inside(root, root / entry["path"])
            if not path.is_file() or _file_sha(path) != entry["sha256"]:
                raise ws.WorkspaceError(f"the before-state file {entry['path']} changed or is missing")
    return _summary(event)
