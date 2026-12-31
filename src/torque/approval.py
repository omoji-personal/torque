"""Per-write approval for connected mode.

The agent requests an approval for one exact write; the consultant grants it at
a real terminal after reading what it does; the gate consumes it once when the
agent runs that exact call. An approval binds the call, the files it deploys or
loads, the org alias and the org's 18-character ID, the client, the change and
a time window. The request file is untrusted: the grant derives everything it
signs from the request's command again.

Two ways to trust a granted approval (workspace.json "approval_verify"):
- "hmac" (tier 1): signed with a key in the consultant's home folder. The agent
  runs as the same OS account, so a script it writes can read that key and forge
  an approval. The gate and the generated permission rules keep recognized tools
  away from the key; that is all.
- "owner-uid" (tier 2, recommended): the consultant grants from a separate OS
  account. The gate accepts only approval files owned by that account and not
  writable by others, which the agent's account cannot create.
Design and limits: docs/connected-approval.md."""
from __future__ import annotations

from datetime import datetime, timezone
from functools import wraps
import fnmatch
import glob
import hashlib
import hmac
import json
import re
import os
from pathlib import Path, PurePosixPath
import secrets
import shlex
import stat
import sys
import time

from . import argv_flags, before_state, changes, consent, delegation, workspace as ws
from .connected_routes import classify_bash, is_simple
from .namespaces import find_namespaces

SCHEMA = "torque.approval/1"
REQUEST_SCHEMA = "torque.approval-request/1"
KINDS = ("command", "mcp", "browser")
TTL_SECONDS = {"command": 900, "mcp": 900, "browser": 1800}
SKEW = 60
PAYLOAD_FILE_CAP = 2000
PAYLOAD_BYTES_CAP = 20 * 1024 * 1024
PAYLOAD_WALK_CAP = 20000
# A package version takes a whole package folder and has no Torque command that checks the files itself.
PACKAGE_CAP_FACTOR = 5
# Flags whose value is a file or folder the command deploys, loads or runs (sf and
# legacy sfdx spellings). Multi-value flags and comma lists are read in full.
PAYLOAD_FLAGS = ("--recovery-snapshot", "-d", "--source-dir", "--sourcepath", "-p", "--metadata-dir", "--deploydir", "-x", "--manifest",
                 "-f", "--file", "--files", "--plan", "--pre-destructive-changes", "--post-destructive-changes",
                 "--predestructivechanges", "--postdestructivechanges", "--sobject-tree-files",
                 "--sobjecttreefiles", "--apex-code-file", "--apexcodefile", "--csvfile", "--csv-file",
                 "--definition-file", "--definitionfile", "--spec")
# Any other word that names something on disk is bound too (_other_named): the CLI has more options that take a
# file than a list here can keep up with. Not these, whose value is a place or a target, never something sent.
NOT_SENT = ("--workspace", "--client", "--change", "-o", "--target-org", "--org", "-u", "--targetusername",
            "--target-dev-hub", "--output-dir", "--output-file", "--results-dir", "--stream-to-file")
# Nor these: a name, a label or a field value, never a path. The letters only where a record command takes them.
TEXT_OPTIONS = ("--name", "--label", "--description", "--alias", "--api-name", "--authoring-bundle", "--package",
                "--job-id", "--sobject", "--record-id", "--where", "--values")
RECORD_TEXT_LETTERS = ("-s", "-i", "-w", "-v")
COMPONENT_FLAGS = ("-m", "--metadata")
# MCP input keys whose string value names a local file or folder the call sends.
MCP_PATH_KEY = re.compile(r"^(?!resources?$).*(?:dir|directory|directorie|path|file|manifest|source|folder)s?$",
                          re.IGNORECASE)
TORQUE_WRITE_WORDS = ("deploy", "data", "org", "recover", "revert")
MIN_RECOVERY_CHARS = 40
MIN_PURPOSE_CHARS = 10
NONPRODUCTION = ("sandbox", "developer", "scratch")
REQUIRED = ("schema", "id", "request_id", "client", "change", "kind", "command", "call_key", "command_sha256",
            "payload_digest", "payload_argv", "payload_check", "cwd", "org_alias", "org_id_18", "org_kind",
            "before_state", "manual_recovery", "validated_job", "approver", "approver_uid", "approver_kind",
            "approver_model", "delegated", "granted_at", "expires_at", "single_use")
WRAPPER_WINDOW = 120
_ID_CHARS = set("0123456789abcdef")
REQUEST_TTL = 3600
# An idempotency key a caller supplies (task D7): 8 to 128 letters, digits and : . _ -,
# starting with a letter or digit.
IDEMPOTENCY_KEY = re.compile(r"[A-Za-z0-9][A-Za-z0-9:._-]{7,127}\Z")
VIEW_SCHEMA = "torque.approval-request-view/1"
DENIAL_SCHEMA = "torque.denial/1"
# A delegated denial's reason class (task D9): 2 to 48 lowercase letters, digits
# and hyphens, starting with a letter or digit.
REASON_CLASS = re.compile(r"[a-z0-9][a-z0-9-]{1,47}\Z")
# `approval status --wait`'s own exit contract (task D10, spec requirement 21):
# granted, denied, expired and timeout each get a distinct code so an
# unattended agent session can branch on the result without parsing text.
# Anything else (a bad --wait value, an R46 violation, an unreadable denial
# file) is a plain usage or workspace error, exit 2, never one of these four.
WAIT_CODES = {"granted": 0, "denied": 20, "expired": 21, "timeout": 22}
# The most seconds `approval status --wait` may be told to poll for.
WAIT_MAX = 3600
# sf argv[1:3] (or [1:2]) -> the view's normalized operation name.
_SF_OPERATIONS = {("project", "deploy", "start"): "deploy", ("project", "deploy", "quick"): "deploy",
                  ("start", "deploy", "project"): "deploy",
                  ("project", "deploy", "resume"): "deploy", ("project", "delete"): "delete",
                  ("data", "create"): "data create", ("data", "update"): "data update",
                  ("data", "upsert"): "data upsert", ("data", "import"): "data import",
                  ("data", "delete"): "delete", ("apex", "run"): "apex run", ("org", "open"): "org open"}
# Legacy sfdx word -> the view's normalized operation name.
_SFDX_OPERATIONS = {"force:source:deploy": "deploy", "force:mdapi:deploy": "deploy", "force:source:push": "deploy",
                    "force:data:record:create": "data create", "force:data:record:update": "data update",
                    "force:data:bulk:upsert": "data upsert", "force:data:bulk:delete": "delete",
                    "force:data:tree:import": "data import",
                    "force:data:record:delete": "delete", "force:apex:execute": "apex run",
                    "force:org:open": "org open"}
_TORQUE_OPERATIONS = {"deploy": "deploy", "recover": "recover", "revert": "revert"}


def _iso(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).isoformat(timespec="seconds")


def _epoch(text: str) -> float:
    value = ws._record_datetime(text)
    if value.utcoffset() is None:
        raise ValueError("timestamp without a time zone")
    return value.timestamp()


def key_path() -> Path:
    """Tier 1 signing key: ~/.config/torque/approval.key (Windows: %APPDATA%\\torque)."""
    if os.name == "nt" and os.environ.get("APPDATA"):
        return Path(os.environ["APPDATA"]) / "torque" / "approval.key"
    return Path.home() / ".config" / "torque" / "approval.key"


def _key(create: bool) -> bytes | None:
    path = key_path()
    if path.is_file() and not path.is_symlink():
        if os.name != "nt":
            st = path.stat()
            if st.st_mode & 0o077 or st.st_uid != os.getuid():
                raise ws.WorkspaceError(f"{path} must be owned by you and readable by you only (chmod 600)")
        else:
            from jsc_common import winacl
            message = winacl.refusal(path, key=True)
            if message:
                raise ws.WorkspaceError(message)
        data = path.read_bytes()
        if len(data) < 32:
            raise ws.WorkspaceError(f"{path} is not a valid approval key")
        return data
    if not create:
        return None
    ws.private_folder(path.parent)
    with os.fdopen(ws.create_private(path), "wb") as handle:
        handle.write(secrets.token_bytes(32))
    return path.read_bytes()


def _canonical(record: dict) -> bytes:
    body = {k: v for k, v in record.items() if k != "signature"}
    return json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def _sign(record: dict, key: bytes) -> str:
    return "hmac-sha256:" + hmac.new(key, _canonical(record), hashlib.sha256).hexdigest()


def call_key_for_command(command: str) -> str:
    """The binding for a shell command: its exact text, outer whitespace trimmed."""
    return "sha256:" + hashlib.sha256(command.strip().encode()).hexdigest()


