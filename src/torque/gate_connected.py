"""Connected mode's decision for one tool call.

Reads are allowed for the client the session was launched for, on the orgs that
client's consent lists; check-only deploys and test runs are allowed and logged;
an org write is allowed only by consuming an approval the consultant granted for
that exact call; a browser action needs a granted browser window; anything the
gate cannot check asks the consultant (and is refused when prompts are skipped);
approval administration is refused, and so is a command that prints or takes a
credential (`sf org display`, `sf org open --url-only`, `sf org login`) or lists
every org on the machine (`sf org list`), with or without an approval. See
docs/connected-approval.md."""
from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import shutil
import urllib.parse

from . import approval, consent, gate, workspace as ws
from .connected_routes import (BROWSER_DATA_CLASSES, INITIATIVE_OWNER, ORG_IDENTITY, Route, classify,
                               is_simple)

RANK = {"allow": 0, "ask": 1, "deny": 2}
PREFIX = "Connected mode: "
# The query that answers "which org is this alias?" without printing a credential. It reads
# the org's own identity, which the consent records, so metadata consent covers it
# (connected_routes.ORG_IDENTITY).
ORG_IDENTITY_QUERY = ('sf data query --query "SELECT Id, Name, IsSandbox, OrganizationType FROM Organization" '
                      '--target-org ALIAS')
CREDENTIAL_REASON = ("`{detail}` prints or takes a credential (an access token, a login URL or a password), so "
                     "the session never runs it, with or without an approval. {identity} The consultant runs "
                     "logins in their own terminal.")
# The approval requests a refusal names, written out so they parse as given. {workspace} is the
# workspace's own path (_workspace_word): a write runs in a project folder below it.
WRITE_REQUEST = ("torque approval request --workspace {workspace} --client {client} --change ID --org {org} "
                 "-- <this exact command>")
BROWSER_REQUEST = ("torque approval request --workspace {workspace} --client {client} --change ID --org {org} "
                   "--browser --minutes 20 --purpose TEXT")
ALL_ORGS_REASON = ("`{detail}` lists every org this machine is logged in to, including orgs outside "
                   "{client}'s consent, so the session never runs it. Use the org aliases in the client's "
                   "consent (`torque client consent show --workspace {workspace} --client {name}`).")
GUARDED_HINT = (" Record data is any plain query or export of the org's records, even one that only counts "
                "them. What this org's consent covers instead is guarded reads: `torque guarded` with {lanes}; "
                "each takes --workspace, --client and --target-org, and `torque guarded --help` lists them.")
GUARDED_LANES = {"counts": ("counts", "fill-rate"), "config_records": ("config",),
                 "test_records": ("record", "related")}
# What the session is told when a route needs a prompt and its permission mode shows none.
SKIPPED_REASON = ("`{detail}` {why}. This session cannot run it: its permission mode ({mode}) shows the "
                  "consultant no prompts. Nothing ran. Stop and tell the consultant: they run it in their own "
                  "terminal, or start a session in the default, acceptEdits or plan permission mode{approval}. "
                  "Do not change the permission mode yourself.")
SKIPPED_WHY = {"unverifiable": "is something the gate cannot check, so the consultant has to see it first",
               "org_write": "changes an org, and each change needs the consultant's approval",
               "browser_write": "changes an org through a browser, and each change needs the consultant's approval"}
# Permission modes in which the host shows the consultant a prompt. Any other named
# mode (bypassPermissions, auto, dontAsk, or one this version does not know) is refused
# for routes the gate cannot check. A missing mode is treated as a prompting one: hosts
# and callers that do not send the field (the doctor probe, older hosts) keep the ask.
PROMPT_MODES = ("default", "acceptEdits", "plan")


@dataclass(frozen=True)
class Decision:
    action: str
    reason: str
    approved: str | None = None   # the approval (or browser window) this allow used


def ask_json(reason: str) -> str:
    return json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "ask",
                                              "permissionDecisionReason": reason}})


