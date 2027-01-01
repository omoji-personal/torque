"""Upgrade a workspace without the per-file merge: shipped files are build output, local edits live in an overlay.

An opt-in path beside `template_updates` (optional; docs/workspace-upgrades.md, "Upgrade without a merge"):

  torque workspace upgrade W --overlay [--dry-run]   classify, then write (or only print the plan)
  torque workspace upgrade W --overlay-rollback      put back everything the last overlay run wrote

One precedence rule for every path P in a managed folder: P holds overlay/P when the overlay has it, else the
build output when Torque ships P, else whatever local file is already there (untouched). A local edit of a shipped
file is copied into the overlay and applied back at P, so its bytes never leave the path a host loads: no rule is
switched off by being moved aside. The overlay and the build folder mirror the host folders without the leading dot
(`.claude/rules/x.md` is `overlay/claude/rules/x.md`), so no host reads either of them as one of its own folders.
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import stat
from uuid import uuid4

from . import __version__
from . import template_updates as tu
from . import workspace as ws

OVERLAY = "overlay"
BUILD = ".torque/build"
STATE = ".torque/overlay.json"
RUNS = ".torque/overlay-runs"
LOCK = ".torque/templates.lock"
FLOOR = "floor/AGENTS-floor.md"
_STATE_SCHEMA = "torque.overlay-state/1"
_RUN_SCHEMA = "torque.overlay-run/1"
REPORT_SCHEMA = "torque.overlay-upgrade/1"
# The host folders Torque writes into; the overlay may hold files under these only.
MANAGED = (".claude/commands", ".claude/rules", ".claude/skills", ".claude/agents",
           ".agents/skills", ".agents/rules", ".agents/agents")


def mirror(path: str) -> str:
    """A host path as it sits in the overlay or the build folder: without the leading dot."""
    return path[1:] if path.startswith(".") else path


def unmirror(path: str) -> str | None:
    """The host path of an overlay or build-folder path; None when it is not under a managed folder."""
    host = "." + path
    return host if any(host.startswith(folder + "/") for folder in MANAGED) else None


def _walk(root: Path, folder: str, warnings: list) -> list[str]:
    """Regular files under `folder` (workspace-relative, `/`-separated). A symlink is skipped with a warning."""
    base = root / folder
    if ws.is_link(base):
        warnings.append(f"{folder} is a symlink or junction; skipped")
        return []
    if not base.is_dir():
        return []
    def failed(exc: OSError):
        raise ws.WorkspaceError(f"Cannot list {folder}: {exc.filename or base}") from exc

    found = []
    for current, dirs, files in os.walk(base, followlinks=False, onerror=failed):
        here = Path(current)
        for name in list(dirs):
            if ws.is_link(here / name):
                warnings.append(f"{(here / name).relative_to(root).as_posix()} is a symlink or junction; skipped")
                dirs.remove(name)
        for name in files:
            item = here / name
            relative = item.relative_to(root).as_posix()
            if item.is_symlink() or not item.is_file():
                warnings.append(f"{relative} is not a regular file; skipped")
            elif not name.startswith(".torque-update-") and not re.fullmatch(r"\.tq[0-9a-f]{8}", name):
                found.append(relative)
    return sorted(found)


def _sha(contents: bytes | None) -> str | None:
    return None if contents is None else tu._hash(contents)


def _same(a: bytes | None, b: bytes | None) -> bool:
    """Compare like the ordinary updater, ignoring line endings and a UTF-8 signature."""
    return a is not None and b is not None and tu._lf(a) == tu._lf(b)


def _load_state(raw: bytes | None) -> dict:
    if raw is None:
        return {"applied": {}, "floor": None}
    try:
        value = json.loads(raw, object_pairs_hook=ws._unique_json_object)
        if value.get("schema") != _STATE_SCHEMA or not isinstance(value.get("applied"), dict):
            raise ValueError("schema")
        for path, digest in value["applied"].items():
            if not _safe_relative(path) or unmirror(mirror(path)) != path or not re.fullmatch("[a-f0-9]{64}", digest):
                raise ValueError("invalid applied file")
        if value.get("floor") is not None and not re.fullmatch("[a-f0-9]{64}", value["floor"]):
            raise ValueError("invalid floor")
        return {"applied": dict(value["applied"]), "floor": value.get("floor")}
    except (ValueError, TypeError, AttributeError, RecursionError) as exc:
        raise ws.WorkspaceError(f"invalid {STATE}; preserve it and repair or remove it before an overlay upgrade") from exc


class _Plan:
    """Rows for the report and the writes that carry them out: (path, new bytes or None to remove, bytes read)."""

    def __init__(self, root_fd):
        self.root_fd = root_fd
        self.rows: list[dict] = []
        self.writes: dict[str, tuple[bytes | None, bytes | None]] = {}
        self.read_cache: dict[str, bytes | None] = {}

    def read(self, path: str) -> bytes | None:
        if path not in self.read_cache:
            self.read_cache[path] = tu._read(self.root_fd, path)
        return self.read_cache[path]

    def write(self, path: str, contents: bytes | None) -> None:
        current = self.read(path)
        if contents == current:
            return
        self.writes[path] = (contents, current)

    def row(self, path: str, action: str, **details) -> dict:
        row = {"path": path, "action": action, **details}
        self.rows.append(row)
        return row


def _excluded() -> frozenset[str]:
    """Rule files `workspace ai-access` owns: never captured, applied or removed here."""
    return ws.mode_rule_paths() | {ws._CONNECTED_RULE_PATH}


def _plan(root: Path, root_fd, mode: str) -> tuple[_Plan, dict]:
    bundle = tu._bundled(mode)
    plan = _Plan(root_fd)
    warnings: list[str] = []
    manifest = tu._load_manifest(plan.read(tu.MANIFEST))["files"]
    state = _load_state(plan.read(STATE))
    excluded = _excluded() - set(bundle)

    previous_build = {}
    for relative in _walk(root, BUILD, warnings):
        inner = relative[len(BUILD) + 1:]
        host = unmirror(inner)
        if host is not None:
            previous_build[host] = relative
    overlay = {}
    for relative in _walk(root, OVERLAY, warnings):
        inner = relative[len(OVERLAY) + 1:]
        if inner == FLOOR:
            continue
        host = unmirror(inner)
        if host is None:
            warnings.append(f"{relative} is not under a folder a host loads ({', '.join(mirror(f) for f in MANAGED)}); "
                            "ignored")
        elif host in excluded:
            warnings.append(f"{relative} is a rule of an AI access mode this workspace is not in (or one "
                            "`workspace ai-access` writes); not applied")
        else:
            overlay[host] = relative

    renames = tu._renames()

    def bases(path: str) -> set[str]:
        """Hashes of the shipped text this path was last given: its manifest record, the previous build copy,
        and for an old Claude Code recipe name, what versions up to 2.0.0a21 installed there."""
        found = set()
        if path in manifest:
            found.add(manifest[path]["sha256"])
        if path in previous_build:
            found.add(_sha(tu._lf(plan.read(previous_build[path]))))
        if path in renames and tu._previous_copy(path) is not None:
            found.add(tu._hash(tu._previous_copy(path)))
        return found - {None}

    def unmodified(path: str, local: bytes) -> bool:
        return tu._hash(tu._lf(local)) in bases(path)

    applied: dict[str, str] = {}

    def from_overlay(path: str, shipped: bytes | None) -> None:
        source = overlay[path]
        held, local = plan.read(source), plan.read(path)
        if held is None:
            raise ws.WorkspaceError(f"{source} disappeared during the overlay upgrade. Check it and retry.")
        if _same(local, held):
            plan.row(path, "applied", overlay=source)
            applied[path] = _sha(local)
        elif (local is None or _sha(local) == state["applied"].get(path)
              or (shipped is not None and _same(local, shipped)) or unmodified(path, local)):
            plan.write(path, held)
            plan.row(path, "reapplied", overlay=source,
                     reason="missing" if local is None else "overlay_edited" if path in state["applied"]
                     else "shipped_text_at_path")
            applied[path] = _sha(held)
        else:
            _check_capture(path, source, held, state["applied"].get(path))
            plan.write(source, local)
            plan.row(path, "captured", overlay=source, reason="edited_since_last_run")
            applied[path] = _sha(local)
        if path.startswith(".agents/rules/"):
            final = plan.writes[source][0] if source in plan.writes else held
            header = tu._lf(final or b"").split(b"\n---\n", 1)[0]
            if not header.startswith(b"---\n") or b"\ntrigger:" not in b"\n" + header[4:]:
                warnings.append(f"{source} has no `trigger:` header: Antigravity discards a rule without one")

    def dropped(path: str, local: bytes | None) -> bool:
        """The overlay held this path on the last run and its file was deleted since: take the shipped text."""
        return (path in state["applied"] and path not in overlay and local is not None
                and _sha(local) == state["applied"][path]
                and plan.read(OVERLAY + "/" + mirror(path)) is None)

    # Shipped paths.
    for path, (contents, source) in sorted(bundle.items()):
        plan.write(BUILD + "/" + mirror(path), contents)
        if path in overlay:
            from_overlay(path, contents)
            continue
        local = plan.read(path)
        if dropped(path, local):
            plan.write(path, contents)
            plan.row(path, "dropped", reason="overlay_file_deleted")
        elif _same(local, contents):
            plan.row(path, "current")
        elif local is None:
            plan.write(path, contents)
            plan.row(path, "added")
        elif unmodified(path, local):
            plan.write(path, contents)
            plan.row(path, "replaced")
        else:
            target = OVERLAY + "/" + mirror(path)
            plan.write(target, local)
            known = bases(path)
            plan.row(path, "moved", overlay=target, reason="edited" if known else "no_record",
                     shipped_changed=(tu._hash(contents) not in known) if known else None)
            applied[path] = _sha(local)

    # Paths Torque shipped before and no longer ships.
    previous = (set(manifest) | set(previous_build) | set(renames)) - set(bundle) - excluded
    for path in sorted(previous):
        if path in previous_build:
            plan.write(previous_build[path], None)
        if path in overlay:
            from_overlay(path, None)
            continue
        local = plan.read(path)
        if local is None:
            continue
        if dropped(path, local) or unmodified(path, local):
            plan.write(path, None)
            plan.row(path, "removed", reason="overlay_file_deleted" if dropped(path, local) else "no_longer_shipped")
        else:
            target = OVERLAY + "/" + mirror(path)
            plan.write(target, local)
            plan.row(path, "moved", overlay=target, reason="no_longer_shipped", shipped_changed=None)
            applied[path] = _sha(local)

    # Overlay files at paths Torque does not ship (firm and client additions placed in the overlay).
    for path in sorted(set(overlay) - set(bundle) - previous):
        from_overlay(path, None)
    # Additions the overlay held last run whose overlay file was deleted.
    for path in sorted(set(state["applied"]) - set(overlay) - set(bundle) - previous):
        local = plan.read(path)
        if dropped(path, local):
            plan.write(path, None)
            plan.row(path, "removed", reason="overlay_file_deleted")

    # Local files in the managed folders that none of the above names: left where they are.
    named = set(bundle) | previous | set(overlay) | set(state["applied"])
    for folder in MANAGED:
        for path in _walk(root, folder, warnings):
            if path in named:
                continue
            plan.row(path, "mode_rule" if path in _excluded() else "local")

    floor = _plan_floor(plan, state)
    claude_md = _plan_claude_md(plan)

    # The manifest in step with the build output, so today's merge still works after an overlay run.
    kept = {path: entry for path, entry in manifest.items() if path in excluded}
    files = {**kept, **{path: {"sha256": tu._hash(contents), "version": __version__}
                        for path, (contents, _source) in bundle.items()}}
    next_manifest = {"schema": tu._SCHEMA, "files": {k: v for k, v in files.items() if not tu._derived(k)}}
    derived = {k: v for k, v in files.items() if tu._derived(k)}
    if derived:
        next_manifest[tu._DERIVED_SECTION] = derived
    plan.write(tu.MANIFEST, (json.dumps(next_manifest, indent=2, sort_keys=True) + "\n").encode())
    if any(plan.writes) or plan.read(STATE) is not None:
        new_state = {"schema": _STATE_SCHEMA, "applied": dict(sorted(applied.items())), "floor": floor.pop("_state")}
        plan.write(STATE, (json.dumps(new_state, indent=2, sort_keys=True) + "\n").encode())
    else:
        floor.pop("_state")
    return plan, {"floor": floor, "claude_md": claude_md, "warnings": warnings}


def _check_capture(path: str, source: str, held: bytes, previous: str | None) -> None:
    """Capture an edit only when the overlay still has the last applied bytes, allowing line endings."""
    lf = tu._lf(held)
    if previous not in (_sha(held), _sha(lf), _sha(lf.replace(b"\n", b"\r\n"))):
        raise ws.WorkspaceError(f"Both {path} and {source} have local edits. Compare them and keep the "
                                "edits you want in both files before retrying the overlay upgrade.")


def _splice(text: str, span: tuple[int, int], block: str) -> str:
    """`text` with the block between its markers replaced by `block` (LF text), in the file's line endings."""
    start, end = span
    if "\r\n" in text:
        block = block.replace("\n", "\r\n")
    return text[:start] + block + text[end:]