def call_key_for_mcp(tool_name: str, tool_input: dict) -> str:
    text = tool_name + "\n" + json.dumps(tool_input, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return "sha256:" + hashlib.sha256(text.encode()).hexdigest()


def _flag_items(argv: list[str], names) -> list[str]:
    return argv_flags.values(argv, names, legacy=argv_flags.is_legacy(argv))


def _json(path: Path, missing=None):
    """The content of a JSON file that decides which other files are sent, read as the CLI does (a byte that is not
    UTF-8 is replaced); `missing` when there is no such file. One that cannot be read refuses the command: the
    files it names could not be covered. A pipe or a device is never opened."""
    if not os.path.lexists(path):
        return missing
    _regular(path)
    try:
        return json.loads(path.read_bytes().decode("utf-8", "replace"))
    except (OSError, ValueError, RecursionError):
        raise ws.WorkspaceError(f"{path} cannot be read as JSON, so the files it names are not known") from None


def _possible(paths) -> list[Path]:
    """`paths`, or a refusal when one has a name that no file can have (a null character, too long): whether it
    exists cannot be looked up, and the CLI may shorten it to one that does."""
    for path in paths:
        try:
            os.lstat(path)
        except (FileNotFoundError, NotADirectoryError):
            continue
        except (OSError, ValueError) as exc:
            raise ws.WorkspaceError(f"{ascii(str(path))[1:-1][:200]} cannot be looked up: "
                                    f"{getattr(exc, 'strerror', None) or 'not a possible file name'}") from None
    return list(paths)


def _regular(path: Path) -> None:
    """Refuses a pipe or a device, also behind a link, before it is opened: a read of one may never end."""
    try:
        regular = stat.S_ISREG(path.stat().st_mode)
    except (OSError, ValueError) as exc:
        raise ws.WorkspaceError(f"{path} cannot be read: {getattr(exc, 'strerror', None) or exc}") from None
    if not regular:
        raise ws.WorkspaceError(f"{path} is not a regular file")


def _plan_files(argv: list[str], cwd: Path) -> list[Path]:
    """The data files the plan of a tree import names, relative to the plan's folder. The option can be shortened
    (`torque data import --pla`), so any other JSON file the command names is looked at too."""
    words = _words(argv)
    if not {"data", "import"} <= words or not ("tree" in words or os.path.basename(argv[0]) not in ("sf", "sfdx")):
        return []
    plans = {cwd / value: _json(cwd / value) for value in _flag_items(argv, ("--plan", "-p"))}
    for path in _direct(argv, cwd):
        if path not in plans and path.is_file():
            try:
                plans[path] = _json(path)
            except ws.WorkspaceError:
                continue
    out = []
    for plan, entries in plans.items():
        for entry in entries if isinstance(entries, list) else []:
            files = entry.get("files") if isinstance(entry, dict) else None
            out += [plan.parent / name for name in files if isinstance(name, str) and name] \
                if isinstance(files, list) else []
    return out


def _command_words(argv: list[str]) -> list[str]:
    """The words that name the command (`project deploy start`), without the program and its options."""
    words: list[str] = []
    for word in argv[3:] if argv[1:2] == ["-m"] else argv[1:]:
        if not re.fullmatch(r"[a-z][a-z0-9:-]*", word):
            break
        words.append(word)
    return words


def _words(argv: list[str]) -> frozenset[str]:
    """The same words in any order or spelling the CLI takes: `sf data tree import`, `sfdx force:data:tree:import`."""
    return frozenset(piece for word in _command_words(argv) for piece in word.split(":") if piece != "force")


def _spelling_problem(argv: list[str]) -> str:
    """Why a command is refused for how it is written, or "". What it sends is read from its words."""
    words = _command_words(argv)
    if any(":" in word for word in words) and not words[0].startswith("force:"):
        return f"write the command with spaces: {argv[0]} {' '.join(words).replace(':', ' ')}"
    if "deploy" in _words(argv) and {"quick", "resume", "cancel"} & _words(argv) and any(
            word == "--use-most-recent" or re.match(r"-r", word) for word in argv):
        return "name the deployment with --job-id: the most recent one can be another by the time it runs"
    return ""


_JS_SPACES = " \t\n\v\f\r\u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000\ufeff"


def _pieces(value: str) -> list[str]:
    """A list option as the CLI reads it: split at each comma without a backslash, trimmed, the quotes taken off."""
    out = []
    for piece in re.split(r"(?<!\\),", value):
        piece = re.sub(r'^"(.*)"$', r"\1", piece.strip(_JS_SPACES).replace("\\,", ","))
        out.append(re.sub(r"^'(.*)'$", r"\1", piece))
    return [piece for piece in dict.fromkeys(out) if piece]


def _other_named(argv: list[str], cwd: Path) -> list[Path]:
    """Every other word of the command that names something on disk, unless it follows an option that takes a name
    or a value. It is looked up again when the approval is used, so a file that appears after the grant (`graphql --body NAME` sends NAME as
    text until a file of that name exists) changes the payload like an edited one."""
    skip, found = False, []
    text = (*NOT_SENT, *TEXT_OPTIONS, *(RECORD_TEXT_LETTERS if {"data", "record"} <= _words(argv) else ()))
    for word in argv[(3 if argv[1:2] == ["-m"] else 1) + len(_command_words(argv)):]:
        if word.startswith("-") and word != "-":
            name, attached, word = word.partition("=")
            skip = name in text and not attached
            if not attached or name in text:
                continue
        elif skip:
            skip = False
            continue
        for piece in dict.fromkeys((word, *word.split(","), *_pieces(word))):
            found += [cwd / name for name in (piece, piece[1:] if piece[:1] == "@" else "")
                      if name and os.path.lexists(cwd / name)]
    return found


def _direct(argv: list[str], cwd: Path) -> list[Path]:
    """The files and folders the command's own words name; no file is opened to find them."""
    # In the package commands -p, -d and -x are a package, a description or a switch, not always a path.
    flags = [flag for flag in PAYLOAD_FLAGS if flag.startswith("--") or not {"package", "package1"} & _words(argv)]
    listed = []
    for value in _flag_items(argv, flags):
        pieces = _pieces(value)                     # --files "a.json, b.json"
        whole = os.path.lexists(cwd / value)        # only some options are lists: a name with a comma in it
        listed += [value, *(piece for piece in pieces if os.path.lexists(cwd / piece))] if whole else pieces or [value]
    bodies = [value[1:] for value in _flag_items(argv, ("--body", "-b")) if value[:1] == "@" and value[1:]] \
        if {"api", "request", "rest"} <= _words(argv) else []
    return list(dict.fromkeys([*(cwd / value for value in (*listed, *bodies)), *_other_named(argv, cwd)]))


def _request_files(argv: list[str], cwd: Path) -> list[Path]:
    """The files the form data of a request file sends (`sf api request rest --file`), relative to the folder the
    command runs in."""
    if not {"api", "request", "rest"} <= _words(argv):
        return []
    out = []
    for value in _flag_items(argv, ("--file", "-f")):
        try:
            parts = _json(cwd / value)["body"]["formdata"]
        except (KeyError, TypeError):
            continue
        out += [cwd / part["src"] for part in parts if isinstance(part, dict) and isinstance(part.get("src"), str)
                and part["src"]] if isinstance(parts, list) else []
    return out


def named_payload(argv: list[str], cwd: Path) -> list[Path]:
    """The files and folders a command names directly, plus the files a tree-import plan or a request file names."""
    cwd = Path(cwd)
    return _possible(dict.fromkeys([*_direct(argv, cwd), *_plan_files(argv, cwd), *_request_files(argv, cwd)]))


def payload_problems(argv: list[str], cwd: Path) -> list[str]:
    """Named payload paths that do not exist or are links (refused, never hashed as empty)."""
    problems = []
    try:
        named = named_payload(argv, cwd)
    except ws.WorkspaceError as exc:
        return [str(exc)]
    linked = False
    for path in named:
        inside = [parent for parent in path.parents if parent == Path(cwd) or Path(cwd) in parent.parents]
        if any(ws.is_link(parent) for parent in reversed(inside)) or ws.is_link(path):
            problems.append(f"{path} is a link; name the real file")
            linked = True
        elif not path.exists():
            problems.append(f"{path} does not exist")
    if linked:
        return problems
    try:
        files = payload_files(argv, cwd, capped=False) or []
    except ws.WorkspaceError as exc:
        return problems + [str(exc)]
    settings = set(_project_files(argv, Path(cwd)))         # one of these can be a link: its target is covered
    problems += [f"{path} is a link; payload files must be real files" for path in files
                 if path.is_symlink() and path not in settings]
    try:
        missing = _component_files(argv, Path(cwd), [10 ** 9])[1]
    except _TooLarge:
        missing = []
    except ws.WorkspaceError as exc:
        return problems + [str(exc)]
    problems += [f"{component} has no file in this project's package folders" for component in missing]
    return problems


def _outside(path, cwd) -> bool:
    """True when `path`, links resolved, is not the working folder or under it."""
    base = os.path.realpath(str(cwd))
    found = os.path.realpath(str(path))
    return not (found == base or found.startswith(base.rstrip(os.sep) + os.sep))


def _holds_engagements(owner: Path, folder: Path) -> bool:
    """`folder` holds the clients or the initiatives of this workspace, or is the root or one
    of these two folders of another one. Compared as files, so another case makes no difference."""
    def same(path: Path) -> bool:
        try:
            return os.path.samefile(path, folder)
        except OSError:
            return False
    root = owner.parent.parent
    places = [root / name for name in ws.ENGAGEMENT_FOLDERS]
    other = folder.parent if folder.name.casefold() in ws.ENGAGEMENT_FOLDERS else folder
    return (any(map(same, [*places, root, *root.parents]))
            or (folder.is_dir() and (other / "workspace.json").is_file()))


def payload_root_problems(argv: list[str], cwd: Path, *, confined=True, owner=None) -> list[str]:
    """V2 I3: the payload paths a delegated approver would read that are not under
    the request's working folder, the only payload root docs/delegated-approver.md
    documents (`{cwd}/**`); [] when there are none. Checked in reading order, so
    nothing outside is opened to find the next path: the named files and folders
    and any tree-import plan first (links resolved, never read), then the data files
    a plan or a request file inside names, then sfdx-project.json, the files it
    puts into the source and the package folders it names, when the command uses them."""
    cwd = Path(cwd)

    def outside(path):
        if confined and _outside(path, cwd):
            return True
        if owner is not None:
            resolved = Path(os.path.realpath(path))
            if _holds_engagements(owner, resolved) or ws.foreign_engagement(owner, resolved):
                raise ws.BoundaryError("the payload includes another client or initiative")
        return False

    try:
        problems = [f"{p} is outside the working folder {cwd}" for p in _possible(_direct(argv, cwd)) if outside(p)]
        if problems:
            return problems
        problems = [f"{p} is outside the working folder {cwd}" for p in named_payload(argv, cwd) if outside(p)]
        if not (_uses_project(argv) or _flag_items(argv, COMPONENT_FLAGS)
                or _flag_items(argv, before_state.MANIFEST_FLAGS)):
            return problems
        # V2-3 I3: the project config's resolved location is checked before it is
        # opened; a link to a file outside the working folder is never read.
        project = _project_root(cwd) / "sfdx-project.json"
        if os.path.lexists(project) and outside(project):
            return problems + [f"{project} is outside the working folder {cwd}; run the command from the project's "
                               "own folder" if project.parent != cwd else
                               f"{project} resolves outside the working folder {cwd}"]
        problems += [f"package folder {p} is outside the working folder {cwd}"
                     for p in _package_dirs(cwd) if outside(p)]
        if problems:
            return problems
        return [f"{p} is outside the working folder {cwd}"
                for p in (*_project_files(argv, cwd), *_same_component(argv, cwd), *_package_version(argv, cwd)[0])
                if outside(p)]
    except (ws.WorkspaceError, OSError) as exc:
        return [str(exc)]


def _project(cwd: Path) -> dict:
    data = _json(_project_root(cwd) / "sfdx-project.json", {})
    return data if isinstance(data, dict) else {}


def _package_entries(cwd: Path) -> list[dict]:
    listed = _project(cwd).get("packageDirectories")
    return [entry for entry in listed if isinstance(entry, dict) and isinstance(entry.get("path"), str)
            and entry["path"]] if isinstance(listed, list) else []


def _package_dirs(cwd: Path) -> list[Path]:
    root = _project_root(cwd)
    if not os.path.lexists(root / "sfdx-project.json"):
        return [root / "force-app"]
    return _possible([root / entry["path"] for entry in _package_entries(cwd)])


def _project_root(cwd: Path) -> Path:
    """The folder whose sfdx-project.json the CLI uses: the nearest one at or above `cwd`, else `cwd`."""
    return next((folder for folder in (cwd, *cwd.parents) if os.path.lexists(folder / "sfdx-project.json")), cwd)


def _replacement_files(cwd: Path) -> list[Path]:
    """The files whose content sfdx-project.json puts into the source as it is deployed (`replaceWithFile`)."""
    root, items = _project_root(cwd), _project(cwd).get("replacements")
    names = [item.get("replaceWithFile") for item in items if isinstance(item, dict)] if isinstance(items, list) else []
    found = _possible([root / name for name in names if isinstance(name, str) and name])
    return [path for path in found if os.path.lexists(path)]


# Folders in which one component is several files: each entry, with everything in it and beside it that has its
# name. An object's or a bot's parts can be sent alone, with its own file; that file sends it whole.
_BUNDLES = {"lwc", "aura", "staticresources", "experiences", "digitalExperiences", "aiAuthoringBundles",
            "genAiPlannerBundles", "genAiPlugins", "genAiFunctions", "waveTemplates", "uiBundles", "webapplications",
            "objectTranslations", "documents", "contentassets", "permissionsets", "workflows", "sharingRules",
            "labels", "externalServiceRegistrations", "lightningTypes", "contentTypes", "appTemplates", "computeApps",
            "integArtifactDefs", "experiencePropertyTypeBundles", "aiAgentDefinitionVersions", "uiWidgets"}
_WITH_PARTS = {"objects", "bots"}


def _same_component(argv: list[str], cwd: Path) -> list[Path]:
    """The rest of the component each named source path is a part of: the CLI sends a component whole, whichever of
    its files the command names (`-d classes/A.cls` sends A.cls-meta.xml, `-d lwc/foo/foo.js` all of foo)."""
    if not _uses_project(argv):
        return []
    root, found = _project_root(cwd), []
    entries: dict[Path, dict[str, list[Path]]] = {}

    def named(folder: Path, stem: str) -> list[Path]:
        """What `folder` holds under that name. Each folder is read once, however many of its files are named."""
        if folder not in entries:
            entries[folder] = {}
            for entry in _entries(folder):
                entries[folder].setdefault(entry.name.split(".")[0], []).append(entry)
        return entries[folder].get(stem.split(".")[0], [])

    for path in _direct(argv, cwd):
        path = Path(os.path.normpath(path))
        above = [folder for folder in (path, *path.parents) if root in folder.parents or root not in path.parents]
        bundle = next((folder for folder in reversed(above) if folder.parent.name in _BUNDLES), None)
        if bundle is not None and bundle.parent.name == "documents":
            bundle = path                           # each document in a folder is a component of its own
        whole = next((folder for folder in above if any(
            (folder / (folder.name + suffix)).is_file() for suffix in (".object-meta.xml", ".bot-meta.xml"))), None) \
            or next((folder for folder in above if folder.parent.name in _WITH_PARTS), None)
        if bundle is None and whole is not None and path != whole:
            if path.parent == whole and path.is_file():
                bundle = whole
            else:
                found += [entry for entry in named(whole, whole.name) if entry.name.startswith(whole.name + ".")]
        if bundle is not None:
            found += named(bundle.parent, bundle.name)
        elif path.is_file():
            base = path.name.removesuffix("-meta.xml")
            found += [path.with_name(name) for name in (base, base + "-meta.xml")
                      if os.path.lexists(path.with_name(name))]
    return list(dict.fromkeys(found))


def _entries(folder: Path) -> list[Path]:
    try:
        return sorted(folder.iterdir())
    except OSError as exc:
        raise ws.WorkspaceError(f"payload folder {folder} cannot be read: {exc.strerror or exc}") from None


def _package_version(argv: list[str], cwd: Path) -> tuple[list[Path], bool]:
    """(what `package version create` takes besides the profiles in every package folder, whether the package was
    found): the package's own folder and the unpackaged metadata, seed metadata and definition file its entry names."""
    if not {"package", "version", "create"} <= _words(argv):
        return [], False
    root = _project_root(cwd)
    names = set(_flag_items(argv, ("--package", "-p")))
    aliases = _project(cwd).get("packageAliases")
    for alias, package_id in aliases.items() if isinstance(aliases, dict) else ():
        if isinstance(package_id, str) and names & {alias, package_id}:
            names |= {alias, package_id}
    folders = {os.path.normpath(cwd / value) for value in _flag_items(argv, ("--path", "-d"))}
    found = []
    entries = [entry for entry in _package_entries(cwd) if entry.get("package") in list(names)
               or os.path.normpath(root / entry["path"]) in folders]
    for entry in entries:
        extra = [entry[key].get("path") for key in ("unpackagedMetadata", "seedMetadata")
                 if isinstance(entry.get(key), dict)]
        for value in (entry["path"], entry.get("definitionFile"), *extra):
            if isinstance(value, str) and value:
                found += [path for path in _possible([base / value for base in dict.fromkeys((root, cwd))])
                          if os.path.lexists(path)]
    return found, bool(entries)


def _uses_project(argv: list[str]) -> bool:
    """True for a command that reads source through the project: a deploy in any spelling, `project delete source`,
    and the agent and package commands."""
    words = _words(argv)
    return bool({"deploy", "push", "agent", "package"} & words) or {"source", "delete"} <= words


def _project_files(argv: list[str], cwd: Path) -> list[Path]:
    """What decides how the project's source is sent besides the source itself: sfdx-project.json, the files it puts
    into the source, and each .forceignore from the deployed folders up to the project (the CLI uses the nearest, and
    looks above the project when the project has none)."""
    if not _uses_project(argv):
        return []
    root = _project_root(cwd)
    folders = {root}
    for start in (*_direct(argv, cwd), *_package_dirs(cwd)):
        start = Path(os.path.normpath(start))
        folders.update(folder for folder in (start, *start.parents) if root in (folder, *folder.parents))
    ignores = sorted(folder / ".forceignore" for folder in folders if os.path.lexists(folder / ".forceignore"))
    if root / ".forceignore" not in ignores:
        ignores += [folder / ".forceignore" for folder in root.parents if os.path.lexists(folder / ".forceignore")][:1]
    project = [root / "sfdx-project.json"] if os.path.lexists(root / "sfdx-project.json") else []
    found = [*project, *ignores, *_replacement_files(cwd)]
    for path in found:
        _regular(path)
    return found


class _TooLarge(Exception):
    pass


def _walk(root: Path, budget: list[int]) -> list[Path]:
    """Every file under root, following no links; raises _TooLarge past the walk cap.
    A root that does not exist gives nothing (payload_problems reports a missing
    named path); any other folder that cannot be listed is a WorkspaceError, never
    silently left out of the file set (V2 I3)."""
    if root.is_file():
        return [root]
    if os.path.lexists(root) and not root.is_dir() and not root.is_symlink():
        _regular(root)
    found: list[Path] = []
    stack = [root]
    while stack:
        folder = stack.pop()
        # The root can be a package folder that sfdx-project.json gives as a link: its content is bound.
        if folder != root and ws.is_link(folder):
            raise ws.WorkspaceError(f"{folder} is a link; put the real folder in its place")
        try:
            entries = list(os.scandir(folder))
        except FileNotFoundError:
            if folder == root:
                continue
            raise ws.WorkspaceError(f"payload folder {folder} cannot be read: it disappeared") from None
        except (OSError, ValueError) as exc:
            raise ws.WorkspaceError(f"payload folder {folder} cannot be read: "
                                    f"{getattr(exc, 'strerror', None) or exc}") from None
        for entry in entries:
            budget[0] -= 1
            if budget[0] < 0:
                raise _TooLarge()
            if entry.is_dir(follow_symlinks=False):
                stack.append(Path(entry.path))
            elif entry.is_file(follow_symlinks=False) or entry.is_symlink():
                found.append(Path(entry.path))
            else:
                _regular(Path(entry.path))
    return found


SELECTOR_FLAGS = ("-m", "--metadata", "-x", "--manifest", "-d", "--source-dir", "--sourcepath", "-p",
                  "--metadata-dir", "--deploydir")


def _is_deploy(argv: list[str]) -> bool:
    return bool({"deploy", "push"} & _words(argv)) and "import" not in _words(argv)


def _whole_project(argv: list[str]) -> bool:
    """True for a deploy with no selector: it sends every package folder."""
    return _is_deploy(argv) and not argv_flags.values(argv, SELECTOR_FLAGS, legacy=argv_flags.is_legacy(argv))


# What `--metadata Agent:NAME` stands for: the CLI adds the parts the agent refers to, whose names are their own.
_AGENT_FOLDERS = ("/bots/", "/genaiplannerbundles/", "/genaiplanners/", "/genaiplugins/", "/genaifunctions/",
                  "/aiauthoringbundles/")


def _agent_bundles(argv: list[str]) -> list[str]:
    """The local agent `agent publish` or `agent preview` compiles; the whole folder of them when none is named."""
    if "agent" not in _words(argv) or not {"publish", "preview"} & _words(argv):
        return []
    names = _flag_items(argv, ("--api-name", "-n", "--authoring-bundle"))
    return ["AiAuthoringBundle:" + name for name in names] or ["AiAuthoringBundle:"]


def _component_files(argv: list[str], cwd: Path, budget: list[int]) -> tuple[list[Path], list[str]]:
    """(project files the command's components come from, named components with no
    local file). A deploy with no selector deploys the whole project (every package
    folder); a wildcard or type-only selector covers every file too."""
    components = _flag_items(argv, COMPONENT_FLAGS)
    manifests = _flag_items(argv, before_state.MANIFEST_FLAGS)
    bundles = _agent_bundles(argv)
    sources, package = _package_version(argv, cwd)
    everything = _whole_project(argv) or ({"package", "version", "create"} <= _words(argv) and not package)
    if not (components or manifests or bundles or package or everything):
        return [], []
    root = _project_root(cwd)
    files = [root / extra for extra in ("sfdx-project.json", ".forceignore") if (root / extra).is_file()]
    for source in sources:
        files += _walk(source, budget)
    try:
        named = before_state.deploy_components(argv, cwd) if (components or manifests) else []
    except ws.WorkspaceError:
        named = components
    wanted: dict[str, list[str]] = {}
    also = [name.replace("AiAuthoringBundle:", "/aiauthoringbundles/").casefold() + ("" if name.endswith(":") else "/")
            for name in bundles]
    for component in named:
        kind, _, name = component.partition(":")
        kind = before_state.proper_kind(kind)
        if not name or "*" in name:
            everything = True
            continue
        if kind == "File":
            continue
        if kind == "Agent":
            also += _AGENT_FOLDERS
        parent = name.rpartition(".")[0]
        wanted[component] = [f"/digitalExperiences/{parent}/"] if parent and kind == "DigitalExperience" \
            else before_state.payload_needles(component)
        if parent:                  # a part goes with the file of what it is a part of: X__c.Y__c with X__c.object
            also.append(f"/{parent}/{parent.rpartition('/')[2]}.".casefold())
    matched: set[str] = set()
    for folder in _package_dirs(cwd):
        for path in _walk(folder, budget):
            text = "/" + path.as_posix()
            hit = [c for c, needles in wanted.items() if any(n in text for n in needles)]
            matched.update(hit)
            plain = text.casefold()
            beside = [needle for needle in also if needle in plain]
            matched.update(beside)
            if everything or hit or beside or (package and "/profiles/" in plain):
                files.append(path)
    missing = [name for name, needle in zip(bundles, also) if needle not in matched and "publish" in _words(argv)]
    return files, [c for c in wanted if c not in matched] + missing


def payload_files(argv: list[str], cwd: Path, capped: bool = True) -> list[Path] | None:
    """The local files that decide what the command writes: named files and folders,
    a tree-import plan's data files, what a request file uploads, the manifest, the
    project's own settings (_project_files), the rest of a component of which one file
    is named, the project files each named component comes from (shared files such as
    CustomLabels included), and the whole project for a deploy with no selector. None when over the caps (capped only)."""
    cwd = Path(cwd)
    budget = [PAYLOAD_WALK_CAP * _walk_factor(argv) if capped else 10 ** 9]
    files: list[Path] = []
    walked: set[Path] = set()
    try:
        for path in (*named_payload(argv, cwd), *_same_component(argv, cwd)):
            if path not in walked and not walked.intersection(path.parents):
                files += _walk(path, budget)
                walked.add(path)
        files += _project_files(argv, cwd)
        files += _component_files(argv, cwd, budget)[0]
    except _TooLarge:
        return None
    except OSError as exc:                      # a lookup that is not allowed: never a crash, never a file left out
        raise ws.WorkspaceError(f"payload file {exc.filename} cannot be read: {exc.strerror or exc}") from None
    unique = list(dict.fromkeys(files))
    return None if capped and len(unique) > PAYLOAD_FILE_CAP * _cap_factor(argv) else unique


def _cap_factor(argv: list[str]) -> int:
    return PACKAGE_CAP_FACTOR if {"package", "version", "create"} <= _words(argv) else 1


def _walk_factor(argv: list[str]) -> int:
    """More entries may be looked at than are sent: publishing an agent looks for it in every package folder."""
    return PACKAGE_CAP_FACTOR if _agent_bundles(argv) else _cap_factor(argv)


def _payload_entries(argv: list[str], cwd: Path, capped: bool = True) -> list[tuple[Path, str]] | None:
    """(path, content sha256) for every payload file, read exactly the way the
    digest needs it: a symlink is hashed as its target text (`link:<target>\\0`)
    then the content read through it. An unreadable file is a WorkspaceError
    (V2 I3: never a constant stand-in, which would hide a change to it). None
    when the payload is over the caps (capped only). The single source both
    payload_digest and payload_listing read, so a view's file list and its
    rolled-up digest can never disagree."""
    cwd = Path(cwd)
    files = payload_files(argv, cwd, capped=capped)
    if files is None:
        return None
    total = 0
    out: list[tuple[Path, str]] = []
    for path in files:
        _regular(path)
        try:
            if capped and total + path.stat().st_size > PAYLOAD_BYTES_CAP * _cap_factor(argv):
                return None
            data = path.read_bytes()
            if path.is_symlink():
                data = ("link:" + os.readlink(path) + "\0").encode() + data
        except OSError as exc:
            raise ws.WorkspaceError(f"payload file {path} cannot be read: {exc.strerror or exc}") from None
        total += len(data)
        out.append((path, hashlib.sha256(data).hexdigest()))
    return out


def _payload_name(path: Path, cwd: Path) -> str:
    try:
        return path.relative_to(cwd).as_posix()
    except ValueError:
        return path.as_posix()


def payload_digest(argv: list[str], cwd: Path, capped: bool = True) -> tuple[str | None, int]:
    """(sha256 over each payload file's path relative to cwd and content hash, file
    count), or (None, 0) over the caps. A link is hashed as its target text and the
    content read through it."""
    cwd = Path(cwd)
    entries = _payload_entries(argv, cwd, capped=capped)
    if entries is None:
        return None, 0
    return _digest_files((_payload_name(path, cwd), sha) for path, sha in entries), len(entries)


def _digest_files(files) -> str:
    lines = [f"{name}\0{sha}\n" for name, sha in files]
    try:
        payload = "".join(sorted(lines)).encode("utf-8")
    except UnicodeEncodeError:
        raise ws.WorkspaceError("A payload filename is not valid UTF-8. Rename it before requesting approval.") from None
    return "sha256:" + hashlib.sha256(payload).hexdigest()


def _dirs(workspace, client, create: bool = True) -> dict[str, Path]:
    folder, _, _ = ws.load_client(workspace, client)
    base = ws._inside(folder, folder / "approvals")
    out = {"client": folder, "base": base}
    created = []
    base_existed = not create or base.exists()
    for name in ("requests", "granted", "consumed"):
        out[name] = ws._inside(folder, base / name)
        if create:
            existed = out[name].exists()
            ws.private_folder(out[name])
            if not existed and name != "granted":
                created.append(out[name])
    out["denied"] = ws._inside(folder, base / "denied")
    if created:
        # V2 I6: folders the delegated approver reads through a default access
        # list entry (never an existing folder: requirement 22).
        ws.share_with_approver(workspace, *([] if base_existed else [base]), *created)
    return out


# Task D19 (spec requirement 16): the paths the delegated approver account
# needs, so an operator can set its file ownership and modes separately from
# the agent's. Patterns are relative to the workspace root, matched with
# fnmatch; {client} is one client's slug and {cwd} is the request's working
# folder (relative to the workspace when it is inside one, which it need not
# be: a real sf project checkout is usually outside the workspace entirely).
# The full table, with the reason for each entry, is
# docs/delegated-approver.md, "Paths the approver account needs".
#
# Traced against the code as it stands after D1-D18, not copied from the plan:
# `_grant_delegated`, `deny_delegated`, `launch.create_binding` and the
# delegated lookup/denial readers they call (`find_by_idempotency_key`,
# `delegated_denials`, `_granted_for`) between them open, scandir, stat or
# lstat every path below and nothing else outside it (fix round 1: the trace
# was widened past `open`/`scandir`/`listdir`/`mkdir` to also cover
# `stat`/`lstat`/`access`, none of which raise a `sys.audit` event in this
# Python; see `tests/test_delegated_reads.py`). `workspace.json` and
# `clients/{client}/consent.json` are read for content; R46
# (`_controls_problem`/`_folder_problem`/`_control_problem`) additionally
# lstats every one of the bare folders below on every delegated grant, deny,
# `create_binding` and lookup call, to confirm none of them belongs to or is
# writable by the approver account, and `ws._inside` (used throughout
# `workspace.py`/`changes.py` to keep a path inside its root) lstats the same
# folders again through `Path.is_symlink()` while resolving `clients/{client}`,
# `clients/{client}/changes` and each `approvals/*` subfolder: `clients`,
# `clients/{client}`, `clients/{client}/changes`, `clients/{client}/approvals`,
# `clients/{client}/approvals/requests`, `clients/{client}/approvals/consumed`
# and `{cwd}` are bare read patterns for exactly this reason, not merely
# incidental traversal permission (`clients/{client}/changes/*` covers
# `changes/<id>/change.json`, read for a request's own change and to check for
# an owner denial; `clients/{client}/changes/**` covers that change's
# `events/*.json`, read the same way, and reaches deeper than the request
# needs but costs the approver nothing extra to have; `approvals/granted` and
# `approvals/denied` are bare read patterns too, both lstat'd the same way and
# also scandir'd, listed separately below alongside their own `*` write
# patterns). `consent-evidence/*` (the plan's draft list) is not read by any
# of these calls; consent.json alone decides whether a grant, deny or launch
# binding may proceed, so it is left out here to keep the approver's grant to
# exactly the files and folders it touches. The delegated grant never writes a
# change-record event or activity.jsonl entry (the agent does, when it
# consumes the approval or claims a binding), so `changes/` and
# activity.jsonl are not writes here; a request is read by its exact file
# name only (never listed), and `consumed/` (the agent's claim markers) is
# never opened for content by the approver, so both stay off the write tuple
# even though their bare folders are lstat'd (read) above.
DELEGATED_READS = ("workspace.json", ".torque/maintenance", "clients", "initiatives", "clients/{client}",
                   "clients/{client}/client.json",
                   "clients/{client}/consent.json", "clients/{client}/changes", "clients/{client}/changes/*",
                   "clients/{client}/changes/**", "clients/{client}/approvals",
                   "clients/{client}/approvals/requests", "clients/{client}/approvals/requests/*.json",
                   "clients/{client}/approvals/granted", "clients/{client}/approvals/granted/*",
                   "clients/{client}/approvals/consumed", "clients/{client}/approvals/denied",
                   "clients/{client}/approvals/denied/*", "{cwd_parent}", "{cwd_parent}/sfdx-project.json",
                   "{cwd_parent}/.forceignore", "{cwd}", "{cwd}/**")
DELEGATED_WRITES = ("clients/{client}/approvals/granted/*", "clients/{client}/approvals/denied/*")
# V2-5: `{cwd_parent}` is each folder on the way to the working folder (for
# clients/acme/cases/ax-01: clients, clients/acme, clients/acme/cases). The
# payload-root check (V2 I3, `_outside`) resolves links in `{cwd}` with
# os.path.realpath, which lstats every one of them; that resolution is what
# stops a payload path from escaping the working folder through a link, so it
# stays. It is an lstat only (no folder is listed or opened), and the approver
# already needs search access on each of these folders to reach `{cwd}` at all.
# In each of those folders, and in the folders above the workspace, these two names are
# looked up (an lstat): the CLI uses the nearest of each. One that is there refuses the
# request, because it is outside `{cwd}`; it is never opened.
LOOKED_UP_ABOVE = ("sfdx-project.json", ".forceignore")


def delegated_path_patterns(client: str, cwd: str) -> tuple[list[str], list[str]]:
    """DELEGATED_READS and DELEGATED_WRITES for one client folder name and one
    working folder (relative to the workspace, or absolute), as fnmatch patterns:
    `{client}` and `{cwd}` filled in, and each `{cwd_parent}` expanded into one exact
    path per folder on the way to `cwd` (never the workspace or file-system root)."""
    client, cwd = glob.escape(client), glob.escape(cwd)
    parents = [p.as_posix() for p in reversed(PurePosixPath(cwd).parents) if str(p) not in (".", "/")]
    reads = []
    for pattern in DELEGATED_READS:
        if pattern.startswith("{cwd_parent}"):
            reads += [parent + pattern.removeprefix("{cwd_parent}") for parent in parents]
        else:
            reads.append(pattern.format(client=client, cwd=cwd))
    return reads, [p.format(client=client, cwd=cwd) for p in DELEGATED_WRITES]


def _resolver(resolve):
    if resolve is not None:
        return resolve
    # The same patience as when the consent was recorded: a command that waits a little is better than one
    # that reports a working alias as unresolved because the Salesforce CLI started slowly.
    from functools import partial
    from jsc_revert.org_detect import resolve_org
    return partial(resolve_org, timeout_seconds=consent._RESOLVE_SECONDS)


def _usable_consent(workspace, client) -> dict:
    item = consent.load_consent(workspace, client)
    problems = consent.consent_problems(item, client=ws.slug_for(client))
    if problems:
        raise ws.WorkspaceError("consent is not usable: " + "; ".join(problems))
    return item


def _org_identity(consent_item: dict, alias: str, resolve, requested_id=None) -> tuple[str, str]:
    entry = consent.approved_org(consent_item, alias)
    if entry is None:
        raise ws.WorkspaceError(f"org {alias!r} is not in this client's consent")
    info = _resolver(resolve)(alias)
    if info is None:
        raise ws.WorkspaceError(f"could not resolve {alias!r} live (not authenticated, or no answer in time); "
                                "nothing was recorded")
    if info.org_id_18 != entry["org_id_18"]:
        raise ws.WorkspaceError(f"the org ID for {alias!r} is now {info.org_id_18}; the consent records "
                                f"{entry['org_id_18']}. The alias points at another org.")
    if requested_id is not None and info.org_id_18 != requested_id:
        raise ws.WorkspaceError("the org ID for this alias has changed since the request. Ask for a new request.")
    kind = info.detected_org_type if info.detected_org_type in NONPRODUCTION else "production"
    return info.org_id_18, kind


def _command_head_ok(argv: list[str]) -> bool:
    from . import gate as g
    head = g._basename(argv[0]) if argv else ""
    if g._is_sf_token(argv[0]) or head in ("torque", "jsc"):
        return True
    if g.PY_LAUNCHER_RE.match(head):
        module, _ = g._python_module(argv[1:])
        return module in g.TORQUE_MAIN_MODULES or bool(module and module.startswith("jsc_revert"))
    return False


def _torque_route(argv: list[str]) -> bool:
    words = command_words(shlex.join(argv))
    return bool(words and words[1] and words[1][0] in TORQUE_WRITE_WORDS)


def _confine(argv: list[str], cwd: Path, confined=True, owner=None) -> None:
    problems = payload_root_problems(argv, cwd, confined=confined, owner=owner)
    if problems:
        message = ("a delegated approver reads payload files only under the request's working folder"
                   if confined else "the files this call uses cannot be bound")
        raise ws.WorkspaceError(message + ": " + "; ".join(problems[:5]))


def _derive_command(argv: list[str], org_alias: str, cwd: Path, extra_namespaces=(), confined=False, owner=None) -> dict:
    """Everything the approval binds for a command, derived from argv alone. With
    `confined` (the delegated view and grant), a payload path outside the working
    folder refuses before any payload file is read."""
    if not isinstance(argv, list) or not argv or not all(isinstance(a, str) and a for a in argv):
        raise ws.WorkspaceError("give the exact write command after --")
    if not _command_head_ok(argv):
        raise ws.WorkspaceError("the command must start with sf, sfdx, torque or jsc (no variables or wrappers)")
    command = shlex.join(argv)
    routes = classify_bash(command)
    writes = [r for r in routes if r.kind == "org_write"]
    if not is_simple(command) or len(routes) != 1 or len(writes) != 1:
        kinds = ", ".join(sorted({r.kind for r in routes}))
        raise ws.WorkspaceError(f"a request covers exactly one write command with no chaining or redirection "
                                f"(this is: {kinds})")
    if writes[0].org != org_alias:
        raise ws.WorkspaceError(f"the command targets {writes[0].org!r}, not {org_alias!r}")
    if any(word.partition("=")[0] == "--flags-dir" for word in argv):
        raise ws.WorkspaceError("write the options in the command itself: with --flags-dir, files in that folder "
                                "decide what the command does")
    if _spelling_problem(argv):
        raise ws.WorkspaceError(_spelling_problem(argv))
    if confined or owner is not None:
        _confine(argv, cwd, confined, owner)
    problems = payload_problems(argv, cwd)
    if problems:
        raise ws.WorkspaceError("the files this command uses cannot be bound: " + "; ".join(problems[:5]))
    digest, count = payload_digest(argv, cwd)
    check = "gate"
    if digest is None:
        if not _torque_route(argv):
            factor = _cap_factor(argv)
            raise ws.WorkspaceError(f"the files this command deploys exceed {PAYLOAD_FILE_CAP * factor} files or "
                                    f"{PAYLOAD_BYTES_CAP * factor // (1024 * 1024)} MB, more than the gate checks "
                                    "in time; " + ("Torque has no route of its own for it, so the consultant runs it "
                                                   "in their own terminal" if {"agent", "package"} & _words(argv) else
                                                   "run it through the torque deploy (or data/org) route, whose "
                                                   "wrapper checks the files itself"))
        digest, count = payload_digest(argv, cwd, capped=False)
        check = "wrapper"
    key = call_key_for_command(command)
    return {"command": command, "call_key": key, "command_sha256": key, "payload_digest": digest,
            "payload_files": count, "payload_argv": list(argv), "payload_check": check, "cwd": str(cwd),
            "namespaces": find_namespaces(argv, cwd, tuple(extra_namespaces)),
            "components": before_state.write_components(argv, cwd)}


def _mcp_paths(value, depth: int = 0) -> list[str]:
    out = []
    if isinstance(value, dict) and depth < 4:
        for key, item in value.items():
            if isinstance(key, str) and MCP_PATH_KEY.search(key):
                out += [v for v in (item if isinstance(item, list) else [item]) if isinstance(v, str) and v]
            out += _mcp_paths(item, depth + 1)
    elif isinstance(value, list) and depth < 4:
        for item in value:
            out += _mcp_paths(item, depth + 1)
    return out


def _derive_mcp(tool_name: str, tool_input: dict, org_alias: str, cwd: Path, confined=False, owner=None) -> dict:
    from .connected_routes import classify
    if not isinstance(tool_name, str) or not tool_name.startswith("mcp__") or not isinstance(tool_input, dict):
        raise ws.WorkspaceError("an MCP request needs the tool name (mcp__server__tool) and its JSON input")
    routes = classify(tool_name, tool_input)
    writes = [r for r in routes if r.kind == "org_write"]
    if len(routes) != 1 or len(writes) != 1 or writes[0].org != org_alias:
        raise ws.WorkspaceError("an MCP request covers one Salesforce write tool call naming this org")
    paths = list(dict.fromkeys(_mcp_paths(tool_input)))
    payload_argv = ["mcp", "--source-dir", *paths] if paths else None
    digest, count = None, 0
    if payload_argv:
        if confined or owner is not None:
            _confine(payload_argv, cwd, confined, owner)
        problems = payload_problems(payload_argv, cwd)
        if problems:
            raise ws.WorkspaceError("the files this call sends cannot be bound: " + "; ".join(problems[:5]))
        digest, count = payload_digest(payload_argv, cwd)
        if digest is None:
            raise ws.WorkspaceError("the files this call sends are too large for the gate to check")
    text = json.dumps(tool_input, sort_keys=True, ensure_ascii=False)
    key = call_key_for_mcp(tool_name, tool_input)
    return {"command": f"{tool_name} {text}", "call_key": key, "command_sha256": key,
            "payload_digest": digest, "payload_files": count, "payload_argv": payload_argv,
            "payload_check": "gate", "cwd": str(cwd),
            "namespaces": find_namespaces([text], Path(".")), "components": [],
            "mcp": {"tool_name": tool_name, "tool_input": tool_input}}


def _derive(req: dict, extra_namespaces=(), confined=False, owner=None) -> dict:
    """The request's call derived again. `confined` (V2 I3): the delegated view and
    grant read payload files only under the request's working folder."""
    if req.get("kind") in ("command", "mcp"):
        cwd = Path(str(req.get("cwd") or ""))
        if not cwd.is_absolute() or not cwd.is_dir():
            raise ws.WorkspaceError("the request's working folder is missing")
        resolved = Path(os.path.realpath(cwd))
        if owner is not None and ws.foreign_engagement(owner, resolved):
            raise ws.BoundaryError("the request's working folder belongs to another client or initiative")
        if req["kind"] == "command":
            return _derive_command(req.get("argv") or req.get("payload_argv"), req.get("org_alias"), cwd,
                                   extra_namespaces, confined=confined, owner=owner)
        mcp = req.get("mcp") or {}
        return _derive_mcp(mcp.get("tool_name"), mcp.get("tool_input"), req.get("org_alias"), cwd,
                           confined=confined, owner=owner)
    if req.get("kind") == "browser":
        purpose = str(req.get("purpose") or "").strip()
        minutes = req.get("browser_minutes")
        if len(purpose) < MIN_PURPOSE_CHARS or type(minutes) is not int or not 1 <= minutes <= 30:
            raise ws.WorkspaceError("a browser approval needs a purpose and 1 to 30 minutes")
        return {"command": f"browser: {purpose}", "call_key": None, "command_sha256": None, "payload_digest": None,
                "payload_files": 0, "payload_argv": None, "payload_check": None, "cwd": None, "namespaces": [],
                "components": []}
    raise ws.WorkspaceError("unknown request kind")


def recovery_snapshot_id(command: str) -> str | None:
    """The snapshot a recovery command restores, read with the recovery's own argument
    parser after Torque's --workspace/--client are taken out (so options may come
    anywhere). None for a command that is not a recovery. Raises for a recovery
    command the parser does not accept, so it can never pass unbound."""
    words = command_words(command)
    if not words:
        return None
    head, rest = words
    if head == "torque":
        from .cli import _context_options
        try:
            rest, _, _ = _context_options(list(rest))
        except ws.WorkspaceError as exc:
            raise ws.WorkspaceError(f"this recovery command cannot be read: {exc}") from exc
        if rest[:1] == ["recover"]:
            tail = rest[1:]
            if tail[:1] == ["run"]:
                tail = ["exec", *tail[1:]]
            jsc_args = ["revert", *tail]
        elif rest[:1] == ["revert"]:
            jsc_args = rest[1:]
        else:
            return None
    else:
        jsc_args = list(rest)
    if jsc_args[:1] != ["revert"]:
        return None
    from jsc_revert.cli import build_parser
    import contextlib
    import io as _io
    try:
        with contextlib.redirect_stderr(_io.StringIO()), contextlib.redirect_stdout(_io.StringIO()):
            args = build_parser().parse_args(jsc_args)
    except SystemExit:
        raise ws.WorkspaceError("this recovery command cannot be read by the recovery's own parser") from None
    if getattr(args, "revert_action", None) != "exec":
        return None
    return args.snapshot_id


def _recovery_snapshot(workspace, client, snapshot_id: str, org_alias: str, org_id: str) -> tuple[Path, list[str]]:
    """(the snapshot folder, the command the recovery will run), read the way the
    recovery executor reads them, for the client's own snapshot store."""
    folder, _, _ = ws.load_client(workspace, client)
    previous = os.environ.get("TORQUE_WORKSPACE")
    os.environ["TORQUE_WORKSPACE"] = str(folder)
    try:
        from jsc_revert import bundle, manifest as mf, revert_planner
        try:
            # The loader considers every matching short ID, including under former aliases.
            for org in bundle.org_dirs(org_id[:15]):
                for candidate in ws._inside(folder, org).glob(f"*-{snapshot_id[:8]}"):
                    manifest = ws._inside(folder, candidate / "manifest.json")
                    if os.path.lexists(manifest):
                        _regular(manifest)
            snap_dir, snap = mf.load_by_id(org_id[:15], org_alias, snapshot_id)
            ws._inside(folder, snap_dir)
        except ws.WorkspaceError:
            raise
        except (ValueError, OSError, RecursionError) as exc:
            raise ws.WorkspaceError(f"cannot read recovery snapshot {snapshot_id} for {org_alias}") from exc
        if str(snap.get("org", {}).get("org_id_18", ""))[:15] != org_id[:15]:
            raise ws.WorkspaceError("the recovery snapshot belongs to another org")
        try:
            plan = recovery_operation(revert_planner.build_revert_command(
                {**snap, "org": {**snap["org"], "alias": org_alias}}, snap_dir))
            if any(not isinstance(word, str) or not word for word in plan):
                raise ValueError("incomplete recovery command")
        except (KeyError, TypeError, ValueError, IndexError, AttributeError, OSError) as exc:
            raise ws.WorkspaceError(f"cannot build a recovery plan from snapshot {snapshot_id}") from exc
    finally:
        if previous is None:
            os.environ.pop("TORQUE_WORKSPACE", None)
        else:
            os.environ["TORQUE_WORKSPACE"] = previous
    return Path(snap_dir), list(plan or [])


def _recovery_left(derived: dict) -> str:
    """What an undo leaves in the org (new components, and those it does not cover or cannot tell were sent), from the snapshot
    this approval is bound to."""
    if not derived.get("recovery_plan"):
        return ""
    from jsc_revert import manifest as mf, revert_capabilities
    from jsc_revert.metadata_scope import MetadataScopeError, deployment_scope
    try:
        snap = mf.load(Path(derived["recovery_snapshot_dir"]))
        if not revert_capabilities.has_metadata_guidance(snap):
            return ""
        scope = deployment_scope(snap["payload"])
        return revert_capabilities.metadata_left(scope.records, scope.uncertain, scope.uncovered)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError, MetadataScopeError):
        return "Torque could not read what stays as it is in Salesforce. Check the snapshot first."


