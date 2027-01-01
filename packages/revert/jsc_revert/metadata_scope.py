"""Resolve original metadata selectors to captured source, without broadening scope.

A retrieve can return parent containers as context. Their presence is not an
instruction to restore them. This module performs only local, read-only work.
"""
from __future__ import annotations

from contextlib import contextmanager
from fnmatch import fnmatchcase
import hashlib
import json
import os
import re
import stat
from pathlib import Path
from typing import NamedTuple
from urllib.parse import unquote
import xml.etree.ElementTree as ET

from . import evidence_json
from .bundle import is_link, link_info
from .snapshot_pre import OBJECT_CHILDREN, _PATH_CONVENTIONS, component_key, confirmed_retrieve


class MetadataScopeError(ValueError):
    """The captured source cannot express the original recovery scope safely."""


@contextmanager
def capture_reads():
    """Keep OS diagnostics and private paths out of capture and recovery messages."""
    try:
        yield
    except OSError:
        raise MetadataScopeError("Captured source could not be read completely.") from None


def matches_selector(selector: str, kind: str, name: str) -> bool:
    """The CLI takes a type in any case and can answer with a percent-encoded name."""
    requested, colon, member = selector.partition(":")
    # Quote encoded glob characters before the single decode. Raw patterns still work.
    member = re.sub(r"\[!?]?[^\]]*\]|%(?:2a|3f|5b)",
                    lambda m: f"[{m[0]}]" if m[0].startswith("%") else m[0], member, flags=re.I)
    requested, pattern = component_key(requested.strip(), member if colon else "*")
    actual, value = component_key(kind, name)
    return actual == requested and fnmatchcase(value, pattern)


def failed_retrieve(manifest: dict) -> bool:
    return manifest.get("phases", {}).get("pre_snapshot", {}).get("status") in ("failed", "partial")


class DeploymentScope(NamedTuple):
    records: list[dict]
    skipped: list[str]
    uncertain: list[str]
    uncovered: list[str]  # Sent, but undo neither restores nor checks it.


def _identified(row):
    return isinstance(row, dict) and all(isinstance(row.get(k), str) and row[k].strip() for k in ("type", "fullName"))


def _key(row):
    return component_key(row["type"], row["fullName"])


def _retrieve_name(kind, name):
    # Task and Event share their custom fields on Activity.
    parent, dot, field = name.partition(".")
    if kind == "CustomField" and dot and parent.casefold() in ("task", "event"):
        return "Activity." + field
    # The report adds this ending to a value set. The retrieve and the source file do not.
    if kind == "GlobalValueSet" and name.casefold().endswith("__gvs"):
        return name[:-len("__gvs")]
    return name


def _report_key(key):
    return key[0], _retrieve_name(*key).casefold()


def _sent(payload, requested, records):
    """An absent key belongs to an older snapshot. An empty list is a new, summary-only report."""
    if "deployed_components" not in payload:
        return None, {}
    reported = payload["deployed_components"]
    if not isinstance(reported, list) or not all(map(_identified, reported)):
        raise MetadataScopeError("The deployed component list is invalid.")
    if not reported:
        exact = set()
        for selector in requested:
            kind, colon, member = selector.partition(":")
            if colon and not any(c in member for c in "*?["):
                exact.add(component_key(kind.strip(), member))
        return exact, {}

    # Keep the retrieve's spelling for paths and reads. Never expand one report
    # name to several distinct captured names that differ only in case.
    captured = {}
    for key in map(_key, records):
        captured.setdefault(_report_key(key), set()).add(key)
    sent, added = set(), {}
    for row in reported:
        key = _key(row)
        identity = _report_key(key)
        matches = captured.get(identity)
        if matches:
            if len(matches) > 1 and key not in matches:
                raise MetadataScopeError("A deployed component name is ambiguous.")
            sent.add(key if len(matches) > 1 else next(iter(matches)))
        # The report names every label in the file. The saved file holds those that were there before.
        elif not (key[0] == "customlabel" and row.get("created") is False
                  and ("CustomLabels", "customlabels") in captured):
            # component_key has already decoded this name once. Protect literal percent signs.
            name = _retrieve_name(*key).replace("%", "%25")
            added[identity] = (f"{row['type'].strip()}:{key[1]}",
                               {"type": key[0], "fullName": name, "before_state": "absent"})
    return sent, dict(added.values())


