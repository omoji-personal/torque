"""The gate as an Antigravity (`agy`) hook.

Antigravity hands a hook its own description of a tool call and reads its own
answer; the gate reads Claude Code's. This module turns one into the other and
runs the same gate, so a build-only workspace refuses in an Antigravity session
what it refuses in a Claude Code one.

Register it in the workspace's `.agents/hooks.json` (see `hook_entry`):

  {"torque-gate": {"PreToolUse": [{"matcher": "*", "hooks": [
      {"type": "command", "command": "PYTHON -I -m torque.gate_antigravity || DENY", "timeout": 30}]}]}}

A hook that fails does not stop the call: Antigravity logs a missing program, an exit
code other than 0, a timeout or an answer it cannot read, and runs the call (its own
hooks.md in 1.5.29; seen with 1.6.4 on Linux). Only a valid "deny" stops one. DENY is
therefore a second command that prints that answer when the first one cannot start or
fails, for example because the interpreter moved or Torque does not load. A hook that
runs past its timeout is the case it cannot cover; the gate answers well inside it.
Versions 1.3.1 and 1.4.9 blocked the call after such a failure.

Antigravity has no answer that means "no opinion". A call the gate has no
objection to is answered "allow" only when it is a read inside the folders the
session was started with, which Antigravity runs without asking anyway, and
"ask" otherwise, which hands it to Antigravity's own permission flow. The gate
never widens what that flow allows, and never turns this "ask" into a refusal.

Connected mode. `torque launch --host antigravity` (or a workspace whose
workspace.json names "host": "antigravity") starts `agy` with a launch record
that names this host. This hook states its host (TORQUE_HOOK_HOST) before it
calls the gate, so only such a record binds the session to its client, and only
while the folder Antigravity was started in (the first workspace path) is that
record's workspace. Any other session is unbound: org calls and every client's
folder are refused. A bound call gets the same connected-mode decision as under
Claude Code, with a call ID built from `conversationId` and `stepIdx`. What
differs:

- Antigravity sends no permission mode, so the gate cannot tell that prompts are
  skipped (`--dangerously-skip-permissions`), where an "ask" would run the call.
  The gate's own explicit ask (a call it cannot check) is therefore answered
  "deny" in every session, with the exact command and the step the consultant
  takes in their own terminal.
- Only the before-call event is handled, so no execution record is written
  after an approved call ran.
- Antigravity's own browser tools are checked as browser tools, which connected
  mode refuses, as it refuses a browser MCP server under Claude Code.
- A session launched with a launch binding is unattended, and its refusal says
  so: under `claude -p` an ask no one answers is a refusal, and it is not known
  that `agy -p` treats one the same way.

Connected mode here is verified offline only: tests feed this module the hook
input Antigravity was observed to send. No connected session has been run in a
live Antigravity session, and it is not known that `conversationId` with
`stepIdx` is unique when one step makes several calls.

Tool names and arguments as observed with Antigravity CLI 1.3.1, and with 1.4.9
on 2026-10-28. 1.4.9 sends its file tools as read_file {Path}, write_file {Path,
Content} and edit_file {Path, Target, Replacement}, where Target is the text to
replace, not a path. 1.3.1 sent view_file {AbsolutePath}, write_to_file,
replace_file_content and multi_replace_file_content {TargetFile}. Both sets are
read, so a session on either version is gated. 1.4.9's run_command sends no
Cwd, so its command is read from the session's folder. A connector call arrives
as call_mcp_tool {ServerName, ToolName, Arguments}, as before, or as a tool of
its own named mcp_SERVER_TOOL. On 2026-11-14 a live 1.5.9 session called this
hook (docs/hosts.md): read_file also sends StartLine and EndLine, write_file also
sends Overwrite, and the hook input adds cwd; the tests replay those shapes.
edit_file and the mcp_ form are still verified offline only.

mcp_SERVER_TOOL joins the two names with one underscore, and either name can
hold underscores of its own: mcp_notes_add_note is the tool add_note of the
server notes, or note of notes_add. A name with exactly one underscore after
`mcp_` splits one way only, so mcp_notes_add is read as the MCP tool
mcp__notes__add, the form call_mcp_tool gets, and decided as that call is. Any
other keeps its own name, which build-only and connected mode block as a tool
they do not recognise.

A call this module passes on under its own name (a tool it does not know, or one
it cannot read) is also refused in every mode when a string argument, or a word
of one, names an engagement's binding, a client's consent, consent evidence,
approval, control, request or claim record, or the approval key. The gate keeps
those records from the tools it knows in every mode, but full mode has no
objection to a tool it does not know, so a tool Antigravity adds or renames
later would reach them there. The check is made here rather than in the gate, so
Claude Code's calls are decided as before.
"""
from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import re
import shlex
import sys
import threading