def _plan_floor(plan: _Plan, state: dict) -> dict:
    """The Torque block in AGENTS.md under the same precedence: overlay/floor/AGENTS-floor.md when it exists, else
    the shipped block. An edited block is kept and copied into the overlay; text outside the markers is never
    changed. Cases without a block (missing file, no markers, damaged markers, the text of an earlier init) are
    handled as today's upgrade handles them (workspace.floor_splice)."""
    shipped, version = ws.floor_block()
    plan.write(BUILD + "/" + FLOOR, shipped.encode("utf-8"))
    block = shipped.rstrip("\n")
    overlay_path = OVERLAY + "/" + FLOOR
    held = plan.read(overlay_path)
    if held is not None:
        try:
            overlay_block = tu._lf(held).decode("utf-8").rstrip("\n")
        except UnicodeDecodeError as exc:
            raise ws.WorkspaceError(f"{overlay_path} must be UTF-8 text") from exc
        if ws.floor_state(overlay_block)["span"] != (0, len(overlay_block)):
            raise ws.WorkspaceError(f"{overlay_path} must contain one complete Torque block with its markers")
    previous = plan.read(BUILD + "/" + FLOOR)
    previous_block = None if previous is None else tu._lf(previous).decode("utf-8", "replace").rstrip("\n")
    row = {"path": "AGENTS.md", "version": version, "_state": None}
    raw = plan.read("AGENTS.md")
    try:
        text = None if raw is None else raw.decode("utf-8")
    except UnicodeDecodeError:
        return {**row, "status": "unreadable"}
    today = ws.floor_splice(text)
    if today["status"] not in ("current", "edited", "replaced"):
        # added, legacy, appended, damaged: no block of the consultant's to keep.
        if today["text"] is not None and today["status"] != "damaged":
            if held is not None:
                base = today["text"]
                plan.write("AGENTS.md", _splice(base, ws.floor_state(base)["span"], overlay_block).encode("utf-8"))
                return {**row, "status": "reapplied", "overlay": overlay_path,
                        "own_text": today["own_text"], "_state": _sha(overlay_block.encode())}
            plan.write("AGENTS.md", today["text"].encode("utf-8"))
        return {**row, "status": today["status"], "problem": today.get("problem"),
                "own_text": today.get("own_text", False)}
    found = ws.floor_state(text)
    local = text[found["span"][0]:found["span"][1]].replace("\r\n", "\n")
    row.update(previous_version=found["version"], own_text=found["own_text"])
    if held is not None:
        if local == overlay_block:
            return {**row, "status": "applied", "overlay": overlay_path, "_state": _sha(overlay_block.encode())}
        if local in (block, previous_block) or _sha(local.encode()) == state.get("floor"):
            plan.write("AGENTS.md", _splice(text, found["span"], overlay_block).encode("utf-8"))
            return {**row, "status": "reapplied", "overlay": overlay_path, "_state": _sha(overlay_block.encode())}
        _check_capture("AGENTS.md", overlay_path, overlay_block.encode(), state.get("floor"))
        plan.write(overlay_path, (local + "\n").encode("utf-8"))
        return {**row, "status": "captured", "overlay": overlay_path, "_state": _sha(local.encode())}
    if state.get("floor") and _sha(local.encode()) == state["floor"]:
        plan.write("AGENTS.md", _splice(text, found["span"], block).encode("utf-8"))
        return {**row, "status": "dropped"}
    if local == block:
        return {**row, "status": "current"}
    if previous_block is not None and local == previous_block:
        plan.write("AGENTS.md", _splice(text, found["span"], block).encode("utf-8"))
        return {**row, "status": "replaced"}
    if previous_block is None and found["version"] != version:
        plan.write("AGENTS.md", _splice(text, found["span"], block).encode("utf-8"))
        return {**row, "status": "replaced", "reason": "no_record_older_version"}
    plan.write(overlay_path, (local + "\n").encode("utf-8"))
    return {**row, "status": "moved", "overlay": overlay_path, "_state": _sha(local.encode())}