def _bind_recovery(derived: dict, workspace, client, org_alias: str, org_id: str) -> dict:
    """For a recovery command, bind every file of its snapshot (manifest and captured
    before-state) and show the command the recovery will run. A change to the
    snapshot after the grant then refuses the approval."""
    snapshot_id = recovery_snapshot_id(derived["command"]) if derived.get("payload_argv") else None
    if snapshot_id is None:
        return {**derived, "recovery_snapshot": None, "recovery_snapshot_dir": None, "recovery_plan": None}
    snap_dir, plan = _recovery_snapshot(workspace, client, snapshot_id, org_alias, org_id)
    payload_argv = [*derived["payload_argv"], "--recovery-snapshot", str(snap_dir)]
    cwd = Path(str(derived["cwd"]))
    problems = payload_problems(["recover", "--source-dir", str(snap_dir)], cwd)
    if problems:
        raise ws.WorkspaceError("the recovery snapshot cannot be bound: " + "; ".join(problems[:5]))
    digest, count = payload_digest(payload_argv, cwd, capped=False)
    return {**derived, "payload_argv": payload_argv, "payload_digest": digest, "payload_files": count,
            "payload_check": "gate" if payload_digest(payload_argv, cwd)[0] else "wrapper",
            "recovery_snapshot": snapshot_id, "recovery_snapshot_dir": os.path.realpath(str(snap_dir)),
            "recovery_plan": plan}


def recovery_operation(command) -> list[str]:
    """A recovery command without the way this interpreter starts the wrapper (`jsc` or
    `python -m jsc_revert.cli`), so a grant and a run from different installs agree."""
    if not command:
        return []
    from jsc_revert import revert_planner
    prefix = revert_planner._jsc_command()
    command = list(command)
    if command[:len(prefix)] == prefix:
        return command[len(prefix):]
    for i, word in enumerate(command[:3]):
        if word == "jsc_revert.cli" or word.endswith(("/jsc", "\\jsc", "jsc.exe")) or word == "jsc":
            return command[i + 1:]
    return command


def recovery_problem(approved: dict, snapshot_dir, plan: list[str]) -> str:
    """Why a recovery run may not use this approval: it must restore the approved
    snapshot, from the approved folder, with exactly the approved operation."""
    if not approved.get("recovery_snapshot") or not approved.get("recovery_snapshot_dir"):
        return "this approval does not name a recovery snapshot"
    if os.path.realpath(str(snapshot_dir)) != approved["recovery_snapshot_dir"]:
        return (f"the recovery would load snapshot files from {snapshot_dir}, not the approved "
                f"{approved['recovery_snapshot_dir']}")
    if recovery_operation(plan) != list(approved.get("recovery_plan") or []):
        return "the recovery operation differs from the approved one"
    return ""


def _extra_namespaces(workspace, config: dict | None = None) -> tuple[str, ...]:
    """Namespaces workspace.json adds to the managed-package list. The delegated
    grant passes the config its caller proof already read (one protected read)."""
    if config is None:
        config = ws.load_workspace(workspace)[1]
    extra = config.get("managed_namespaces")
    return tuple(n for n in extra if isinstance(n, str)) if isinstance(extra, list) else ()


def create_request(workspace, client, change_id, org_alias, *, argv=None, mcp=None, browser_minutes=None,
                   purpose=None, before_state_event=None, manual_recovery=None, validated_job=None,
                   cwd=None, resolve=None, capture=None, capture_data=None) -> dict:
    """Record a request (the agent may run this). Nothing is approved until the
    consultant grants it."""
    ws.require_writable(workspace)
    item = _usable_consent(workspace, client)
    if capture_data and capture_data not in consent.data_allowed(item, org_alias):
        label = "record data" if capture_data == "records" else "metadata"
        raise ws.WorkspaceError(f"this client's consent does not cover {label}; use --manual-recovery")
    changes.load_change(workspace, client, change_id)
    cwd = Path(os.path.realpath(str(cwd or os.getcwd())))
    if sum(x is not None and x != [] for x in (argv, mcp, browser_minutes)) != 1:
        raise ws.WorkspaceError("give exactly one of: a command after --, an MCP call, or --browser")
    if browser_minutes is not None:
        kind = "browser"
        req = {"kind": kind, "purpose": (purpose or "").strip(), "browser_minutes": browser_minutes,
               "org_alias": org_alias}
    elif mcp is not None:
        kind = "mcp"
        req = {"kind": kind, "mcp": {"tool_name": mcp[0], "tool_input": mcp[1]}, "org_alias": org_alias,
               "cwd": str(cwd)}
    else:
        kind = "command"
        req = {"kind": kind, "argv": list(argv), "payload_argv": list(argv), "cwd": str(cwd), "org_alias": org_alias}
    derived = _derive(req, _extra_namespaces(workspace), owner=ws.load_client(workspace, client)[0])
    if manual_recovery is not None and len(manual_recovery.strip()) < MIN_RECOVERY_CHARS:
        raise ws.WorkspaceError(f"a manual recovery path needs at least {MIN_RECOVERY_CHARS} characters")
    if validated_job is not None and (not isinstance(validated_job, str) or not validated_job.isalnum()):
        raise ws.WorkspaceError("the validated job must be a Salesforce ID")
    org_id, org_kind = _org_identity(item, org_alias, resolve)
    derived = _bind_recovery(derived, workspace, client, org_alias, org_id)
    # Only start a capture once the command, files, change, consent and org are known.
    if capture is not None:
        before_state_event = capture(org_id)
    if before_state_event is not None:
        before_state.load_before_state(workspace, client, change_id, before_state_event)
    ident = "req-" + secrets.token_hex(6)
    record = {"schema": REQUEST_SCHEMA, "id": ident, "client": ws.slug_for(client), "change": change_id,
              **req, **derived, "org_id_18": org_id, "org_kind": org_kind,
              "before_state_event": before_state_event,
              "manual_recovery": manual_recovery.strip() if manual_recovery else None,
              "validated_job": validated_job, "created_at": _iso(time.time())}
    dirs = _dirs(workspace, client)
    ws._write_json(dirs["requests"] / f"{ident}.json", record, private=True)
    step = "sharing the request"
    try:
        ws.share_with_approver(workspace, dirs["requests"] / f"{ident}.json")
        step = "recording the request in the change"
        changes.append_approval_event(workspace, client, change_id, "approval_request",
                                      {"request_id": ident, "command": derived["command"], "request_kind": kind,
                                       "command_sha256": derived["command_sha256"],
                                       "payload_digest": derived["payload_digest"],
                                       "org_alias": org_alias, "org_id_18": org_id, "org_kind": org_kind,
                                       "validated_job": validated_job, "before_state_event": before_state_event,
                                       "manual_recovery": record["manual_recovery"]})
        if record["manual_recovery"]:
            step = "recording the manual recovery note"
            changes.add_note(workspace, client, change_id,
                             f"Manual recovery path for {ident} ({org_alias}): {record['manual_recovery']}",
                             kind="decision")
    except (OSError, ws.WorkspaceError) as exc:
        raise ws.WorkspaceError(f"Request {ident} was saved, but {step} failed. "
                                f"Check change {change_id} before retrying. {exc}") from exc
    return record


def _valid_id(value: str, prefix: str) -> bool:
    return (isinstance(value, str) and value.startswith(prefix) and len(value) == len(prefix) + 12
            and set(value[len(prefix):]) <= _ID_CHARS)


def load_request(workspace, client, request_id) -> dict:
    return load_request_hashed(workspace, client, request_id)[0]


def load_request_hashed(workspace, client, request_id) -> tuple[dict, str]:
    """The request and the SHA-256 of the exact bytes it was read from. Every field
    a view or a grant relies on is validated here, so a tampered or malformed
    request surfaces as a WorkspaceError once, rather than a raw KeyError or
    ValueError later."""
    if not _valid_id(request_id, "req-"):
        raise ws.WorkspaceError("a request ID looks like req-0123456789ab")
    path = _dirs(workspace, client, create=False)["requests"] / f"{request_id}.json"
    try:
        if not stat.S_ISREG(path.lstat().st_mode):
            raise ValueError("expected a regular request file")
        raw = path.read_bytes()
        req = json.loads(raw, object_pairs_hook=ws._unique_json_object)
    except (OSError, ValueError, RecursionError) as exc:
        raise ws.WorkspaceError(f"no readable request {request_id} for this client") from exc
    if not isinstance(req, dict) or req.get("schema") != REQUEST_SCHEMA or req.get("id") != request_id \
            or req.get("client") != ws.slug_for(client):
        raise ws.WorkspaceError(f"invalid request file: {path}")
    job = req.get("validated_job")
    if (req.get("kind") not in KINDS or not isinstance(req.get("org_alias"), str) or not req["org_alias"].strip()
            or not _valid_id(req.get("change"), "chg-") or ws.foreign_owner(req, "client", ws.slug_for(client))
            or not isinstance(req.get("org_id_18"), str) or not req["org_id_18"]
            or (job is not None and (not isinstance(job, str) or not job.isalnum()))
            or any(req.get(k) is not None and not isinstance(req[k], str)
                   for k in ("before_state_event", "manual_recovery", "purpose"))
            or (req["kind"] == "mcp" and not isinstance(req.get("mcp"), dict))):
        raise ws.WorkspaceError(f"invalid request file: {path}")
    try:
        _iso(_epoch(req.get("created_at")) + REQUEST_TTL)
    except (TypeError, ValueError, OverflowError, OSError) as exc:
        raise ws.WorkspaceError(f"invalid request file: {path}") from exc
    return req, "sha256:" + hashlib.sha256(raw).hexdigest()


def request_sha256_of(workspace, client, request_id) -> str:
    return load_request_hashed(workspace, client, request_id)[1]


def operation_for(kind: str, argv: list[str] | None, mcp: dict | None) -> str:
    """The view's normalized operation name for a request: one of `deploy`,
    `data create/update/upsert/import`, `delete`, `apex run`, `recover`, `revert`,
    `org open`, `browser window`, `mcp:<tool>` or `other:<words>`."""
    if kind == "browser":
        return "browser window"
    if kind == "mcp":
        return "mcp:" + str((mcp or {}).get("tool_name"))
    words = [w for w in (argv or [])[1:] if not w.startswith("-")]
    found = command_words(shlex.join(argv)) if argv else None
    if found:
        from .cli import _context_options
        rest, _, _ = _context_options(found[1])
        if rest and rest[0] in _TORQUE_OPERATIONS:
            return _TORQUE_OPERATIONS[rest[0]]
        if rest[:2] == ["data", "bulk"]:
            rest = ["data", *rest[2:]]
        if rest[:1] == ["data"] and len(rest) > 1:
            return "delete" if rest[1] == "delete" else f"data {rest[1]}"
        return "other:" + " ".join(rest[:3])
    if words and words[0].startswith("force:"):
        return _SFDX_OPERATIONS.get(words[0], "other:" + words[0])
    for size in (3, 2):
        if tuple(words[:size]) in _SF_OPERATIONS:
            return _SF_OPERATIONS[tuple(words[:size])]
    return "other:" + " ".join(words[:3])