from . import gate
from . import hosts

HOOK_NAME = "torque-gate"
HOOK_MODULE = "torque.gate_antigravity"
# Antigravity's default; the gate ends itself well inside it (gate.GATE_TIME_BUDGET).
HOOK_TIMEOUT = 30
# Antigravity runs commands in PowerShell on Windows and in the user's shell elsewhere.
SHELL_TOOL = "PowerShell" if os.name == "nt" else "Bash"
# Antigravity tool -> (the gate's tool, its path argument, where Antigravity puts the path).
# read_file, write_file and edit_file are 1.4.9's file tools; the others are 1.3.1's.
# list_dir also takes Path, the name 1.4.9's file tools use: a list_dir that names no
# folder is checked as a listing of the session's folder, which would leave a Path
# it does name unchecked.
FILE_TOOLS = {"view_file": ("Read", "file_path", ("AbsolutePath",)),
              "read_file": ("Read", "file_path", ("Path",)),
              "list_dir": ("LS", "path", ("DirectoryPath", "Path")),
              "write_to_file": ("Write", "file_path", ("TargetFile",)),
              "write_file": ("Write", "file_path", ("Path",)),
              "replace_file_content": ("Edit", "file_path", ("TargetFile",)),
              "edit_file": ("Edit", "file_path", ("Path",)),
              "multi_replace_file_content": ("MultiEdit", "file_path", ("TargetFile",)),
              "sed_file": ("Edit", "file_path", ("TargetFile", "AbsolutePath")),
              "notebook_edit": ("NotebookEdit", "notebook_path", ("TargetFile", "AbsolutePath"))}
# Antigravity tool -> (the gate's tool, the argument with the pattern, the argument with the folder).
SEARCH_TOOLS = {"grep_search": ("Grep", "Query", "SearchPath"),
                "find_by_name": ("Glob", "Pattern", "SearchDirectory")}
# Text typed into a command that is already running is a command line too. A call
# that types text this module cannot read keeps its own name; a manage_task call
# that types nothing (it lists or stops tasks) has nothing to check (`gate_event`).
INPUT_TOOLS = ("manage_task", "send_command_input")
# A manage_task action with one of these in its name types into the command.
# "send_input" is the one observed; the others are guesses that fail closed.
_TYPING_ACTIONS = ("input", "send", "write", "stdin")
# Tools that name no file, run no command and reach no network: nothing for the
# gate to check. A worker started by one of them sends its own calls through this hook.
PLAIN_TOOLS = frozenset({
    "ask_custom_permission", "ask_permission", "ask_question", "command_status", "define_subagent", "finish",
    "invoke_subagent", "list_permissions", "list_plugin_accounts", "list_resources", "manage_subagents",
    "run_workflow", "search_marketplace", "send_message", "wait", "wait_5_seconds"})
# Network reads that name no file or page: nothing for the gate to check, and
# Antigravity's own flow decides.
NETWORK_TOOLS = frozenset({"search_web"})
# Tools whose arguments can name a file or a page, or carry a prompt that does:
# every string argument is checked the way an MCP tool's is.
SCANNED_TOOLS = frozenset({
    "browser_click_element", "browser_drag_pixel_to_pixel", "browser_get_dom", "browser_get_network_request",
    "browser_input", "browser_list_network_requests", "browser_mouse_down", "browser_mouse_up",
    "browser_move_mouse", "browser_press_key", "browser_refresh_page", "browser_resize_window", "browser_scroll",
    "browser_scroll_dom", "browser_select_option", "browser_subagent", "capture_browser_console_logs",
    "capture_browser_screenshot", "click_browser_pixel", "delete_knowledge", "execute_browser_javascript",
    "generate_image", "list_browser_pages", "manage_inbox", "open_browser_url", "read_browser_page",
    "read_resource", "read_url_content", "schedule"})