def deployment_scope(payload: dict, *, include_absent: bool = True) -> DeploymentScope:
    """Apply the report within the original selectors, keeping the full backup intact."""
    selectors = payload.get("selectors") or {}
    if not isinstance(selectors, dict):
        raise MetadataScopeError("The original selector record is invalid.")
    requested = selectors.get("metadata_args") or []
    if not isinstance(requested, list) or not requested:
        raise MetadataScopeError("No original --metadata selectors are recorded; review the capture manually.")
    if any(selectors.get(key) for key in ("source_dirs", "manifest_paths", "destructive_manifest_paths")):
        raise MetadataScopeError("Mixed deploy selectors have no complete captured recovery scope; review them manually.")
    records = payload.get("files")
    if not isinstance(records, list) or not all(map(_identified, records)):
        raise MetadataScopeError("The captured component list is invalid.")
    if any(not isinstance(s, str) or not s.strip() for s in requested):
        raise MetadataScopeError("The original metadata selector is invalid.")
    sent, added = _sent(payload, requested, records)
    excluded = {} if sent is None else dict.fromkeys(key for key in map(_key, records) if key not in sent)
    for entry in records:
        if _key(entry) in excluded:
            continue
        if entry.get("filePath") is not None and not isinstance(entry["filePath"], str):
            raise MetadataScopeError("The captured component list is invalid.")
        if entry.get("before_state") in ("retrieve_failed", "unknown"):
            raise MetadataScopeError("The retrieve failed for at least one component.")

    def accounted_for(entry):
        return (_key(entry) in excluded
                or str(entry.get("before_state", "")).lower() == "present"
                or (include_absent and entry.get("before_state") == "absent"
                    and entry.get("filePath") is None and entry.get("before_checksum") is None))

    selected = []
    parents = set()
    unnamed = set()  # The report says nothing about what this selector asked for.
    for selector in requested:
        matches = [entry for entry in records if matches_selector(selector, entry["type"], entry["fullName"])]
        if not matches or not all(map(accounted_for, matches)):
            raise MetadataScopeError(f"No complete before-state for requested selector {selector!r}.")
        selected.extend(matches)
        if excluded and not (any(_key(entry) in sent for entry in matches)
                             or any(matches_selector(selector, row["type"], row["fullName"]) for row in added.values())):
            unnamed.update(map(_key, matches))
        # A whole object can send children. A field never implies its parent.
        if _key(matches[0])[0] == "CustomObject":
            parents.update(_key(entry)[1].casefold() for entry in matches)
            prefixes = tuple(_key(entry)[1] + "." for entry in matches)
            children = []
            for entry in records:
                kind, name = _key(entry)
                if kind in OBJECT_CHILDREN and name.startswith(prefixes):
                    children.append(entry)
            if not all(map(accounted_for, children)):
                raise MetadataScopeError("An explicitly selected object has an incompletely captured child.")
            selected.extend(children)
    states, files = {}, {}
    for entry in selected:
        key = _key(entry)
        if key in excluded:
            continue
        state = entry["before_state"].lower()
        if states.setdefault(key, state) != state:
            raise MetadataScopeError("Contradictory before-states for the same component.")
        files[key, entry.get("filePath")] = entry
    # A whole-object or whole-kind retrieve cannot list children that did not exist yet.
    uncovered = [":".join(key) for key in sent or () if key not in states] if payload.get("deployed_components") else []
    for reported, row in added.items():
        kind, name = _report_key(_key(row))
        if ((kind in OBJECT_CHILDREN and name.partition(".")[0] in parents)
                or any(matches_selector(s, kind, row["fullName"]) for s in requested)):
            if not include_absent:
                raise MetadataScopeError("No prior version for a new component.")
            files[_key(row), None] = row
        else:
            uncovered.append(reported)
    # Without a usable list nothing is known about the others either.
    unsure = [key for key in excluded if key in unnamed or not payload.get("deployed_components")]
    return DeploymentScope(list(files.values()), [" ".join(key) for key in excluded if key not in unsure],
                           [":".join(key) for key in unsure], sorted(uncovered))