def view_components(argv: list[str] | None, cwd) -> list[str]:
    """What a command changes, normalized (sorted, unique) for the view only: deploy
    components, Record:Object:Id, Record:Object:external:Field for an upsert (both
    flag spellings), or (when the write names no component Torque can list)
    Record:Object:where:CLAUSE. R44: an upsert is normalized here, never inside
    before_state.write_components, which grant()'s production before-state check
    (via _derive_command) still reads at its unchanged a15 behavior; folding this
    into that function let a long-flag upsert grant in production with no
    before-state, via --new-component, which a15 always refused outright."""
    if not argv:
        return []
    words = [w for w in argv[1:] if not w.startswith("-")][:3]
    legacy = argv_flags.is_legacy(argv)
    # V2 I5: a bulk upsert (`sf data upsert bulk`, legacy `force:data:bulk:upsert`)
    # names its object and external ID field the same way a record upsert does.
    if tuple(words[:2]) == ("data", "upsert") and words[2:3] in (["record"], ["bulk"]) \
            or (legacy and words[:1] == ["force:data:bulk:upsert"]):
        sobject = argv_flags.values(argv, ("-s", "--sobject", "--sobjecttype"), legacy=legacy)
        field = argv_flags.values(argv, ("-i", "--external-id", "--externalid"), legacy=legacy)
        found = [f"Record:{sobject[0]}:external:{field[0]}"] if sobject and field else []
    else:
        found = before_state.write_components(list(argv), Path(cwd))
    if not found:
        sobject = argv_flags.values(argv, ("-s", "--sobject"))
        where = argv_flags.values(argv, ("-w", "--where"))
        if sobject and where:
            found = [f"Record:{sobject[0]}:where:{' '.join(where[0].split())}"]
    return sorted(set(found))


# V2 I5: MCP input keys (compared case-insensitively) that carry a write's object,
# record ID and external ID field.
MCP_OBJECT_KEYS = ("sobject", "sobjecttype", "sobjectname", "objectname", "objectapiname", "object")
MCP_RECORD_KEYS = ("recordid", "id")
MCP_EXTERNAL_KEYS = ("externalidfield", "externalidfieldname", "externalid")


def _mcp_value(tool_input: dict, keys) -> str | None:
    found = {k.casefold(): v for k, v in tool_input.items() if isinstance(k, str)}
    return next((found[k].strip() for k in keys if isinstance(found.get(k), str) and found[k].strip()), None)


def mcp_view_components(mcp: dict | None, cwd) -> list[str]:
    """V2 I5: what an MCP write request changes, normalized for the view only (the
    grant's own derived components stay as they were, for the same reason R44
    keeps upserts out of before_state.write_components): Record:Object:Id,
    Record:Object:external:Field or Record:Object when the input names an
    object, else the deploy components of the local files it sends. [] when the
    input names neither."""
    mcp = mcp if isinstance(mcp, dict) else {}
    tool_input = mcp.get("tool_input") if isinstance(mcp.get("tool_input"), dict) else {}
    sobject = _mcp_value(tool_input, MCP_OBJECT_KEYS)
    if sobject:
        record = _mcp_value(tool_input, MCP_RECORD_KEYS)
        field = _mcp_value(tool_input, MCP_EXTERNAL_KEYS)
        return [f"Record:{sobject}:{record}" if record else
                f"Record:{sobject}:external:{field}" if field else f"Record:{sobject}"]
    paths = list(dict.fromkeys(_mcp_keyed_paths(tool_input)))
    if not paths or cwd is None:
        return []
    # V2-3 I5: a path the input names as a manifest (its key says so, or the file
    # is package.xml) is read as a manifest, so the view lists its members.
    argv = ["sf", "project", "deploy", "start",
            *[a for key, p in paths
              for a in (("--manifest" if "manifest" in key.casefold() or Path(p).name == "package.xml"
                         else "--source-dir"), p)]]
    return sorted(set(before_state.deploy_components(argv, Path(cwd))))


def _mcp_keyed_paths(value, depth: int = 0) -> list[tuple[str, str]]:
    """`_mcp_paths` with the input key each path came from (view only)."""
    out = []
    if isinstance(value, dict) and depth < 4:
        for key, item in value.items():
            if isinstance(key, str) and MCP_PATH_KEY.search(key):
                out += [(key, v) for v in (item if isinstance(item, list) else [item]) if isinstance(v, str) and v]
            out += _mcp_keyed_paths(item, depth + 1)
    elif isinstance(value, list) and depth < 4:
        for item in value:
            out += _mcp_keyed_paths(item, depth + 1)
    return out


def payload_listing(argv: list[str] | None, cwd) -> list[dict]:
    """Every payload file, path relative to cwd and its own sha256 (the same hash
    payload_digest folds into its rolled-up digest), sorted by path."""
    if not argv:
        return []
    cwd = Path(cwd)
    entries = _payload_entries(list(argv), cwd, capped=False) or []
    return sorted(({"path": _payload_name(path, cwd), "sha256": sha} for path, sha in entries),
                  key=lambda f: f["path"])


def _screen_lines(req: dict, derived: dict, org_id: str, org_kind: str, kind_line: str,
                  *, middle: tuple[str, ...] = ()) -> list[str]:
    """The lines every approval screen shares: client, org, kind, call, working
    folder and components, then (with room in `middle` for the grant screen's own
    New/Check-only/Before rows) namespaces and payload. Raw (unescaped): grant()
    escapes each line itself at write time; screen_lines() escapes the whole list
    once for the view."""
    return [f"Client:      {req['client']}    Change: {req.get('change')}",
            f"Org:         {req['org_alias']}  {org_id}  {org_kind.upper()}",
            kind_line,
            f"Call:        {derived['command']}",
            f"Working in:  {derived['cwd'] or 'n/a'}",
            f"Components:  {', '.join(derived['components']) or 'not listed'}",
            *middle,
            f"Namespaces:  {', '.join(derived['namespaces']) or 'none'}",
            f"Payload:     {derived['payload_digest'] or 'n/a'} ({derived['payload_files']} files)"]


def _ttl(req: dict) -> int:
    """The approval window this request's kind (and, for a browser window, its
    requested minutes, capped) allows. Shared by request_view and grant so a
    request's advertised expiry and its actual grant window can never drift
    apart."""
    kind = req["kind"]
    minutes = req.get("browser_minutes") if kind == "browser" else None
    return min(TTL_SECONDS[kind], int(minutes) * 60) if minutes else TTL_SECONDS[kind]


def screen_lines(req: dict, derived: dict, org_id: str, org_kind: str, ttl: int) -> list[str]:
    """What a delegated approver reviews: the grant screen without the terminal
    prompt, every line escaped through printable() exactly once (control and
    bidirectional-override characters shown as escapes, never printed raw)."""
    kind_line = f"Kind:        {req['kind']}; valid {ttl // 60} minutes"
    lines = [*_screen_lines(req, derived, org_id, org_kind, kind_line),
             f"Purpose:     {req.get('purpose') or 'n/a'}"]
    return [printable(line) for line in lines]


def _view_is_delegated(workspace, getuid=None) -> bool:
    """V2-3: the view is on the delegated path when the account running it is the
    workspace's named approver delegate and (V2-4) that delegate's kind is "ai".
    Anyone else, including a named human approver, gets the a15 derivation,
    without payload-root confinement."""
    if not hasattr(os, "getuid") and getuid is None:
        return False
    from . import delegation
    approver = delegation.delegate_for(ws.load_workspace(workspace)[1], "approver")
    return approver is not None and approver["kind"] == "ai" and approver["uid"] == (getuid or os.getuid)()


def request_view(workspace, client, request_id, *, resolve=None, confined=None, getuid=None) -> dict:
    """The parsed, normalized request an automated approver matches and reviews.
    Everything is derived again from the request's command; the org is resolved
    live and must still match the consent. `confined` (V2 I3) limits payload
    reads to the request's working folder; by default it applies only when the
    named approver delegate runs the view (the delegated grant confines again
    itself), so a human request's view matches what the human grant accepts."""
    req, sha = load_request_hashed(workspace, client, request_id)
    item = _usable_consent(workspace, client)
    if confined is None:
        confined = _view_is_delegated(workspace, getuid)
    derived = _derive(req, _extra_namespaces(workspace), confined=confined, owner=ws.load_client(workspace, client)[0])
    org_id, org_kind = _org_identity(item, req["org_alias"], resolve, req["org_id_18"])
    if not confined:
        derived = _bind_recovery(derived, workspace, client, req["org_alias"], org_id)
    kind = req["kind"]
    minutes = req.get("browser_minutes") if kind == "browser" else None
    ttl = _ttl(req)
    argv = derived.get("payload_argv") if kind == "command" else None
    cwd = derived.get("cwd")
    components = (mcp_view_components(req.get("mcp"), cwd) if kind == "mcp"
                  else view_components(argv, cwd) if argv else [])
    files = payload_listing(derived.get("payload_argv"), cwd) if cwd else []
    if derived.get("payload_argv") and (
            len(files) != derived["payload_files"]
            or _digest_files((f["path"], f["sha256"]) for f in files) != derived["payload_digest"]):
        raise ws.WorkspaceError("the files changed during review; show this request again")
    return {"schema": VIEW_SCHEMA, "request_id": request_id, "request_sha256": sha, "client": req["client"],
            "change": req.get("change"), "kind": kind, "operation": operation_for(kind, argv, req.get("mcp")),
            "org_alias": req["org_alias"], "org_id_18": org_id, "org_kind": org_kind,
            "components": components, "cwd": cwd,
            "payload": {"digest": derived["payload_digest"], "count": len(files), "files": files},
            "purpose": req.get("purpose"), "browser_minutes": minutes,
            "before_state_event": req.get("before_state_event"), "manual_recovery": req.get("manual_recovery"),
            "validated_job": req.get("validated_job"), "created_at": req.get("created_at"),
            "expires_at": _iso(_epoch(req["created_at"]) + REQUEST_TTL) if req.get("created_at") else None,
            "screen": screen_lines(req, derived, org_id, org_kind, ttl)}


def _require_operator(presence, confirm=None, typed: bool = False) -> None:
    """A person at a real terminal outside the session; with `typed` (and no injected
    presence check), a typed code too."""
    injected = presence is not None
    if presence is None:
        from .presence import operator_present as presence
    check = presence()
    if not check.ok:
        raise ws.WorkspaceError(f"approvals are granted by the consultant at a real terminal: {check.reason}")
    if typed and (confirm is not None or not injected):
        if confirm is None:
            from .presence import confirm_code as confirm
        if not confirm():
            raise ws.WorkspaceError("the confirmation code did not match; nothing was changed")


def _denied(workspace, client, change_id, request_id) -> bool:
    events = changes.get_change(workspace, client, change_id)["events"]
    return any(e["kind"] == "approval_deny" and e.get("request_id") == request_id for e in events)


def _user() -> str:
    from jsc_revert.intent_marker import _current_user_name
    return _current_user_name()


def _audit_trail_rows(path) -> list[dict]:
    """Setup Audit Trail rows from `sf data query --json` output or a JSON list."""
    try:
        source = Path(path).expanduser()
        _regular(source)
        data = json.loads(source.read_text(encoding="utf-8-sig"), object_pairs_hook=ws._unique_json_object)
    except (OSError, ValueError, RuntimeError) as exc:
        raise ws.WorkspaceError(f"cannot read the audit trail file {path}") from exc
    invalid = ws.WorkspaceError(f"incomplete or invalid audit trail in {path}")
    if isinstance(data, dict):
        result = data.get("result", data)
        if (not _cli_ok(data) or not isinstance(result, dict)
                or result.get("done", result is data) is not True or not isinstance(result.get("records"), list)):
            raise invalid
        data = result["records"]
        total = result.get("totalSize", len(data))
        if type(total) is not int or total != len(data):
            raise invalid
    if not isinstance(data, list):
        raise invalid
    for row in data:
        if not isinstance(row, dict) or _sf_time(row.get("CreatedDate")) is None:
            raise invalid
        text = row.get("Display") or row.get("Action")
        if not isinstance(text, str) or not text.strip():
            raise invalid
    return data


def _cli_ok(data) -> bool:
    if not isinstance(data, dict):
        return False
    status = data.get("status", 0)
    return type(status) in (int, str) and status in (0, "0")


def _sf_time(text) -> float | None:
    if not isinstance(text, str):
        return None
    value = re.sub(r"([+-]\d{2})(\d{2})$", r"\1:\2", text.replace("Z", "+00:00"))
    try:
        return _epoch(value)
    except (ValueError, OverflowError, OSError):
        return None


def _audit_changes(rows: list[dict], components: list[str], since: str) -> list[str]:
    start = _epoch(since)
    names = {c.partition(":")[2].split(".")[-1].split(":")[-1] for c in components if ":" in c}
    names.discard("")
    found = []
    for row in rows:
        at = _sf_time(row.get("CreatedDate"))
        text = str(row.get("Display") or row.get("Action") or "")
        if at is not None and at > start and any(n.casefold() in text.casefold() for n in names):
            found.append(f"{row.get('CreatedDate')} {text}")
    return found


def live_deploy_report(job_id: str, org: str) -> dict | None:
    """The check-only job's status, read live with `sf project deploy report`."""
    import subprocess
    from jsc_common import tools
    try:
        done = tools.run(["sf", "project", "deploy", "report", "--job-id", job_id, "--target-org", org,
                          "--json"], capture_output=True, text=True, timeout=120)
        data = json.loads(done.stdout or "{}", object_pairs_hook=ws._unique_json_object)
    except (OSError, ValueError, RecursionError, subprocess.SubprocessError):
        return None
    result = data.get("result") if done.returncode == 0 and _cli_ok(data) else None
    return result if isinstance(result, dict) else None


def _validation_status(job: str, result: dict) -> str:
    """A live job summary can omit the component list. Its status must still agree with all reported evidence."""
    from .checks.deploy_result import _normalise
    if not isinstance(result, dict):
        return "unknown"
    for key in ("id", "jobId"):
        ident = result.get(key, job)
        if not isinstance(ident, str) or (ident != job and not (
                {len(ident), len(job)} == {15, 18} and ident[:15] == job[:15])):
            return "unknown"
    if result.get("checkOnly") is False:
        return "(NOT a check-only job)"
    if result.get("checkOnly") is not True or not result.get("id"):
        return "unknown"
    status = result.get("status")
    if status in ("Failed", "Canceled", "SucceededPartial", "Pending", "Queued", "InProgress", "Canceling"):
        return status
    if result.get("done") is True and result.get("success") is True:
        report = _normalise(result, "", [], "")
        if report.assessment() in ("reported_success", "missing_components") and not report.invalid_component_rows():
            return "Succeeded"
    return "unknown"


def _check_review(current_sha: str, derived: dict, request_sha256, payload_digest) -> None:
    """The grant covers exactly what was reviewed: the request file's bytes and the
    digest over the payload file set and contents. Either differing refuses. Either
    argument left None (the a15 owner call, before this task) skips its check."""
    if request_sha256 is not None and request_sha256 != current_sha:
        raise delegation.Refusal("request-changed", "the request file changed after it was reviewed; nothing "
                                                    "was granted")
    if payload_digest is not None and payload_digest != (derived["payload_digest"] or "none"):
        raise delegation.Refusal("payload-changed", "the files this call uses changed after they were reviewed; "
                                                    "nothing was granted")


def grant(workspace, client, request_id, *, new_components=(), presence=None, confirm=None, out=None,
          resolve=None, now=None, report=None, audit_trail=None, delegated=False, model_id=None,
          request_sha256=None, payload_digest=None, idempotency_key=None, env=None, ancestors=None,
          getuid=None, root_owner=None, control_stat=None) -> dict:
    """The consultant's grant, at a real terminal, after reading the call. With
    `delegated`, the workspace's delegated approver's grant instead (tier 2, no
    terminal; see _grant_delegated). `control_stat`, like `root_owner`, is an
    injectable override for a caller that cannot make the workspace's control
    files and folders genuinely belong to another account (fix round 1: a
    contract or test that needs this fakes ownership for this one call through
    the parameter, never by swapping the process-global `_control_stat`, which
    would also change what a concurrent caller in the same process sees)."""
    ws.require_writable(workspace)
    if delegated:
        if new_components:
            raise ws.WorkspaceError("--new-component belongs to the consultant's production grants; a delegated "
                                    "grant never covers production")
        return _grant_delegated(workspace, client, request_id, model_id=model_id, request_sha256=request_sha256,
                                payload_digest=payload_digest, idempotency_key=idempotency_key, out=out,
                                resolve=resolve, now=now, env=env, ancestors=ancestors, getuid=getuid,
                                root_owner=root_owner, control_stat=control_stat)
    if model_id is not None:
        raise ws.WorkspaceError("--model-id applies only to a delegated grant (--delegated)")
    if idempotency_key is not None:
        raise ws.WorkspaceError("--idempotency-key applies only to a delegated grant (--delegated)")
    _require_operator(presence)
    out = out or sys.stdout
    req, current = load_request_hashed(workspace, client, request_id)
    change_id = req.get("change")
    changes.load_change(workspace, client, change_id)
    if _denied(workspace, client, change_id, request_id) \
            or _delegated_denial(workspace, client, request_id, control_stat=control_stat):
        raise ws.WorkspaceError(f"{request_id} was denied; ask for a new request")
    config = ws.load_workspace(workspace)[1]
    if _ai_approver(config):
        raise delegation.Refusal("human-grant-needs-human-approver", HUMAN_GRANT_REFUSAL)
    verify = config.get("approval_verify", "hmac")
    if verify == "owner-uid" and (not hasattr(os, "getuid") or os.getuid() != config.get("approver_uid")):
        # Before the live org read, the screen and the typed code: a grant from the wrong
        # account costs the consultant no review.
        raise ws.WorkspaceError("this workspace takes approvals only from the approver account "
                                f"(uid {config.get('approver_uid')}); grant from that account")
    item = _usable_consent(workspace, client)
    derived = _derive(req, _extra_namespaces(workspace), owner=ws.load_client(workspace, client)[0])
    _check_review(current, derived, request_sha256, None)
    org_id, org_kind = _org_identity(item, req["org_alias"], resolve, req["org_id_18"])
    derived = _bind_recovery(derived, workspace, client, req["org_alias"], org_id)
    _check_review(current, derived, None, payload_digest)
    new_components = [c for c in new_components if isinstance(c, str) and c]
    before = None
    recovery = req.get("manual_recovery") if isinstance(req.get("manual_recovery"), str) else None
    if recovery is not None and len(recovery.strip()) < MIN_RECOVERY_CHARS:
        recovery = None
    if org_kind == "production" and req["kind"] == "browser":
        if not recovery:
            raise ws.WorkspaceError("a production browser window needs a written manual recovery path "
                                    f"(--manual-recovery, at least {MIN_RECOVERY_CHARS} characters)")
    elif org_kind == "production":
        if req.get("before_state_event"):
            before = before_state.load_before_state(workspace, client, change_id, req["before_state_event"])
            if not derived["components"]:
                raise ws.WorkspaceError("Torque cannot list what this write changes, so no before-state can be "
                                        "checked against it; ask for a new request with a written manual "
                                        "recovery path (--manual-recovery)")
            if before.get("org_id_18") and before["org_id_18"] != org_id:
                raise ws.WorkspaceError(f"the before-state was captured from another org ({before['org_id_18']}), "
                                        f"not {org_id}")
            if req.get("created_at") and _epoch(before["captured_at"]) > _epoch(req["created_at"]) + SKEW:
                raise ws.WorkspaceError("the before-state was captured after the request; it must come first")
            missing = [c for c in before_state.coverage(derived["components"], before) if c not in new_components]
            if missing:
                raise ws.WorkspaceError("the before-state does not cover: " + ", ".join(missing)
                                        + " (declare a new component with --new-component TYPE:NAME, or ask for "
                                        "a request with a manual recovery path)")
        elif not recovery:
            raise ws.WorkspaceError("production needs an independent before-state (--before-state or "
                                    "--capture-before-*) or a written manual recovery path")
    kind = req["kind"]
    ttl = _ttl(req)
    job = req.get("validated_job")
    job_line = job or "none recorded"
    if job:
        result = report(job, req["org_alias"]) if report else None
        if report is None:
            job_line += " (result not read)"
        elif not result:
            job_line += " (result could not be read)"
        else:
            job_line += " " + _validation_status(job, result)
    drift = _audit_changes(_audit_trail_rows(audit_trail), derived["components"], before["captured_at"]) \
        if audit_trail and before else []
    kind_line = (f"Kind:        {kind}; valid {ttl // 60} minutes"
                + ("; single use" if kind != "browser" else "; every browser action in the window"))
    middle = [f"New:         {', '.join(new_components) or 'none declared'}",
              f"Check-only:  {job_line}",
              "Before:      " + (f"{before['path']} ({len(before['files'])} files, {before.get('how') or 'recorded'}, "
                                 f"captured {before['captured_at']}"
                                 + (f" from {before['org_id_18']})" if before.get("org_id_18")
                                    else "; org not verified)")
                                 if before else recovery or ("not required" if org_kind != "production" else "n/a"))]
    lines = [
        *_screen_lines(req, derived, org_id, org_kind, kind_line, middle=middle),
        *([f"Recovery:    snapshot {derived['recovery_snapshot']} will run: "
           f"{ws.command_text(derived['recovery_plan']) if derived['recovery_plan'] else 'NOTHING (no plan)'}"]
          if derived.get("recovery_snapshot") else []),
        *([f"Not undone:  {left}"] if (left := _recovery_left(derived)) else []),
    ]
    if derived["namespaces"]:
        lines.append("Warning:     this call names managed-package components; check that this is intended.")
    for row in drift:
        lines.append(f"Warning:     Setup changed after the before-state was captured: {row}")
    for line in lines:
        out.write(printable(line) + "\n")
    out.flush()
    if confirm is None:
        from .presence import confirm_code as confirm
    if not confirm():
        raise ws.WorkspaceError("the confirmation code did not match; nothing was granted")
    t = now if now is not None else time.time()
    record = _base_record(
        req, request_id, derived, org_id, org_kind, t=t, ttl=ttl,
        before_state=({"event_id": before["event_id"], "sha256": before["sha256"], "path": before["path"],
                       "captured_at": before["captured_at"], "how": before.get("how"),
                       "org_id_18": before.get("org_id_18"), "job": before.get("job")} if before else None),
        manual_recovery=recovery, new_components=new_components,
        approver={"approver": _user(), "approver_uid": os.getuid() if hasattr(os, "getuid") else None,
                  "approver_kind": "human", "approver_model": None, "delegated": False})
    if verify != "owner-uid":
        record["signature"] = _sign(record, _key(create=True))
    dirs = _dirs(workspace, client)
    if delegation.delegated_tier2(config):
        # Fix round 1, item 3: only a workspace with a named tier 2 approver
        # delegate can ever race against deny_delegated (it cannot run
        # anywhere else), so the marker is skipped entirely for every other
        # workspace; a plain a15 grant writes nothing new here.
        decision = _claim_decision(dirs, request_id, "granted", record["id"])
        if decision["outcome"] != "granted":
            raise ws.WorkspaceError(f"{request_id} was denied; ask for a new request")
    path = dirs["granted"] / f"{record['id']}.json"
    ws._write_json(path, record, private=True)
    if os.name != "nt":
        path.chmod(0o600 if verify == "hmac" else 0o644)
    try:
        _log_grant(workspace, client, record)
    except (OSError, ws.WorkspaceError):
        if verify != "owner-uid":
            path.unlink(missing_ok=True)
            raise ws.WorkspaceError("the grant could not be recorded in the change record; nothing was granted")
        out.write("Note: the change record is not writable from this account; the grant is logged when used.\n")
    return record


