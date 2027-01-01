"""Claude Code permission rules for a connected workspace: ask before every
Salesforce and Torque write route, every interpreter and runner and every browser
server; deny approval administration and edits to mode, consent, approval and
Salesforce CLI files; never allow bypass mode. The host enforces these rules; the
gate enforces its own checks as well (docs/connected-approval.md)."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import sys

from . import __version__
from . import workspace as ws
from .connected_routes import EXTENSIBLE_COMMANDS

SF_WRITE_PREFIXES = (
    "sf project deploy start", "sf project deploy quick", "sf project deploy resume", "sf project delete",
    "sf project reset", "sf data create", "sf data update", "sf data upsert", "sf data delete",
    "sf data import", "sf apex run", "sf org assign", "sf org create", "sf org delete", "sf org refresh",
    "sf org open", "sf package install", "sf package uninstall", "sf api request", "sf community publish",
    "sf agent",
    "sfdx",
)
TORQUE_WRITE_PREFIXES = ("torque deploy", "torque data", "torque org", "torque recover", "torque revert",
                         "torque browser", "torque qa", "torque probes", "torque ai-regression", "jsc")
INTERPRETERS = ("python", "python3", "py", "node", "deno", "bun", "ruby", "perl", "php", "bash", "sh", "zsh",
                "pwsh", "osascript", "npx", "npm", "pnpm", "yarn", "make", "curl", "wget", "xargs", "eval",
                "source", "claude")
# Interpreter and runner families, any version or variant (python3.12, nodejs, pip3).
INTERPRETER_FAMILIES = ("python", "py", "pypy", "node", "deno", "bun", "ruby", "perl", "php", "pwsh",
                        "powershell", "pip", "pipx", "uv", "npx", "npm", "pnpm", "yarn", "make", "gmake",
                        "bash", "zsh", "dash", "ksh", "fish", "osascript", "expect", "tmux", "screen", "script",
                        "sudo", "ssh", "docker", "podman", "claude", "cci", "cumulusci")
BROWSER_SERVERS = ("mcp__claude-in-chrome", "mcp__chrome-devtools", "mcp__playwright", "mcp__computer-use")
ASK_RULES = tuple([f"Bash({p}:*)" for p in (*SF_WRITE_PREFIXES, *TORQUE_WRITE_PREFIXES, *INTERPRETERS)]
                  + [f"Bash({p}{suffix}:*)" for p in sorted(EXTENSIBLE_COMMANDS)
                     for suffix in ("", ".exe", ".cmd", ".bat")]
                  + ["Bash(sf code-analyzer:*)", "Bash(sf dev:*)", "Bash(sf lightning dev:*)"]
                  + [f"Bash({family}*)" for family in INTERPRETER_FAMILIES]
                  + ["Bash(sh *)", "Bash(env *)", "Bash(exec *)"] + list(BROWSER_SERVERS))
FIXED_DENY_RULES = (
    "Bash(torque approval grant:*)", "Bash(torque approval deny:*)",
    "Bash(torque approval launch-binding:*)",
    "Bash(torque approval permissions *--write*)",
    "Bash(torque client consent record:*)", "Bash(torque client consent sign-off:*)",
    "Bash(torque client consent suspend:*)", "Bash(torque launch:*)", "Bash(torque workspace ai-access:*)",
    "Bash(torque workspace delegate:*)",
    "Bash(sf alias set:*)", "Bash(sf alias unset:*)", "Bash(sf config set:*)", "Bash(sf config unset:*)",
    "Edit(/workspace.json)", "Edit(/clients/*/consent.json)", "Edit(/clients/*/consent-evidence/**)",
    "Edit(/clients/*/approvals/**)", "Edit(/.claude/**)",
    "Read(~/.config/torque/approval.key)", "Edit(~/.config/torque/approval.key)",
    "Read(~/.sfdx/**)", "Edit(~/.sfdx/**)", "Read(~/.sf/**)", "Edit(~/.sf/**)",
    "Edit(~/.local/share/sf/**)", "Edit(~/.claude/settings*.json)",
)
BYPASS_KEY = "disableBypassPermissionsMode"
SKIPPING_MODES = ("bypassPermissions", "auto", "dontAsk")
PROFILES = ("interactive", "unattended")
PROFILE_FILE = ".claude/torque-permissions.json"
PROFILE_SCHEMA = "torque.permissions/1"
# Routes the gate itself decides (by approval); the unattended profile leaves them
# to the gate, because a matching ask rule still prompts after a hook allow and a
# `claude -p` session has no one to answer (docs/connected-approval.md, "Host
# facts verified", the unattended addendum row on a matching ask rule after allow).
GATED_ASK = tuple([f"Bash({p}:*)" for p in (*SF_WRITE_PREFIXES, *TORQUE_WRITE_PREFIXES)] + list(BROWSER_SERVERS))


def _absolute_rule_path(path: Path) -> str:
    """A path in Claude Code's absolute rule form: //path, with Windows drives as //c/..."""
    text = path.as_posix()
    match = re.match(r"^([A-Za-z]):/(.*)$", text)
    if match:
        return f"//{match.group(1).lower()}/{match.group(2)}"
    return "/" + text if text.startswith("/") else "//" + text