# The server name a scanned tool is given in the gate's `mcp__SERVER__TOOL` form.
# Connected mode tells a browser tool by its server's name, so Antigravity's
# browser tools get one it reads as a browser.
SCANNED_SERVER = "antigravity"
BROWSER_SERVER = "antigravity_browser"
# How 1.4.9 names a connector's tool when it sends it as a tool of its own: mcp_SERVER_TOOL.
DIRECT_MCP = "mcp_"
READ_ONLY = ("view_file", "read_file", "list_dir", "grep_search", "find_by_name")
_PATH_ARGUMENTS = ("AbsolutePath", "Path", "DirectoryPath", "SearchPath", "SearchDirectory")
# How a launch record says its session was started with `torque launch --delegated`.
UNATTENDED = "binding"


CANNOT_START = ("Torque gate: it could not start, so this call is blocked. In your own terminal, run torque doctor for "
                 "this workspace.")


def _deny_command(windows: bool) -> str:
    """The command that answers "deny" for a gate that could not. `sh` prints the JSON
    itself. On Windows the text holds no double quote, because how one survives
    `cmd /c` depends on how the caller quoted the whole line; PowerShell puts them in."""
    if not windows:
        return "echo '" + json.dumps({"decision": "deny", "reason": CANNOT_START}) + "'"
    return ("powershell -NoProfile -NonInteractive -Command ('{#decision#:#deny#,#reason#:#" + CANNOT_START
            + "#}').Replace('#',[string][char]34)")


def _quoted(python: str, windows: bool) -> str:
    if not windows and re.search(r"[^\w\s@%+=:,./~-]", python):
        return shlex.quote(python)                       # sh reads an apostrophe or a bracket as its own
    return f'"{python}"' if re.search(r"\s", python) else python


def _plain_command(python: str, windows: bool) -> str:
    return f"{_quoted(python, windows)} -I -m {HOOK_MODULE}"


def hook_command(python: str, windows: bool | None = None) -> str:
    """The hook command for an interpreter that has Torque installed. Antigravity
    runs it through `cmd /c` on Windows and `sh -c` elsewhere, from `.agents/`.
    -I keeps the working folder, PYTHONPATH and the user site off sys.path, so a
    torque/ folder written into the workspace is never imported. What follows `||`
    answers "deny" when that interpreter does not start or the gate fails."""
    windows = os.name == "nt" if windows is None else windows
    return f"{_plain_command(python, windows)} || {_deny_command(windows)}"


def torque_hook(command) -> tuple[str, bool] | None:
    """(interpreter, whether it is today's form) of a hook command Torque wrote: today's,
    or the one before 2.0.0a29 without the answer after `||`. None for any other command."""
    text = command if isinstance(command, str) else ""
    for tail, windows in ((" || " + _deny_command(False), False), (" || " + _deny_command(True), True), ("", None)):
        end = f" -I -m {HOOK_MODULE}{tail}"
        if not text.endswith(end):
            continue
        written = text[:-len(end)]
        if windows is False:
            try:
                words = shlex.split(written)
            except ValueError:
                words = []
            if len(words) == 1 and written == _quoted(words[0], False):
                return words[0], os.name != "nt"
        python = written.strip('"')
        if written == (f'"{python}"' if re.search(r"\s", python) else python):
            # Before 2.0.0a29 a path was put in quotes only for a space in it.
            return python, windows is not None and windows == (os.name == "nt") and written == _quoted(python, windows)
        return None
    return None