def _base_record(req: dict, request_id: str, derived: dict, org_id: str, org_kind: str, *, t: float, ttl: int,
                 approver: dict, before_state=None, manual_recovery=None, new_components=()) -> dict:
    """The approval record both grant paths write (F28), in the a15 field order. The
    identity block `approver` names approver, approver_uid, approver_kind,
    approver_model and delegated."""
    kind = req["kind"]
    return {"schema": SCHEMA, "id": "apr-" + secrets.token_hex(6), "request_id": request_id,
            "client": req["client"], "change": req.get("change"), "kind": kind, "command": derived["command"],
            "call_key": derived["call_key"], "command_sha256": derived["command_sha256"],
            "payload_digest": derived["payload_digest"], "payload_check": derived["payload_check"],
            "payload_argv": derived["payload_argv"], "cwd": derived["cwd"], "org_alias": req["org_alias"],
            "org_id_18": org_id, "org_kind": org_kind, "before_state": before_state,
            "manual_recovery": manual_recovery, "validated_job": req.get("validated_job"),
            "new_components": list(new_components), "namespaces": derived["namespaces"],
            "recovery_snapshot": derived.get("recovery_snapshot"), "recovery_plan": derived.get("recovery_plan"),
            "recovery_snapshot_dir": derived.get("recovery_snapshot_dir"),
            **{k: approver[k] for k in ("approver", "approver_uid", "approver_kind", "approver_model", "delegated")},
            "granted_at": _iso(t), "expires_at": _iso(t + ttl), "single_use": kind != "browser"}


def _grant_delegated(workspace, client, request_id, *, model_id, request_sha256, payload_digest, idempotency_key,
                     out, resolve, now, env, ancestors, getuid, root_owner, control_stat) -> dict:
    """A delegated approver's grant: tier 2, no terminal, never for production or an
    unknown org, bound to the request it reviewed, recorded with its kind and
    identity. Every decision comes from the one protected read of workspace.json
    the caller proof made (R46: that file and the client's consent.json must not be
    owned or writable by the approver account). Writes only the approval file (the
    change record is the agent's; the gate logs the grant when the approval is used).
    Every refusal is a delegation.Refusal with a reason class: an unreadable,
    future-dated or underivable request or change record is `request-changed`; a
    request past the request TTL is `request-expired`. With `idempotency_key`
    (D7), a repeat of the exact same request, reviewed hash and payload digest
    returns the earlier grant instead of making a new one; the agent-session,
    tier 2, R46 control-file/folder and reviewed-hash checks above still run on
    every call, so an idempotency key never bypasses them. `control_stat`
    (fix round 1) is `_controls_problem`'s own injectable owner lookup, threaded
    through rather than defaulted here, so a caller with no way to actually chown
    the workspace's control files can prove this exact call's R46 check without
    touching the module-global `_control_stat` that other, unrelated calls in the
    same process also read."""
    actor, config, root, config_st = delegation._delegated_proof(
        workspace, "approver", model_id=model_id, getuid=getuid, env=env, ancestors=ancestors,
        root_owner=root_owner)
    if not delegation.delegated_tier2(config):
        raise delegation.Refusal("tier-2-required", "a delegated grant needs tier 2 (owner-uid) approvals and "
                                                    "the workspace's approver account as its named approver")
    try:
        client_folder = ws.load_client(root, client)[0]
    except (OSError, ws.WorkspaceError) as exc:
        raise delegation.Refusal("request-changed", f"cannot read the client folder: {exc}") from None
    controls = _controls_problem(root, client_folder, config["approver_uid"], workspace_st=config_st,
                                 control_stat=control_stat)
    if controls:
        raise delegation.Refusal("not-delegated", controls)
    # The client folder is already known good (the R46 check just read it), so this
    # cannot fail where the earlier try/except above needed to catch it.
    dirs = _dirs(workspace, client, create=False)
    if not isinstance(request_sha256, str) or not request_sha256 \
            or not isinstance(payload_digest, str) or not payload_digest:
        raise delegation.Refusal("request-changed", "a delegated grant names the reviewed request's SHA-256 and "
                                                    "payload digest (--request-sha256, --payload-digest)")
    if idempotency_key is not None:
        # The R46 controls check above already ran, so a lookup here is trusted the
        # same as a fresh grant. Only an exact repeat (same request, same reviewed
        # hash and payload) returns the earlier grant; anything else about this key
        # is a conflict, never a silent reuse of someone else's review.
        existing = find_by_idempotency_key(workspace, client, idempotency_key, config=config,
                                           control_stat=control_stat)
        if existing is not None:
            if existing.get("request_id") != request_id or existing.get("reviewed_request_sha256") != request_sha256 \
                    or (existing.get("payload_digest") or "none") != payload_digest:
                raise delegation.Refusal("idempotency-conflict", "this idempotency key was already used for a "
                                                                  "different request or reviewed content; "
                                                                  "nothing was granted")
            # V2 I2: an exact repeat is returned only after every check below (the
            # request re-read and re-hashed, the payload derived again, consent and
            # the org's live classification) passes, exactly as for a fresh grant.
    else:
        existing = None
    out = out or sys.stdout
    t = now if now is not None else time.time()
    try:
        req, current = load_request_hashed(workspace, client, request_id)
        created = _epoch(req["created_at"])
        change_id = req.get("change")
        changes.load_change(workspace, client, change_id)
    except (OSError, ValueError, TypeError, KeyError, ws.WorkspaceError) as exc:
        raise delegation.Refusal("request-changed", f"the request or its change record cannot be read: {exc}") \
            from None
    # Fix round 1, item 2: _delegated_denial's own R46/unreadable-file check must
    # raise with its own reason class (not be swallowed into "request-changed" by
    # the broad except above), so it runs after that try/except, not inside it.
    denied = _denied(workspace, client, change_id, request_id) \
        or _delegated_denial(workspace, client, request_id, control_stat=control_stat)
    if created > t + SKEW:
        raise delegation.Refusal("request-changed", f"{request_id} is dated in the future; nothing was granted")
    if t > created + REQUEST_TTL + SKEW:
        raise delegation.Refusal("request-expired", f"{request_id} is older than {REQUEST_TTL // 60} minutes; "
                                                    "ask for a new request")
    if denied:
        raise delegation.Refusal("request-denied", f"{request_id} was denied; ask for a new request")
    try:
        item = _usable_consent(workspace, client)
    except ws.WorkspaceError as exc:
        raise delegation.Refusal("consent-unusable", str(exc)) from None
    try:
        derived = _derive(req, _extra_namespaces(workspace, config), confined=True, owner=client_folder)
    except (OSError, ValueError, TypeError, KeyError, ws.WorkspaceError) as exc:
        raise delegation.Refusal("request-changed", f"the request's call cannot be derived: {exc}") from None
    _check_review(current, derived, request_sha256, payload_digest)
    entry = consent.approved_org(item, req["org_alias"]) or {}
    try:
        org_id, org_kind = _org_identity(item, req["org_alias"], resolve, req["org_id_18"])
    except (ws.WorkspaceError, OSError, ValueError) as exc:
        raise delegation.Refusal("org-production-or-unknown", "delegated approvals need an org identified live "
                                                              f"as non-production: {exc}") from None
    if org_kind not in NONPRODUCTION or entry.get("kind") not in NONPRODUCTION \
            or req.get("org_kind") not in NONPRODUCTION:
        raise delegation.Refusal("org-production-or-unknown", "delegated approvals are refused for production "
                                                              "and unknown orgs; the consultant grants those")
    ttl = _ttl(req)
    record = _base_record(req, request_id, derived, org_id, org_kind, t=t, ttl=ttl,
                          approver={"approver": actor.account, "approver_uid": actor.uid,
                                    "approver_kind": actor.kind, "approver_model": actor.model,
                                    "delegated": True})
    if existing is not None:
        # V2-3 I2: the stored grant is returned only when it binds exactly the call
        # derived again now (call key, payload, argv, folder, org), not only the
        # same request id and reviewed hashes.
        if _retry_binding_mismatch(existing, record) or existing.get("reviewed_request_sha256") != current:
            raise delegation.Refusal("idempotency-conflict", "the approval stored under this idempotency key "
                                                              "binds a different call than this request now "
                                                              "derives; nothing was granted")
        return existing
    for line in screen_lines(req, derived, org_id, org_kind, ttl):
        out.write(line + "\n")
    out.flush()
    if idempotency_key is not None:
        # Two callers racing for the same key agree on one approval_id here (the
        # atomic step); a key reserved earlier for a different request is the same
        # idempotency-conflict as finding a completed grant for one above.
        reserved = _reserve_key(dirs, idempotency_key, record["id"], request_id)
        if reserved["request_id"] != request_id:
            raise delegation.Refusal("idempotency-conflict", "this idempotency key was already used for a "
                                                              "different request or reviewed content; "
                                                              "nothing was granted")
        record["id"] = reserved["approval_id"]
    # Fix round 1, item 3: the atomic, race-closing check, right before publish.
    # The scan-based `denied` check above already refused a request a denial had
    # already reached disk for; this instead closes the window where a
    # deny_delegated() call racing this one has not written its denied/ file yet
    # but wins the shared decision-<request_id> marker first.
    decision = _claim_decision(dirs, request_id, "granted", record["id"])
    if decision["outcome"] != "granted":
        raise delegation.Refusal("request-denied", f"{request_id} was denied; ask for a new request")
    record["reviewed_request_sha256"] = request_sha256
    record["idempotency_key"] = idempotency_key
    published = _publish_grant(workspace, client, record)
    if published is not record:
        # V2 I2: the publish race handed back a file another call wrote. It is
        # returned only when it is a complete, valid approval for this same review.
        path = dirs["granted"] / f"{record['id']}.json"
        if _stored_approval_problem(published, path, config, ws.slug_for(client),
                                    {"approval_id": record["id"], "request_id": request_id,
                                     "key": idempotency_key}) \
                or published.get("reviewed_request_sha256") != request_sha256 \
                or (published.get("payload_digest") or "none") != payload_digest \
                or _retry_binding_mismatch(published, record):
            raise delegation.Refusal("idempotency-conflict", "the approval already stored under this "
                                                              "idempotency key is not a valid grant of this "
                                                              "review; nothing was granted")
    return published


def _publish_grant(workspace, client, record: dict) -> dict:
    """Write a delegated grant's approval file, readable by the agent account's gate
    (0644, owned by the approver account that runs this). Two grants that raced to
    the same reserved id (D7's idempotent retry) both try to publish it; the loser's
    write fails because the winner's file already exists, and it reads that file
    back instead of raising, returning it when it is the same idempotent grant."""
    path = _dirs(workspace, client, create=False)["granted"] / f"{record['id']}.json"
    try:
        ws._write_json(path, record)
    except ws.WorkspaceError:
        existing = _read(path)
        if existing is not None and record.get("idempotency_key") is not None \
                and existing.get("idempotency_key") == record["idempotency_key"]:
            return existing
        raise
    path.chmod(0o644)
    return record


def _owner_mismatch(st, approver) -> bool:
    """The one stat-based ownership test (F28): not the approver account's, or
    writable by someone else. Shared, so it is written once, by `_approver_owned`
    and by `_problem`'s owner-uid branch (which still emits its own a15 message per
    case; fix round 1 finding 1)."""
    return st.st_uid != approver or st.st_mode & 0o022


def _approver_owned(path: Path, config: dict) -> str:
    """"" when the file and its folder belong to the tier 2 approver account and no
    one else can write them; otherwise why not. Shared by the gate's owner-uid
    ownership check (F28) and D7's idempotency-marker/record lookup."""
    approver = config.get("approver_uid")
    if config.get("approval_verify") != "owner-uid" or type(approver) is not int:
        return "not a tier 2 workspace"
    try:
        st, folder = path.lstat(), path.parent.stat()
    except OSError:
        return "missing"
    if path.is_symlink() or _owner_mismatch(st, approver):
        return "not owned by the approver account, or writable by others"
    if _owner_mismatch(folder, approver):
        return "its folder is not the approver account's"
    return ""


def _key_marker(dirs: dict, key: str) -> Path:
    """The reservation file for an idempotency key: a name derived from the key
    itself (never the key in the clear in a file name), under approvals/granted so
    it shares that folder's tier 2 ownership."""
    return dirs["granted"] / ("idem-" + hashlib.sha256(key.encode()).hexdigest()[:32] + ".json")


def _reserve_key(dirs: dict, key: str, approval_id: str, request_id: str) -> dict:
    """Claim `key` for `approval_id`/`request_id`, or return whoever claimed it
    first. The claim is the atomic step (O_EXCL): two callers racing for the same
    key agree on one approval_id without a lock."""
    marker = _key_marker(dirs, key)
    value = {"key": key, "approval_id": approval_id, "request_id": request_id}
    if _exclusive(marker, value):
        marker.chmod(0o644)
        return value
    found = _read(marker)
    if not found or found.get("key") != key or not _valid_id(found.get("approval_id"), "apr-"):
        raise ws.WorkspaceError(f"the idempotency marker for {key} is unreadable; nothing was granted")
    return found


DECISION_OUTCOMES = ("granted", "denied")


def _decision_marker(dirs: dict, request_id: str) -> Path:
    """The per-request exclusive decision marker (fix round 1, item 3): a name
    derived from the request_id itself, under approvals/granted so it shares that
    folder's tier 2 ownership, exactly like the idempotency marker."""
    return dirs["granted"] / f"decision-{request_id}.json"


def _claim_decision(dirs: dict, request_id: str, outcome: str, record_id) -> dict:
    """Claim `request_id`'s grant/deny decision, or return whoever claimed it
    first. The claim is the atomic step (O_EXCL, the same primitive
    `_reserve_key` uses): whichever of `grant()`, `_grant_delegated()` or
    `deny_delegated()` reaches this first for a given request owns the outcome.
    The caller compares its own `outcome` against the returned one: a match
    (including a repeat by the same side, such as an idempotent retry or a
    second denial) proceeds normally; a mismatch means the other side won and
    the caller refuses."""
    marker = _decision_marker(dirs, request_id)
    value = {"request_id": request_id, "outcome": outcome, "record_id": record_id}
    if _exclusive(marker, value):
        marker.chmod(0o644)
        return value
    found = _read(marker)
    if not found or found.get("request_id") != request_id or found.get("outcome") not in DECISION_OUTCOMES:
        raise ws.WorkspaceError(f"the grant/deny decision marker for {request_id} is unreadable; nothing "
                                "was decided")
    return found


def find_by_idempotency_key(workspace, client, key, *, config=None, control_stat=None) -> dict | None:
    """The approval already granted under `key`, or None when no grant has
    completed for it yet (no reservation, a reservation with no published
    approval, or either file untrustworthy under this workspace's tier 2 rule).
    R46 keeps running here too: a lookup in a tier 2 workspace whose control files
    or folders belong to the approver account trusts nothing it finds (D7).
    `control_stat` (fix round 1) is the same injectable owner lookup
    `_grant_delegated` threads through when it calls this for an idempotent
    retry; a standalone lookup (the CLI's `approval lookup`) leaves it at the
    default, `approval._control_stat`."""
    if not isinstance(key, str) or not IDEMPOTENCY_KEY.fullmatch(key):
        raise ws.WorkspaceError("an idempotency key is 8 to 128 letters, digits and : . _ -")
    config = config if config is not None else _config(workspace)
    dirs = _dirs(workspace, client, create=False)
    marker = _key_marker(dirs, key)
    found = _read(marker)
    if not found or _approver_owned(marker, config):
        return None
    approver = config.get("approver_uid")
    if config.get("approval_verify") == "owner-uid" and type(approver) is int:
        try:
            root = ws.load_workspace(workspace)[0]
        except (OSError, ws.WorkspaceError):
            return None
        if _controls_problem(root, dirs["client"], approver, control_stat=control_stat):
            return None
    if found.get("key") != key or not _valid_id(found.get("approval_id"), "apr-") \
            or not _valid_id(found.get("request_id"), "req-"):
        return None
    path = dirs["granted"] / f"{found.get('approval_id')}.json"
    record = _read(path)
    if record is None or _approver_owned(path, config) \
            or _stored_approval_problem(record, path, config, ws.slug_for(client), found):
        return None
    return record


def _stored_approval_problem(record: dict, path: Path, config: dict, slug: str, marker: dict) -> str:
    """V2 I2: why an approval stored under an idempotency key cannot be returned as
    that key's grant; "" when it can. The whole record is checked, not only its
    owner and key: the approval schema and every required field, its id and file
    name, the client, the marker's approval and request ids, the recorded
    approver identity (a delegated grant by this workspace's approver delegate,
    never for a production or unknown org) and a well-formed validity window.
    Expiry is not checked: a lookup reconciles history, and the gate checks
    expiry when the approval is used."""
    if not isinstance(record, dict) or record.get("schema") != SCHEMA or any(k not in record for k in REQUIRED) \
            or record.get("kind") not in KINDS or not _valid_id(record.get("id"), "apr-") \
            or path.name != f"{record.get('id')}.json" or record.get("client") != slug \
            or record.get("id") != marker.get("approval_id") or record.get("request_id") != marker.get("request_id") \
            or record.get("idempotency_key") != marker.get("key") \
            or not isinstance(record.get("reviewed_request_sha256"), str) or record.get("delegated") is not True:
        return "malformed approval"
    if _stored_fields_problem(record):
        return "malformed approval"
    identity = _identity_problem(record, config, config.get("approval_verify", "hmac"))
    if identity:
        return identity
    try:
        granted, expires = _epoch(record["granted_at"]), _epoch(record["expires_at"])
    except (TypeError, ValueError):
        return "malformed approval"
    if expires < granted or expires - granted > TTL_SECONDS[record["kind"]] + SKEW:
        return "approval window is longer than allowed"
    return ""


ORG_ID_18 = re.compile(r"00D[0-9A-Za-z]{15}\Z")
# V2-3 I2: the fields an idempotent retry compares between the stored approval and
# the call derived again now (plus the reviewed request hash, compared separately).
# V2-4: every binding field `_base_record` writes from the request, the derived call
# and the org, including payload_check (a gate approval relabeled "wrapper" would
# skip the gate's payload recheck). Not compared: schema, id, request_id,
# client and idempotency_key (checked against the marker by
# `_stored_approval_problem`), the approver identity (checked by `_identity_problem`),
# reviewed_request_sha256 (compared separately) and granted_at/expires_at (the
# stored grant's own window).
RETRY_BINDINGS = ("kind", "change", "command", "call_key", "command_sha256", "payload_digest", "payload_check",
                  "payload_argv", "cwd", "org_alias", "org_id_18", "org_kind", "before_state", "manual_recovery",
                  "validated_job", "new_components", "namespaces", "recovery_snapshot", "recovery_plan",
                  "recovery_snapshot_dir", "single_use")


def _stored_fields_problem(record: dict) -> bool:
    """V2-3 I2: True when a stored approval's binding fields do not have the types
    and shapes a grant writes (presence alone is not enough)."""
    def text(value) -> bool:
        return isinstance(value, str) and bool(value)

    def sha(value) -> bool:
        return isinstance(value, str) and SHA256_TEXT.fullmatch(value) is not None
    argv = record.get("payload_argv")
    argv_ok = argv is None or (isinstance(argv, list) and bool(argv) and all(text(a) for a in argv))
    if not (text(record.get("command")) and text(record.get("change")) and text(record.get("org_alias"))
            and isinstance(record.get("org_id_18"), str) and ORG_ID_18.fullmatch(record["org_id_18"])
            and type(record.get("single_use")) is bool and argv_ok
            and (record.get("payload_digest") is None or sha(record.get("payload_digest")))
            and sha(record.get("reviewed_request_sha256"))):
        return True
    if record["kind"] == "browser":
        return any(record.get(k) is not None for k in ("call_key", "command_sha256", "payload_argv", "cwd"))
    if record["kind"] == "command" and argv is None:
        return True
    return not (sha(record.get("call_key")) and sha(record.get("command_sha256")) and text(record.get("cwd"))
                and record.get("payload_check") in ("gate", "wrapper"))


def _retry_binding_mismatch(stored: dict, fresh: dict) -> list[str]:
    """V2-3 I2: the binding fields where a stored approval differs from the record
    this retry would write now."""
    fresh = json.loads(json.dumps({k: fresh.get(k) for k in RETRY_BINDINGS}))
    return [k for k in RETRY_BINDINGS if k not in stored or stored[k] != fresh[k]]


def printable(text: str) -> str:
    """text with every non-printable character (control, escape, bidirectional
    formatting) shown as an escape, so the screen shows what will run."""
    return "".join(c if c.isprintable() or c == " " else c.encode("unicode_escape").decode("ascii")
                   for c in str(text))


def _log_grant(workspace, client, record: dict) -> None:
    changes.append_approval_event(workspace, client, record["change"], "approval_grant",
                                  {"request_id": record["request_id"], "approval_id": record["id"],
                                   "command": record["command"], "command_sha256": record.get("command_sha256"),
                                   "payload_digest": record.get("payload_digest"), "org_alias": record["org_alias"],
                                   "org_id_18": record["org_id_18"], "org_kind": record["org_kind"],
                                   "approver": record["approver"], "approver_uid": record.get("approver_uid"),
                                   "approver_kind": record.get("approver_kind"),
                                   "approver_model": record.get("approver_model"),
                                   "delegated": record.get("delegated"), "granted_at": record["granted_at"],
                                   "expires_at": record["expires_at"], "before_state": record["before_state"],
                                   "manual_recovery": record["manual_recovery"],
                                   "validated_job": record["validated_job"]})