HOME_KEY_RULES = ("Read(~/.config/torque/approval.key)", "Edit(~/.config/torque/approval.key)")


def _absolute_key_rules() -> tuple[str, str]:
    from .approval import key_path
    key = _absolute_rule_path(key_path())
    return f"Read({key})", f"Edit({key})"


def _home_rule_is_the_key() -> bool:
    """True when the fixed `~/.config/torque/approval.key` rules name this account's
    key exactly: POSIX, where key_path() is always under Path.home(). Claude Code
    reads `~/path` in a Read or Edit rule from the home of the account running the
    session (docs/connected-approval.md, "Host facts verified", file rules), so
    there the ~ form protects the running account's key wherever it lives."""
    from .approval import key_path
    return os.name != "nt" and key_path() == Path.home() / ".config" / "torque" / "approval.key"


def deny_rules(delegated: bool = False) -> tuple[str, ...]:
    """The fixed rules plus the approval key at its real location on this platform.

    V2-2: a delegated write runs as the setup delegate, a separate OS account whose
    home is not the home of the agent account that later runs the session, so it
    must not bake its own key path into the rules. On POSIX the fixed ~ rules
    already name the session account's key, so the delegated rules are the fixed
    rules alone. The owner's (non-delegated) output is unchanged from a15."""
    if delegated and _home_rule_is_the_key():
        return FIXED_DENY_RULES
    return FIXED_DENY_RULES + _absolute_key_rules()


DENY_RULES = FIXED_DENY_RULES


def generate(profile: str = "interactive", *, delegated: bool = False) -> dict:
    """The `permissions` object for WORKSPACE/.claude/settings.json. Adds no allow
    rule. The unattended profile drops every ask rule for a route GATED_ASK names
    (the gate decides those by approval instead); every other ask rule, including
    the interpreter and runner backstop, stays, since a `claude -p` session has no
    one to answer an ask the gate itself does not resolve."""
    if profile not in PROFILES:
        raise ws.WorkspaceError(f"unknown permission profile {profile!r}")
    ask = [r for r in ASK_RULES if profile == "interactive" or r not in GATED_ASK]
    return {"ask": ask, "deny": list(dict.fromkeys(deny_rules(delegated))), BYPASS_KEY: "disable"}


def _body(rule: str) -> tuple[str, str] | None:
    if not rule.endswith(")") or "(" not in rule:
        return None
    tool, body = rule[:-1].split("(", 1)
    return tool, body


def _globs(body: str) -> list[str]:
    """A rule body as glob patterns over the command text (`*` is any text). A final
    `:*` means the prefix alone or followed by a space and anything."""
    if body.endswith(":*"):
        return [body[:-2], body[:-2] + " *"]
    return [body]


def _intersects(p: str, q: str) -> bool:
    """True when some text matches both glob patterns (exact, not sampled)."""
    from functools import lru_cache

    @lru_cache(maxsize=None)
    def match(i: int, j: int) -> bool:
        if i == len(p) and j == len(q):
            return True
        if i < len(p) and p[i] == "*":
            return match(i + 1, j) or (j < len(q) and match(i, j + 1))
        if j < len(q) and q[j] == "*":
            return match(i, j + 1) or (i < len(p) and match(i + 1, j))
        return i < len(p) and j < len(q) and p[i] == q[j] and match(i + 1, j + 1)
    return match(0, 0)


def _covered(rule: str) -> bool:
    """True when an allow rule could match any call the generated rules ask about or
    deny: the glob languages of the two rules intersect."""
    if rule in ASK_RULES or rule in deny_rules():
        return True
    if rule in ("Bash", "Bash(*)") or rule.startswith("mcp__*"):
        return True
    if any(rule == server or rule.startswith(server + "__") or rule.startswith(server + "*")
           for server in BROWSER_SERVERS):
        return True
    mine = _body(rule)
    if mine is None:
        return False
    tool, body = mine
    for generated in ASK_RULES + deny_rules():
        theirs = _body(generated)
        if theirs and theirs[0] == tool and any(_intersects(a, b) for a in _globs(body) for b in _globs(theirs[1])):
            return True
    return False


def _gated(rule: str) -> bool:
    """True when `rule`'s glob language intersects a GATED_ASK route: the same
    intersection test `_covered` uses (reusing `_body`/`_globs`/`_intersects`),
    scoped to GATED_ASK instead of every generated rule. Catches a variant
    spelling that is not string-identical to a GATED_ASK entry but still
    overlaps one either way: a space instead of `:*` (`Bash(torque deploy *)`),
    an added flag (`Bash(sf project deploy start --target-org:*)`), or a
    broader prefix (`Bash(sf project deploy:*)`, which covers `start` too)."""
    if rule in GATED_ASK:
        return True
    if any(rule == server or rule.startswith(server + "__") or rule.startswith(server + "*")
           for server in BROWSER_SERVERS):
        return True
    mine = _body(rule)
    if mine is None:
        return False
    tool, body = mine
    for generated in GATED_ASK:
        theirs = _body(generated)
        if theirs and theirs[0] == tool and any(_intersects(a, b) for a in _globs(body) for b in _globs(theirs[1])):
            return True
    return False