def allow_json(reason: str) -> str:
    return json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "allow",
                                              "permissionDecisionReason": reason}})


def unattended(root: Path) -> bool:
    """The workspace runs the unattended permission profile, which is honored only
    for a tier 2 workspace whose approver is a named delegate."""
    from . import delegation, permissions
    try:
        config = ws.load_workspace(root)[1]
    except (OSError, ws.WorkspaceError):
        return False
    return permissions.load_profile(root) == "unattended" and delegation.delegated_tier2(config)


def _worst(decisions: list[Decision]) -> Decision:
    return max(decisions, key=lambda d: RANK[d.action]) if decisions else Decision("allow", "")


def _deny(text: str) -> Decision:
    return Decision("deny", PREFIX + text)


def _bound_client(env, workspace: Path) -> str | None:
    value = env.get("TORQUE_CLIENT")
    if not value:
        return None
    try:
        slug = ws.slug_for(value)
    except ws.WorkspaceError:
        return None
    return slug if (workspace / "clients" / slug / "client.json").is_file() else None


def _workspace_word(workspace: Path, tool_name: str) -> str:
    """The workspace's path as one word of the shell the session runs its commands in: a
    PowerShell call gets PowerShell's quoting, a Bash call POSIX quoting (Git Bash on Windows
    too), any other tool the platform's (ws.command_text)."""
    windows = True if "powershell" in tool_name.casefold() else False if tool_name == "Bash" else None
    return ws.command_text([os.path.realpath(str(workspace))], windows=windows)


def _identity_advice(bound: str | None, item: dict | None, problems: list[str]) -> str:
    """How the session learns which org an alias points to: the identity query where the bound
    client's consent lets it run for an approved org, otherwise from the consultant. A refusal
    never names a command the gate would refuse in turn."""
    if bound and not problems and any({"metadata", "records"} & consent.data_allowed(item, org["alias"])
                                      for org in consent._orgs(item)):
        return f"To check which org one of {bound}'s approved aliases points to, run {ORG_IDENTITY_QUERY}."
    return "To check which org an alias points to, ask the consultant."


def _guarded(workspace: Path, bound: str | None) -> list[Path]:
    """Folders a client-bound connected session treats as other engagements'
    context: every other client and every internal initiative."""
    clients = workspace / "clients"
    initiatives = [workspace / "initiatives"] if (workspace / "initiatives").exists() else []
    if not bound:
        return [clients, *initiatives]
    try:
        return [p for p in clients.iterdir() if p.name != bound and (p.is_dir() or p.is_symlink())] + initiatives
    except OSError:
        return [clients, *initiatives]


FILE_WRITE_TOOLS = {"Write", "Edit", "MultiEdit", "NotebookEdit"}


def _protected_roots(env) -> tuple[list[Path], list[Path]]:
    """(folders no recognized tool may name, extra folders no file tool may write).

    The first holds the Salesforce CLI's credentials, alias and config files and
    its installation and plugins: changing them would send an approved command
    to another org or run other code under an approved command's name. The
    second is every folder on PATH this account can write, where a program of
    the same name as an approved one could be placed."""
    home = Path(os.path.realpath(str(env.get("HOME") or Path.home())))
    named = [home / ".sf", home / ".sfdx", home / ".local" / "share" / "sf", home / ".config" / "sf",
             home / ".cache" / "sf", Path(os.path.realpath(str(approval.key_path())))]
    executable = shutil.which("sf", path=env.get("PATH"))
    if executable:
        real = Path(os.path.realpath(executable))
        named.append(real.parent.parent if real.parent.name == "bin" else real.parent)
    writable = []
    for entry in (env.get("PATH") or "").split(os.pathsep):
        if entry and os.path.isdir(entry) and os.access(entry, os.W_OK):
            writable.append(Path(os.path.realpath(entry)))
    return named, writable