def hook_entry(python: str) -> dict:
    """The entry to merge into the workspace's `.agents/hooks.json`."""
    return {HOOK_NAME: {"PreToolUse": [{"matcher": "*", "hooks": [
        {"type": "command", "command": hook_command(python), "timeout": HOOK_TIMEOUT}]}]}}


def _first_path(payload: dict) -> str:
    """The first workspace path, the folder Antigravity was started in; "" when
    the hook input names none."""
    paths = payload.get("workspacePaths")
    return paths[0] if isinstance(paths, list) and paths and isinstance(paths[0], str) else ""


def _folder(payload: dict) -> str:
    """The session's working folder: the first workspace path, else the folder
    above `.agents`, where Antigravity starts the hook."""
    first = _first_path(payload)
    if first:
        return first
    here = Path.cwd()
    return str(here.parent if here.name == ".agents" else here)


def _call_id(payload: dict) -> str | None:
    """The call's ID in approval and activity records, `conversationId:stepIdx`;
    None when the hook input lacks either."""
    conversation, step = payload.get("conversationId"), payload.get("stepIdx")
    if isinstance(conversation, str) and conversation and type(step) is int:
        return f"{conversation}:{step}"
    return None


def _types_nothing(args: dict) -> bool:
    """A manage_task call that sends no text to its command: it has no `Input`,
    and its action is absent or is not a word for typing."""
    action = args.get("Action")
    if "Input" in args or not (action is None or isinstance(action, str)):
        return False
    return not any(word in (action or "").casefold() for word in _TYPING_ACTIONS)


def _mcp_name(value) -> bool:
    """A server or tool name the gate can read back out of `mcp__SERVER__TOOL`:
    text with no `__` in it and no `_` at either end."""
    return (isinstance(value, str) and bool(value) and value == value.strip() and value.isprintable()
            and "__" not in value and not value.startswith("_") and not value.endswith("_"))


def gate_event(payload: dict) -> dict:
    """The tool call in the form the gate reads. A tool this module does not
    know keeps its own name, which build-only and connected mode block as a tool
    they do not recognise. So does a known one this module cannot read: a file
    tool without the argument that names its file, typed input that is not
    text, an MCP call without a usable server or tool name, and an
    mcp_SERVER_TOOL name that does not split one way only."""
    call = payload.get("toolCall")
    if not isinstance(call, dict) or not isinstance(call.get("name"), str) or not call["name"]:
        raise ValueError("the hook input has no tool name")
    name, args = call["name"], call.get("args")
    if args is None:
        args = {}
    if not isinstance(args, dict):
        raise ValueError("the tool arguments must be an object")
    folder = _folder(payload)
    cwd, tool, tool_input = folder, name, args
    if name == "run_command":
        if not isinstance(args.get("CommandLine"), str):
            raise ValueError("run_command has no CommandLine")
        tool, tool_input = SHELL_TOOL, {"command": args["CommandLine"]}
        if isinstance(args.get("Cwd"), str) and args["Cwd"]:
            cwd = os.path.join(folder, args["Cwd"])
    elif name in INPUT_TOOLS:
        if isinstance(args.get("Input"), str):
            tool, tool_input = SHELL_TOOL, {"command": args["Input"]}
        elif name == "manage_task" and _types_nothing(args):
            tool, tool_input = "Task", {}
    elif name in FILE_TOOLS:
        gate_tool, key, sources = FILE_TOOLS[name]
        path = next((args[source] for source in sources if isinstance(args.get(source), str) and args[source]), None)
        if path is not None:
            tool, tool_input = gate_tool, {key: path}
        elif name == "list_dir":
            tool, tool_input = gate_tool, {key: folder}
    elif name in SEARCH_TOOLS:
        gate_tool, pattern, where = SEARCH_TOOLS[name]
        if isinstance(args.get(pattern), str):
            tool, tool_input = gate_tool, {"pattern": args[pattern]}
            if isinstance(args.get(where), str) and args[where]:
                tool_input["path"] = args[where]
            includes = args.get("Includes")
            if isinstance(includes, list) and all(isinstance(item, str) for item in includes):
                tool_input["glob"] = ",".join(includes)
    elif name == "call_mcp_tool":
        server, called = args.get("ServerName"), args.get("ToolName")
        if _mcp_name(server) and _mcp_name(called):
            arguments = args.get("Arguments")
            if isinstance(arguments, str):
                try:
                    arguments = json.loads(arguments)
                except ValueError:
                    arguments = {"value": arguments}
            tool = f"mcp__{server}__{called}"
            tool_input = arguments if isinstance(arguments, dict) else {"value": arguments}
    elif name.startswith(DIRECT_MCP) and not name.startswith("mcp__"):
        # A connector's tool sent as a tool of its own, its arguments its own (1.4.9).
        server, _, called = name[len(DIRECT_MCP):].partition("_")
        if "_" not in called and _mcp_name(server) and _mcp_name(called):
            tool = f"mcp__{server}__{called}"
    elif name in PLAIN_TOOLS or name in NETWORK_TOOLS:
        tool, tool_input = "Task", {}
    elif name in SCANNED_TOOLS:
        tool = f"mcp__{BROWSER_SERVER if 'browser' in name else SCANNED_SERVER}__{name}"
    return {"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": tool_input, "cwd": cwd,
            "session_id": payload.get("conversationId"), "tool_use_id": _call_id(payload)}