def merge(settings: dict, generated: dict, profile: str = "interactive") -> dict:
    """The settings with the generated rules added, allow rules for those routes
    removed, the user's other rules kept, and bypass mode disabled. Under the
    unattended profile, an existing ask rule that gates a route (by glob
    intersection, `_gated`, not only a string-identical GATED_ASK entry) is
    dropped too (F13's counterpart at merge time): a rule the owner wrote
    earlier, before the workspace switched profile, must not survive the
    switch to unattended, even spelled with a different flag or prefix width."""
    out = dict(settings)
    perms = dict(out.get("permissions") or {})
    for key in ("ask", "deny"):
        existing = perms.get(key) if isinstance(perms.get(key), list) else []
        if key == "ask" and profile == "unattended":
            existing = [r for r in existing if not _gated(r)]
        perms[key] = list(dict.fromkeys([*existing, *generated[key]]))
    allow = perms.get("allow") if isinstance(perms.get("allow"), list) else []
    perms["allow"] = [r for r in allow if not (isinstance(r, str) and _covered(r))]
    perms[BYPASS_KEY] = generated[BYPASS_KEY]
    if perms.get("defaultMode") in SKIPPING_MODES:
        perms.pop("defaultMode")
    out["permissions"] = perms
    return out


def _drift_a15(settings: dict, generated: dict) -> list[str]:
    """Readiness problems: missing generated rules, allow rules that overlap their
    routes (the ask still wins, but the allow shows an intent to skip it), bypass mode."""
    perms = settings.get("permissions") if isinstance(settings.get("permissions"), dict) else {}
    ask = perms.get("ask") if isinstance(perms.get("ask"), list) else []
    deny = perms.get("deny") if isinstance(perms.get("deny"), list) else []
    allow = perms.get("allow") if isinstance(perms.get("allow"), list) else []
    problems = [f"missing ask rule {r}" for r in generated["ask"] if r not in ask]
    # V2-2: the ~ key rule stands in for the absolute one when it names this
    # account's own key (rules a setup delegate wrote carry only the ~ form).
    standing_in = (dict(zip(_absolute_key_rules(), HOME_KEY_RULES)) if _home_rule_is_the_key() else {})
    problems += [f"missing deny rule {r}" for r in generated["deny"]
                 if r not in deny and not (r in standing_in and standing_in[r] in deny)]
    problems += [f"allows {r}, which connected mode asks about or denies" for r in allow
                 if isinstance(r, str) and _covered(r)]
    if perms.get(BYPASS_KEY) != "disable":
        problems.append("bypass permissions mode is not disabled (permissions.disableBypassPermissionsMode)")
    if perms.get("defaultMode") in SKIPPING_MODES:
        problems.append(f"defaultMode is {perms['defaultMode']}, which skips the consultant's prompts")
    return problems


def drift(settings: dict, generated: dict, profile: str = "interactive") -> list[str]:
    """`_drift_a15`'s problems, plus, under the unattended profile, any ask rule
    that gates a route (`_gated`: a glob intersection, not only a
    string-identical GATED_ASK entry, so a variant spelling of the same route
    is caught too): a matching ask rule still declines the call even after the
    gate's hook returns allow (docs/connected-approval.md), so it must not be
    there for a route the gate itself decides."""
    problems = _drift_a15(settings, generated)
    if profile == "unattended":
        perms = settings.get("permissions") if isinstance(settings.get("permissions"), dict) else {}
        ask = perms.get("ask") if isinstance(perms.get("ask"), list) else []
        problems += [f"the unattended profile must not ask on {r}; the gate decides it by approval"
                     for r in ask if _gated(r)]
    return problems


def settings_path(workspace) -> Path:
    root, _ = ws.load_workspace(workspace)
    return ws._inside(root, root / ".claude" / "settings.json")


def load_sidecar(root) -> dict | None:
    """The setup sidecar's raw content, or None when it does not exist. A read
    failure (bad JSON, not an object) comes back as `{"schema": None}`, which
    `load_profile` turns into "invalid": fail closed, never treat an unreadable
    sidecar as absent-and-interactive."""
    path = Path(root) / PROFILE_FILE
    # V2 I1: only "no such file" means absent. `Path.exists()` also answers False
    # for a stat that fails (EACCES on the folder, for one), which would have read
    # an unstatable sidecar as absent-and-interactive.
    # V2-3 I1: lstat, not stat. A dangling symlink is a directory entry that
    # exists but cannot be resolved; stat would raise FileNotFoundError for it
    # and read it as absent. Only FileNotFoundError from lstat (no entry at all)
    # is absent; ENOTDIR (a path component is not a folder) is a structural
    # error, so invalid.
    try:
        os.lstat(path)
    except FileNotFoundError:
        return None
    except OSError:
        return {"schema": None}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"schema": None}
    return data if isinstance(data, dict) else {"schema": None}