def deny(workspace, client, request_id, reason, *, presence=None, confirm=None) -> dict:
    ws.require_writable(workspace)
    _require_operator(presence, confirm, typed=True)
    if not isinstance(reason, str) or not reason.strip():
        raise ws.WorkspaceError("give a reason")
    req = load_request(workspace, client, request_id)
    return changes.append_approval_event(workspace, client, req["change"], "approval_deny",
                                         {"request_id": request_id, "reason": reason.strip(),
                                          "command": req.get("command"), "command_sha256": req.get("command_sha256"),
                                          "payload_digest": req.get("payload_digest"),
                                          "org_alias": req.get("org_alias"), "org_id_18": req.get("org_id_18"),
                                          "org_kind": req.get("org_kind"), "approver": _user(),
                                          "before_state_event": req.get("before_state_event"),
                                          "manual_recovery": req.get("manual_recovery"),
                                          "validated_job": req.get("validated_job")})


def _authentic_grant(path: Path, record: dict, config: dict, client: str, *, control_stat=None) -> bool:
    """Whether a file under approvals/granted/ is a real grant this workspace's
    tier 2 approver made: the same record-field, ownership and R46 controls checks
    the gate applies before consuming a grant (`_problem`), without the time
    window (F21: an expired-but-genuine grant still counts as "already granted"
    for the exclusivity rule between a grant and a delegated denial; a time-based
    check belongs to whether the grant can still be *used*, not whether it was
    genuinely made). `control_stat`: see `_controls_problem`."""
    if record.get("schema") != SCHEMA or any(k not in record for k in REQUIRED) \
            or record.get("kind") not in KINDS or not _valid_id(record.get("id"), "apr-") \
            or path.name != f"{record.get('id')}.json" or record.get("client") != client:
        return False
    approver = config.get("approver_uid")
    if config.get("approval_verify") != "owner-uid" or type(approver) is not int or path.is_symlink():
        return False
    try:
        st, folder = path.lstat(), path.parent.stat()
    except OSError:
        return False
    if _owner_mismatch(st, approver) or _owner_mismatch(folder, approver):
        return False
    layout = _granted_layout(path, client)
    if layout is None or _controls_problem(*layout, approver, control_stat=control_stat):
        return False
    return not _identity_problem(record, config, "owner-uid")


def _granted_for(workspace, client, request_id, config, *, control_stat=None) -> bool:
    """F21: an authentic grant already exists for this request, checked the same
    way the gate verifies a grant it is about to consume (ownership, R46
    controls, record fields), so a forged or approver-unowned file under
    approvals/granted/ can never itself block a delegated denial. `control_stat`:
    see `_controls_problem`."""
    dirs = _dirs(workspace, client, create=False)
    slug = ws.slug_for(client)
    return any(record.get("request_id") == request_id
              and _authentic_grant(path, record, config, slug, control_stat=control_stat)
              for path, record in _granted(dirs))


def deny_delegated(workspace, client, request_id, reason_class, *, model_id, reason, env=None, ancestors=None,
                   getuid=None, now=None, root_owner=None, control_stat=None) -> dict:
    """A delegated approver's refusal, published where the waiting session reads it
    (D10) and the log lists it (D16). A denial passes the same identity and
    control checks a delegated grant does: agent-session, not-delegated (no
    delegate, wrong uid, R41 separate-account, workspace.json owner/mode), tier 2
    (owner-uid, connected, the approver delegate matches config["approver_uid"]),
    and R46 (the workspace root, clients/, the client folder, workspace.json and
    consent.json must not belong to or be writable by the approver account).
    Writes exactly one file the approver owns in approvals/denied/ (mode 0644)
    and nothing else: no change-record event, no activity.jsonl entry (unlike the
    consultant's own `deny`, which is a change event and writes no file here).

    F21 / exclusivity: refused with reason class `already-granted` when an
    authentic grant already exists for this request (`_granted_for`, a scan of
    approvals/granted/), so a request already granted can never also collect a
    denial. The matching direction (a request already denied, delegated or not,
    refuses a later grant) is enforced in `grant`/`_grant_delegated` via
    `_delegated_denial`. Fix round 1, item 3: right before this function writes
    anything, it also claims the shared `decision-<request_id>` marker
    (`_claim_decision`, the same O_EXCL primitive the idempotency marker uses);
    `grant`/`_grant_delegated` claim the same marker right before they publish a
    grant. Whichever side reaches the marker first for a given request owns the
    outcome; the loser refuses even when the scan above saw nothing yet (the race
    window a check-then-write pattern alone cannot close). A repeat denial (this
    same side winning or re-reading its own earlier claim) always sees
    outcome == "denied" and proceeds normally; a request may be denied more than
    once, and nothing here treats a repeat denial as a conflict.

    `root_owner` and `control_stat` are the same injectable overrides
    `grant`/`_grant_delegated` take, for a caller that cannot make the
    workspace's control files and folders genuinely belong to a separate OS
    account. Fail closed: an unreadable or malformed request, workspace
    configuration or control file refuses rather than being treated as absent."""
    ws.require_writable(workspace)
    actor, config, root, config_st = delegation._delegated_proof(
        workspace, "approver", model_id=model_id, getuid=getuid, env=env, ancestors=ancestors,
        root_owner=root_owner)
    if not delegation.delegated_tier2(config):
        raise delegation.Refusal("tier-2-required", "a delegated denial needs tier 2 (owner-uid) approvals and "
                                                    "the workspace's approver account as its named approver")
    try:
        client_folder = ws.load_client(root, client)[0]
    except (OSError, ws.WorkspaceError) as exc:
        raise delegation.Refusal("request-changed", f"cannot read the client folder: {exc}") from None
    controls = _controls_problem(root, client_folder, config["approver_uid"], workspace_st=config_st,
                                 control_stat=control_stat)
    if controls:
        raise delegation.Refusal("not-delegated", controls)
    if not isinstance(reason_class, str) or not REASON_CLASS.fullmatch(reason_class):
        raise ws.WorkspaceError("a reason class is 2 to 48 lowercase letters, digits and hyphens")
    if not isinstance(reason, str) or not reason.strip():
        raise ws.WorkspaceError("give a reason")
    try:
        req, sha = load_request_hashed(workspace, client, request_id)
    except ws.WorkspaceError as exc:
        raise delegation.Refusal("request-changed", str(exc)) from None
    if _granted_for(workspace, client, request_id, config, control_stat=control_stat):
        raise delegation.Refusal("already-granted", f"{request_id} already has a granted approval; nothing "
                                                    "was denied")
    dirs = _dirs(workspace, client, create=False)
    folder = dirs["denied"]
    if not folder.is_dir():
        raise ws.WorkspaceError("approvals/denied does not exist; the workspace owner creates it for the "
                                "approver account")
    # Fix round 1, item 3: the atomic, race-closing check, right before publish.
    # The scan-based F21 check above already refused a request a grant had
    # already reached disk for; this instead closes the window where a grant()
    # or _grant_delegated() call racing this one has not written its apr-*.json
    # file yet but wins the shared decision-<request_id> marker first. A repeat
    # denial (this same side, winning or losing the race against itself) always
    # sees outcome == "denied" here and proceeds normally.
    denial_id = "dny-" + secrets.token_hex(6)
    decision = _claim_decision(dirs, request_id, "denied", denial_id)
    if decision["outcome"] != "denied":
        raise delegation.Refusal("already-granted", f"{request_id} already has a granted approval; nothing "
                                                    "was denied")
    t = now if now is not None else time.time()
    record = {"schema": DENIAL_SCHEMA, "id": denial_id, "request_id": request_id,
              "request_sha256": sha, "client": req["client"], "change": req.get("change"),
              "reason_class": reason_class, "reason": printable(reason.strip())[:500], "approver": actor.account,
              "approver_uid": actor.uid, "approver_kind": actor.kind, "approver_model": actor.model,
              "delegated": True, "denied_at": _iso(t)}
    path = folder / f"{record['id']}.json"
    ws._write_json(path, record)
    path.chmod(0o644)
    return record


DENIAL_REQUIRED = ("schema", "id", "request_id", "request_sha256", "client", "change", "reason_class", "reason",
                   "approver", "approver_uid", "approver_kind", "approver_model", "delegated", "denied_at")


def delegated_denials(workspace, client, *, config=None, control_stat=None) -> list[dict]:
    """Denials the workspace's delegated approver published, trusted the same way
    a grant is. Fails closed on anything that cannot be verified, rather than
    silently reporting no denials: a caller (an owner grant among them) that
    treated an untrustworthy "no denials" as ground truth could grant a request a
    delegated approver already denied.

    Fix round 1, item 1: R46 (the workspace root, clients/, the client folder,
    workspace.json and consent.json must not belong to or be writable by the
    approver account) runs first, the same check and the same call-scoped
    `control_stat` seam `find_by_idempotency_key`/`_granted_for` use; a violation
    raises `delegation.Refusal("not-delegated", ...)` instead of returning [].

    Fix round 1, item 2: a dny-*.json file that exists but cannot be read,
    parsed, or is missing a required field also raises
    (`delegation.Refusal("denial-unreadable", ...)`), never treated as absent.
    The pre-existing missing-`denied`-folder case (no delegated denial has ever
    been written for this client, or the delegate/config do not even name this
    account as approver) stays silent (`[]`): that is a provisioning state, not
    an untrustworthy one. A denial file that reads fine and has every required
    field, but does not itself belong to the account workspace.json currently
    names as approver (for example: workspace.json was edited to name a
    different approver_uid than the one that actually wrote the file), is still
    filtered out silently: it is simply not an authentic denial from the account
    currently named, not evidence the control files cannot be trusted.

    V2 I4: a denied/ folder that exists but cannot be stat'ed or listed raises
    `denial-unreadable`, and so does an approver-owned denial whose fields,
    file name or recorded identity do not check out (`_denial_problem`)."""
    config = config if config is not None else _config(workspace)
    item = delegation.delegate_for(config, "approver")
    dirs = _dirs(workspace, client, create=False)
    folder = dirs["denied"]
    if item is None or item["uid"] != config.get("approver_uid"):
        return []
    # V2 I4: only a folder that does not exist means "no denials"; one that cannot
    # be stat'ed or listed is an error (`Path.is_dir()` and `glob` would both have
    # read it as empty).
    # V2-3 I4: lstat, and only FileNotFoundError is "no denials". ENOTDIR (a
    # parent is not a folder) and a denied/ entry that is not a real folder
    # (a regular file, a link) are structural errors, never an empty folder.
    try:
        folder_st = os.lstat(folder)
    except FileNotFoundError:
        return []
    except OSError as exc:
        raise delegation.Refusal("denial-unreadable", f"{folder} cannot be read ({exc.strerror or exc}); "
                                                      "nothing was decided") from None
    if not stat.S_ISDIR(folder_st.st_mode):
        raise delegation.Refusal("denial-unreadable", f"{folder} exists but is not a folder; nothing was decided")
    approver = config.get("approver_uid")
    if config.get("approval_verify") == "owner-uid" and type(approver) is int:
        try:
            root = ws.load_workspace(workspace)[0]
        except (OSError, ws.WorkspaceError) as exc:
            raise delegation.Refusal("not-delegated", f"cannot verify the workspace's control files: {exc}") \
                from None
        controls = _controls_problem(root, dirs["client"], approver, control_stat=control_stat)
        if controls:
            raise delegation.Refusal("not-delegated", controls)
    try:
        names = sorted(entry.name for entry in os.scandir(folder))
    except OSError as exc:
        raise delegation.Refusal("denial-unreadable", f"{folder} cannot be listed ({exc.strerror or exc}); "
                                                      "nothing was decided") from None
    out = []
    slug = ws.slug_for(client)
    for path in [folder / n for n in names if fnmatch.fnmatch(n, "dny-*.json")]:
        record = _read(path)
        if record is None or record.get("schema") != DENIAL_SCHEMA or any(k not in record for k in DENIAL_REQUIRED):
            raise delegation.Refusal("denial-unreadable",
                                     f"{path} exists but cannot be trusted as a denial; nothing was decided")
        if _approver_owned(path, config):
            continue
        problem = _denial_problem(record, path, item, slug)
        if problem:
            raise delegation.Refusal("denial-unreadable", f"{path} is not a valid denial ({problem}); nothing "
                                                          "was decided")
        out.append(record)
    return out


SHA256_TEXT = re.compile(r"sha256:[0-9a-f]{64}\Z")


def _denial_problem(record: dict, path: Path, item: dict, slug: str) -> str:
    """V2 I4: why an approver-owned denial file is not a valid denial; "" when it
    is. Every field has its type, and the recorded identity is the workspace's
    delegated approver's (same account and uid, `delegated` true, a known kind,
    a model for an AI approver and none for a person). The kind is checked for
    consistency with the record's own model, not against the delegate's current
    kind: a denial stays history when the same account's delegate kind is later
    changed (a person replacing an automated reviewer), and the file's ownership
    already ties it to the approver account."""
    kind, model = record.get("approver_kind"), record.get("approver_model")
    if not _valid_id(record.get("id"), "dny-") or path.name != f"{record['id']}.json":
        return "its id does not match the file name"
    if not _valid_id(record.get("request_id"), "req-") or record.get("client") != slug:
        return "its request or client is not this one"
    if not isinstance(record.get("request_sha256"), str) or not SHA256_TEXT.fullmatch(record["request_sha256"]):
        return "its request_sha256 is not a SHA-256"
    if record.get("change") is not None and not isinstance(record.get("change"), str):
        return "its change is not a change id"
    if not isinstance(record.get("reason_class"), str) or not REASON_CLASS.fullmatch(record["reason_class"]) \
            or not isinstance(record.get("reason"), str) or not record["reason"].strip():
        return "its reason class or reason is missing"
    if record.get("delegated") is not True or kind not in delegation.KINDS \
            or type(record.get("approver_uid")) is not int or record.get("approver_uid") != item["uid"] \
            or record.get("approver") != item["account"]:
        return "it was not recorded by the workspace's delegated approver"
    if (kind == "ai" and (not isinstance(model, str) or not delegation.MODEL_RE.fullmatch(model))) \
            or (kind == "human" and model is not None):
        return "its approver model does not match the approver's kind"
    try:
        _epoch(record.get("denied_at"))
    except (TypeError, ValueError):
        return "its denied_at is not a time"
    return ""


def _delegated_denial(workspace, client, request_id, *, control_stat=None) -> dict | None:
    """The delegated denial of `request_id`, or None. V2 I4: a denial is bound to
    the request file it reviewed; one whose request_sha256 is not the request's
    current SHA-256 is an error, never read as this request's denial."""
    found = next((d for d in delegated_denials(workspace, client, control_stat=control_stat)
                  if d.get("request_id") == request_id), None)
    if found is None:
        return None
    try:
        current = load_request_hashed(workspace, client, request_id)[1]
    except ws.WorkspaceError as exc:
        raise delegation.Refusal("denial-unreadable", f"the denial of {request_id} cannot be checked against "
                                                      f"its request: {exc}") from None
    if found.get("request_sha256") != current:
        raise delegation.Refusal("denial-unreadable", f"the denial of {request_id} was not made for the request "
                                                      "file as it stands; nothing was decided")
    return found


def _problem(record: dict, path: Path, config: dict, client: str, now: float) -> str:
    """Why a granted approval cannot be used; "" when it can."""
    if record.get("schema") != SCHEMA or any(k not in record for k in REQUIRED) \
            or record.get("kind") not in KINDS or not _valid_id(record.get("id"), "apr-") \
            or path.name != f"{record.get('id')}.json" or record.get("client") != client:
        return "malformed approval"
    verify = config.get("approval_verify", "hmac")
    st = path.lstat()
    if path.is_symlink():
        return "approval file is a link"
    if verify == "owner-uid":
        approver = config.get("approver_uid")
        if not hasattr(os, "getuid"):
            return "owner-uid approvals are not supported on this platform"
        if type(approver) is not int or approver == os.getuid():
            return "tier 2 needs a separate approver account; approver_uid is this account"
        # F28: the stat-based ownership test is shared (_owner_mismatch), the same
        # one D7's idempotency lookup trusts a marker or a granted file by
        # (_approver_owned); the two a15 messages below stay exact (fix round 1
        # finding 1: no test anywhere pins their text, but the ruling does).
        if _owner_mismatch(st, approver):
            return "the approval file's owner is not the approver account, or others can write it"
        if _owner_mismatch(path.parent.stat(), approver):
            return "approvals/granted must be owned by the approver account and writable only by it"
        layout = _granted_layout(path, client)
        if layout is None:
            return "the approval file is not in the workspace's clients/<client>/approvals/granted layout"
        controls = _controls_problem(*layout, approver)
        if controls:
            return controls
    elif verify == "hmac":
        if os.name != "nt":
            if st.st_mode & 0o077 or st.st_uid != os.getuid():
                return "approval file must be mode 0600 and owned by this user"
        else:
            from jsc_common import winacl
            message = winacl.refusal(path, "the approval file")
            if message:
                return message
        try:
            key = _key(create=False)
        except ws.WorkspaceError as exc:
            return str(exc)
        if key is None or not isinstance(record.get("signature"), str) \
                or not hmac.compare_digest(record["signature"], _sign(record, key)):
            return "approval signature does not verify"
    else:
        return "unknown approval verification in workspace.json"
    identity = _identity_problem(record, config, verify)
    if identity:
        return identity
    try:
        granted, expires = _epoch(record["granted_at"]), _epoch(record["expires_at"])
    except (TypeError, ValueError):
        return "malformed approval"
    if granted > now + SKEW:
        return "approval is dated in the future"
    if expires - granted > TTL_SECONDS[record["kind"]] + SKEW or expires < granted:
        return "approval window is longer than allowed"
    if now > expires:
        return "approval expired"
    return ""


HUMAN_GRANT_REFUSAL = ("this workspace's approver account belongs to an AI delegate, so it takes no owner "
                       "(human) approvals; production approvals need a workspace whose approver is a person")


def _ai_approver(config: dict) -> bool:
    """R45: the workspace names an AI approver delegate, so its approver account is
    the AI's, and a human-kind record from that account cannot be told from a forged
    one. Such a workspace takes no owner (human) approvals. Fails closed: an
    approver entry (or delegates value) that cannot be read counts as AI."""
    delegates = config.get("delegates")
    if delegates is None:
        return False
    if not isinstance(delegates, dict):
        return True
    if "approver" not in delegates:
        return False
    item = delegation.delegate_for(config, "approver")
    return item is None or item["kind"] == "ai"


def _control_stat(path, st=None):
    """The default owner-and-mode lookup for a control file or folder: `st` when
    the caller already holds the fstat of a protected read, else lstat (a symlink
    is seen, never followed). Every caller below takes its own `control_stat`
    override in place of this (fix round 1); a caller that passes none gets this
    one, read fresh from the module each time, so a test's monkeypatch of
    `approval._control_stat` still reaches a call that names no override."""
    return st if st is not None else os.lstat(path)


def _control_problem(path, approver, st=None, *, control_stat=None) -> str:
    """R46: why a control file (workspace.json, a client's consent.json) cannot be
    trusted in a tier 2 workspace; "" when it can. The approver account must not
    own it, nobody but its owner may write it, and it must be a regular file.
    `control_stat` (fix round 1), when given, replaces `_control_stat` for this
    one call only; the default is looked up on the module at call time, not
    captured at import time, so an unrelated monkeypatch of the global (kept for
    the gate's own R46 check, which has no call-scoped seam of its own) still
    applies to a caller that passes no override."""
    try:
        found = (control_stat or _control_stat)(path, st)
    except OSError:
        return f"cannot read {path}; control files must not be owned or writable by the approver account"
    if not stat.S_ISREG(found.st_mode) or found.st_uid == approver or found.st_mode & 0o022:
        return (f"{path} is owned by the approver account, writable by others or not a regular file; control "
                "files must not be owned or writable by the approver account")
    return ""


def _folder_problem(path, approver, *, control_stat=None) -> str:
    """R46 for a folder holding a control file: a real folder (not a link), not the
    approver account's, and, when others can write it, sticky (S_ISVTX), so nobody
    can rename or replace an entry they do not own. `control_stat`: see
    `_control_problem`."""
    try:
        found = (control_stat or _control_stat)(path)
    except OSError:
        return f"cannot read {path}; control folders must not be owned or writable by the approver account"
    if not stat.S_ISDIR(found.st_mode) or found.st_uid == approver:
        return (f"{path} is owned by the approver account or is not a real folder; control folders must not be "
                "owned or writable by the approver account")
    if found.st_mode & 0o022 and not found.st_mode & stat.S_ISVTX:
        return (f"{path} is writable by others without the sticky bit; control folders must not be owned or "
                "writable by the approver account")
    return ""


def _controls_problem(root: Path, client_folder: Path, approver, workspace_st=None, *, control_stat=None) -> str:
    """R46: the workspace root, clients/ and the client's folder, then workspace.json
    (from `workspace_st`, the fstat of a protected read, when given) and the
    client's consent.json. `control_stat` (fix round 1): an injectable override
    for the owner lookup every one of those checks makes, in place of mutating
    the process-global `approval._control_stat`, so one caller (a delegated
    grant that cannot actually chown the workspace) faking ownership for its own
    check can never also change what a different, concurrent caller in the same
    process sees through the untouched default. `_grant_delegated` (the only
    production caller that needs this) threads its own `control_stat` through
    here; `_problem` (the gate's R46 check, run when a granted approval is
    consumed) passes none, because no real caller of the gate needs to fake
    ownership, only tests do, and they still do it by monkeypatching the
    default."""
    for folder in (root, root / "clients", client_folder):
        problem = _folder_problem(folder, approver, control_stat=control_stat)
        if problem:
            return problem
    return (_control_problem(root / ws.CONFIG, approver, workspace_st, control_stat=control_stat)
            or _control_problem(client_folder / consent.FILE, approver, control_stat=control_stat))


def _granted_layout(path: Path, client: str) -> tuple[Path, Path] | None:
    """(workspace root, client folder) for an approval file at
    <root>/clients/<client>/approvals/granted/<id>.json, the layout _dirs builds;
    None when the file is anywhere else, so a layout change cannot point the R46
    check at other folders."""
    granted = path.parent
    approvals = granted.parent
    folder = approvals.parent
    clients = folder.parent
    if granted.name != "granted" or approvals.name != "approvals" or folder.name != client \
            or clients.name != "clients":
        return None
    return clients.parent, folder