def _plan_claude_md(plan: _Plan) -> dict | None:
    raw = plan.read("CLAUDE.md")
    if raw is None:
        return None
    text = tu._lf(raw).decode("utf-8", "replace")
    if text in ws.LEGACY_CLAUDE_NOTES:
        plan.write("CLAUDE.md", ws.CLAUDE_NOTES.encode("utf-8"))
        return {"status": "update"}
    return None if tu._imports_agents(text) else {"status": "no_import"}


def _missing_dirs(root: Path, paths) -> list[str]:
    """Folders that writing `paths` would create, shallowest first."""
    found: list[str] = []
    for path in paths:
        parts = path.split("/")[:-1]
        for depth in range(1, len(parts) + 1):
            folder = "/".join(parts[:depth])
            if folder not in found and not (root / folder).exists():
                found.append(folder)
    return sorted(found, key=lambda folder: (folder.count("/"), folder))


def _write_snapshot(root: Path, run_id: str, plan: _Plan, created_dirs: list[str], created_files: list[str]) -> Path:
    folder = root / RUNS / (".pending-" + run_id)
    for part in (root / ".torque", root / RUNS):
        if ws.is_link(part):
            raise ws.WorkspaceError(f"{part.relative_to(root).as_posix()} must be a real folder, not a symlink")
    ws.private_folder(folder.parent)
    folder.mkdir(mode=0o700)
    (folder / "before").mkdir(mode=0o700)
    entries = []
    for number, (path, (new, old)) in enumerate(sorted(plan.writes.items())):
        entry = {"path": path, "before_sha256": _sha(old), "after_sha256": _sha(new), "before": None}
        if old is not None:
            name = f"before/{number:05d}"
            with os.fdopen(ws.create_private(folder / name), "wb") as stream:
                stream.write(old)
            entry["before"] = name
        entries.append(entry)
    record = {"schema": _RUN_SCHEMA, "id": run_id, "torque_version": __version__,
              "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
              "entries": entries, "created_dirs": created_dirs, "created_files": created_files, "complete": False}
    with os.fdopen(ws.create_private(folder / "run.json"), "w", encoding="utf-8") as stream:
        json.dump(record, stream, indent=2)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
    return folder.rename(root / RUNS / run_id)