def load_profile(root) -> str:
    """"interactive" only when no sidecar file exists yet. "invalid" whenever
    one does exist but is unreadable, is not a JSON object, or its "schema" or
    "profile" value does not match PROFILE_SCHEMA/PROFILES, a read failure
    included (fail closed: an existing, damaged sidecar is never treated the
    same as no sidecar at all). Otherwise the sidecar's own "profile" value."""
    data = load_sidecar(root)
    if data is None:
        return "interactive"
    if data.get("schema") != PROFILE_SCHEMA or data.get("profile") not in PROFILES:
        return "invalid"
    return data["profile"]


# The fail-closed shim's text in releases before the current one (gate.HOOK_SHIM_CODE),
# so a gate hook entry Torque wrote then is still recognised as Torque's own.
_EARLIER_SHIMS = (
    "import os,sys;sys.excepthook=lambda t,e,b:(print('Build-only mode: the gate could not load ('+t.__name__+"
    "': '+str(e)+'); blocking to fail closed.',file=sys.stderr,flush=True),os._exit(2));from torque.gate import "
    "main;sys.exit(main())",
    "import os,sys;sys.excepthook=lambda t,e,b:(print('De-identified mode: the gate could not load ('+t.__name__+"
    "': '+str(e)+'); blocking to fail closed.',file=sys.stderr,flush=True),os._exit(2));from torque.gate import "
    "main;sys.exit(main())",
    # 2.0.0a21's, before the message named the recovery step.
    "import os,sys;sys.excepthook=lambda t,e,b:(print('(Torque gate could not load: '+t.__name__+': '+str(e)+'; "
    "call blocked)',file=sys.stderr,flush=True),os._exit(2));from torque.gate import main;sys.exit(main())")
# The shell-form command Torque wrote (gate.hook_command; its first form lacked -I).
_TORQUE_SHELL_HOOK = re.compile(r'"(?P<python>[^"]+)" (?:-I )?-c "(?P<shim>[^"]+)"')
HOOK_EVENTS = ("PreToolUse", "PostToolUse", "PostToolUseFailure")


def gate_hook_item(python: str, event: str = "PreToolUse") -> dict:
    """The command hook that runs the gate, in Claude Code's exec form: `command` is
    the interpreter and `args` its argument vector, spawned with no shell, so nothing
    is quoted or parsed and no Git Bash is needed on Windows. Before a call it also
    sets "onFailure": "block" (Claude Code 2.1.295 and later): a hook that cannot
    start, for example because its interpreter moved, exits with a code other than 0
    or 2, or times out then blocks the call instead of letting it run. After a call
    there is nothing to block."""
    from . import gate
    from .cli import HOOK_TIMEOUT
    item = {"type": "command", "command": python.replace("\\", "/"), "args": ["-I", "-c", gate.HOOK_SHIM_CODE],
            "timeout": HOOK_TIMEOUT}
    if event == "PreToolUse":
        item["onFailure"] = "block"
    return item


def hook_calls(entry) -> list:
    """The calls of one entry in a settings file; none when it holds something else there."""
    calls = entry.get("hooks") if isinstance(entry, dict) else None
    return calls if isinstance(calls, list) else []


def gate_hook_call(item) -> tuple[str, ...] | str | None:
    """How a hook entry runs the gate: its argument vector in exec form (`args` set),
    its command line in shell form, or None when it does not run torque.gate."""
    if not isinstance(item, dict):
        return None
    command, args = item.get("command"), item.get("args")
    if isinstance(args, list):
        argv = (command, *args)
        if all(isinstance(word, str) for word in argv) and command and any("torque.gate" in word for word in argv):
            return argv
        return None
    return command if isinstance(command, str) and "torque.gate" in command else None


def torque_hook_python(item) -> str | None:
    """The interpreter of a gate hook entry Torque itself wrote, in either form and with
    any of its shims, or None for another entry, such as one the owner wrote. Only
    Torque's own entries are ever converted or pointed at another interpreter."""
    from . import gate
    shims = (gate.HOOK_SHIM_CODE, *_EARLIER_SHIMS)
    call = gate_hook_call(item)
    if isinstance(call, tuple):
        return call[0] if len(call) == 4 and call[1:3] == ("-I", "-c") and call[3] in shims else None
    match = _TORQUE_SHELL_HOOK.fullmatch(call.strip()) if isinstance(call, str) else None
    return match["python"] if match and match["shim"] in shims else None


def _gate_item(item) -> bool:
    return gate_hook_call(item) is not None


# With one of these Claude Code runs a hook beside the call, or for some calls only.
UNGATED_FIELDS = ("async", "asyncRewake", "if")


def unchecked_type(item: dict) -> str:
    """Why a host does not run this entry's command at all, or "": only the type "command" does."""
    kind = item.get("type")
    if kind == "command":
        return ""
    return ('has no type "command"' if kind is None else f"has the type {json.dumps(kind)} and not \"command\"")


def ungated(item: dict) -> str:
    """Why Claude Code does not wait for this entry's command before every call, or ""."""
    if kind := unchecked_type(item):
        return kind + ", so Claude Code does not run its command"
    return next((f'has "{field}" set, so Claude Code does not wait for it before every call'
                 for field in UNGATED_FIELDS if item.get(field)), "")