def _identity_problem(record: dict, config: dict, verify: str) -> str:
    """The gate's acceptance rule for who granted an approval: a recorded kind on
    every record; a human (owner) grant names no model; an AI or other delegated
    grant only in a tier 2 workspace whose delegated approver (same account, same
    kind) made it, and never for a production or unknown org."""
    kind, is_delegated, model = record.get("approver_kind"), record.get("delegated"), record.get("approver_model")
    if kind not in delegation.KINDS or type(is_delegated) is not bool:
        return "malformed approval"
    if kind == "ai" and (not isinstance(model, str) or not delegation.MODEL_RE.fullmatch(model)):
        return "malformed approval"
    if kind == "human" and model is not None:
        return "malformed approval"
    if not is_delegated:
        if kind != "human":
            return "an AI approval must come from the workspace's delegated approver"
        if _ai_approver(config):
            return HUMAN_GRANT_REFUSAL
        return ""
    item = delegation.delegate_for(config, "approver")
    if verify != "owner-uid" or not delegation.delegated_tier2(config) or item is None \
            or item["kind"] != kind or record.get("approver_uid") != item["uid"] \
            or record.get("approver") != item["account"]:
        return "a delegated approval needs a tier 2 workspace whose delegated approver made it"
    if record.get("org_kind") not in NONPRODUCTION:
        return "a delegated approval is never valid for a production or unknown org"
    return ""


def _record_paths(folder: Path, pattern: str) -> list[Path]:
    """A missing store is empty. Report a store that cannot be listed."""
    try:
        with os.scandir(folder) as entries:
            return sorted(folder / e.name for e in entries if fnmatch.fnmatch(e.name, pattern))
    except FileNotFoundError:
        return []
    except OSError as exc:
        raise ws.WorkspaceError(f"cannot list {folder}") from exc


def _granted(dirs: dict, *, inventory=False, problems: list | None = None) -> list[tuple[Path, dict]]:
    out = []
    for path in _record_paths(dirs["granted"], "apr-*.json"):
        record = _read(path)
        if record is not None:
            out.append((path, record))
        elif problems is not None:
            problems.append(f"invalid approval file: {path.name}")
        elif inventory:
            raise ws.WorkspaceError(f"cannot read approval {path.name}")
    return out


def _use_lock(workspace, client):
    ws.require_writable(workspace)
    return ws._file_lock(_dirs(workspace, client)["base"] / ".use.lock")


def _serialize_use(function):
    """One order for claims, activity, wrapper starts and confirmed releases."""
    @wraps(function)
    def locked(workspace, client, *args, **kwargs):
        with _use_lock(workspace, client):
            return function(workspace, client, *args, **kwargs)
    return locked


def _activity(dirs: dict, entry: dict) -> None:
    """One line per allowed connected-mode org action, for the reviewer. Raises when
    it cannot be written: the caller then refuses the action. Under the use lock, a
    last line that was cut off is moved to a file of its own first."""
    path = ws._inside(dirs["client"], dirs["base"] / "activity.jsonl")
    flags = os.O_RDWR | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd = os.open(path, flags, 0o600)
    with os.fdopen(fd, "a+b") as handle:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise ws.WorkspaceError("activity.jsonl must be a regular file")
        if info.st_size:
            handle.seek(-1, os.SEEK_END)
        if info.st_size and handle.read() != b"\n":
            handle.seek(0)
            tail = handle.read().rsplit(b"\n", 1)[-1]
            try:
                json.loads(tail)
            except ValueError:
                backup = path.with_name("activity.partial-" + secrets.token_hex(8))
                with os.fdopen(ws.create_private(backup), "wb") as saved:
                    saved.write(tail)
                    saved.flush()
                    os.fsync(saved.fileno())
                handle.truncate(info.st_size - len(tail))
            else:
                handle.write(b"\n")
        handle.write((json.dumps({"at": _iso(time.time()), **entry}, ensure_ascii=False) + "\n").encode())


def _logged(dirs: dict, entry: dict) -> bool:
    """Whether the activity log holds this use. Only lines that name the approval count: a
    damaged line about another call says nothing here, one about this approval leaves it open.
    A last line that was cut off holds no use: _activity moves it out of the way."""
    path = ws._inside(dirs["client"], dirs["base"] / "activity.jsonl")
    try:
        lines = path.read_bytes().split(b"\n")
    except FileNotFoundError:
        return False
    ident = entry["approval_id"]
    # Older attempts may have identical session, tool and timestamp.
    prior = 0 if entry.get("use_id") else _releases(dirs, ident)
    for number, line in enumerate(lines, 1):
        if ident.encode() not in line:
            continue
        try:
            row = json.loads(line, object_pairs_hook=ws._unique_json_object)
        except (ValueError, ws.WorkspaceError):
            if number == len(lines):
                break
            row = None
        if not isinstance(row, dict) or (entry.get("use_id") and entry["use_id"] == row.get("use_id") and row != entry):
            raise ws.WorkspaceError(f"line {number} of {path.name} does not say whether approval {ident} was used")
        if row.get("approval_id") != ident:
            continue
        if prior and str(row.get("action")).startswith("released: "):
            prior -= 1
        elif not prior and row.get("action") == entry["action"] and _same_use(row, entry):
            return True
    if prior:
        raise ws.WorkspaceError(f"{path.name} does not hold every release of approval {ident}")
    return False


@_serialize_use
def log_activity(workspace, client, entry: dict) -> None:
    ws.require_writable(workspace)
    _activity(_dirs(workspace, client), entry)


def _unreleased(workspace, client, dirs, record):
    events = changes.get_change(workspace, client, record["change"])["events"]
    uses = [e for e in events if e["kind"] == "approval_consume" and e["approval_id"] == record["id"]]
    for n in range(1, _releases(dirs, record["id"]) + 1):
        saved = _read(dirs["consumed"] / f"{record['id']}.released-{n}")
        match = next((e for e in uses if saved and _same_use(e, saved)), None)
        if (match is None or _log_time(saved.get("at")) == float("-inf")
                or saved["at"] != match.get("claimed_at", saved["at"])):
            raise ws.WorkspaceError("uncertain approval release")
        uses.remove(match)
    return uses


def _same_use(event, marker):
    return (event.get("use_id") == marker.get("use_id")
            and all(k in marker and k in event and event[k] == marker[k] for k in ("session_id", "tool_use_id")))


def _used(workspace, client, dirs, record):
    try:
        return os.path.lexists(dirs["consumed"] / record["id"]) or bool(_unreleased(workspace, client, dirs, record))
    except (OSError, ws.WorkspaceError):
        return True


def _log_use(workspace, client, record: dict, claim: dict) -> None:
    """The approval_consume event (and a grant event the approver could not write).
    Raises when the change record cannot be written."""
    events = changes.get_change(workspace, client, record["change"])["events"]
    if not any(e["kind"] == "approval_grant" and e.get("approval_id") == record["id"] for e in events):
        _log_grant(workspace, client, record)
    changes.append_approval_event(workspace, client, record["change"], "approval_consume", {
        "approval_id": record["id"], "request_id": record["request_id"], "command": record["command"],
        "command_sha256": record.get("command_sha256"), "payload_digest": record.get("payload_digest"),
        "org_alias": record["org_alias"], "org_id_18": record["org_id_18"], "org_kind": record["org_kind"],
        "approver": record.get("approver"), "approver_uid": record.get("approver_uid"),
        "approver_kind": record.get("approver_kind"), "approver_model": record.get("approver_model"),
        "delegated": record.get("delegated"), "before_state": record.get("before_state"),
        "manual_recovery": record.get("manual_recovery"), "validated_job": record.get("validated_job"),
        "granted_at": record.get("granted_at"), "expires_at": record.get("expires_at"),
        **claim})


def _binding_problem(workspace, client, record: dict) -> str:
    """The approval's change must still load, and the client's consent must still be
    usable and name the approved org ID for its alias."""
    try:
        changes.load_change(workspace, client, record.get("change"))
    except (OSError, ws.WorkspaceError):
        return "the approval's change record is missing or invalid"
    try:
        item = consent.load_consent(workspace, client)
    except (OSError, ws.WorkspaceError):
        item = None
    problems = consent.consent_problems(item, client=ws.slug_for(client))
    if problems:
        return "consent is not usable: " + "; ".join(problems)
    entry = consent.approved_org(item, record.get("org_alias"))
    if entry is None or entry.get("org_id_18") != record.get("org_id_18"):
        return "the client's consent no longer names the org ID this approval was granted for"
    if record.get("delegated") is not False and entry.get("kind") not in NONPRODUCTION:
        return "a delegated approval is never valid for a production or unknown org"
    return ""


def _use_line(record, claim):
    action = "browser window first use" if record["kind"] == "browser" else "approved write"
    return {"action": action, "approval_id": record["id"], "org_alias": record["org_alias"],
            "command": record["command"], "at": claim.get("claimed_at", claim.get("at")),
            **{k: claim[k] for k in ("session_id", "tool_use_id", "tool", "use_id") if k in claim}}


def _prior_use(workspace, client, dirs, record) -> str:
    """What earlier calls left of this approval: "available" or "used", or, when one was
    interrupted, "repaired" (its use now stands in both records) or "interrupted" (a claim
    without a use). Only a call that saved everything leaves a marker with `at`, the one a
    wrapper accepts; a repair never writes one."""
    marker = ws._inside(dirs["client"], dirs["consumed"] / record["id"])
    claim = ws._read_json(marker) if os.path.lexists(marker) else None
    if claim is not None and ("at" in claim or claim.get("repaired") is True):
        return "used"
    uses = _unreleased(workspace, client, dirs, record)
    if not uses:
        return "available" if claim is None else "interrupted"
    if len(uses) != 1 or any(uses[0].get(k) != record.get(k) for k in ("request_id", "command", "org_alias")):
        raise ws.WorkspaceError("uncertain use in change record")
    event = uses[0]
    # Before 2.0.0a30 a failed line in the log took the marker away and left the event.
    pending = {k: event[k] for k in ("use_id", "session_id", "tool_use_id", "tool") if k in event}
    prior_at = claim.get("claimed_at") if claim is not None else event["created_at"]
    pending["claimed_at"] = event.get("claimed_at", prior_at)
    if _log_time(pending["claimed_at"]) == float("-inf") or (claim is not None and (
            not _same_use(event, claim) or prior_at != pending["claimed_at"])):
        raise ws.WorkspaceError("use marker does not match the change record")
    if claim is None:
        ws._write_json(marker, pending, private=True)
    line = _use_line(record, pending)
    if not _logged(dirs, line):
        _activity(dirs, line)
    ws._atomic_replace_text(marker, json.dumps({**pending, "repaired": True}), private=True)
    return "repaired"


def _save_use(workspace, client, dirs, record, claim) -> None:
    """The use of a claimed approval in both records, then the marker that says so."""
    _log_use(workspace, client, record, claim)
    _activity(dirs, _use_line(record, claim))
    ws._atomic_replace_text(dirs["consumed"] / record["id"], json.dumps({**claim, "at": claim["claimed_at"]}),
                            private=True)


def _record_use(workspace, client, dirs, record, now, session_id, tool_use_id, **extra) -> str:
    """Claim the approval and record its use; "" or why the caller refuses the action. A
    claim stays: whoever cannot say that nothing was recorded must not offer it again."""
    marker = dirs["consumed"] / record["id"]
    claim = {"claimed_at": _iso(now), "session_id": session_id, "tool_use_id": tool_use_id,
             "use_id": secrets.token_hex(16), **extra}
    try:
        ws._write_json(marker, claim, private=True)
        _save_use(workspace, client, dirs, record, claim)
    except (OSError, ws.WorkspaceError) as exc:
        counted = "it counts as used now" if os.path.lexists(marker) else "it was not used"
        return f"the approval's use could not be recorded ({exc}); {counted}, and nothing ran"
    return ""


@_serialize_use
def consume(workspace, client, call_key, org_alias, *, config, session_id=None, tool_use_id=None,
            cwd=None, now=None) -> tuple[bool, str]:
    """Use a matching granted approval once. Returns (True, approval ID) or (False, why).
    Raises while the workspace is in maintenance (the gate then refuses the call)."""
    ws.require_writable(workspace)
    now = now if now is not None else time.time()
    slug = ws.slug_for(client)
    dirs = _dirs(workspace, client)
    reasons = []
    available = []
    for path, record in _granted(dirs):
        if record.get("call_key") != call_key or record.get("org_alias") != org_alias \
                or record.get("kind") == "browser":
            continue
        problem = _problem(record, path, config, slug, now)
        # An expired approval without a marker was never used; there is nothing to finish.
        if not problem or (problem == "approval expired" and os.path.lexists(dirs["consumed"] / record["id"])):
            try:
                prior = _prior_use(workspace, client, dirs, record)
                problem = {"available": "", "repaired": "approval already used, activity log repaired"}.get(
                    prior, "approval already used")
            except (OSError, ValueError, ws.WorkspaceError) as exc:
                problem = f"an earlier use of this approval cannot be ruled out ({exc})"
        if problem:
            reasons.append(problem)
            continue
        available.append(record)
    for record in available:
        if problem := _binding_problem(workspace, client, record):
            reasons.append(problem)
            continue
        if record["kind"] == "command":
            here = os.path.realpath(str(cwd)) if cwd is not None else None
            if here is not None and here != record.get("cwd"):
                reasons.append(f"the approval is for a command run in {record.get('cwd')}, not {here}")
                continue
        if record.get("payload_argv") and record.get("payload_check") != "wrapper":
            try:
                digest, _ = payload_digest(record["payload_argv"], Path(str(record.get("cwd"))))
            except ws.WorkspaceError as exc:
                reasons.append(f"the files this call uses cannot be checked: {exc}")
                continue
            if digest is None:
                return False, "the files this call uses are too large for the gate to check"
            if digest != record.get("payload_digest"):
                reasons.append("the files this call uses changed after the approval")
                continue
        failed = _record_use(workspace, client, dirs, record, now, session_id, tool_use_id)
        if failed:
            return False, failed
        return True, record["id"]
    return False, "; ".join(dict.fromkeys(reasons)) or "no granted approval matches this exact call"


def find_browser_approval(workspace, client, org_alias, *, config, now=None) -> dict | None:
    """A valid browser window for this org, the one granted last, with no side effect."""
    now = now if now is not None else time.time()
    slug = ws.slug_for(client)
    dirs = _dirs(workspace, client)
    for path, record in sorted(_granted(dirs), key=lambda found: _log_time(found[1].get("granted_at")), reverse=True):
        if record.get("kind") == "browser" and record.get("org_alias") == org_alias \
                and not _problem(record, path, config, slug, now) and not _binding_problem(workspace, client, record):
            return record
    return None


@_serialize_use
def note_browser_use(workspace, client, record: dict, *, tool_name=None, session_id=None, tool_use_id=None,
                     now=None) -> None:
    """Log one browser action in a window; its first use is also a change event."""
    ws.require_writable(workspace)
    now = now if now is not None else time.time()
    dirs = _dirs(workspace, client)
    prior = _prior_use(workspace, client, dirs, record)
    if prior == "available":
        failed = _record_use(workspace, client, dirs, record, now, session_id, tool_use_id, tool=tool_name)
        if failed:
            raise ws.WorkspaceError(failed)
    elif prior == "interrupted":
        # A window serves every action until it ends, so its first use is only finished here.
        claim = ws._read_json(dirs["consumed"] / record["id"])
        _save_use(workspace, client, dirs, record, claim)
    _activity(dirs, {"action": "browser", "approval_id": record["id"], "org_alias": record["org_alias"],
                     "tool": tool_name, "session_id": session_id, "tool_use_id": tool_use_id})


def active_browser_approval(workspace, client, org_alias, *, config, now=None, session_id=None,
                            tool_use_id=None) -> dict | None:
    """A valid browser window for this org, with its use logged."""
    record = find_browser_approval(workspace, client, org_alias, config=config, now=now)
    if record is not None:
        note_browser_use(workspace, client, record, session_id=session_id, tool_use_id=tool_use_id, now=now)
    return record


def require(workspace, client, org_alias, argv, *, config, cwd=None, now=None) -> tuple[bool, str]:
    """For scripts: consume the approval for this exact command before running it."""
    if not argv:
        return False, "give the exact write command after --"
    return consume(workspace, client, call_key_for_command(shlex.join(argv)), org_alias, config=config,
                   cwd=cwd if cwd is not None else os.getcwd(), now=now)


def command_words(command: str) -> tuple[str, list[str]] | None:
    """("torque" or "jsc", the words after it) for a Torque route command."""
    from . import gate as g
    try:
        words = shlex.split(command)
    except ValueError:
        return None
    if not words:
        return None
    head = g._basename(words[0])
    if head in ("torque", "jsc"):
        return head, words[1:]
    if g.PY_LAUNCHER_RE.match(head):
        module, after = g._python_module(words[1:])
        if module in g.TORQUE_MAIN_MODULES:
            return "torque", words[1 + after:]
        if module and module.startswith("jsc_revert"):
            return "jsc", words[1 + after:]
    return None


def _config(workspace) -> dict:
    return ws.load_workspace(workspace)[1]


def _consumed(dirs: dict, record: dict) -> tuple[Path, dict] | None:
    marker = dirs["consumed"] / str(record.get("id"))
    try:
        used = _read(marker)
        _epoch(used["at"])
    except (OSError, ValueError, KeyError, TypeError, ws.WorkspaceError):
        return None
    return (marker, used) if isinstance(used, dict) else None


def _authentic(workspace, client, path: Path, record: dict, used: dict, config: dict) -> bool:
    """The approval verifies (signature or owner, window at its use) and is still bound."""
    slug = ws.slug_for(client)
    return not (_problem(record, path, config, slug, _epoch(used["at"]))
                or _binding_problem(workspace, client, record))


def _exclusive(path: Path, value: dict) -> bool:
    """Create path only if it does not exist (the atomic step of every claim)."""
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        return False
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(json.dumps(value))
    return True


def _read(path: Path) -> dict | None:
    try:
        if stat.S_ISREG(path.lstat().st_mode):
            return ws._read_json(path)
    except (OSError, ws.WorkspaceError):
        return None
    return None


def _same_folder(record: dict, cwd) -> bool:
    here = os.path.realpath(str(cwd if cwd is not None else os.getcwd()))
    return record.get("cwd") is None or here == record.get("cwd")


def _wrapper_matches(workspace, client, invocation, org_alias, *, window, now, config, cwd):
    dirs = _dirs(workspace, client)
    head, words = invocation
    for path, record in _granted(dirs):
        if record.get("org_alias") != org_alias or record.get("kind") != "command":
            continue
        found = _consumed(dirs, record)
        if found is None:
            continue
        marker, used = found
        if now - _epoch(used["at"]) > window or (dirs["consumed"] / f"{record['id']}.wrapper").exists():
            continue
        if command_words(str(record.get("command"))) != (head, list(words)):
            continue
        if not _same_folder(record, cwd):
            continue
        if not _authentic(workspace, client, path, record, used, config):
            continue
        yield path, record, marker, used


def consumed_for_wrapper(workspace, client, invocation: tuple[str, list[str]], org_alias, *,
                         window=WRAPPER_WINDOW, now=None, config=None, cwd=None) -> dict | None:
    """The approval the gate consumed in the last `window` seconds for this exact
    Torque route invocation, run from the approved folder (`cwd`, default the current
    one), authenticated again, with its files checked again in full, claimed
    atomically so it serves one wrapper run."""
    ws.require_writable(workspace)
    now = now if now is not None else time.time()
    config = config if config is not None else _config(workspace)
    dirs = _dirs(workspace, client)
    for _path, record, _marker, _used in _wrapper_matches(workspace, client, invocation, org_alias,
                                                            window=window, now=now, config=config, cwd=cwd):
        if record.get("payload_argv"):
            try:
                digest, _ = payload_digest(record["payload_argv"], Path(str(record.get("cwd"))), capped=False)
            except ws.WorkspaceError:
                continue
            if digest != record.get("payload_digest"):
                continue
        # The files can be large, so they are read before the lock other sessions wait for.
        with _use_lock(workspace, client):
            if _consumed(dirs, record) and _exclusive(dirs["consumed"] / f"{record['id']}.wrapper",
                                                      {"at": _iso(now), "cwd": record.get("cwd")}):
                return record
    return None


MAX_RELEASES = 3


def _releases(dirs: dict, approval_id: str) -> int:
    pattern = re.compile(re.escape(approval_id) + r"\.released-\d+$")
    return sum(1 for p in dirs["consumed"].iterdir() if pattern.match(p.name))


def _release(dirs: dict, approval_id: str, why: str, org_alias: str) -> bool:
    """Return a consumed approval (nothing ran), keeping its markers for the record."""
    count = _releases(dirs, approval_id)
    if count >= MAX_RELEASES:
        return False
    base = dirs["consumed"] / approval_id
    for suffix in (".wrapper", ".child"):
        side = base.with_name(approval_id + suffix)
        if side.exists():
            os.replace(side, base.with_name(f"{approval_id}.released-{count + 1}{suffix.replace('.', '-')}"))
    os.replace(base, base.with_name(f"{approval_id}.released-{count + 1}"))
    try:
        _activity(dirs, {"action": f"released: {why}", "approval_id": approval_id, "org_alias": org_alias})
    except OSError:
        pass
    return True


@_serialize_use
def release_for_retry(workspace, client, invocation: tuple[str, list[str]], org_alias, *,
                      window=WRAPPER_WINDOW, now=None, config=None, cwd=None) -> bool:
    """After the wrapper could not resolve the org (nothing ran), return the approval
    the gate just consumed for this exact invocation, so the same command can be run
    again inside its window. At most three times per approval; each release is logged."""
    ws.require_writable(workspace)
    now = now if now is not None else time.time()
    config = config if config is not None else _config(workspace)
    dirs = _dirs(workspace, client)
    for _path, record, _marker, _used in _wrapper_matches(workspace, client, invocation, org_alias,
                                                            window=window, now=now, config=config, cwd=cwd):
        return _release(dirs, record["id"], "the org could not be resolved", org_alias)
    return False


PARENT_WINDOW = 1800


@_serialize_use
def authorize_child(workspace, client, approval_id, child_words: list[str]) -> None:
    """The revert executor names the one wrapper command it will start for the
    approval its own run verified (once per verified run)."""
    ws.require_writable(workspace)
    if not _valid_id(approval_id, "apr-"):
        raise ws.WorkspaceError("invalid approval ID")
    dirs = _dirs(workspace, client)
    if _read(dirs["consumed"] / f"{approval_id}.wrapper") is None:
        raise ws.WorkspaceError("the approval was not verified by the parent run")
    if not _exclusive(dirs["consumed"] / f"{approval_id}.child", {"child": list(child_words)}):
        raise ws.WorkspaceError("a child command was already named for this approval")