def _finish_snapshot(folder: Path, failed: list[str]) -> None:
    record = ws._read_json(ws._inside(folder, folder / "run.json"))
    record.update(complete=True, failed=failed)
    ws._atomic_replace_text(folder / "run.json", json.dumps(record, indent=2) + "\n", private=True)


def upgrade(workspace, *, dry_run: bool = False) -> dict:
    """Classify every managed file (module docstring), then write the result, or only report it with `dry_run`.
    A real run first saves the previous bytes of everything it writes (`rollback` restores them)."""
    if ws.is_link(Path(workspace).expanduser()):
        raise ws.WorkspaceError("workspace root must not be a symlink or junction")
    root, config = ws.load_workspace(workspace)
    mode = ws.access_mode(config)
    torque_existed = (root / ".torque").exists()
    lock_existed = (root / LOCK).exists()
    root_fd = tu._open_root(root)
    run_id = None
    failed: list[str] = []
    try:
        with tu._locked(root_fd, dry_run):
            plan, extra = _plan(root, root_fd, mode)
            if not dry_run and plan.writes:
                run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid4().hex[:8]
                created_dirs = _missing_dirs(root, [*plan.writes, f"{RUNS}/{run_id}/run.json"])
                if not torque_existed and ".torque" not in created_dirs:
                    created_dirs.insert(0, ".torque")
                created_files = [] if lock_existed else [LOCK]
                snapshot = _write_snapshot(root, run_id, plan, created_dirs, created_files)
                # Do not adopt a new baseline for an edit that failed to reach the other copy.
                tracking = (STATE, tu.MANIFEST)
                for path in sorted(plan.writes, key=lambda name: (name in tracking, name)):
                    if failed and path in tracking:
                        failed.append(path)
                        continue
                    new, old = plan.writes[path]
                    done = tu._remove(root_fd, path, old) if new is None else tu._publish(root_fd, path, new, old)
                    if not done:
                        failed.append(path)
                _finish_snapshot(snapshot, failed)
    finally:
        tu._close_root(root_fd)
    written = sorted(plan.writes.keys() - set(failed))
    rows = [row for row in plan.rows if row["path"] not in failed and row.get("overlay") not in failed]
    if "AGENTS.md" in failed or OVERLAY + "/" + FLOOR in failed:
        extra["floor"]["status"] = "failed"
    if "CLAUDE.md" in failed:
        extra["claude_md"] = {"status": "failed"}
    counts = Counter(row["action"] for row in rows)
    return {"schema": REPORT_SCHEMA, "workspace": str(root), "dry_run": dry_run, "package_version": __version__,
            "mode": mode, "run": run_id, "rows": rows, "counts": dict(counts),
            "from_overlay": sum(counts[key] for key in ("moved", "applied", "reapplied", "captured")),
            "writes": len(written), "write_paths": written, "failed": failed, **extra}


