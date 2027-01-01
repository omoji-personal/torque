"""Read Salesforce metadata files into components.

Source format (`*.field-meta.xml`, `*.flow-meta.xml`, ...) and, where cheap, Metadata API format
(`objects/X.object` with its fields, validation rules and record types inside, `flows/X.flow`, ...).
A file that cannot be parsed becomes one component with `error` set; it never stops the run.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
import stat
from urllib.parse import unquote

from ..workspace import _unique_json_object, is_link
from .config import ConfigError, settings_file
from .xmlread import Node, XmlError, parse

SOURCE_SUFFIXES = [
    (".field-meta.xml", "CustomField"), (".object-meta.xml", "CustomObject"), (".flow-meta.xml", "Flow"),
    (".validationrule-meta.xml", "ValidationRule"), (".permissionset-meta.xml", "PermissionSet"),
    (".permissionsetgroup-meta.xml", "PermissionSetGroup"), (".recordtype-meta.xml", "RecordType"),
    (".custompermission-meta.xml", "CustomPermission"), (".profile-meta.xml", "Profile"),
    (".flexipage-meta.xml", "FlexiPage"), (".layout-meta.xml", "Layout"), (".md-meta.xml", "CustomMetadata"),
    (".settings-meta.xml", "Settings"), (".namedcredential-meta.xml", "NamedCredential"),
    (".externalcredential-meta.xml", "ExternalCredential"),
]
MDAPI_SUFFIXES = [
    (".object", "CustomObject"), (".flow", "Flow"), (".permissionset", "PermissionSet"),
    (".permissionsetgroup", "PermissionSetGroup"), (".custompermission", "CustomPermission"),
    (".profile", "Profile"), (".flexipage", "FlexiPage"), (".layout", "Layout"), (".md", "CustomMetadata"),
    (".settings", "Settings"), (".namedcredential", "NamedCredential"),
    (".externalcredential", "ExternalCredential"),
]
CODE_SUFFIXES = [(".cls", "ApexClass"), (".trigger", "ApexTrigger")]
BUNDLE_TYPES = {"lwc": "LightningComponentBundle", "aura": "AuraDefinitionBundle"}
SKIP_DIRS = {".git", "node_modules", ".sf", ".sfdx", "__tests__", ".localdevserver", ".vscode", "__pycache__"}
# Fields inside a Metadata API object file, by tag.
MDAPI_CHILDREN = {"fields": "CustomField", "validationRules": "ValidationRule", "recordTypes": "RecordType"}
CUSTOM_SUFFIX = re.compile(r"__(c|mdt|e|b|x)$", re.I)


@dataclass(eq=False)
class Component:
    type: str
    name: str
    path: str                       # absolute file path, or the bundle folder
    node: Node | None = None        # parsed XML (None for Apex, bundles and unreadable files)
    source: str | None = None       # Apex source text
    fmt: str = "source"             # "source" or "mdapi"
    error: str | None = None        # why the file could not be read
    error_line: int | None = None
    status: str = "unknown"         # new, changed, unchanged, failed, unknown
    state: str = ""                 # the state a deploy result gave, as written there
    baseline: "Component | None" = None
    extra: dict = field(default_factory=dict)
    settings: "dict | None" = None  # Apex: its -meta.xml file's status and apiVersion (None: no readable file)

    @property
    def ref(self) -> str:
        return f"{self.type}:{self.name}"

    @property
    def key(self) -> tuple[str, str]:
        return (self.type, self.name.lower())

    @property
    def line(self) -> int | None:
        return self.node.line if self.node is not None else None

    def fingerprint(self):
        """What "changed" means for `--baseline`: the same comparison `check deployed` uses for code."""
        if self.node is not None:
            return ("xml", self.node.fingerprint())
        if self.source is not None:
            return ("text", code_text(self.source), tuple(sorted((self.settings or {}).items())))
        if self.type in BUNDLE_TYPES.values() and os.path.isdir(self.path):
            return ("bundle", bundle_files(self.path))
        return ("none", self.error or "")


def code_text(text: str) -> str:
    """Code as compared: line endings made one kind, whitespace at the end of each line and of the file removed.
    Nothing else: a space inside a string, or the line break that ends a // comment, is content."""
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    return "\n".join(line.rstrip() for line in lines).rstrip()