def _protected_reason(tool_name: str, tool_input: dict, cwd: Path, env) -> str:
    named, writable = _protected_roots(env)
    targets: list[Path] = []
    if tool_name in FILE_WRITE_TOOLS or tool_name in gate.READ_TOOLS:
        key = gate.PATH_TOOLS.get(tool_name, "file_path")
        raw = tool_input.get(key) or tool_input.get("notebook_path")
        if isinstance(raw, str) and raw:
            target = gate._resolve(cwd, raw)
            if any(gate._is_within(target, root) for root in named):
                return ("the approval key and the Salesforce CLI's credentials, aliases, configuration and "
                        "installation stay out of it")
            if tool_name in FILE_WRITE_TOOLS and any(gate._is_within(target, root) for root in writable):
                return ("writing into a folder on PATH could replace a program an approved command runs; "
                        "the consultant installs programs")
        return ""
    for text in [tool_input["command"]] if isinstance(tool_input.get("command"), str) else \
            list(gate._command_strings(tool_input)):
        for toks, _ in gate._segments_with_separators(gate._expand_home_in_command(text)):
            programs = {gate._basename(tok) for tok in toks} & gate.WEB_READERS.keys()
            for tok in toks:
                for part in (tok, *(file for program in programs for file in gate.sent_file(program, tok))):
                    targets += gate._token_paths(part, cwd)[0]
    if any(gate._is_within(t, root) for t in targets for root in named):
        return "the Salesforce CLI's credentials, aliases, configuration and installation stay out of it"
    return ""


# My Domain host suffixes, with the kind of org they belong to.
_SF_SUFFIXES = tuple((f".{kind}.{rest}" if kind != "prod" else f".{rest}", kind)
                     for kind in ("sandbox", "develop", "scratch", "prod")
                     for rest in ("my.salesforce.com", "lightning.force.com", "my.salesforce-setup.com",
                                  "vf.force.com", "my.site.com", "file.force.com"))
_URL_RE = re.compile(r"https?://[^\s\"'<>]+", re.IGNORECASE)


def org_key(url: str) -> tuple[str, str] | None:
    """(My Domain name, org kind) for a Salesforce org URL or host; None for any
    other host (including Salesforce sites that are not an org, such as login)."""
    host = (urllib.parse.urlsplit(url).hostname if "://" in url else url.split("/")[0]) or ""
    host = host.casefold().rstrip(".")
    for suffix, kind in _SF_SUFFIXES:
        if host.endswith(suffix) and len(host) > len(suffix):
            return host[:-len(suffix)], kind
    return None


def _same_org(found: tuple[str, str], approved: tuple[str, str]) -> bool:
    """The host belongs to the approved org: same kind, same My Domain name, or that
    name followed by a Visualforce or package suffix (`acme--c`)."""
    return found[1] == approved[1] and (found[0] == approved[0] or found[0].startswith(approved[0] + "--"))


def browser_org(item: dict | None, url: str) -> tuple[bool, str | None]:
    """(is a Salesforce org URL, the approved alias it belongs to or None)."""
    found = org_key(url)
    if found is None:
        return False, None
    for org in consent._orgs(item):
        approved = org_key(org.get("instance_url") or "")
        if approved and _same_org(found, approved):
            return True, org["alias"]
    return True, None


def _other_workspace(route: Route, cwd, workspace) -> bool:
    """A route that names its workspace (a guarded read) names another one than the
    workspace this decision is for."""
    if route.workspace is None:
        return False
    try:
        named = os.path.realpath(os.path.join(str(cwd), os.path.expanduser(route.workspace)))
        return os.path.normcase(named) != os.path.normcase(os.path.realpath(str(workspace)))
    except (OSError, ValueError):
        return True


def _route_client(route: Route) -> str | None:
    if route.client is None:
        return None
    if route.client == "*":
        return "*"
    if route.client.startswith(INITIATIVE_OWNER):
        return "<initiative>"
    try:
        return ws.slug_for(route.client)
    except ws.WorkspaceError:
        return "<invalid>"