def _safe_relative(path) -> bool:
    """A workspace-relative path a run record may name: `/`-separated, no empty, `.` or `..` part, not absolute."""
    return (isinstance(path, str) and path and "\0" not in path and not path.startswith("/")
            and (os.name != "nt" or ("\\" not in path and ":" not in path))
            and all(part not in ("", ".", "..") for part in path.split("/")))


def _runs(root: Path) -> list[Path]:
    base = root / RUNS
    if ws.is_link(base) or not base.is_dir():
        return []
    # A folder without run.json is an upgrade that stopped while it saved the earlier files. It had
    # changed nothing yet, so it is not a run and does not stand in the way of the one before it.
    times = {}
    for item in base.iterdir():
        if item.name.startswith(".pending-") or ws.is_link(item):
            continue
        try:
            if not stat.S_ISDIR(item.stat().st_mode):
                continue
            info = (item / "run.json").lstat()
        except FileNotFoundError:
            continue
        if not stat.S_ISREG(info.st_mode):
            raise ws.WorkspaceError(f"{item}/run.json must be a regular file without links")
        times[item] = (item.name.split("-", 1)[0], info.st_mtime_ns)
    runs = sorted(times, key=times.get)
    if len(runs) > 1 and times[runs[-1]] == times[runs[-2]]:
        last = _newest_tied([item for item in runs if times[item] == times[runs[-1]]])
        runs.remove(last)
        runs.append(last)
    return runs