def _binding(payload: dict, environ=os.environ) -> str:
    """Connected mode: a launched session (TORQUE_LAUNCH) keeps its binding only
    while the folder Antigravity was started in is the workspace its launch
    record names. Otherwise the binding is taken out of this process, and the
    gate decides the call for an unbound session. Returns how the session that
    keeps its binding was launched (the record's `via`), else ""."""
    if not environ.get("TORQUE_LAUNCH"):
        return ""
    # Imported only here: a session that was not launched never loads it.
    from . import launch
    first = _first_path(payload)
    record = launch.session_record(first, environ) if first else None
    if record is None:
        environ.pop("TORQUE_LAUNCH", None)
        environ.pop("TORQUE_CLIENT", None)
        return ""
    return str(record.get("via") or "")


def _inside_session(payload: dict, args: dict) -> bool:
    """True when every folder or file the read names is inside a folder the
    session was started with (the working folder and those added to it)."""
    folder = _folder(payload)
    roots = [Path(os.path.realpath(root)) for root in payload.get("workspacePaths") or [folder]
             if isinstance(root, str) and root]
    named = [args[key] for key in _PATH_ARGUMENTS if isinstance(args.get(key), str) and args[key]]
    return bool(named) and all(
        any(gate._is_within(Path(os.path.realpath(os.path.join(folder, path))), root) for root in roots)
        for path in named)


def _record_reason(event: dict) -> str:
    """Why a call this module passes on under its own name is refused in every
    mode, or "": a string argument, or a word of one, names a record the gate
    keeps from the tools it knows, or the approval key (see the module docstring)."""
    cwd = Path(os.path.realpath(str(event["cwd"])))
    for target in gate._touched_paths(event["tool_input"], cwd):
        if gate.APPROVAL_KEY_RE.search(target.as_posix()) or gate._protected_record(target):
            return (f"Torque gate: {event['tool_name']} is not a tool this hook can read, and it names a client's "
                    "consent, approval or control record, an engagement's binding or the approval key. Only the "
                    "consultant's torque commands change those, in every mode.")
    return ""


def _no_objection(payload: dict) -> str:
    """Antigravity's decision for a call the gate lets through: "allow" only for
    a read inside the session's folders, which Antigravity runs without asking
    anyway; "ask" for the rest, so its own permission flow still decides."""
    call = payload["toolCall"]
    name, args = call["name"], call.get("args") or {}
    return "allow" if name in READ_ONLY and _inside_session(payload, args) else "ask"


def _explicit(text: str) -> tuple[str, str] | None:
    """Connected mode's own allow or ask, which the gate prints for Claude Code."""
    try:
        output = json.loads(text)["hookSpecificOutput"]
        decision = output["permissionDecision"]
    except (ValueError, KeyError, TypeError):
        return None
    if decision not in ("allow", "ask", "deny"):
        return None
    return decision, str(output.get("permissionDecisionReason") or "")