def selected_records(payload: dict, *, include_absent: bool = False) -> list[dict]:
    return deployment_scope(payload, include_absent=include_absent).records


INVENTORY_FILE = ".capture-inventory.json"


def _no_symlink_path(path: Path, *, writing: bool = False) -> None:
    if ".." in path.parts or any(is_link(parent, writing=writing) for parent in (*reversed(path.parents), path)):
        raise MetadataScopeError("Captured source path contains traversal, a symlink or a reparse point.")


def _contained_file(path: Path, root: Path) -> Path:
    _no_symlink_path(path)
    _no_symlink_path(root)
    if not path.is_file():
        raise MetadataScopeError("Captured source file is missing.")
    canonical = path.resolve()
    if not canonical.is_relative_to(root.resolve()):
        raise MetadataScopeError("Captured source path is outside metadata-before.")
    return canonical


def _source_files(root: Path):
    """Never accept an incomplete inventory. Recursive glob can omit unreadable folders."""
    _no_symlink_path(root)
    pending = [root]
    while pending:
        with capture_reads(), os.scandir(pending.pop()) as entries:
            found = [(path, path.lstat()) for path in map(Path, entries)]
        for path, info in found:
            if link_info(info):
                raise MetadataScopeError("Captured source contains a link or junction.")
            if stat.S_ISDIR(info.st_mode):
                pending.append(path)
            elif stat.S_ISREG(info.st_mode):
                yield path