def _walk_error(exc: OSError):
    # A partial tree cannot establish what changed or what was checked.
    raise exc


def _source_dirs(parent: str, names: list[str]) -> list[str]:
    return sorted(d for d in names if d not in SKIP_DIRS and not is_link(Path(parent, d)))


def bundle_files(folder: str) -> tuple:
    """(relative path, compared text) for each file of a Lightning component bundle, tests left out."""
    out = []
    for dirpath, dirnames, filenames in os.walk(folder, onerror=_walk_error):
        dirnames[:] = _source_dirs(dirpath, dirnames)
        for f in sorted(filenames):
            full = os.path.join(dirpath, f)
            text = code_text(_read_bytes(full).decode("utf-8-sig", errors="surrogateescape"))
            out.append((Path(os.path.relpath(full, folder)).as_posix(), text))
    return tuple(out)


@dataclass
class Project:
    root: str | None = None             # folder holding sfdx-project.json
    source_api_version: str | None = None
    namespace: str = ""


def is_custom(api_name: str) -> bool:
    return bool(CUSTOM_SUFFIX.search(api_name))


def classify(path: str) -> tuple[str, str, str] | None:
    """(type, suffix, format) for a metadata file, or None."""
    low = os.path.basename(path).lower()
    if low.endswith("-meta.xml"):
        for suffix, typ in SOURCE_SUFFIXES:
            if low.endswith(suffix):
                return typ, suffix, "source"
        return None   # companions (.cls-meta.xml) and types without rules
    for suffix, typ in CODE_SUFFIXES:
        if low.endswith(suffix):
            return typ, suffix, "source"
    for suffix, typ in MDAPI_SUFFIXES:
        if low.endswith(suffix):
            if typ == "CustomMetadata" and Path(path).parent.name.lower() != "custommetadata":
                return None   # a Markdown file, not a custom metadata record
            return typ, suffix, "mdapi"
    return None


def _read_bytes(path: str) -> bytes:
    def nonblocking(name, flags):
        return os.open(name, flags | getattr(os, "O_NONBLOCK", 0))

    with open(path, "rb", opener=nonblocking) as fh:
        if not stat.S_ISREG(os.fstat(fh.fileno()).st_mode):
            raise OSError(f"not a regular file: {path}")
        return fh.read()


def _code_settings(path: str, typ: str) -> dict | None:
    """The status (Active when not given) and API version in the settings file next to a class or trigger."""
    try:
        node = parse(_read_bytes(path + "-meta.xml"))
    except FileNotFoundError:
        if os.path.islink(path + "-meta.xml"):
            raise
        return None
    version = node.value("apiVersion").strip()
    if node.tag != typ or not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", version):
        raise XmlError(f"expected {typ} settings with an API version", node.line)
    return {"status": node.value("status").strip() or "Active",
            "apiVersion": version + ".0" if version.isdigit() else version}


_ROOT_TAG = re.compile(rb"(?:\xef\xbb\xbf)?\s*(?:<\?xml[^>]*\?>)?\s*<([A-Za-z]\w*)\b[^>]*?\bxmlns\s*=\s*[\"']"
                       rb"http://soap\.sforce\.com/2006/04/metadata[\"']")
_COMMENT = re.compile(rb"<!--.*?-->", re.DOTALL)
# Files that are no metadata, whatever they quote; reading each would slow the check on a folder with a website in it.
_OTHER_FILES = {".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".json", ".map", ".css", ".scss", ".less", ".html", ".htm",
                ".txt", ".csv", ".yaml", ".yml", ".toml", ".sh", ".ps1", ".py", ".png", ".jpg", ".jpeg", ".gif", ".svg",
                ".ico", ".webp", ".woff", ".woff2", ".ttf", ".pdf", ".zip", ".gz", ".log", ".lock"}


# The folder that holds the folders of these types; their full name starts with it, as in a deploy result.
_FOLDERED = {"Report": "reports", "Dashboard": "dashboards", "Document": "documents", "EmailTemplate": "email"}