def _rewritten(item: dict, wanted: dict) -> dict:
    """Torque's own gate entry as `wanted` writes it; fields Torque does not set stay, but for
    those with which Claude Code would not wait for the check before a call."""
    drop = {"command", "args", "shell", "onFailure"} | (set(UNGATED_FIELDS) if "onFailure" in wanted else set())
    return {**{key: value for key, value in item.items() if key not in drop}, **wanted}


def _with_hooks(settings: dict, hook_python: str | None = None) -> dict:
    """Wire the fail-closed gate hook under PreToolUse, PostToolUse and
    PostToolUseFailure (matcher .*), in exec form (gate_hook_item). A gate entry
    Torque wrote earlier (by `workspace init`, build-only mode, another setup or an
    earlier version, in either form) is kept in its place and pointed at this
    interpreter: it may name one the account that runs the session cannot start
    (R43). A gate entry the owner wrote is left as it is, and none is added beside it.
    All three events are wired (F3): PostToolUse fires only for a Bash exit 0,
    and PostToolUseFailure fires instead of it for a nonzero exit
    (docs/connected-approval.md, "Host facts verified"), so recording execution
    (D14) needs both to see every call, not only the successful ones.

    Controller ruling R43: `hook_python` names the interpreter explicitly,
    defaulting to `sys.executable` (unchanged for the owner path, which
    ordinarily writes its own settings for its own later interactive session).
    A delegated write must not silently record the setup delegate's own
    `sys.executable`: that account's interpreter (its own venv, its own PATH)
    may not be one the different agent account that later runs the hook can
    execute at all, which would fail the hook open, not closed, exactly the
    failure this whole mechanism exists to prevent."""
    python = hook_python or sys.executable
    out = dict(settings)
    hooks = out.get("hooks") or {}
    if not isinstance(hooks, dict) or any(not isinstance(hooks.get(event) or [], list) for event in HOOK_EVENTS):
        raise ws.WorkspaceError(".claude/settings.json holds hooks in a form Claude Code does not read; correct or "
                                "remove them first")
    hooks = dict(hooks)
    for event in HOOK_EVENTS:
        wanted = gate_hook_item(python, event)
        entries, present = [], False
        for entry in hooks.get(event) or []:
            if any(map(_gate_item, hook_calls(entry))):
                if all(torque_hook_python(item) is not None for item in entry["hooks"]):
                    entry = {**entry, "matcher": ".*"}
                entry = {**entry, "hooks": [_rewritten(item, wanted) if torque_hook_python(item) is not None else item
                                            for item in entry["hooks"]]}
                present = True
            entries.append(entry)
        if not present:
            entries.append({"matcher": ".*", "hooks": [wanted]})
        hooks[event] = entries
    out["hooks"] = hooks
    return out


def _claude_wired(data: dict) -> bool | None:
    """Claude Code's settings run the gate before each call; None for a shape Torque does not rewrite."""
    hooks = data.get("hooks", {})
    if not isinstance(hooks, dict) or not isinstance(hooks.get("PreToolUse", []), list):
        return None
    return any(_gate_item(item) for entry in hooks.get("PreToolUse", []) for item in hook_calls(entry))


def _claude_merged(data: dict, entry: dict) -> dict:
    hooks = dict(data.get("hooks") or {})
    hooks["PreToolUse"] = [*(hooks.get("PreToolUse") or []), *entry["hooks"]["PreToolUse"]]
    return {**data, "hooks": hooks}


def _claude_converted(data: dict) -> tuple[dict, int]:
    """The settings with each gate entry Torque wrote in shell form, or with an earlier
    shim, rewritten as gate_hook_item writes it for the same interpreter, and how many
    changed. An entry the owner wrote, and Torque's current exec-form entry, are kept as
    they are."""
    from . import gate
    hooks = data.get("hooks")
    if not isinstance(hooks, dict):
        return data, 0
    count, out = 0, dict(hooks)
    for event in HOOK_EVENTS:
        if not isinstance(hooks.get(event), list):
            continue
        entries = []
        for entry in hooks[event]:
            if isinstance(entry, dict) and isinstance(entry.get("hooks"), list):
                items = []
                for item in entry["hooks"]:
                    python, call = torque_hook_python(item), gate_hook_call(item)
                    outdated = python is not None and (isinstance(call, str) or call[3] != gate.HOOK_SHIM_CODE)
                    current = _rewritten(item, gate_hook_item(python, event)) if outdated else item
                    count += current != item
                    items.append(current)
                entry = {**entry, "hooks": items}
            entries.append(entry)
        out[event] = entries
    return ({**data, "hooks": out}, count) if count else (data, 0)


def _antigravity_wired(data: dict) -> bool | None:
    """Antigravity's hook file runs the gate; None when the gate's name there holds something else."""
    from . import gate_antigravity as agy
    wired = any(agy.HOOK_MODULE in str(hook.get("command") or "")
                for spec in data.values() if isinstance(spec, dict)
                and isinstance(spec.get("PreToolUse"), list)
                for entry in spec["PreToolUse"] for hook in hook_calls(entry) if isinstance(hook, dict))
    return None if not wired and agy.HOOK_NAME in data else wired