def _asked_reason(reason: str, event: dict, unattended: bool) -> str:
    """The gate's reason for an ask, now a refusal: the exact call, and how the consultant
    approves it (as gate_connected.SKIPPED_REASON says: in their own terminal)."""
    tool_input = event["tool_input"]
    command = tool_input.get("command") if isinstance(tool_input.get("command"), str) else ""
    shown = f"`{command}`" if command else f"this {event['tool_name']} call"
    why = ("This session was launched unattended, with a launch binding, so there is no one to ask. "
           if unattended else "Antigravity cannot be relied on to show the consultant a prompt (a session "
                              "started with --dangerously-skip-permissions skips it). ")
    return (f"{reason} {why}The call is refused and nothing ran. Stop and tell the consultant: they read {shown} "
            "and, if it is safe, run it in their own terminal. Do not change the session's permission settings.")


def _say(stream, decision: str, reason: str = "") -> int:
    stream.write(json.dumps({"decision": decision, "reason": reason}) + "\n")
    stream.flush()
    return 0


def _out_of_time(stream) -> None:
    """The hard end of the gate's time budget: block the call and end the process."""
    try:
        _say(stream, "deny", f"Torque gate: its {gate.GATE_TIME_BUDGET:g}-second time budget for one call ran "
                             "out; blocking to fail closed.")
    finally:
        os._exit(0)


def main() -> int:
    stdout = sys.stdout
    watchdog = threading.Timer(gate.GATE_TIME_BUDGET + gate.WATCHDOG_GRACE, _out_of_time, [stdout])
    watchdog.daemon = True
    watchdog.start()
    try:
        answer = _answer()
    finally:
        # A watchdog that has already fired is waited for: it denies the call and ends the process, so its answer
        # is the only one on stdout.
        watchdog.cancel()
        watchdog.join()
    if answer is None:
        stdout.write("{}\n")
        return 0
    return _say(stdout, *answer)


def _answer() -> tuple[str, str] | None:
    """The decision and its reason for the event on standard input; None for an event with no tool call."""
    try:
        # This hook states its host: a launch record written for another host does not bind here.
        os.environ[hosts.HOOK_HOST_ENV] = hosts.ANTIGRAVITY.key
        payload = json.loads(gate._hook_input())
        if not isinstance(payload, dict):
            raise ValueError("the hook input must be a JSON object")
        if "toolCall" not in payload:
            # An event with no tool call (after a call, around a model call, at the
            # end): nothing to decide.
            return None
        event = gate_event(payload)
        # The folder the session was started in binds it, as CLAUDE_PROJECT_DIR does
        # under Claude Code: leaving that folder does not end the gating.
        os.environ["CLAUDE_PROJECT_DIR"] = _folder(payload)
        launched = _binding(payload)
        if event["tool_name"] == payload["toolCall"]["name"]:
            # Not read by this module: checked before the gate, so a refusal here never
            # comes after connected mode has used an approval for the call.
            refused = _record_reason(event)
            if refused:
                return "deny", refused
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = gate.evaluate(json.dumps(event))
    except Exception as exc:
        return "deny", f"Torque gate: this call could not be read ({exc}); blocking to fail closed."
    if code != 0:
        # The gate names Claude Code's tools when it suggests what to use instead.
        reason = err.getvalue().strip().replace(hosts.CLAUDE.tool_hint, hosts.ANTIGRAVITY.tool_hint)
        return "deny", reason or "Torque gate: this call is blocked."
    explicit = _explicit(out.getvalue())
    if explicit and explicit[0] == "ask":
        # The hook input carries no permission mode, so a session run with
        # --dangerously-skip-permissions would run the call the gate asked about, and it is not
        # known that `agy -p` refuses one. The refusal is made here, for every session.
        return "deny", _asked_reason(explicit[1], event, launched == UNATTENDED)
    return explicit or (_no_objection(payload), "")


if __name__ == "__main__":
    raise SystemExit(main())