def _newest_tied(folders: list[Path]) -> Path:
    """On a coarse clock, one run writes the bytes the next run backs up."""
    from graphlib import TopologicalSorter

    message = "Cannot determine the order of simultaneous overlay runs. Kept all snapshots."
    before, writers = {}, {}
    try:
        for folder in folders:
            record = ws._read_json(ws._inside(folder, folder / "run.json"))
            failed = set(record.get("failed", []))
            before[folder] = set()
            for entry in record["entries"]:
                path = entry["path"]
                if path in failed or entry["before_sha256"] == entry["after_sha256"]:
                    continue
                before[folder].add((path, entry["before_sha256"]))
                writers.setdefault((path, entry["after_sha256"]), set()).add(folder)
        order = TopologicalSorter()
        newest = set(folders)
        for folder, inputs in before.items():
            previous = set().union(*(writers.get(item, ()) for item in inputs))
            order.add(folder, *previous)
            newest.difference_update(previous)
        order.prepare()  # A cycle leaves no reliable ordering.
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise ws.WorkspaceError(message) from exc
    if len(newest) != 1:
        raise ws.WorkspaceError(message)
    return newest.pop()


def rollback(workspace) -> dict:
    """Put back the previous bytes of every path the newest overlay run wrote, while each still holds what that run
    wrote; remove the folders and the lock file it created, then the snapshot itself. A path changed since is left
    alone and listed under `conflicts`; the snapshot is then kept."""
    if ws.is_link(Path(workspace).expanduser()):
        raise ws.WorkspaceError("workspace root must not be a symlink or junction")
    root, _config = ws.load_workspace(workspace)
    if not (root / LOCK).exists():
        # Refuse a damaged snapshot before creating a lock. Check again under the lock.
        _rollback_record(root)
    root_fd = tu._open_root(root)
    try:
        with tu._locked(root_fd, False):
            record, result = _rollback_run(root, root_fd)
            if os.name != "nt":
                _cleanup_run(root, record, result)
        if os.name == "nt":  # A lock file cannot be removed while its handle is open.
            _cleanup_run(root, record, result)
        return result
    finally:
        tu._close_root(root_fd)


def _managed_target(path: str) -> bool:
    """A working file, a mirror of one, or a tracking file written by the overlay."""
    if path in (STATE, tu.MANIFEST, "AGENTS.md", "CLAUDE.md"):
        return True
    for prefix in (OVERLAY + "/", BUILD + "/"):
        if path.startswith(prefix):
            inner = path[len(prefix):]
            return inner == FLOOR or unmirror(inner) is not None
    return unmirror(mirror(path)) == path


def _snapshot_items(folder: Path):
    """Check every entry before descent, including unlisted files removed by cleanup."""
    pending = [folder]
    while pending:
        for item in pending.pop().iterdir():
            if ws.is_link(item):
                raise ws.WorkspaceError(f"link in overlay snapshot: {item}. Kept the snapshot.")
            if stat.S_ISDIR(item.stat().st_mode):
                pending.append(item)
            yield item