def _antigravity_converted(data: dict) -> tuple[dict, int]:
    """Antigravity's hook file with each command Torque wrote before 2.0.0a29 replaced by
    today's for the same interpreter (it answers "deny" itself when the gate cannot
    start), and how many changed. Every other entry stays as it is."""
    from . import gate_antigravity as agy
    out, count = json.loads(json.dumps(data)), 0
    for spec in out.values():
        entries = spec.get("PreToolUse") if isinstance(spec, dict) else None
        for entry in entries if isinstance(entries, list) else []:
            for item in hook_calls(entry):
                written = agy.torque_hook(item.get("command")) if isinstance(item, dict) else None
                if written is not None and not written[1]:
                    item["command"] = agy.hook_command(written[0])
                    count += 1
    return (out, count) if count else (data, 0)


def _short_limit(timeout) -> bool:
    from . import gate_antigravity as agy
    return isinstance(timeout, (int, float)) and timeout < agy.HOOK_TIMEOUT


def _antigravity_rewritten(data: dict, python: str) -> dict:
    """Antigravity's hook file with Torque's own entry pointed at `python`, covering every
    tool, switched on and with time to answer. A command, a matcher or a switch that also serves someone
    else's hook stays as it is."""
    from . import gate_antigravity as agy
    out = json.loads(json.dumps(data))
    own = lambda item: isinstance(item, dict) and agy.torque_hook(item.get("command")) is not None
    for spec in out.values():
        entries = spec.get("PreToolUse") if isinstance(spec, dict) else None
        entries = entries if isinstance(entries, list) else []
        for entry in entries:
            calls = hook_calls(entry)
            alone = bool(calls) and all(map(own, calls))
            for item in filter(own, calls):
                item.update(type="command", command=agy.hook_command(python))
                if _short_limit(item.get("timeout")):
                    item["timeout"] = agy.HOOK_TIMEOUT
            if alone:
                entry["matcher"] = "*"
        if entries and all(hook_calls(entry) and all(map(own, hook_calls(entry))) for entry in entries) \
                and set(spec) <= {"PreToolUse", "enabled"}:
            spec.pop("enabled", None)
    return out


def _store(path: Path, data: dict) -> None:
    """Write a host's hook file: a new one, or the text of an existing one with its mode kept."""
    text = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    ws.private_folder(path.parent)
    if path.exists():
        # The file's mode and group stay: a settings file another account reads stays readable.
        ws._atomic_replace_text(path, text, keep_mode=True)
    else:
        ws.atomic_write_new(path, text)


def wire_gate_hooks(root, *, claude: bool = True, antigravity: bool = False, check: bool = False,
                    add: bool = True, python: str | None = None) -> list[dict]:
    """Add the gate's before-call hook where it is missing (unless not `add`): Claude
    Code's in .claude/settings.json and, with `antigravity`, Antigravity's in
    .agents/hooks.json, for the interpreter that runs this (`python`). A Claude Code
    gate entry Torque wrote in shell form is converted to exec form for the same
    interpreter, and an Antigravity entry it wrote before 2.0.0a29 to today's command;
    an entry the owner wrote and everything else in those files is kept,
    and a file that is not a JSON object is never rewritten. One row per host: host, path,
    status (present, added, converted; missing or to_convert under `check`; failed with a
    reason) and the entry to add by hand."""
    from . import gate_antigravity as agy
    python = python or sys.executable
    root = Path(root)
    rows = []
    if claude:
        entry = {"hooks": {"PreToolUse": [{"matcher": ".*", "hooks": [gate_hook_item(python)]}]}}
        rows.append(_wire(root, ".claude/settings.json", "Claude Code", entry, check, add,
                          _claude_wired, _claude_merged, _claude_converted))
    if antigravity:
        entry = agy.hook_entry(python)
        rows.append(_wire(root, ".agents/hooks.json", "Antigravity", entry, check, add,
                          _antigravity_wired, lambda data, entry: {**data, **entry}, _antigravity_converted))
    return rows


def _wire(root: Path, relative: str, host: str, entry: dict, check: bool, add: bool, wired, merged,
          converted=None) -> dict:
    """One host's part of wire_gate_hooks: `wired(data)` reads the file's state, `merged`
    adds the entry, and `converted` rewrites Torque's own older entries."""
    path = ws._inside(root, root.joinpath(*relative.split("/")))
    row = {"host": host, "path": relative, "entry": entry}
    try:
        data = ws._read_json(path) if path.exists() else {}
        state = wired(data)
    except ws.WorkspaceError:
        state = None
    if state is None:
        return {**row, "status": "failed",
                "reason": f"{relative} is not a JSON object, or holds its hooks in another shape, so Torque left "
                          "it as it is"}
    if state:
        data, count = converted(data) if converted else (data, 0)
        if not count:
            return {**row, "status": "present"}
        if check:
            return {**row, "status": "to_convert", "count": count}
        status = "converted"
    elif check or not add:
        return {**row, "status": "missing"}
    else:
        data, status = merged(data, entry), "added"
    new = not path.exists()
    try:
        _store(path, data)
        if new and os.name != "nt" and relative == ".claude/settings.json":
            # Readable to a setup delegate that later rewrites it with --with-hooks
            # (docs/delegated-approver.md); the workspace folder itself stays private.
            path.chmod(0o644)
    except OSError as exc:
        return {**row, "status": "failed", "reason": f"{relative} could not be written ({exc})"}
    return {**row, "status": status}


