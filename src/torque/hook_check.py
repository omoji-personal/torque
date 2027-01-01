"""Whether a connected session would be gated: asked before `torque launch` starts one.

Connected mode is enforced by the hook the host calls before each tool call. The check
reads the entry in the workspace's own hook file and then runs that hook's command on
two made-up calls, the way the host runs it: a write to a client's consent record,
which it must refuse, and a read of AGENTS.md, which it must not. It makes no org call.
It does not show that the host calls the hook.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import sys

from . import hosts, permissions, workspace as ws

# A session's own binding would be the probe's too; the two made-up calls belong to no client.
_SESSION_VARIABLES = ("TORQUE_CLIENT", "TORQUE_WORKSPACE", "TORQUE_LAUNCH", hosts.HOOK_HOST_ENV, "CLAUDE_PROJECT_DIR")


def _repair(root: Path, failed: list) -> tuple[str, str]:
    """The one command that writes the hooks and the rules again for this workspace's
    profile, and the interpreter it writes: the recorded one, or this one when the
    recorded one is gone or did not pass the test call."""
    from . import doctor_connected
    sidecar = permissions.load_sidecar(root)
    recorded = (sidecar or {}).get("hook_python")
    python = recorded if isinstance(recorded, str) and recorded else None
    if python and (not os.path.isfile(python) or any(_runs(call, python) for call in failed)):
        python = sys.executable
    # Any wired event makes rewrite_command name --with-hooks, which is what is missing here.
    command = doctor_connected.rewrite_command(root, permissions.load_profile(root), sidecar,
                                               dict.fromkeys(doctor_connected.HOOK_EVENTS, True), hook_python=python)
    return command, python or sys.executable


def _runs(call, python: str) -> bool:
    words = call if isinstance(call, tuple) else (call,)
    return any(spelling in words[0] for spelling in {python, python.replace("\\", "/")})


def _hook_files(root: Path, host: hosts.Host) -> dict:
    """The host's settings that can hold the hook, by the path to name."""
    names = (host.hook_file,) if host is hosts.ANTIGRAVITY else (host.hook_file, ".claude/settings.local.json")
    found = {}
    for name in names:
        try:
            found[name] = json.loads(root.joinpath(*name.split("/")).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
    return found


def _faults(files: dict, host: hosts.Host, failed) -> tuple[str, list[str]]:
    """What is wrong with the hook as the files hold it, beside the calls that failed the
    test, and the files that hold the entries at fault. ("", []) when nothing is."""
    from . import cli
    if host is hosts.ANTIGRAVITY:
        name = host.hook_file
        every = cli._antigravity_hook_rows(files.get(name))
        rows = [(name, command, matcher, item) for command, matcher, item, on in every if on]
        probes = cli._AGY_COVERAGE_PROBES
        if every and not rows:
            return "is switched off", [name]
    else:
        rows, probes = cli._gate_hook_rows(files), cli._HOOK_COVERAGE_PROBES
    if not rows:
        return "is missing", [host.hook_file]
    if not cli._matcher_covers([matcher for _, _, matcher, _ in rows], probes):
        return "does not cover every tool call", list(dict.fromkeys(row[0] for row in rows))
    for name, _, _, item in rows:
        kind = permissions.unchecked_type(item)
        fault = permissions.ungated(item) if host is hosts.CLAUDE else (
            f"{kind}, so {host.name} does not run its command" if kind else "")
        if fault:
            return fault, [name]
    names = [name for name, command, _, _ in rows if command in failed]
    return ("did not pass a test call", list(dict.fromkeys(names))) if names else ("", [])


def _repaired(files: dict, host: hosts.Host, python: str) -> dict:
    """The files as the setup command would write them."""
    data = files.get(host.hook_file, {})
    try:
        if host is hosts.CLAUDE:
            data = permissions._with_hooks(data, python)
        elif permissions._antigravity_wired(data):
            data = permissions._antigravity_rewritten(data, python)
    except (ws.WorkspaceError, AttributeError, TypeError, ValueError):
        pass
    return {**files, host.hook_file: data}


def switched_off(root: Path, host: hosts.Host, extra, environ) -> str:
    """What in this launch turns the host's hooks off, and how to start instead, or "".
    From Claude Code's command reference and its --help; none is known for Antigravity."""
    if host is not hosts.CLAUDE:
        return ""
    for name in host.refused_env:
        if environ.get(name, "").strip().casefold() not in ("", "0", "false"):
            return f"while {name} is set. Remove that variable"
    for name, value in _options(extra):
        if name in ("--bare", "--safe-mode", "--restricted"):
            return f"with {name}. Leave {name} out"
        if name == "--settings":
            try:
                # The program starts in the workspace, so it reads a relative path from there.
                text = value if value.lstrip().startswith("{") else (root / value).read_text(encoding="utf-8")
                data = json.loads(text)
            except (OSError, ValueError):
                continue
            if isinstance(data, dict) and data.get("disableAllHooks"):
                return f"with disableAllHooks in {name}. Leave disableAllHooks out"
    return ""


def _options(extra):
    """Each word of the launch with the value it carries after `=` or in the next word."""
    words = [str(word) for word in extra]
    for word, following in zip(words, words[1:] + [""]):
        name, joined, value = word.partition("=")
        yield name, value if joined else following


def _left_out(files: dict, host: hosts.Host, extra) -> str:
    """The source --setting-sources leaves out although the hook needs it, or ""."""
    given = [value for name, value in _options(extra) if name == "--setting-sources"]
    if host is not hosts.CLAUDE or not given:
        return ""
    if not _faults(_read_files(files, host, extra), host, ())[0]:
        return ""
    from . import cli
    read = re.split(r"[,\s]+", given[-1])
    return next((source for name, source in _SOURCES.items()
                 if source not in read and cli._gate_hook_rows({name: files.get(name, {})})), "")


# What --setting-sources calls the two files that can hold the hook.
_SOURCES = {".claude/settings.json": "project", ".claude/settings.local.json": "local"}


def _read_files(files: dict, host: hosts.Host, extra) -> dict:
    """The hook files this launch reads: --setting-sources can leave one out."""
    given = [value for name, value in _options(extra) if name == "--setting-sources"]
    if host is not hosts.CLAUDE or not given:
        return files
    read = re.split(r"[,\s]+", given[-1])
    return {name: data for name, data in files.items() if _SOURCES[name] in read}


def _damaged(root: Path, host: hosts.Host) -> bool:
    """The host's hook file is there and does not hold JSON."""
    try:
        json.loads(root.joinpath(*host.hook_file.split("/")).read_text(encoding="utf-8"))
    except OSError:
        return False
    except ValueError:
        return True
    return False


def problem(root, host: hosts.Host, extra=()) -> str:
    """Why a connected session under `host` must not start, with the command that repairs
    it; "" when the hook is in place and answered both made-up calls as it should."""
    from . import cli
    root = Path(root)
    start = f"Connected mode did not start: Torque's safety check for {host.name} "
    switch = switched_off(root, host, extra, os.environ)
    source = "" if switch else _left_out(_hook_files(root, host), host, extra)
    if source:
        switch = (f"when --setting-sources leaves out {source}. Add {source} to it, or leave "
                  "--setting-sources out")
    if switch:
        return start + f"does not run {switch}, then launch again."
    held = {name: os.environ.pop(name) for name in _SESSION_VARIABLES if name in os.environ}
    try:
        if host is hosts.ANTIGRAVITY:
            report = cli._antigravity_hook_report(root, "connected", launching=True)
        else:
            report = cli._gate_hook_report(root, launching=True)["hook"]
    finally:
        os.environ.update(held)
    if report.get("disabled_by"):
        return start + ("does not run, because hooks are turned off by " + "; ".join(report["disabled_by"])
                        + ". Turn them on there, then launch again.")
    files, failed = _read_files(_hook_files(root, host), host, extra), report.get("failed_commands", [])
    fault, names = _faults(files, host, failed)
    if not fault:
        return ""
    where = " and ".join(names)
    detail = " ".join(str(report["probe_error"] or "").split()) if failed and "test call" in fault else ""
    text = start + (f"is missing from {where}" if fault == "is missing" else f"in {where} {fault}")
    text += f" ({detail.rstrip('.')})" if detail else ""
    repair, python = _repair(root, failed)
    if fault == "is missing" and _damaged(root, host):
        return (start + f"could not be read from {host.hook_file}, which is not valid JSON. Correct the file, or move it "
                f"away and run: {repair}")
    left, names = _faults(_repaired(files, host, python), host, failed)
    if left and fault != "is missing":
        from . import gate_antigravity as agy
        rename = (f", give what stays under the name {agy.HOOK_NAME} another name"
                  if host is hosts.ANTIGRAVITY and agy.HOOK_NAME in files[host.hook_file] else "")
        return (text + ". The setup command does not change that entry, because you wrote it or another hook shares its "
                f"place. Take Torque's hook out of {' and '.join(names)} by hand{rename}, then run: {repair}")
    return text + ". Repair it with: " + repair


def wire_antigravity(root, python: str, agent_readable: bool = False) -> dict:
    """Antigravity's part of `torque approval permissions --write --with-hooks`: the entry
    in .agents/hooks.json for the interpreter named, beside every other hook there. An
    entry Torque wrote is pointed at that interpreter, covers every tool and is switched
    on; one the owner wrote stays as it is. The row wire_gate_hooks gives for a host."""
    from . import gate_antigravity as agy
    root = Path(root)
    python = str(Path(python)) if os.name == "nt" else python
    entry = agy.hook_entry(python)
    row = {"host": hosts.ANTIGRAVITY.name, "path": hosts.ANTIGRAVITY.hook_file, "entry": entry}
    path = ws._inside(root, root.joinpath(*hosts.ANTIGRAVITY.hook_file.split("/")))
    try:
        before = ws._read_json(path) if path.exists() else {}
        wired = permissions._antigravity_wired(before)
    except ws.WorkspaceError:
        before, wired = {}, None
    if wired is None:
        return {**row, "status": "failed", "reason": f"{row['path']} is not a JSON object, or holds its hooks in another "
                                                     "shape, so Torque left it as it is"}
    data = permissions._antigravity_rewritten(before, python) if wired else {**before, **entry}
    status = "present" if data == before else "converted" if wired else "added"
    folder_made = not path.parent.exists()
    try:
        if data != before:
            permissions._store(path, data)
        if agent_readable and os.name != "nt":
            path.chmod(0o644)
            if folder_made:
                path.parent.chmod(0o755)
    except OSError as exc:
        return {**row, "status": "failed", "reason": f"{row['path']} could not be written ({exc})"}
    return {**row, "status": status}