def _full_name(kind: str, path: str) -> str:
    """The name a deploy result gives the component of a file: `Account.All` for a list view, `Sales/Monthly` for a
    report, else the file's own name."""
    parts = Path(path).parts
    name = parts[-1]
    if name.lower().endswith("-meta.xml"):
        name = name[:-len("-meta.xml")]
    stem = unquote(name.rsplit(".", 1)[0])
    if len(parts) > 3 and parts[-4].lower() == "objects":
        return f"{parts[-3]}.{stem}"
    above = [part.lower() for part in parts[:-1]]
    if _FOLDERED.get(kind) in above:
        start = len(above) - above[::-1].index(_FOLDERED[kind])
        return "/".join([*parts[start:-1], stem])
    return stem


def without_rules(paths: list[str], covered: set[str], names: dict | None = None,
                  unreadable: list | None = None) -> dict[tuple[str, str, str], Counter]:
    """The metadata files under the given folders and files whose type is neither read nor in `covered`: for each
    (type, folder, name), the same in source and Metadata API format, how often each compared text is there. A
    settings file next to content (Apex, a Lightning component) has its content's type, so it is left out with it.
    `names` counts (text, `Type:Name`) pairs with the original spelling, `unreadable` the metadata files that could not
    be opened. A file under two of the paths counts once."""
    out: dict[tuple[str, str, str], Counter] = {}
    seen: set[str] = set()
    for root in paths:
        for path in walk(os.path.abspath(root)):
            if os.path.normcase(path) in seen:
                continue
            seen.add(os.path.normcase(path))
            folder, name = Path(path).parts[-2:]
            if name.startswith(".") or os.path.splitext(name)[1].lower() in _OTHER_FILES or classify(path):
                continue
            try:
                with open(path, "rb") as fh:
                    head = fh.read(4096)
                    found = _ROOT_TAG.match(_COMMENT.sub(b"", head))
                    if not found or found.group(1) == b"Package" or found.group(1).decode() in covered:
                        continue
                    text = code_text((head + fh.read()).decode("utf-8-sig", errors="surrogateescape"))
            except OSError:
                if unreadable is not None and name.lower().endswith("-meta.xml"):
                    unreadable.append(name)
                continue
            kind = found.group(1).decode()
            full = _full_name(kind, path)
            key = (kind, folder.lower(), full.lower())
            out.setdefault(key, Counter())[text] += 1
            if names is not None:
                names.setdefault(key, Counter())[text, f"{kind}:{full}"] += 1
    return out


def read_file(path: str, keep_objects: bool = False) -> list[Component]:
    """The components one file holds. Unreadable files give one component with `error`. `keep_objects`: a
    Metadata API object file is also its object, even a standard object that defines nothing of its own (a
    retrieve of that object)."""
    hit = classify(path)
    if not hit:
        return []
    typ, suffix, fmt = hit
    base = os.path.basename(path)
    stem = unquote(base[: len(base) - len(suffix)])
    parts = Path(path).parts
    if typ in ("ApexClass", "ApexTrigger"):
        try:
            text = _read_bytes(path).decode("utf-8-sig")
        except UnicodeDecodeError:
            return [Component(typ, stem, path, error="Apex source is not valid UTF-8")]
        except OSError as exc:
            return [Component(typ, stem, path, error=f"could not read the file ({exc.strerror or exc})")]
        if not text.strip():
            return [Component(typ, stem, path, error="Apex source is empty")]
        try:
            settings = _code_settings(path, typ)
        except (OSError, XmlError) as exc:
            return [Component(typ, stem, path, error=f"could not read {base}-meta.xml ({exc})")]
        return [Component(typ, stem, path, source=text, settings=settings)]
    if typ in ("CustomField", "ValidationRule", "RecordType") and fmt == "source":
        name = f"{parts[-3] if len(parts) >= 3 else '?'}.{stem}"
    else:
        name = stem
    try:
        node = parse(_read_bytes(path))
        if node.tag != typ and not (typ == "Settings" and node.tag.endswith("Settings")):
            raise XmlError(f"expected a {typ} document", node.line)
    except XmlError as exc:
        return [Component(typ, name, path, fmt=fmt, error=str(exc), error_line=exc.line)]
    except OSError as exc:
        return [Component(typ, name, path, fmt=fmt, error=f"could not read the file ({exc.strerror or exc})")]
    if typ == "CustomObject" and fmt == "mdapi":
        return _mdapi_object(node, stem, path, keep_objects)
    return [Component(typ, name, path, node=node, fmt=fmt)]