def torque_version_of(python: str) -> str | None:
    """The version of the Torque an interpreter holds, asked of it the way the hook starts it (-I);
    None when it does not answer."""
    try:
        done = subprocess.run([python, "-I", "-c", "import torque; print(torque.__version__)"], capture_output=True,
                              text=True, timeout=60)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return done.stdout.strip() or None if done.returncode == 0 else None


def _gate_items(root: Path):
    """(host, file, its data, hook entry, interpreter, whether Torque wrote it) for every gate entry of the workspace."""
    from . import gate_antigravity as agy
    for host, relative in (("Claude Code", ".claude/settings.json"), ("Antigravity", ".agents/hooks.json")):
        try:
            data = ws._read_json(root.joinpath(*relative.split("/")))
        except (ws.WorkspaceError, OSError):
            continue
        specs = [data.get("hooks")] if host == "Claude Code" else list(data.values())
        for item in (item for spec in specs if isinstance(spec, dict) for entries in spec.values()
                     if isinstance(entries, list) for entry in entries
                     for item in hook_calls(entry) if isinstance(item, dict)):
            if host == "Claude Code":
                call, python = gate_hook_call(item), torque_hook_python(item)
                if call is not None:
                    yield host, relative, data, item, python or (call[0] if isinstance(call, tuple) else None), python is not None
            else:
                command, written = str(item.get("command") or ""), agy.torque_hook(item.get("command"))
                if written is not None:
                    yield host, relative, data, item, written[0], True
                elif command.endswith(f" -I -m {agy.HOOK_MODULE}"):
                    yield host, relative, data, item, command[:-len(f" -I -m {agy.HOOK_MODULE}")].strip('"'), False


def other_gates(root) -> list[dict]:
    """The gate hooks of this workspace that run another version of Torque than this one: an update
    installed in another place leaves them as they are. One row per host and interpreter: host,
    path, python, version, and whether Torque wrote the entry (`movable`)."""
    here = sys.executable.replace("\\", "/")
    rows, known = [], {here: __version__}
    for host, relative, _data, _item, python, own in _gate_items(Path(root)):
        if not python:
            continue
        if python not in known:
            known[python] = torque_version_of(python)
        row = {"host": host, "path": relative, "python": python, "version": known[python], "movable": own}
        if known[python] not in (None, __version__) and row not in rows:
            rows.append(row)
    return rows


def move_gate_hooks(root) -> list[str]:
    """Point the gate entries Torque wrote at the interpreter that runs this; returns the files changed.
    An entry the owner wrote, and everything else in those files, stays."""
    from . import gate_antigravity as agy
    changed: dict[str, dict] = {}
    for _host, relative, data, item, _python, own in _gate_items(Path(root)):
        wanted = dict(item)
        if own and relative == ".claude/settings.json":
            event = next((name for name, entries in data["hooks"].items() if isinstance(entries, list)
                          and any(item is held for entry in entries for held in hook_calls(entry))), "PreToolUse")
            wanted = _rewritten(item, gate_hook_item(sys.executable, event))
        elif own:
            wanted["command"] = agy.hook_command(sys.executable)
        if wanted != item:
            item.clear()
            item.update(wanted)
            changed[relative] = data
    for relative, data in changed.items():
        path = ws._inside(Path(root), Path(root).joinpath(*relative.split("/")))
        ws._atomic_replace_text(path, json.dumps(data, indent=2, ensure_ascii=False) + "\n", keep_mode=True)
    return list(changed)


def _owner_presence(presence, confirm) -> None:
    """The a15 check of write_settings, unchanged: presence, and the typed code
    unless a caller injects presence without a confirm."""
    injected = presence is not None
    if presence is None:
        from .presence import operator_present as presence
    check = presence()
    if not check.ok:
        raise ws.WorkspaceError(f"the owner writes permission rules at a real terminal: {check.reason}")
    if confirm is not None or not injected:
        if confirm is None:
            from .presence import confirm_code as confirm
        if not confirm():
            raise ws.WorkspaceError("the confirmation code did not match; nothing was written")