def decide_connected(tool_name, tool_input, workspace, cwd, *, env, permission_mode=None, session_id=None,
                     tool_use_id=None) -> Decision:
    workspace = Path(workspace)
    tool_input = tool_input if isinstance(tool_input, dict) else {}
    oversized = gate._oversized_reason(tool_name, tool_input)
    if oversized:
        return _deny(oversized.replace("Build-only mode: ", ""))
    bound = _bound_client(env, workspace)
    ok, reason = gate._decide(tool_name, tool_input, workspace, cwd, org_rules=False,
                              guarded=_guarded(workspace, bound))
    if not ok:
        text = reason.replace("Build-only mode: ", "")
        if "client context" in text and bound:
            # The bound client's own folder is open here, so the build-only sentence would say too much.
            general = "client context stays out of the AI session"
            text = (text.replace(general, f"this session is bound to {bound}, and other clients' folders stay "
                                          "out of it", 1) if general in text
                    else text + f" This session is bound to {bound}; other clients' folders stay out of it.")
        return _deny(text)
    protected = _protected_reason(tool_name, tool_input, Path(cwd), env)
    if protected:
        return _deny(protected + ".")
    routes = classify(tool_name, tool_input)
    if all(r.kind == "local" and _route_client(r) in (None, bound) and not _other_workspace(r, cwd, workspace)
           for r in routes):
        return Decision("allow", "")
    from . import permissions
    if permissions.load_profile(workspace) == "invalid":
        # V2 I1: fail closed before anything below can consume an approval. A
        # damaged or unreadable sidecar is never read as the interactive profile.
        return _deny(f"the permission profile ({permissions.PROFILE_FILE}) is unreadable or invalid. "
                     "The consultant reruns the permissions setup step.")
    unbound = _deny("no client is bound to this session. The consultant starts it with "
                    "`torque launch --workspace W --client NAME`.")
    config = ws.load_workspace(workspace)[1]
    item = consent.load_consent(workspace, bound) if bound else None
    problems = consent.consent_problems(item, client=bound)
    command = tool_input.get("command") if isinstance(tool_input.get("command"), str) else ""
    writes = [r for r in routes if r.kind == "org_write"]
    decisions: list[Decision] = []
    pending_write: Route | None = None
    after_allow: list = []
    approved_id: str | None = None
    skipping = bool(permission_mode) and permission_mode not in PROMPT_MODES
    guarded_on = ws.guarded_reads_on(config)
    name = bound or "NAME"
    here = _workspace_word(workspace, tool_name)

    def lanes(org) -> str:
        """What guarded reads can answer for this org where a plain record read cannot, or ''."""
        allowed = consent.data_allowed(item, org)
        classes = [name for name in consent.GUARDED_CLASSES if name in allowed]
        if not guarded_on or "records" in allowed or not classes:
            return ""
        return GUARDED_HINT.format(lanes=", ".join(
            " or ".join(f"`{lane}`" for lane in GUARDED_LANES[name]) + f" (class {name})" for name in classes))

    browser_tool = tool_name.startswith("mcp__") and gate._mcp_surface(tool_name) == "browser"
    if browser_tool:
        # An explicit foreign URL is additional evidence of a scope violation.
        # A matching URL cannot authorize a browser read or change below.
        for url in [u for v in gate._string_values(tool_input) for u in _URL_RE.findall(v)]:
            is_org, alias = browser_org(item, url)
            if is_org and (alias is None or not bound):
                decisions.append(_deny(f"{url.split('?')[0]} is a Salesforce org that is not in "
                                       f"{bound or 'a bound client'}'s consent."))
    for route in routes:
        client = _route_client(route)
        if route.kind == "credential":
            # Refused before anything else, bound or not: no consent or approval covers it.
            decisions.append(_deny(CREDENTIAL_REASON.format(detail=route.detail,
                                                            identity=_identity_advice(bound, item, problems))))
        elif route.kind == "all_orgs":
            decisions.append(_deny(ALL_ORGS_REASON.format(detail=route.detail, client=bound or "the bound client",
                                                          name=name, workspace=here)))
        elif not bound and (client is not None or route.kind not in ("local", "admin", "unverifiable")):
            decisions.append(unbound)
        elif client not in (None, bound):
            owner = (f"the internal initiative {route.client[len(INITIATIVE_OWNER):]}"
                     if client == "<initiative>" else route.client)
            decisions.append(_deny(f"this session is bound to {bound}; it cannot act for {owner}."))
        elif _other_workspace(route, cwd, workspace):
            decisions.append(_deny("a guarded read names another workspace than the one this session works in."))
        elif route.workspace is not None and route.kind == "read" and command and not is_simple(command, tool_name):
            # `cd elsewhere && torque guarded ... --workspace .` would read another folder's
            # workspace than the one the path was checked against.
            decisions.append(_deny("run a guarded read on its own, with nothing chained, piped or redirected."))
        elif route.kind not in ("local", "admin") and route.org is not None and problems:
            decisions.append(_deny(f"{bound}'s consent is not usable: " + "; ".join(problems) + "."))
        elif route.kind not in ("local", "admin") and route.org is not None \
                and consent.approved_org(item, route.org) is None:
            decisions.append(_deny(f"org {route.org!r} is not in {bound}'s consent."))
        elif skipping and route.kind in ("unverifiable", "org_write", "browser_write"):
            decisions.append(_deny(SKIPPED_REASON.format(
                detail=route.detail, why=SKIPPED_WHY[route.kind], mode=permission_mode,
                approval="" if route.kind == "unverifiable" else ", where the session first asks for an "
                         "approval (`torque approval request ... -- <the exact command>`)")))
        elif route.kind == "local":
            decisions.append(Decision("allow", ""))
        elif route.kind == "admin":
            decisions.append(_deny(f"`{route.detail}`: only the consultant runs this, in their own terminal. "
                                   "If the work needs it, tell the consultant."))
        elif route.kind == "no_org":
            decisions.append(_deny(f"{route.detail}: name exactly one org with --target-org (-o); "
                                   "the default org is never used in connected mode."))
        elif route.kind == "unverifiable":
            text = (f"the gate cannot check what `{route.detail}` does. Read it (and any script it runs) "
                    "before allowing it; it must not write to an org without an approval. Run untrusted "
                    "project tooling in an isolated environment without Salesforce credentials; "
                    "a host prompt does not provide that isolation.")
            decisions.append(Decision("ask", PREFIX + text))
        elif route.kind == "browser_read":
            decisions.append(_deny("external browser and desktop reads have no verified org context. "
                                   "Use Torque's isolated browser with --target-org ORG, consent for "
                                   "metadata and record data, and a granted browser window."))
        elif problems:
            decisions.append(_deny(f"{bound}'s consent is not usable: " + "; ".join(problems) + "."))
        elif route.org is not None and consent.approved_org(item, route.org) is None:
            decisions.append(_deny(f"org {route.org!r} is not in {bound}'s consent."))
        elif route.kind in ("read", "check_only"):
            category = route.data or "metadata"
            allowed_data = consent.data_allowed(item, route.org)
            if category == ORG_IDENTITY:
                # The org's own identity: metadata consent covers it, and so does record data
                # (the Organization row is a record), as it did before.
                category = "records" if "records" in allowed_data and "metadata" not in allowed_data else "metadata"
            lane = category in consent.GUARDED_CLASSES
            # Every `torque guarded` read carries its workspace: the two that read only
            # metadata (`org`, `policy candidates`) are behind the same switch.
            if (lane or route.workspace is not None) and not ws.guarded_reads_on(config):
                decisions.append(_deny("guarded reads are off for this workspace. The owner turns them on at a "
                                       "real terminal with `torque workspace guarded-reads on --path W`."))
            elif (category not in allowed_data and not (lane and "records" in allowed_data)) \
                    or (lane and "metadata" not in allowed_data):
                label = {"records": "record data", "debug_logs": "debug logs", "config_records":
                         "configuration records", "test_records": "test records"}.get(category, category)
                decisions.append(_deny(f"{bound}'s consent does not cover {label} for {route.org}."
                                       if lane else f"{bound}'s consent does not cover {label}."
                                       + (lanes(route.org) if category == "records" else "")))
            else:
                if route.kind == "check_only":
                    after_allow.append(lambda org=route.org: approval.log_activity(
                        workspace, bound, {"action": "check-only", "org_alias": org, "command": command or tool_name,
                                           "session_id": session_id, "tool_use_id": tool_use_id}))
                decisions.append(Decision("allow", ""))
        elif route.kind == "browser_write" and not route.org:
            # A browser MCP or devtools tool cannot show which org its page is in after
            # navigation and redirects, so it never makes changes in connected mode.
            decisions.append(_deny("browser changes go through Torque's own browser, `torque browser ... "
                                   "--target-org ORG`, which checks each request's org against a granted "
                                   "window; external browser tools have no verified org context."))
        elif route.kind == "browser_write":
            if not set(BROWSER_DATA_CLASSES) <= consent.data_allowed(item, route.org):
                decisions.append(_deny(f"{bound}'s browser consent must cover metadata and record data."))
                continue
            window = approval.find_browser_approval(workspace, bound, route.org, config=config)
            if window and route.headed and window.get("delegated") is not False:
                decisions.append(_deny(f"the browser window for {route.org} was granted by a delegated approver, "
                                       "so Torque's browser runs headless only: run it without --headed."))
            elif window:
                approved_id = window["id"]
                after_allow.append(lambda win=window: approval.note_browser_use(
                    workspace, bound, win, tool_name=tool_name, session_id=session_id, tool_use_id=tool_use_id))
                decisions.append(Decision("allow", ""))
            else:
                decisions.append(_deny(f"browser changes in {route.org} need a browser window for {route.org}: "
                                       f"`{BROWSER_REQUEST.format(workspace=here, client=name, org=route.org)}`, "
                                       "then the consultant grants it."))
        elif route.kind == "org_write":
            if len(writes) != 1 or (command and not is_simple(command, tool_name)):
                decisions.append(_deny("run one approved write command on its own, with nothing chained, "
                                       "piped or redirected."))
                continue
            # Consumed only after every other route is decided (below), so a call that is
            # denied for another reason never uses up its approval.
            pending_write = route
        else:
            decisions.append(_deny(f"unrecognized route {route.kind}."))
    worst = _worst(decisions)
    if worst.action == "ask" and pending_write is not None:
        # A yes at the prompt must not stand in for the write's approval: one reading of
        # the line found the write, another found something the gate cannot check
        # (`$result = sf project deploy start ...` in PowerShell, `env -C DIR sf ...`).
        return _deny("this command holds an org write and something the gate cannot check. Run the one "
                     "approved write command on its own, with nothing before it.")
    if worst.action != "allow":
        return worst
    if pending_write is not None:
        if tool_name.startswith("mcp__"):
            key = approval.call_key_for_mcp(tool_name, tool_input)
        else:
            key = approval.call_key_for_command(command)
        used, why = approval.consume(workspace, bound, key, pending_write.org, config=config,
                                     session_id=session_id, tool_use_id=tool_use_id, cwd=cwd)
        if not used:
            request = WRITE_REQUEST.format(workspace=here, client=bound, org=pending_write.org)
            return _deny(f"{why}. Ask for it with `{request}`, then stop until the consultant grants it.")
        approved_id = why
    try:
        for record in after_allow:
            record()
    except (OSError, ws.WorkspaceError) as exc:
        return _deny(f"the action could not be recorded ({exc}); it was refused.")
    return Decision(worst.action, worst.reason, approved_id if worst.action == "allow" else None)