def _parent_state(workspace, client, approval_id, org_alias, invocation, *, window, now, config, cwd):
    if not _valid_id(approval_id, "apr-") or invocation is None:
        return None
    dirs = _dirs(workspace, client)
    path = dirs["granted"] / f"{approval_id}.json"
    record = _read(path)
    found = _consumed(dirs, record) if record else None
    wrapper = _read(dirs["consumed"] / f"{approval_id}.wrapper")
    child = _read(dirs["consumed"] / f"{approval_id}.child")
    if not found or not wrapper or not child:
        return None
    try:
        started = _epoch(wrapper["at"])
    except (KeyError, TypeError, ValueError):
        return None
    if record.get("org_alias") != org_alias or now - started > window or child.get("child") != list(invocation[1]):
        return None
    if not _same_folder(record, cwd) or not _authentic(workspace, client, path, record, found[1], config):
        return None
    return dirs, record


@_serialize_use
def approved_parent(workspace, client, approval_id, org_alias, invocation=None, *, window=PARENT_WINDOW,
                    now=None, config=None, cwd=None) -> dict | None:
    """For the wrapper the revert executor starts: the approval its parent verified in
    the last `window` seconds, authenticated again, for exactly the command the parent
    named, run from the approved folder, claimed atomically once."""
    ws.require_writable(workspace)
    now = now if now is not None else time.time()
    config = config if config is not None else _config(workspace)
    state = _parent_state(workspace, client, approval_id, org_alias, invocation, window=window, now=now,
                          config=config, cwd=cwd)
    if state is None:
        return None
    dirs, record = state
    if not _exclusive(dirs["consumed"] / f"{approval_id}.child-used", {"at": _iso(now)}):
        return None
    return record


@_serialize_use
def release_child(workspace, client, approval_id, org_alias, invocation, *, window=PARENT_WINDOW, now=None,
                  config=None, cwd=None) -> bool:
    """The revert's child could not resolve the org (nothing ran): return the parent's
    approval, so the same `torque recover` command can be run again in its window."""
    ws.require_writable(workspace)
    now = now if now is not None else time.time()
    config = config if config is not None else _config(workspace)
    state = _parent_state(workspace, client, approval_id, org_alias, invocation, window=window, now=now,
                          config=config, cwd=cwd)
    if state is None:
        return False
    dirs, record = state
    if (dirs["consumed"] / f"{approval_id}.child-used").exists():
        return False
    return _release(dirs, approval_id, "the recovery child could not resolve the org", org_alias)


def list_approvals(workspace, client, problems: list | None = None) -> list[dict]:
    """Every approval of this client. With `problems`, a file that is none is named there
    and the others are listed; without it, it raises."""
    dirs = _dirs(workspace, client, create=False)
    slug = ws.slug_for(client)
    out = []
    for path, record in _granted(dirs, inventory=True, problems=problems):
        # History includes approvals written before delegated identity fields existed.
        if (record.get("schema") != SCHEMA or record.get("client") != slug or ws.foreign_owner(record, "client", slug)
                or not _valid_id(record.get("id"), "apr-") or path.stem != record["id"]
                or not _valid_id(record.get("request_id"), "req-") or not _valid_id(record.get("change"), "chg-")
                or record.get("kind") not in KINDS or not isinstance(record.get("command"), str)
                or not record["command"].strip() or _log_time(record.get("granted_at")) == float("-inf")
                or _log_time(record.get("expires_at")) < _log_time(record["granted_at"])):
            if problems is None:
                raise ws.WorkspaceError(f"invalid approval file: {path.name}")
            problems.append(f"invalid approval file: {path.name}")
            continue
        out.append({**{k: record.get(k) for k in ("id", "request_id", "change", "kind", "command", "org_alias",
                                                  "org_kind", "granted_at", "expires_at", "approver")},
                    "used": _used(workspace, client, dirs, record)})
    return out


def list_requests(workspace, client, problems: list | None = None) -> list[dict]:
    """Every request of this client; `problems` as in list_approvals."""
    dirs = _dirs(workspace, client, create=False)
    out = []
    for path in _record_paths(dirs["requests"], "req-*.json"):
        try:
            req = load_request(workspace, client, path.stem)
            if not isinstance(req.get("command"), str) or not req["command"].strip():
                raise ws.WorkspaceError(f"invalid request file: {path.name}")
        except ws.WorkspaceError:
            if problems is None:
                raise
            problems.append(f"invalid request file: {path.name}")
            continue
        out.append({k: req.get(k) for k in ("id", "change", "kind", "command", "org_alias", "org_kind",
                                            "created_at")})
    return out


def _cutoff(since: str) -> float:
    try:
        cutoff = ws._record_datetime(since)
        if cutoff.utcoffset() is None:
            cutoff = cutoff.replace(tzinfo=timezone.utc)
        return cutoff.timestamp()
    except (TypeError, ValueError, OverflowError, OSError):
        raise ws.WorkspaceError("--since needs a real ISO date or time") from None


def _before(since: str | None, at) -> bool:
    """Compare instants. A date alone starts at midnight UTC, as in the log.
    Leave records with missing or unreadable timestamps visible for review.
    """
    if since is None or not at:
        return False
    cutoff = _cutoff(since)
    try:
        return _epoch(at) < cutoff
    except (TypeError, ValueError, OverflowError, OSError):
        return False


def _log_time(at) -> float:
    """The sort key for one approval_log row (oldest first): the row's own
    created_at parsed to an epoch, not a raw string comparison. The rows this
    function merges come from more than one writer (`_iso`, always seconds
    precision; `changes._append` and `ws._now()`, which include microseconds
    whenever the instant has any), so two ISO strings for the same second can
    disagree lexically ("...:35.303329+00:00" sorts after "...:35+00:00", a
    "." comparing greater than a "+", even when the microsecond instant came
    first): comparing the parsed instants instead keeps the sort correct
    regardless of which writer produced a row. A missing or unparseable
    timestamp sorts first, rather than raising or silently landing at the
    wrong end of the log.

    Fix round 1, item 1: `at` may be a non-string (a launch record's own
    created_at is agent-writable and untyped on disk); `datetime.fromisoformat`
    raises TypeError for a non-string argument, not ValueError. Both are
    caught, so a malformed or hostile value never crashes the sort."""
    try:
        return _epoch(at) if at else float("-inf")
    except (TypeError, ValueError, OverflowError, OSError):
        return float("-inf")


def _launch_problem_row(path: Path, message: str, approval_id=None) -> dict:
    """Fix round 1, item 1: a launch record that cannot be trusted enough to
    show as evidence at all (unreadable, not a JSON object, or missing/
    malformed required fields) is shown as this instead of being silently
    dropped or crashing the log: the row still names its kind and source, a
    `problem` field names the file and why, and every identity field is null
    rather than guessed at from untrustworthy content."""
    return {"change": None, "created_at": None, "kind": "launch", "request_id": None, "approval_id": approval_id,
            "command": None, "approver": None, "approver_uid": None, "approver_kind": None, "approver_model": None,
            "delegated": None, "via": None, "verified": False, "reason_class": None, "source": "launch record",
            "problem": f"{path.name}: {message}"}


def _launch_verified(root: Path, config: dict, slug: str, record: dict) -> bool:
    """R53: a launch row is agent-written evidence (the launching account,
    including the delegated AI path, writes its own record in
    approvals/consumed/ once it claims a binding). `verified` is true only
    when the record's own via is "binding" and the binding it names still
    passes D11's full binding verification (`launch._checked_binding`:
    `_read_binding` plus the field and date checks the claim and the gate's
    own re-check share, using this workspace's current delegate config, the
    same call-scoped seam those callers use) and the record's own approver
    fields (nonce, kind, the binding's recorded dates, the approver identity)
    still agree with what that binding currently says. A presence or probe
    launch has no binding to check against and is always false, the same
    self-account trust a15 already gave a presence launch; a forged, stale
    or non-matching binding reference is false too, never raised: an
    unverifiable launch is still shown as evidence, only marked, never
    hidden and never allowed to crash the log on malformed content."""
    from . import launch as launch_mod
    if record.get("via") != "binding" or not delegation.delegated_tier2(config):
        return False
    try:
        binding, created, expires = launch_mod._checked_binding(root, config, slug, record.get("binding_id"),
                                                                time.time())
    except (delegation.Refusal, TypeError, ValueError, KeyError, AttributeError, OSError):
        return False
    approver = {k: binding[k] for k in ("approver", "approver_uid", "approver_kind", "approver_model")}
    return not (record.get("id") != binding["id"] or not created - SKEW <= _log_time(record.get("created_at")) <= expires
               or record.get("nonce") != binding["nonce"] or record.get("kind") != binding["approver_kind"]
               or record.get("binding_created_at") != binding["created_at"]
               or record.get("binding_expires_at") != binding["expires_at"] or record.get("approver") != approver)


def approval_log(workspace, client, since: str | None = None) -> list[dict]:
    """Approval activity across the client, oldest first, for the reviewer's
    sample (spec requirements 19 and 23): change-record events (a15, plus
    approval_executed's outcome), delegated decisions not yet reflected in a
    change record, launches and workspace setup steps. Every row carries
    approver_kind, approver_uid, approver_model, delegated, reason_class and
    its source: "change record", "decision file", "launch record" or
    "workspace setup". `since` (F24) filters every row type by its own
    timestamp.

    A decision file is trusted only the way the gate itself would trust it: a
    grant is shown only when it passes the same authenticity checks the gate
    applies before consuming one (`_authentic_grant`: record shape, ownership,
    R46 on the workspace's control files, the delegated-identity rule), so a
    forged, unowned or malformed file under approvals/granted/ is never shown
    as an approver's decision, exactly as it could never be consumed; a
    denial is read only through `delegated_denials`, which raises rather than
    silently reporting none on an R46 violation or an unreadable denial file,
    so an untrustworthy "no denials" state is never mistaken for "nothing was
    denied" here either (the exception is not caught; it reaches the caller
    the same way every other reader of approvals/denied/ in this module
    lets it).

    A launch record is agent-written evidence, not a decision (fix round 1):
    it is always shown, never excluded for being unverifiable, but a launch
    row also carries `via` and `verified` (R53), true only for a `binding`
    launch whose binding still checks out and whose recorded fields still
    agree with it; `delegated` reflects `via == "binding"`, not the launch's
    kind (a human delegate's binding-based launch is still delegated). A
    `.launch` file this function cannot trust enough to show as a launch at
    all (unreadable, not a JSON object, or missing/malformed required
    fields) becomes a `problem` row instead of raising or vanishing: the row
    still names its kind and source, `problem` names the file and why, and
    the rest of the log (grants, denials, other launches, setup steps)
    renders normally around it."""
    from . import launch
    root, config = ws.load_workspace(workspace)
    slug = ws.slug_for(client)
    if since is not None:
        _cutoff(since)
    rows = []
    for change in changes.list_changes(workspace, client):
        item = changes.get_change(workspace, client, change["id"])
        jobs = [e for e in item["events"] if e["kind"] == "metadata_observation"]
        for event in item["events"]:
            if event["kind"] not in changes.APPROVAL_KINDS and event["kind"] != changes.BEFORE_STATE_KIND:
                continue
            if _before(since, event["created_at"]):
                continue
            row = {"change": change["id"], **{k: event.get(k) for k in (
                "created_at", "kind", "request_id", "approval_id", "command", "org_alias", "org_id_18", "org_kind",
                "approver", "approver_kind", "session_id", "tool_use_id", "reason")},
                   "approver_uid": event.get("approver_uid"), "approver_model": event.get("approver_model"),
                   "delegated": event.get("delegated"), "reason_class": event.get("reason_class"),
                   "source": "change record"}
            if event["kind"] == "approval_consume":
                # Linked only by job ID (the validated job a quick deploy promotes); other
                # observations on the org after the use are listed as unlinked.
                row["validated_job"] = event.get("validated_job")
                row["later_observations"] = [
                    {"job_id": j.get("job_id"), "result": j.get("result"),
                     "linked": bool(event.get("validated_job")) and j.get("job_id") == event.get("validated_job")}
                    for j in jobs
                    if j.get("target_org") == event.get("org_alias")
                    and _epoch(j["created_at"]) >= _epoch(event["created_at"])]
            elif event["kind"] == "approval_executed":
                # R52 (F46): outcome and exit_status, for this kind only; every
                # other kind's rows keep exactly their a15 keys and values.
                row["outcome"] = event.get("outcome")
                row["exit_status"] = event.get("exit_status")
            rows.append(row)
    dirs = _dirs(workspace, client, create=False)
    logged = {r.get("approval_id") for r in rows if r["kind"] == "approval_grant"}
    for path, record in _granted(dirs):
        if not record.get("delegated") or not _valid_id(record.get("id"), "apr-") or record["id"] in logged:
            continue
        if _before(since, record.get("granted_at")):
            continue
        if not _authentic_grant(path, record, config, slug):
            # Never shown as an approver's grant unless it passes the same
            # authenticity checks the gate itself applies before consuming
            # one: a forged, unowned or malformed file falls through exactly
            # as if it were not there, the same as a grant the gate refuses.
            continue
        rows.append({"change": record.get("change"), "created_at": record.get("granted_at"),
                     "kind": "approval_grant", "request_id": record.get("request_id"),
                     "approval_id": record.get("id"), "command": record.get("command"),
                     "org_alias": record.get("org_alias"), "org_id_18": record.get("org_id_18"),
                     "org_kind": record.get("org_kind"), "approver": record.get("approver"),
                     "approver_uid": record.get("approver_uid"), "approver_kind": record.get("approver_kind"),
                     "approver_model": record.get("approver_model"), "delegated": True,
                     "reason_class": None, "source": "decision file"})
    for denial in delegated_denials(workspace, client, config=config):
        if _before(since, denial.get("denied_at")):
            continue
        rows.append({"change": denial.get("change"), "created_at": denial.get("denied_at"), "kind": "approval_deny",
                     "request_id": denial.get("request_id"), "approval_id": None, "command": None,
                     "reason": denial.get("reason"), "reason_class": denial.get("reason_class"),
                     "approver": denial.get("approver"), "approver_uid": denial.get("approver_uid"),
                     "approver_kind": denial.get("approver_kind"), "approver_model": denial.get("approver_model"),
                     "delegated": True, "source": "decision file"})
    for path in _record_paths(dirs["consumed"], "*.launch"):
        # Fix round 1, item 1: every step below reads content the launching
        # account (which, for a delegated AI launch, is the agent) wrote.
        # Nothing here may raise; a file that cannot be trusted enough to
        # show as a launch at all becomes a problem row instead.
        record = _read(path)
        if not isinstance(record, dict):
            rows.append(_launch_problem_row(path, "not a readable JSON object"))
            continue
        kind = record.get("kind")
        if kind == "probe":
            continue
        if (record.get("schema") != launch.LAUNCH_SCHEMA or record.get("client") != slug
                or not isinstance(record.get("workspace"), str) or not launch.LAUNCH_ID.fullmatch(path.stem)
                or record.get("id") != path.stem or kind not in ("human", "ai")
                or record.get("via") not in ("binding", "presence")):
            rows.append(_launch_problem_row(path, "invalid or misplaced launch record"))
            continue
        created_at = record.get("created_at")
        if _log_time(created_at) == float("-inf"):
            rows.append(_launch_problem_row(path, "missing or malformed created_at", path.stem))
            continue
        if _before(since, created_at):
            continue
        # The folder was renamed or moved since, or typed in another case; or the file is another workspace's.
        here = record["workspace"] == str(root)
        approver = record.get("approver")
        approver = approver if here and isinstance(approver, dict) else {}
        rows.append({"change": None, "created_at": created_at, "kind": "launch",
                     "request_id": None, "approval_id": record.get("id"), "command": None,
                     "approver": approver.get("approver"), "approver_uid": approver.get("approver_uid"),
                     "approver_kind": kind if kind == "human" else approver.get("approver_kind"),
                     "approver_model": approver.get("approver_model"),
                     # F8: delegated reflects via, not kind (a human delegate's binding-based
                     # launch is still a delegated one; only via: presence is the a15 self-
                     # account, non-delegated case).
                     "delegated": record.get("via") == "binding", "via": record.get("via"),
                     # R53: agent-written evidence; verified only for a binding launch whose
                     # binding still checks out and whose fields still agree with it.
                     "verified": here and _launch_verified(root, config, slug, record),
                     "reason_class": None, "source": "launch record",
                     "problem": None if here else f"{path.name}: recorded when the workspace had another path; "
                                                  "the file names the account"})
    for step in delegation.setup_steps(root, slug):
        if _before(since, step.get("at")):
            continue
        rows.append({"change": None, "created_at": step.get("at"), "kind": "setup", "request_id": None,
                     "approval_id": None, "command": step["step"], "approver": step.get("account"),
                     "approver_uid": step.get("uid"), "approver_kind": step.get("kind"),
                     "approver_model": step.get("model"), "delegated": step.get("via") == "delegate",
                     "reason_class": None, "source": "workspace setup"})
    return sorted(rows, key=lambda r: _log_time(r["created_at"]))


def decision(workspace, client, request_id, *, now=None, config=None) -> tuple[str, dict]:
    """Where a request stands, for the waiter (task D10, spec requirement 21) and
    any other read-only caller: `granted`, `denied`, `expired` or `pending`.
    Read-only throughout, so the agent account can run it directly: nothing here
    claims, consumes or writes a file (no `_claim`, no `_activity`, no grant or
    denial is ever created).

    A denial always wins over a grant, and is trusted only through the same two
    fail-closed readers everything else in this module uses: the delegated
    approver's file (`_delegated_denial`, which runs R46 and raises
    `delegation.Refusal` on an unreadable/malformed denial file or a workspace
    whose control files could have been forged by the approver account, rather
    than silently reporting "no denial") and the consultant's own change-record
    `approval_deny` event. Neither is a bare file existence check.

    A grant is trusted only when it passes the exact authenticity checks the
    gate applies before consuming it (`_problem`): record shape, ownership,
    R46 on the workspace's control files and folders, and the signature or
    delegated-identity rule. A record that merely sits in approvals/granted/
    but fails any of those (forged, unowned, malformed, wrong client) is never
    read as granted; it falls through exactly as if it were not there.

    F11 / R47 (fix round 1): a request whose own REQUEST_TTL plus SKEW has
    passed with no surviving, unused grant is `expired`, the same tolerance the
    grant path itself gives a request (`_grant_delegated` accepts a request up
    to SKEW seconds in the future and refuses only past `created + REQUEST_TTL
    + SKEW`), so the waiter never calls a request expired while the grant path
    could still accept and grant it. A genuine grant whose own TTL expired
    unused is `expired` too. A grant that was used before it expired is still
    `granted` (it happened), even if it has since expired.

    Reads only approvals bound to this exact `request_id`; a grant or denial
    for a different request in the same client is skipped, never reported."""
    now = now if now is not None else time.time()
    config = config if config is not None else _config(workspace)
    req = load_request(workspace, client, request_id)
    slug = ws.slug_for(client)
    denial = _delegated_denial(workspace, client, request_id)
    if denial:
        return "denied", {k: denial.get(k) for k in ("id", "reason_class", "reason", "approver", "approver_kind",
                                                       "approver_model", "denied_at")}
    events = changes.get_change(workspace, client, req["change"])["events"]
    owner = next((e for e in events if e["kind"] == "approval_deny" and e.get("request_id") == request_id), None)
    if owner:
        return "denied", {"reason_class": "owner-denied", "reason": owner.get("reason"),
                          "approver": owner.get("approver"), "approver_kind": "human"}
    dirs = _dirs(workspace, client, create=False)
    expired = False
    for path, record in _granted(dirs):
        if record.get("request_id") != request_id:
            continue
        problem = _problem(record, path, config, slug, now)
        if problem and problem != "approval expired":
            continue
        used = _used(workspace, client, dirs, record)
        if problem == "approval expired" and not used:
            expired = True
            continue
        return "granted", {"approval_id": record["id"], "expires_at": record["expires_at"], "used": used,
                           "approver": record.get("approver"), "approver_kind": record.get("approver_kind")}
    created = req.get("created_at")
    # R47 (fix round 1): + SKEW matches the grant path's own tolerance for a
    # request's age (_grant_delegated refuses only past created + REQUEST_TTL +
    # SKEW), so the waiter never reports "expired" for a request the grant path
    # could still accept and grant.
    if expired or (created and now > _epoch(created) + REQUEST_TTL + SKEW):
        return "expired", {"why": "the approval's window ended unused" if expired else "the request is older "
                                                                                      "than one hour"}
    return "pending", {}


def wait_for_decision(workspace, client, request_id, seconds, *, poll=1.0, clock=time.time,
                      sleep=time.sleep) -> tuple[str, dict]:
    """Bounded polling for `decision()` (spec requirement 21): an unattended agent
    session waiting on a pending request gets `granted`, `denied` or `expired`
    as soon as `decision()` reports one; a still-`pending` request is checked
    again, no more often than every `poll` seconds, until `seconds` have
    elapsed, then `timeout`. Never a busy loop: every `sleep` call between reads
    is for a strictly positive duration (the deadline check above it already
    returns before `sleep` could ever be asked for zero or a negative wait), and
    the loop only ever re-reads `decision()`, never writes anything.

    Raises `ws.WorkspaceError` for `seconds` outside 0 to WAIT_MAX (a usage
    error, not one of `granted`/`denied`/`expired`/`timeout`). Propagates
    `delegation.Refusal` from `decision()` unchanged: an R46 violation or an
    unreadable denial file is not a decision this function can make, so it is
    not silently folded into `pending` or `timeout`; see
    `cli_approval._status` for how `approval status --wait` turns that into
    its own exit 2 rather than any of WAIT_CODES."""
    if type(seconds) is not int or not 0 <= seconds <= WAIT_MAX:
        raise ws.WorkspaceError(f"--wait takes 0 to {WAIT_MAX} seconds")
    if not poll > 0:
        raise ws.WorkspaceError("poll must be positive")
    deadline = clock() + seconds
    while True:
        state, detail = decision(workspace, client, request_id, now=clock())
        if state != "pending":
            return state, detail
        if (remaining := deadline - clock()) <= 0:
            return "timeout", {"waited_seconds": seconds}
        sleep(min(poll, remaining))