def _rollback_record(root):
    runs = _runs(root)
    if not runs:
        raise ws.WorkspaceError(f"no overlay upgrade to roll back in {root}: {RUNS} holds no run")
    folder = runs[-1]
    path = folder / "run.json"
    name = path.relative_to(root).as_posix()
    try:
        record = ws._read_json(ws._inside(root, path))
    except (OSError, ValueError) as exc:
        raise ws.WorkspaceError(f"Cannot read {name}. Kept the snapshot.") from exc
    if not isinstance(record, dict) or not isinstance(record.get("id"), str) or not record["id"].strip():
        raise ws.WorkspaceError(f"{name} has no run identifier. Kept the snapshot.")
    entries = record.get("entries")
    if (record.get("schema") != _RUN_SCHEMA or not isinstance(entries, list)
            or not all(isinstance(e, dict) and _safe_relative(e.get("path")) and _managed_target(e["path"])
                       and {"before", "before_sha256", "after_sha256"} <= e.keys()
                       and (e["before"] is None or re.fullmatch(r"before/\d{5}", str(e["before"])))
                       for e in entries)
            or not all(isinstance(record.get(key, []), list) and all(map(_safe_relative, record.get(key, [])))
                       for key in ("created_dirs", "created_files", "failed"))):
        raise ws.WorkspaceError(f"{name} is not an overlay run record")
    paths = {e["path"] for e in entries}
    folders = {parent.as_posix() for p in paths | {name} for parent in Path(p).parents}
    if (len(paths) != len(entries) or set(record.get("failed", [])) - paths
            or set(record.get("created_dirs", [])) - folders or set(record.get("created_files", [])) - {LOCK}):
        raise ws.WorkspaceError(f"{name} lists unrelated or repeated paths. Kept the snapshot.")
    for relative in (*record.get("created_dirs", []), *record.get("created_files", [])):
        ws._inside(root, root / relative)
    ws._inside(root, folder / "before")
    for entry in entries:
        if entry["before"] is not None:
            saved = ws._inside(root, folder / entry["before"])
            if saved.exists() and not saved.is_file():
                raise ws.WorkspaceError(f"{name} lists a non-file backup. Kept the snapshot.")
    listed = {e["before"] for e in entries}
    for item in _snapshot_items(folder):
        if folder / "before" not in item.parents:
            continue
        relative = item.relative_to(folder).as_posix()
        if not item.is_dir() and not item.name.startswith(".") and relative not in listed:
            raise ws.WorkspaceError(f"{name} does not list {relative}. Kept the snapshot.")
    return folder, record


def _rollback_run(root, root_fd):
    folder, record = _rollback_record(root)
    restored, already, conflicts = [], [], []
    failed = set(record.get("failed", []))
    for entry in reversed(record["entries"]):
        path = entry["path"]
        if path in failed:
            continue
        try:
            before = None if entry["before"] is None else (folder / entry["before"]).read_bytes()
        except OSError:
            conflicts.append(path)
            continue
        if _sha(before) != entry["before_sha256"]:
            conflicts.append(path)
            continue
        current = tu._read(root_fd, path)
        if _sha(current) == entry["after_sha256"]:
            done = (tu._remove(root_fd, path, current) if before is None
                    else tu._publish(root_fd, path, before, current))
            (restored if done else conflicts).append(path)
        elif _sha(current) == entry["before_sha256"]:
            already.append(path)
        else:
            conflicts.append(path)
    if not conflicts:
        for item in sorted(_snapshot_items(folder), key=lambda p: len(p.parts), reverse=True):
            if item.is_file():
                item.unlink()
            else:
                item.rmdir()
        folder.rmdir()
    return record, {"schema": "torque.overlay-rollback/1", "workspace": str(root), "run": record["id"],
                    "restored": len(restored), "already": len(already), "conflicts": conflicts,
                    "removed_dirs": [], "snapshot_kept": bool(conflicts)}


def _cleanup_run(root, record, result):
    if not result["conflicts"]:
        removed_dirs = result["removed_dirs"]
        for path in record.get("created_files", []):
            target = root / path
            if target.is_file() and not target.is_symlink() and target.stat().st_size == 0:
                try:
                    target.unlink()
                except PermissionError:
                    if os.name != "nt":
                        raise  # Windows may have another waiter holding the lock open.
        for path in sorted(record.get("created_dirs", []), key=lambda p: p.count("/"), reverse=True):
            try:
                (root / path).rmdir()
                removed_dirs.append(path)
            except OSError:
                pass
        if not (root / RUNS).exists() or not any((root / RUNS).iterdir()):
            try:
                (root / RUNS).rmdir()
            except OSError:
                pass