def write_settings(workspace, presence=None, confirm=None, *, profile="interactive", with_hooks=False,
                   delegated=False, model_id=None, env=None, ancestors=None, getuid=None,
                   root_owner=None, hook_python=None) -> Path:
    """Merge the generated rules into WORKSPACE/.claude/settings.json: the owner at
    a terminal, or the workspace's setup delegate (SETUP_WRITES["permissions"]).
    The unattended profile is only for a tier 2 workspace with a named, matching
    approver delegate (delegation.delegated_tier2); a tier 1 (hmac) or
    non-connected workspace refuses with reason class tier-2-required. On the
    delegated path this decision, and the settings path itself, come from
    `delegation._delegated_actor_and_config`'s own single protected read, never a
    second, separately timed `ws.load_workspace` (fix round 1, important 1): that
    call's own agent-session check runs first, so an AI session refuses with
    agent-session before any tier-2 decision is even reached, delegated or not.
    The owner path is unaffected: `ws.load_workspace` after the owner's own
    presence check, exactly as a15 and D2's `set_ai_access` do it.

    F12: a file the calling delegate's own uid wrote defaults to 0600 (mkstemp),
    unreadable to the different account the gate and hooks later run as; both the
    settings file and the sidecar relax to 0644 (the containing .claude directory
    to 0755) whenever this write is delegated or the profile is unattended. The
    harness chowns them to root afterward (matches workspace.py's
    set_ai_access/_connected_rule and consent.py's _save). The owner/interactive
    path is unchanged (still mkstemp's 0600/0700). R55 (spec requirement 22,
    superseding fix round 1's minor 4): `.claude` itself relaxes only when this
    call is the one that created it (existence read before `mkdir`), exactly
    like `workspace.py`'s `_connected_rule`/`.claude/rules`; a preexisting
    `.claude` is never re-moded as a side effect of this call, whoever owns it.

    F13, extended by fix round 1's important 2: the sidecar is also (re)written,
    reflecting the new profile, whenever one already exists, even on a plain
    owner/interactive write with no delegation and no unattended profile; and it
    is written before the settings file's own mode is relaxed, not after, so a
    chmod failure past that point (a directory this call cannot own, an
    unexpected OS error) can never leave settings.json rewritten to a new profile
    while the sidecar still names the old one: both files' *content* is always
    written together, before either file's *mode* is touched.

    Controller ruling R43: `hook_python` (default `sys.executable`) is the
    explicit interpreter path baked into the gate hook command when
    `with_hooks` is set, and is recorded in the sidecar's own "hook_python" key;
    see `_with_hooks`.

    `root_owner` (a callable `Path -> int`, default `path.stat().st_uid`) is
    threaded straight through to `delegation._delegated_actor_and_config`: it
    exists only so a test can name a workspace-directory owner distinct from the
    delegate's own uid (controller ruling R41, a delegate must be a separate OS
    account from the one that owns the workspace directory; landed in D1's fix
    round 1 after this task's brief was written, same as D2's identically named
    parameter)."""
    ws.require_writable(workspace)
    from . import delegation
    if profile not in PROFILES:
        raise ws.WorkspaceError(f"unknown permission profile {profile!r}")
    actor = None
    if delegated:
        actor, config, root = delegation._delegated_actor_and_config(
            workspace, "setup", model_id=model_id, getuid=getuid, env=env, ancestors=ancestors,
            root_owner=root_owner)
    else:
        _owner_presence(presence, confirm)
        root, config = ws.load_workspace(workspace)
    if profile == "unattended":
        if not delegation.delegated_tier2(config):
            raise delegation.Refusal("tier-2-required", "the unattended profile is only for a tier 2 workspace "
                                                        "whose approver is a named delegate")
    path = ws._inside(root, root / ".claude" / "settings.json")
    claude_existed = path.parent.exists()
    ws.private_folder(path.parent)
    current = ws._read_json(path) if path.exists() else {}
    merged = merge(current, generate(profile, delegated=actor is not None), profile)
    resolved_hook_python = None
    if with_hooks:
        resolved_hook_python = (hook_python or sys.executable).replace("\\", "/")
        merged = _with_hooks(merged, resolved_hook_python)
    text = json.dumps(merged, indent=2, ensure_ascii=False) + "\n"
    if path.exists():
        ws._atomic_replace_text(path, text)
    else:
        ws.atomic_write_new(path, text)
    agent_readable = actor is not None or profile == "unattended"
    target = ws._inside(root, root / PROFILE_FILE)
    write_sidecar = agent_readable or target.exists()
    if write_sidecar:
        import hashlib
        sidecar = {"schema": PROFILE_SCHEMA, "profile": profile, "written_at": ws._now(),
                   "written_by": (actor or delegation.human_actor()).as_dict(),
                   "settings_sha256": hashlib.sha256(text.encode()).hexdigest()}
        if resolved_hook_python is not None:
            sidecar["hook_python"] = resolved_hook_python
        body = json.dumps(sidecar, indent=2) + "\n"
        ws._atomic_replace_text(target, body) if target.exists() else ws.atomic_write_new(target, body)
    # Both files now hold matching content; only file/directory modes remain, so
    # a failure from here on (a directory this call cannot chmod, an unexpected
    # OS error) can no longer leave settings.json rewritten without a sidecar
    # that reflects it.
    if agent_readable and os.name != "nt":
        path.chmod(0o644)
        if not claude_existed:
            path.parent.chmod(0o755)
        if write_sidecar:
            target.chmod(0o644)
    return path