def write_capture_inventory(root: Path) -> None:
    """Index every source file at capture time, including unlisted companions."""
    root = root.absolute()
    files = {}
    with capture_reads():
        for path in sorted(_source_files(root), key=lambda p: p.relative_to(root).as_posix()):
            if path.name not in {INVENTORY_FILE, ".retrieve-result.json"}:
                files[path.relative_to(root).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    target = root / INVENTORY_FILE
    _no_symlink_path(target, writing=True)
    target.write_text(json.dumps({"schema": 1, "algorithm": "sha256", "files": files}, indent=2) + "\n", encoding="utf-8")
    target.chmod(0o600)


@capture_reads()
def _file_index(payload: dict, root: Path) -> dict[Path, str]:
    index = {}
    inventory = root / INVENTORY_FILE
    try:
        inventory.lstat()
    except FileNotFoundError:
        pass  # Older snapshots have only the manifest.
    else:
        _contained_file(inventory, root)
        try:
            record = evidence_json.loads(inventory.read_text(encoding="utf-8-sig"))
            if (type(record["schema"]) is not int or record["schema"] != 1
                    or record["algorithm"] != "sha256" or not isinstance(record["files"], dict)):
                raise ValueError
            for name, checksum in record["files"].items():
                relative = Path(name)
                if (relative.anchor or ".." in relative.parts or not relative.parts
                        or not isinstance(checksum, str) or not re.fullmatch(r"[0-9a-f]{64}", checksum)):
                    raise ValueError
                index[root / relative] = checksum
        except (ValueError, TypeError, KeyError) as exc:
            raise MetadataScopeError("Capture-time source inventory is invalid.") from exc
    for record in payload.get("files", []):
        if not isinstance(record, dict) or not isinstance(record.get("filePath"), str):
            continue
        path = Path(record["filePath"])
        path = path if path.is_absolute() else root / path
        if ".." in path.parts or not path.is_relative_to(root):
            continue
        checksum = record.get("before_checksum")
        if not isinstance(checksum, str) or not re.fullmatch(r"[0-9a-f]{64}", checksum):
            continue
        if path in index and index[path] != checksum:
            raise MetadataScopeError("Captured manifest and source inventory disagree.")
        index[path] = checksum
    return index


@capture_reads()
def _verified(path: Path, root: Path, index: dict[Path, str]) -> Path:
    path = _contained_file(path, root)
    expected = index.get(path)
    if not expected:
        raise MetadataScopeError("Required source/companion has no capture-time checksum inventory; review legacy recovery manually.")
    if hashlib.sha256(path.read_bytes()).hexdigest() != expected:
        raise MetadataScopeError("Captured source no longer matches its recorded checksum.")
    return path


def _logical_relative(path: Path, root: Path) -> Path:
    relative = path.relative_to(root)
    if len(relative.parts) > 3 and relative.parts[1:3] == ("main", "default"):
        relative = Path(*relative.parts[3:])
    return relative


def _matches_path(parts: tuple[str, ...], *pattern: str, **names: str) -> bool:
    """Only the name in a source convention can be encoded. Keep folders and suffixes exact."""
    if len(parts) != len(pattern):
        return False
    for part, template in zip(parts, pattern):
        if template.startswith("{"):
            key, suffix = template[1:].split("}", 1)
            if not part.endswith(suffix) or unquote(part.removesuffix(suffix)) != names[key]:
                return False
        elif part != template:
            return False
    return True


def _component_paths(entry: dict, path: Path, root: Path, index: dict[Path, str]) -> set[Path]:
    kind, name = component_key(entry["type"], entry["fullName"])
    parts = _logical_relative(path, root).parts
    paired = {"ApexClass": ("classes", ".cls"), "ApexTrigger": ("triggers", ".trigger"),
              "ApexPage": ("pages", ".page"), "ApexComponent": ("components", ".component")}
    if kind in paired:
        folder, suffix = paired[kind]
        if not any(_matches_path(parts, folder, "{name}" + ending, name=name)
                   for ending in (suffix, suffix + "-meta.xml")):
            raise MetadataScopeError("Captured source path does not match the selected component name/type.")
        body = path.with_name(path.name.removesuffix("-meta.xml"))
        return {_verified(body, root, index), _verified(Path(str(body) + "-meta.xml"), root, index)}
    if kind in {"AuraDefinitionBundle", "LightningComponentBundle"}:
        folder = "aura" if kind == "AuraDefinitionBundle" else "lwc"
        if len(parts) < 3 or not _matches_path(parts[:2], folder, "{name}", name=name):
            raise MetadataScopeError("Captured bundle path does not match its selected component.")
        name = parts[1]
        bundle = path
        for _ in parts[2:]: bundle = bundle.parent
        current = set(_source_files(bundle))
        captured = {child for child in index if child.is_relative_to(bundle)}
        if current != captured:
            raise MetadataScopeError("Bundle files differ from the capture-time inventory.")
        if kind == "LightningComponentBundle":
            required = {bundle / (name + ".js"), bundle / (name + ".js-meta.xml")}
            if not required <= captured:
                raise MetadataScopeError("Required Lightning component source/metadata is missing.")
        elif not any((bundle / (name + suffix)) in captured for suffix in (".cmp", ".app", ".evt", ".intf", ".tokens")):
            raise MetadataScopeError("Required Aura bundle definition is missing.")
        return {_verified(child, root, index) for child in captured}
    if kind == "StaticResource":
        if any(_matches_path(parts, "staticresources", template, name=name)
               for template in ("{name}.resource", "{name}.resource-meta.xml")):
            name = path.name.removesuffix("-meta.xml").removesuffix(".resource")
        elif len(parts) >= 3 and _matches_path(parts[:2], "staticresources", "{name}", name=name):
            name = parts[1]
        else:
            raise MetadataScopeError("Captured resource path does not match its selected component.")
        base = path
        for _ in parts[1:]: base = base.parent
        meta, body, folder = base / (name + ".resource-meta.xml"), base / (name + ".resource"), base / name
        files = {_verified(meta, root, index)}
        if body.is_file():
            files.add(_verified(body, root, index))
        elif folder.is_dir():
            current = set(_source_files(folder))
            captured = {child for child in index if child.is_relative_to(folder)}
            if not captured or current != captured:
                raise MetadataScopeError("Resource files differ from capture-time inventory.")
            files.update(_verified(child, root, index) for child in captured)
        else:
            raise MetadataScopeError("Required static resource body is missing.")
        return files
    conventions = {**_PATH_CONVENTIONS, "CustomLabels": ("labels", "CustomLabels.labels-meta.xml")}
    convention = conventions.get(kind)
    if convention is None:
        raise MetadataScopeError(f"Torque has no undo for the component kind {kind}. If you need the earlier "
                                 "version, put it back by hand.")
    folder, filename = convention
    values = {"name": name}
    if "{parent}" in folder:
        if "." not in name:
            raise MetadataScopeError("Selected child component has no parent-qualified name.")
        values["parent"], values["name"] = name.split(".", 1)
    if not _matches_path(parts, *folder.split("/"), filename, **values):
        raise MetadataScopeError("Captured source path does not match the selected component name/type.")
    return {_verified(path, root, index)}


@capture_reads()
def recovery_files(payload: dict, snapshot_dir: Path, *, partial: bool = False) -> list[Path]:
    """Return exact, capture-indexed files with complete required companions."""
    snapshot_dir = snapshot_dir.absolute()
    _no_symlink_path(snapshot_dir)
    root = (snapshot_dir / "metadata-before").resolve()
    _no_symlink_path(snapshot_dir / "metadata-before")
    records = selected_records(payload, include_absent=partial)
    _check_saved_retrieve(root, records, payload["files"])
    index = _file_index({"files": records} if "deployed_components" in payload else payload, root)
    result = set()
    for entry in records:
        if entry["before_state"] == "absent":
            continue
        raw = entry.get("filePath")
        if not isinstance(raw, str) or not raw:
            raise MetadataScopeError("Selected component has no captured source path.")
        path = Path(raw)
        path = _contained_file(path if path.is_absolute() else root / path, root)
        files = _component_paths(entry, path, root, index)
        for candidate in files:
            if candidate.name.endswith("-meta.xml"):
                try:
                    actual = ET.parse(candidate).getroot().tag
                except (ET.ParseError, LookupError, ValueError) as exc:
                    raise MetadataScopeError("Selected source metadata XML is invalid.") from exc
                kind, _ = component_key(entry["type"], entry["fullName"])
                if actual not in (kind, "{http://soap.sforce.com/2006/04/metadata}" + kind):
                    raise MetadataScopeError(f"Captured container cannot restore just {entry['type']}.")
        result.update(files)
    return sorted(result)


def _check_saved_retrieve(root: Path, records: list[dict], captured: list[dict]) -> None:
    """Older snapshots can lack a separate reply, but it must agree if present."""
    path = root / ".retrieve-result.json"
    try:
        try:
            path.lstat()
        except FileNotFoundError:
            return
        _contained_file(path, root)
        result = confirmed_retrieve(evidence_json.loads(path.read_text(encoding="utf-8-sig")))
        retrieved = {(_key(row), row["state"] == "Failed") for row in result["files"]}
        original = {_key(row) for row in captured}
        names = {_report_key(key) for key, _ in retrieved}
        for row in records:
            key = _key(row)
            if key not in original:  # Report-only child: the retrieve must not have listed it.
                if _report_key(key) in names:
                    raise ValueError
            elif (key, row["before_state"] == "absent") not in retrieved:
                raise ValueError
    except ValueError:
        raise MetadataScopeError("The saved retrieve reply does not confirm this backup.") from None


def captured_source_relative(path: Path) -> Path:
    """Retain source structure without returning traversal or symlink paths."""
    _no_symlink_path(path)
    root = next((parent for parent in path.parents if parent.name == "metadata-before"), None)
    if root is None:
        raise MetadataScopeError("File staging requires a captured metadata-before source path.")
    relative = _contained_file(path, root).relative_to(root.resolve())
    if relative.is_absolute() or ".." in relative.parts:
        raise MetadataScopeError("Invalid captured source relative path.")
    return relative