_LABELS = (("current", "current"), ("replaced", "replaced"), ("added", "added"),
           ("moved", "moved to the overlay"), ("applied", "from the overlay"), ("reapplied", "re-applied"),
           ("captured", "captured"), ("dropped", "dropped from the overlay"), ("removed", "removed"),
           ("local", "local files left in place"), ("mode_rule", "mode rules left to ai-access"))


def summary(report: dict, path: str) -> str:
    """One line of counts, then one line for each file that needs the consultant's attention."""
    dry = report["dry_run"]

    def command(*words: str) -> str:
        return ws.command_text(["torque", "workspace", "upgrade", path, *words])
    counts = report["counts"]
    lines = [f"Overlay upgrade of {report['workspace']} against Torque {report['package_version']}"
             + ("; dry run, nothing was written." if dry else "."),
             ", ".join(f"{counts[key]} {label}" for key, label in _LABELS if counts.get(key)) + "."]
    for row in report["rows"]:
        name, action = row["path"], row["action"]
        if action == "moved":
            why = {"edited": "edited here", "no_record": "differs from the shipped text and has no record",
                   "no_longer_shipped": "no longer shipped and edited here"}[row["reason"]]
            changed = {True: "; the shipped text changed since your edit",
                       False: "; the shipped text has not changed", None: ""}[row.get("shipped_changed")]
            lines.append(f"Moved to the overlay: {name} ({why}{changed}). Still loaded from {name}; "
                         f"your copy is {row['overlay']}.")
        elif action == "captured":
            lines.append(f"Captured: {name} was edited after the last run; the edit is now {row['overlay']}.")
        elif action == "reapplied":
            lines.append(f"Re-applied: {row['overlay']} to {name}.")
        elif action == "dropped":
            lines.append(f"Dropped: {name} takes the shipped text again (its overlay file was deleted).")
        elif action == "removed":
            lines.append(f"Removed: {name} (no longer shipped, unchanged here).")
    floor = report.get("floor") or {}
    floor_lines = {
        "moved": "Torque block in AGENTS.md: edited here; kept, and copied to overlay/floor/AGENTS-floor.md. Delete "
                 "that file to take the shipped block.",
        "captured": "Torque block in AGENTS.md: edited after the last run; the edit is now in overlay/floor/.",
        "reapplied": "Torque block in AGENTS.md: overlay/floor/AGENTS-floor.md applied between the markers again.",
        "dropped": "Torque block in AGENTS.md: takes the shipped block again (its overlay file was deleted).",
        "replaced": "Torque block in AGENTS.md: replaced with the shipped block"
                    + (" (no record of the older shipped block, so edits inside it are not kept; the previous text "
                       "is in the run snapshot)" if floor.get("reason") else "") + ".",
        "added": "AGENTS.md: added with the Torque block.", "appended": "AGENTS.md: the Torque block appended.",
        "legacy": "AGENTS.md: the unchanged text of an earlier init replaced with the current text.",
        "damaged": f"AGENTS.md not changed: {floor.get('problem')}.",
        "unreadable": "AGENTS.md not changed: it is not UTF-8 text."}
    if floor.get("status") in floor_lines:
        lines.append(floor_lines[floor["status"]])
    claude = report.get("claude_md") or {}
    if claude.get("status") == "update":
        lines.append("CLAUDE.md: the unchanged text of an earlier init replaced by @AGENTS.md.")
    elif claude.get("status") == "no_import":
        lines.append("Note: CLAUDE.md does not import AGENTS.md, so Claude Code does not load the Torque block.")
    for warning in report.get("warnings", []):
        lines.append("Warning: " + warning)
    for failure in report.get("failed", []):
        lines.append(f"Not written: {failure}. Files changed while the upgrade ran. Check both copies before retrying.")
    if dry:
        lines.append(f"Run it: {command('--overlay')}")
    elif report.get("run"):
        lines.append(f"Run {report['run']}: {report['writes']} files written. Undo it with: "
                     f"{command('--overlay-rollback')}")
    else:
        lines.append("Nothing to write.")
    return "\n".join(lines)


def rollback_summary(report: dict) -> str:
    lines = [f"Rolled back overlay run {report['run']} in {report['workspace']}: {report['restored']} files "
             f"restored" + (f", {report['already']} already as before" if report["already"] else "") + "."]
    for path in report["conflicts"]:
        lines.append(f"Not restored: {path} changed after the upgrade; compare it with the run snapshot.")
    if report["snapshot_kept"]:
        lines.append(f"The snapshot is kept in {RUNS}/{report['run']}.")
    return "\n".join(lines)