def _mdapi_object(node: Node, obj: str, path: str, keep: bool = False) -> list[Component]:
    out = []
    defines = any(node.child(k) is not None for k in ("label", "nameField", "deploymentStatus", "customSettingsType"))
    if keep or defines or is_custom(obj):
        out.append(Component("CustomObject", obj, path, node=node, fmt="mdapi"))
    for tag, typ in MDAPI_CHILDREN.items():
        for c in node.all(tag):
            out.append(Component(typ, f"{obj}.{c.value('fullName')}", path, node=c, fmt="mdapi"))
    return out


def walk(root: str):
    if os.path.isfile(root):
        yield root
        return
    for dirpath, dirnames, filenames in os.walk(root, onerror=_walk_error):
        dirnames[:] = _source_dirs(dirpath, dirnames)
        for f in sorted(filenames):
            path = os.path.join(dirpath, f)
            try:
                mode = os.stat(path).st_mode
            except OSError:
                mode = stat.S_IFREG             # a link that leads nowhere is reported where it is read
            if stat.S_ISREG(mode) or stat.S_ISDIR(mode):
                yield path                      # reading a pipe (a mounted .env file) would wait for ever


def bundles(root: str) -> list[Component]:
    if os.path.isfile(root):
        for folder in Path(root).parents:
            if folder.name in SKIP_DIRS:
                break
            kind = BUNDLE_TYPES.get(folder.parent.name.lower())
            if kind:
                return [Component(kind, folder.name, str(folder))]
        return []
    out = []
    if not os.path.isdir(root):
        return out
    for dirpath, dirnames, _files in os.walk(root, onerror=_walk_error):
        dirnames[:] = _source_dirs(dirpath, dirnames)
        kind = BUNDLE_TYPES.get(os.path.basename(os.path.dirname(dirpath)).lower())
        if kind:
            out.append(Component(kind, os.path.basename(dirpath), dirpath))
            dirnames[:] = []
    return out


def read_tree(paths: list[str], keep_objects: bool = False) -> list[Component]:
    """Every component under the given folders and files, in a stable order."""
    out: list[Component] = []
    seen: set[str] = set()
    for root in paths:
        root = os.path.abspath(root)
        for f in walk(root):
            key = os.path.normcase(f)
            if key in seen:
                continue
            seen.add(key)
            out.extend(read_file(f, keep_objects))
        for b in bundles(root):
            if os.path.normcase(b.path) not in seen:
                seen.add(os.path.normcase(b.path))
                out.append(b)
    return out


def find_project(paths: list[str]) -> Project:
    """The sfdx-project.json at or above the first path."""
    if not paths:
        return Project()
    here = Path(os.path.abspath(paths[0]))
    if here.is_file():
        here = here.parent
    for folder in (here, *here.parents):
        candidate = folder / "sfdx-project.json"
        if settings_file(candidate):
            try:
                data = json.loads(candidate.read_text(encoding="utf-8-sig"), object_pairs_hook=_unique_json_object)
            except (OSError, ValueError, RecursionError):
                raise ConfigError(f"{candidate}: cannot read a valid JSON project file") from None
            if not isinstance(data, dict):
                raise ConfigError(f"{candidate}: expected a JSON object")
            version = data.get("sourceApiVersion")
            namespace = data.get("namespace")
            if version is not None and (type(version) not in (int, float, str)
                                        or not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", str(version))):
                raise ConfigError(f"{candidate}: expected a numeric sourceApiVersion")
            if namespace is not None and (not isinstance(namespace, str) or any(c.isspace() for c in namespace)):
                raise ConfigError(f"{candidate}: expected a namespace without spaces or an empty string")
            return Project(root=str(folder), source_api_version=str(version) if version is not None else None,
                           namespace=namespace or "")
    return Project()
