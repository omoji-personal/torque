"""One entry point, with lazy adapters to the existing Salesforce workflow packages."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import importlib
from importlib import resources
import importlib.util
import inspect
import io
import json
import os
import re
from pathlib import Path, PurePath, PureWindowsPath
import shutil
import stat
import sys
import subprocess

from . import __version__
from . import cli_approval
from . import delegation
from . import hosts
from . import workspace as ws

DELEGATES = {
    "advisory": "jsc_advisory.cli",
    "qa": "jsc_qa.cli",
    "revert": "jsc_revert.cli",
    "logs": "jsc_loganalyzer.cli",
    "browser": "jsc_browser_tests.cli",
    "meeting": "meeting_processor.cli",
    "lesson": "jsc_memory.cli",
    "probes": "jsc_probes.cli",
    "ai-regression": "jsc_ai_prompt_regression.cli",
}
PUBLIC_ROUTES = {"deploy": ("revert", ["deploy"]), "data": ("revert", ["data"]),
                 "org": ("revert", ["org"]), "recover": ("revert", ["revert"])}
# Old path overrides must not carry one client's data directory into another client's scope.
STATE_OVERRIDES = (
    "JSC_MEMORY_ROOT", "JSC_MEMORY_DIR", "JSC_REVERT_DIR", "JSC_SESSION_SPOOL_DIR",
    "JSC_QA_SKIP_TOKEN_PATH", "JSC_DEPLOY_INTENT_TOKEN_PATH", "JSC_QA_ADV_PROBE_OUT",
    "TORQUE_QA_ROUTER", "TORQUE_TEST_USERS", "TORQUE_BROWSER_FLOWS", "TORQUE_BROWSER_REGISTRY",
    "TORQUE_AI_FIXTURES",
    "TORQUE_PARITY_SCRIPT", "TORQUE_BASELINE_ORG",
)


def _print_json(value: object) -> None:
    print(json.dumps(value, indent=2, ensure_ascii=False))


ERROR_SCHEMA = "torque.error/1"


class UsageError(Exception):
    """An argument error, with the parser of the command it belongs to."""

    def __init__(self, parser: argparse.ArgumentParser, message: str):
        super().__init__(message)
        self.parser, self.message = parser, message


class TorqueParser(argparse.ArgumentParser):
    """argparse that reports an argument error to main() instead of exiting, so the
    error can name the subcommand and, with --json, come back as JSON."""

    def error(self, message: str):
        raise UsageError(self, message)

    def format_help(self) -> str:
        if self.prog != "torque":
            return super().format_help()
        # The top level: commands under headings, in the order a consultant meets them.
        action = next(a for a in self._actions if isinstance(a, argparse._SubParsersAction))
        helps = {choice.dest: choice.help or "" for choice in action._choices_actions}
        lines = [self.format_usage().rstrip(), "", self.description or ""]
        listed = set()
        for heading, names in HELP_GROUPS:
            lines += ["", heading + ":"]
            for name in names:
                if name in action.choices:
                    listed.add(name)
                    lines.append(f"  {name:<14} {helps.get(name, '')}")
        rest = [name for name in action.choices if name not in listed]
        if rest:
            lines += ["", "Other:", *(f"  {name:<14} {helps.get(name, '')}" for name in rest)]
        lines += ["", "Options:", "  -h, --help     show this help and exit", "  --version      show the version",
                  "", self.epilog or "", "Each command has its own help: torque COMMAND --help."]
        return "\n".join(lines) + "\n"


HELP_GROUPS = (
    ("Start here", ("workspace", "demo", "doctor", "workflows")),
    ("Daily records", ("context", "session", "handoff", "change", "client", "initiative", "engagement")),
    ("Salesforce work", ("check", "deploy", "data", "org", "recover", "browser", "qa", "logs", "advisory",
                         "guarded")),
    ("Lessons and other tools", ("lesson", "meeting", "probes", "ai-regression", "mask")),
    ("Controls the owner runs", ("approval", "launch", "revert")),
)


def _subparser_for(parser: argparse.ArgumentParser, args: list[str]) -> argparse.ArgumentParser:
    """The parser of the deepest subcommand the words name (`torque client add`)."""
    current = parser
    for word in args:
        action = next((a for a in current._actions if isinstance(a, argparse._SubParsersAction)), None)
        if action is None:
            break
        if word in action.choices:
            current = action.choices[word]
    return current


def _os_error_text(exc: OSError) -> str:
    """An operating-system error in words, with the path it concerns."""
    paths = [str(p) for p in (exc.filename, getattr(exc, "filename2", None)) if p]
    length = ws.windows_length if os.name == "nt" else len
    path = max(paths, key=length, default="")
    winerror = getattr(exc, "winerror", None)
    if os.name == "nt" and length(path) >= 248 and (winerror in (3, 206) or exc.errno in (2, 36)):
        return (f"a path is too long for Windows ({length(path)} characters; without long paths enabled the limit "
                f"is 260): {path}. Choose a shorter workspace folder, or enable long paths (torque doctor shows "
                "the setting)")
    if winerror == 3 or exc.errno == 2:
        what = "a file or folder on this path does not exist"
    elif winerror == 5 or exc.errno == 13:
        what = "access is denied (another program may hold the file, or the folder is read-only)"
    else:
        what = exc.strerror or type(exc).__name__
    return f"{what}: {path}" if path else what


def _failure(as_json: bool, code: str, message: str, *, next_command: str | None = None,
             usage: str | None = None, exit_code: int = 2, **extra) -> int:
    """Report a failure: the plain message on stderr, and with --json also one JSON
    object (torque.error/1) on stdout."""
    if as_json:
        _print_json({"schema": ERROR_SCHEMA, "ok": False, "code": code, "message": message,
                     **({"usage": usage} if usage else {}), "next_command": next_command,
                     "exit_code": exit_code, **extra})
    if usage:
        print(usage, file=sys.stderr)
    print(message if message.startswith("torque") else f"torque: {message}", file=sys.stderr)
    if next_command and not as_json and next_command not in message:
        print(f"Next: {next_command}", file=sys.stderr)
    return exit_code


def _client_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--workspace", required=True, help="private workspace directory")
    scope = parser.add_mutually_exclusive_group(required=True)
    scope.add_argument("--client", help="explicit client name or slug")
    scope.add_argument("--initiative", help="explicit internal initiative name or slug")


def _window_args(parser: argparse.ArgumentParser) -> None:
    """Which session records `context` and `handoff` show."""
    parser.add_argument("--limit", type=int, default=ws.SESSION_WINDOW, metavar="N",
                        help=f"at most N session records, newest first (default {ws.SESSION_WINDOW})")
    parser.add_argument("--since", metavar="DATE", help="only records from this date (YYYY-MM-DD, local) or time on")
    parser.add_argument("--all", action="store_true", dest="everything", help="every session record")


def _window(parsed: argparse.Namespace) -> dict:
    return {"limit": None if parsed.everything else parsed.limit,
            "since": ws.parse_since(parsed.since) if parsed.since else None}


def _scope(parsed: argparse.Namespace) -> tuple[str, str]:
    """(name, kind) for the engagement a command names."""
    if getattr(parsed, "initiative", None):
        return parsed.initiative, "initiative"
    return parsed.client, "client"


def _disable_abbreviations(parser: argparse.ArgumentParser) -> None:
    """Accept only exact option names, in this parser and every subparser, so an
    abbreviation such as `--clie` is never read as `--client`."""
    parser.allow_abbrev = False
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for child in action.choices.values():
                _disable_abbreviations(child)


def build_parser() -> argparse.ArgumentParser:
    parser = TorqueParser(prog="torque", description="Salesforce consulting workflows and private client context.")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", metavar="COMMAND")
    work = sub.add_parser("workspace", help="initialize or update a private consulting workspace")
    work_sub = work.add_subparsers(dest="action", required=True)
    init = work_sub.add_parser("init", help="create local files; does not connect an org")
    init.add_argument("path")
    init.add_argument("--name", required=True)
    init.add_argument("--profile", choices=ws.PROFILES, default="generic")
    init.add_argument("--no-hook", action="store_true",
                      help="do not wire the gate hook in .claude/settings.json (docs/ai-access.md)")
    init.add_argument("--force", action="store_true",
                      help="set up the workspace in a folder that already holds other files (they are kept; an "
                           "existing AGENTS.md or CLAUDE.md is not replaced)")
    init.add_argument("--json", action="store_true")
    upgrade = work_sub.add_parser("upgrade", help="update packaged recipes while preserving local edits")
    upgrade.add_argument("path")
    upgrade.add_argument("--check", action="store_true", help="show available updates without writing")
    upgrade.add_argument("--diff", metavar="FILE", help="compare one managed file with its packaged text; writes nothing")
    upgrade.add_argument("--accept", metavar="FILE", action="append",
                         help="keep this local file, or every managed file in this folder, as your version: "
                              "records the packaged text it was compared with; writes only the manifest")
    upgrade.add_argument("--no-hook", action="store_true",
                         help="in a build-only workspace, do not add a missing gate hook")
    upgrade.add_argument("--move-hook", action="store_true",
                         help="point the gate hook at this installation when it still runs another one's Torque")
    upgrade.add_argument("--overlay", action="store_true",
                         help="optional: no per-file merge; shipped files are replaced, a local edit is copied to "
                              "overlay/ and stays in force at its path (docs/workspace-upgrades.md)")
    upgrade.add_argument("--dry-run", action="store_true", help="with --overlay: show the plan without writing")
    upgrade.add_argument("--overlay-rollback", action="store_true",
                         help="put back everything the last --overlay run wrote")
    upgrade.add_argument("--json", action="store_true")
    ai_access = work_sub.add_parser("ai-access", help="set build-only or connected mode; the owner runs this, "
                                                      "not an AI session")
    ai_access.add_argument("mode", choices=ws.AI_ACCESS_MODES)
    ai_access.add_argument("--approval", choices=ws.APPROVAL_VALUES,
                           help="connected mode only: org writes need a per-write approval (required)")
    ai_access.add_argument("--verify", choices=ws.APPROVAL_VERIFY,
                           help="connected mode only: hmac (same OS account) or owner-uid (separate approver account)")
    ai_access.add_argument("--approver-uid", type=int, help="owner-uid verification: the approver account's uid")
    ai_access.add_argument("--path", default=".", help="workspace directory; defaults to the current directory")
    ai_access.add_argument("--delegated", action="store_true",
                           help="the workspace's setup delegate is running this, not the owner")
    ai_access.add_argument("--model-id", help="delegated only: the AI reviewer's model identifier")
    ai_access.add_argument("--no-hook", action="store_true",
                           help="full and build-only: add no gate hook (one Torque added for build-only mode "
                                "is still taken out when the workspace leaves it for full mode)")
    ai_access.add_argument("--json", action="store_true")
    guarded_reads = work_sub.add_parser("guarded-reads", help="switch guarded reads on or off for a connected "
                                                               "workspace; the owner runs this, not an AI session")
    guarded_reads.add_argument("value", choices=("on", "off"))
    guarded_reads.add_argument("--path", default=".", help="workspace directory; defaults to the current directory")
    delegate_p = work_sub.add_parser("delegate", help="name a delegated approver or setup delegate; the owner "
                                                       "at a real terminal, or an administrator provisioning "
                                                       "the workspace, runs this")
    delegate_p.add_argument("--path", default=".", help="workspace directory; defaults to the current directory")
    delegate_p.add_argument("--role", required=True, choices=delegation.ROLES)
    delegate_p.add_argument("--account", required=True, help="the delegate's OS account name")
    delegate_p.add_argument("--uid", required=True, type=int, help="the delegate account's numeric uid")
    delegate_p.add_argument("--kind", required=True, choices=delegation.KINDS)
    delegate_p.add_argument("--json", action="store_true")
    demo = sub.add_parser("demo", help="create an offline synthetic consulting workspace; no org needed")
    demo.add_argument("path")
    demo.add_argument("--json", action="store_true")
    client = sub.add_parser("client", help="manage a client's private context")
    client_sub = client.add_subparsers(dest="action", required=True)
    add = client_sub.add_parser("add")
    add.add_argument("name")
    add.add_argument("--workspace", required=True)
    add.add_argument("--org", help="record an alias only; no login or org call")
    add.add_argument("--json", action="store_true")
    clients = client_sub.add_parser("list")
    clients.add_argument("--workspace", required=True)
    clients.add_argument("--json", action="store_true")
    set_org = client_sub.add_parser("set-org", help="change the org alias a client names; no login or org call")
    set_org.add_argument("--workspace", required=True)
    set_org.add_argument("--client", required=True)
    set_org.add_argument("--target-org", required=True, metavar="ALIAS")
    set_org.add_argument("--json", action="store_true")
    cli_approval.register_consent(client_sub)
    initiative = sub.add_parser("initiative", help="manage an internal initiative's private context")
    initiative_sub = initiative.add_subparsers(dest="action", required=True)
    i_add = initiative_sub.add_parser("add")
    i_add.add_argument("name")
    i_add.add_argument("--workspace", required=True)
    i_add.add_argument("--owner", help="accountable person")
    i_add.add_argument("--json", action="store_true")
    for action in ("list", "show", "set-state"):
        p = initiative_sub.add_parser(action)
        p.add_argument("--workspace", required=True)
        p.add_argument("--json", action="store_true")
        if action != "list":
            p.add_argument("name")
        if action == "set-state":
            p.add_argument("state", choices=("active", "paused", "closed", "archived"))
            p.add_argument("--reason")
            p.add_argument("--review-date")
            p.add_argument("--outcome")
    engagement = sub.add_parser("engagement", help="list clients and initiatives together")
    engagement_sub = engagement.add_subparsers(dest="action", required=True)
    e_list = engagement_sub.add_parser("list")
    e_list.add_argument("--workspace", required=True)
    e_list.add_argument("--kind", choices=("client", "initiative"))
    e_list.add_argument("--json", action="store_true")
    context = sub.add_parser(
        "context", help="read only the selected client's context and recent sessions",
        description="Print the selected client's context: where things stand, its lessons from earlier work (with "
                    "the torque lesson for command that finds the ones for a task), change summaries, recent "
                    "session records and notes.",
        epilog="Whatever is cut or not shown (records outside --limit, --since or --all, notes past --max-chars, "
               "corrections) is named with the command that shows it. A record another record corrects is shown "
               "as corrected. With --json and no --max-chars the notes are complete; the records still follow "
               "--limit, --since and --all.")
    _client_args(context)
    _window_args(context)
    context.add_argument("--max-chars", type=int, metavar="N",
                         help=f"the most characters the text prints (default {ws.CONTEXT_BUDGET:,}): where things "
                              "stand, lessons, changes, history and notes together; whatever is cut is named with "
                              "the command that shows it. With --json it bounds the notes, which are otherwise complete")
    context.add_argument("--json", action="store_true")
    session = sub.add_parser(
        "session", help="append or read user-reported session records",
        description="Append or read user-reported session records. list and show read every record of the "
                    "client, recheck each referenced evidence file against its recorded hash and show a changed "
                    "or missing one; the journal is not rewritten, and an unchanged hash does not prove the "
                    "recorded result. A record another record corrects is shown as corrected.")
    sessions = session.add_subparsers(dest="action", required=True)
    entry = sessions.add_parser(
        "add", description="Append one session record; earlier records are never changed.",
        epilog="Repeat --check and --evidence as needed. Each --evidence file is referenced and hashed, not "
               "copied: leave it where it is. A wrong earlier record gets a new one with --corrects ID; the old "
               "file is not edited. Exit 4: the record IS saved but a --learned lesson was not (it held a "
               "credential-looking value, or a firm lesson named a client); do not run session add again, save "
               "the lesson with the torque lesson add ... --session ID line it prints.")
    _client_args(entry)
    entry.add_argument("--summary", help="what was done and what it rests on (required here or in --input)")
    entry.add_argument("--status", choices=ws.STATUSES, help="default: prepared")
    entry.add_argument("--evidence", action="append", metavar="FILE",
                       help="reference and hash a file; does not assess its contents (repeatable; all are kept, in order)")
    entry.add_argument("--input", metavar="FILE",
                       help="read the record's fields from a JSON or YAML file, or - for standard input "
                            "(keys: the option names, such as summary, status, evidence); an option given "
                            "on the command line wins over the file")
    entry.add_argument("--learned", action="append", metavar="TEXT",
                       help="a lesson this session taught, saved with the record and linked to it (repeatable). "
                            "Write it as `When: ... Do: ... Because: ...`")
    entry.add_argument("--learned-scope", choices=("client", "firm"),
                       help="client: the selected client or initiative (default); firm: every client, so the "
                            "text must not identify one")
    entry.add_argument("--learned-from", choices=("consultant", "agent"),
                       help="consultant: their correction or instruction, saved as an active lesson; agent "
                            "(default): saved as a candidate until it is reviewed")
    basis = entry.add_argument_group("what a check rested on (each optional; see docs/engagement-records.md)")
    basis.add_argument("--check", choices=ws.CHECK_KINDS, action="append",
                       help="the kind of check (repeatable): read-back (what was sent, read back), scripted (a script "
                            "or test), rendered (a page rendered and looked at), live (the real entry point used), "
                            "reviewed")
    basis.add_argument("--as-user", metavar="TEXT",
                       help="as whom it was checked: admin, a named persona, a guest, an integration user (a role "
                            "is enough; no personal data needed)")
    basis.add_argument("--in-org", metavar="ALIAS",
                       help="the org it was checked in, or n/a for an offline check. Torque adds sandbox or production when the client's consent "
                            "record names the org (no org call)")
    basis.add_argument("--not-covered", metavar="TEXT", help="what the check did not cover")
    basis.add_argument("--accepted-by", metavar="TEXT",
                       help="who you report accepted the work (a lead, a tester, the client); required with "
                            "--status accepted; shown as reported, never as Torque's confirmation")
    basis.add_argument("--corrects", metavar="SESSION_ID",
                       help="an earlier record of this client or initiative that this one corrects; the earlier "
                            "file is not changed, and context and handoff show it as corrected")
    basis.add_argument("--resolves", metavar="SESSION_ID",
                       help="report finishing an earlier incomplete item in this client or initiative. "
                            "Keeps the original record and takes it off the open list.")
    entry.add_argument("--change", metavar="ID",
                       help="link the record to a change record (torque change list); change handoff lists it")
    entry.add_argument("--json", action="store_true")
    for action in ("list", "show"):
        p = sessions.add_parser(action)
        _client_args(p)
        p.add_argument("--json", action="store_true")
        if action == "show":
            p.add_argument("entry_id")
    handoff = sub.add_parser("handoff", help="render a handoff from the actual selected-client journal")
    _client_args(handoff)
    _window_args(handoff)
    handoff.add_argument("--change", metavar="ID", help="only this change and the session records linked to it")
    handoff.add_argument("--format", choices=("markdown", "json"), default="markdown",
                         help="the document's format (default markdown)")
    handoff.add_argument("--output", metavar="FILE",
                         help="write the document to FILE; run again, it replaces the file it wrote and keeps the "
                              "previous one as FILE.bak, and leaves a file edited since (or one Torque did not "
                              "write) as it is, writing the new render to FILE.new. Otherwise print it")
    handoff.add_argument("--force", action="store_true",
                         help="with --output: replace the file even when it was edited since Torque wrote it (the "
                              "previous content is kept as FILE.bak)")
    handoff.add_argument("--json", action="store_true",
                         help="report as JSON: with --output, where it was written; without, the document as JSON")
    doctor = sub.add_parser("doctor", help="inspect dependencies and config locally unless --live is requested")
    doctor.add_argument("--workspace")
    doctor.add_argument("--client")
    doctor.add_argument("--json", action="store_true")
    doctor.add_argument("--live", action="store_true",
                        help="with --workspace and --client in connected mode, resolve each approved org and "
                             "compare its ID with the consent")
    doctor.add_argument("--for", dest="capability",
                        choices=("workspace", "salesforce", "browser-login", "browser", "meeting"), default="workspace",
                        help="browser-login: signing a host browser tab in (needs the Salesforce CLI); "
                             "browser: Torque's own Playwright browser (also needs Playwright and its browser)")
    change = sub.add_parser("change", help="connect requirements, decisions, checks and handoff")
    actions = change.add_subparsers(dest="action", required=True)
    for action in ("create", "list", "show", "note", "check", "verify-deploy", "handoff"):
        cp = actions.add_parser(action)
        _client_args(cp)
        cp.add_argument("--json", action="store_true")
        if action not in ("create", "list"):
            cp.add_argument("change_id")
        if action == "create":
            cp.add_argument("--title", required=True)
            cp.add_argument("--outcome", required=True, help="the client's intended business result")
            cp.add_argument("--criterion", action="append", default=[])
            cp.add_argument("--org", help="record a planned target; no org call")
        elif action == "note":
            cp.add_argument("--text", required=True)
            cp.add_argument("--kind", choices=("note", "decision", "next_step"), default="note")
        elif action == "check":
            cp.add_argument("--criterion", required=True, help="AC1, AC2, etc.")
            cp.add_argument("--result", choices=("pass", "fail", "unknown", "not_run"), required=True)
            cp.add_argument("--summary", required=True)
            cp.add_argument("--evidence", help="capture a private evidence file; result remains operator-reported")
        elif action == "verify-deploy":
            cp.add_argument("--org", required=True)
            cp.add_argument("--job-id", required=True)
            cp.add_argument("--component", action="append", default=[])
            cp.add_argument("--manifest")
        elif action == "handoff":
            cp.add_argument("--output", help="write the report to a file; run again, it replaces the file it wrote "
                                             "(keeping FILE.bak), and leaves an edited one as it is (writing FILE.new)")
            cp.add_argument("--force", action="store_true",
                            help="with --output: replace the file even when it was edited since Torque wrote it")
    criterion = actions.add_parser("criterion", help="add or retire an acceptance criterion of an existing change")
    criterion_actions = criterion.add_subparsers(dest="criterion_action", required=True)
    c_add = criterion_actions.add_parser("add", help="add a criterion; it gets the next ID (AC3, ...)")
    _client_args(c_add)
    c_add.add_argument("change_id")
    c_add.add_argument("--text", required=True, help="the criterion, as the client would check it")
    c_add.add_argument("--json", action="store_true")
    c_retire = criterion_actions.add_parser("retire", help="retire a criterion; its ID and earlier checks are kept")
    _client_args(c_retire)
    c_retire.add_argument("change_id")
    c_retire.add_argument("criterion_id", metavar="CRITERION", help="AC1, AC2, ...")
    c_retire.add_argument("--reason", required=True, help="why it no longer applies")
    c_retire.add_argument("--json", action="store_true")
    workflows = sub.add_parser(
        "workflows", help="discover bundled conversational and native workflows",
        description="List and read Torque's recipes and the practice skills. A recipe name is an instruction for "
                    "the assistant, not a shell command; natural language works as well as a name.",
        epilog="list: each recipe's name and when to use it, then the practice skills (their first line). "
               "list --json: the catalogue, one entry per recipe with name, group, description, use_when, kind "
               "(guided: a recipe that uses existing tools; native: a Torque command read with conversational "
               "interpretation; compatibility: an old name kept so it still works), implementation and "
               "source_command (the original command name, null for a later addition). "
               "show NAME (a catalogue name): the recipe as the selected workspace's host runs it; with "
               "--workspace that workspace's own copy comes first, local edits included, and without one the "
               "packaged recipe is shown. show NAME also prints a practice skill, and show NAME/REFERENCE one of "
               "its references.")
    workflows.add_argument("action", nargs="?", choices=("list", "show"), default="list")
    workflows.add_argument("name", nargs="?")
    workflows.add_argument("--json", action="store_true")
    workflows.add_argument("--workspace", help="prefer a selected workspace local recipe; otherwise show the packaged reference")
    workflows.add_argument("--host", metavar="HOST",
                           help="read the recipe for claude, codex or antigravity (agy). Overrides "
                                "TORQUE_WORKFLOW_HOST and then the workspace default for this read only.")
    cli_approval.register(sub)
    from . import guarded
    guarded.register(sub)
    from .checks import command as check_command
    check_command.register(sub)
    from .masking import command as mask_command
    mask_command.register(sub)
    for route in PUBLIC_ROUTES:
        sub.add_parser(route, add_help=False, help=f"{route} operations with selected-client evidence; use {route} --help")
    for route in DELEGATES:
        sub.add_parser(route, add_help=False, help=f"forward to the {route} workflow; use {route} --help")
    _disable_abbreviations(parser)
    parser.epilog = ("Delegated workflows accept --workspace PATH --client NAME for isolated client state. "
                     "Use the delegated --help for its native arguments. No global hooks or sf replacement.")
    return parser


def _scope_options(argv: list[str], names: tuple[str, ...] = ("--workspace", "--client")) -> tuple[list[str], dict]:
    """Split a delegated command's words into its own arguments and the scope options
    it names (their values by option name)."""
    remaining: list[str] = []
    values: dict[str, str] = {}
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--":
            remaining.extend(argv[i:])
            break
        option = arg.split("=", 1)[0]
        if option not in names:
            remaining.append(arg)
            i += 1
            continue
        if "=" in arg:
            value = arg.split("=", 1)[1]
        else:
            i += 1
            if i >= len(argv) or argv[i].startswith("--"):
                raise ws.WorkspaceError(f"{option} needs a value")
            value = argv[i]
        if not value.strip():
            raise ws.WorkspaceError(f"{option} needs a nonempty value")
        if option in values and values[option] != value:
            raise ws.WorkspaceError(f"conflicting {option} values")
        values[option] = value
        i += 1
    if "--client" in values and "--initiative" in values:
        raise ws.WorkspaceError("name a client or an initiative, not both")
    return remaining, values


def _context_options(argv: list[str]) -> tuple[list[str], str | None, str | None]:
    remaining, values = _scope_options(argv)
    return remaining, values.get("--workspace"), values.get("--client")


def _inherited_client(selected: str) -> Path:
    """A client folder must be the registration itself, even when its name normalizes to another slug."""
    path = Path(selected).expanduser().absolute()
    if ws.is_link(path) or ws.is_link(path.parent):
        raise ws.WorkspaceError("the selected client folder must not be a link")
    candidate = path.resolve()
    client, _, _ = ws.load_client(candidate.parent.parent, candidate.name)
    if not path.samefile(client):
        raise ws.WorkspaceError("the selected folder is not the registered client folder")
    return client


@contextmanager
def delegated_context(path: Path | None, route: str, argv: list[str], display: str | None = None):
    previous_argv = sys.argv
    changes: dict[str, str | None] = {}
    if path is not None:
        changes = {"TORQUE_WORKSPACE": str(path), "JSC_ROOT": str(path)}
        changes.update({key: None for key in STATE_OVERRIDES})
        # Editable optional adapters belong to this client's explicit config directory.
        for key, filename in (("TORQUE_QA_ROUTER", "qa-router.yaml"),
                              ("TORQUE_TEST_USERS", "test-users.json"),
                              ("TORQUE_BROWSER_FLOWS", "browser-flows"),
                              ("TORQUE_BROWSER_REGISTRY", "object-registry.yaml"),
                              ("TORQUE_AI_FIXTURES", "ai-fixtures")):
            candidate = ws._inside(path, path / "config" / filename)
            directory_adapter = key in {"TORQUE_BROWSER_FLOWS", "TORQUE_AI_FIXTURES"}
            if candidate.is_dir() if directory_adapter else candidate.is_file():
                changes[key] = str(candidate)
        parity_config = ws._inside(path, path / "config" / "parity.json")
        if parity_config.is_file():
            parity = ws._read_json(parity_config)
            script, source_org = parity.get("script"), parity.get("baseline_org")
            if (not isinstance(script, str) or not script or Path(script).is_absolute()
                    or PureWindowsPath(script).drive or PureWindowsPath(script).root or ":" in script
                    or any(part in ("", ".", "..") for part in re.split(r"[/\\]", script))):
                raise ws.WorkspaceError("config/parity.json script must be a relative file under this client's config directory")
            if not isinstance(source_org, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", source_org):
                raise ws.WorkspaceError("config/parity.json baseline_org must be a nonempty org alias")
            config_root = ws._inside(path, path / "config")
            adapter = ws._inside(config_root, config_root / script).resolve()
            if not adapter.is_relative_to(config_root.resolve()):
                raise ws.WorkspaceError("config/parity.json script must stay under this client's config directory")
            if not adapter.is_file():
                raise ws.WorkspaceError("config/parity.json script does not exist")
            changes["TORQUE_PARITY_SCRIPT"] = str(adapter)
            changes["TORQUE_BASELINE_ORG"] = source_org
    previous = {key: os.environ.get(key) for key in changes}
    try:
        for key, value in changes.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        sys.argv = [display or f"torque {route}", *argv]
        yield
    finally:
        sys.argv = previous_argv
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


# `torque lesson` commands that write, or read a workspace's own state: they need a
# workspace. The others (for, recall, list, show, search, stats, selfcheck) also work
# without one, on the lessons shipped with Torque.
LESSON_NEEDS_WORKSPACE = frozenset({"add", "capture", "helpful", "stale", "verify", "retire", "restore", "edit",
                                    "review", "promote", "harvest", "migrate"})


def _meeting_args(scope: Path | None, args: list[str]) -> list[str]:
    """Check the package's file arguments before it opens a recording or writes an existing output."""
    parser = TorqueParser(prog="torque meeting", add_help=False)
    for option in ("--video", "--transcript", "--output"):
        parser.add_argument(option)
    paths, _ = parser.parse_known_args(args)
    for key, value in vars(paths).items():
        if value is not None:
            if not value.strip():
                raise ws.WorkspaceError(f"--{key} needs a path")
            if scope is not None and ws.foreign_engagement(scope, Path(value).resolve()):
                raise ws.WorkspaceError(f"--{key} belongs to a different client or initiative")
    if paths.output is None:
        if scope is None:
            raise ws.WorkspaceError("meeting needs --output PATH or --workspace PATH --client NAME")
        from datetime import datetime, timezone
        output = scope / "artifacts" / "meetings" / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        return [*args, "--output", str(ws._inside(scope, output))]
    output = Path(paths.output).resolve()
    frames = output / "frames"
    if frames.is_symlink() or frames.resolve() != frames:
        raise ws.WorkspaceError("meeting frames must not be a link")
    files = [output / "timeline.json", output / "meta.json"]
    if frames.is_dir():
        files.extend(p for p in frames.iterdir() if p.suffix.lower() == ".jpg")
    for path in files:
        try:
            info = path.lstat()
        except FileNotFoundError:
            continue
        if not stat.S_ISREG(info.st_mode) or info.st_nlink > 1:
            raise ws.WorkspaceError("meeting output must be a regular file without links")
    return args


def _dispatch(route: str, argv: list[str], display: str | None = None) -> int:
    # Lessons work for an internal initiative as for a client; the other routes are for clients.
    lessons = route == "lesson"
    args, selected = _scope_options(argv, ("--workspace", "--client", "--initiative") if lessons
                                    else ("--workspace", "--client"))
    root_arg, client_name, initiative = (selected.get(name) for name in ("--workspace", "--client", "--initiative"))
    flags = args[:args.index("--")] if "--" in args else args
    help_only = not args or any(x in ("-h", "--help", "--version") for x in flags)
    scope = None
    # Legacy JSC_ROOT may still name the old employer checkout. It is an output compatibility
    # variable, never an implicit client selection for this entry point.
    root_arg = root_arg or os.environ.get("TORQUE_WORKSPACE")
    if (client_name or initiative) and not root_arg and not help_only:
        raise ws.WorkspaceError(f"--{'client' if client_name else 'initiative'} requires --workspace PATH")
    if not help_only:
        ws.require_package_writable(root_arg)
    if root_arg and not help_only:
        if client_name:
            scope, _, _ = ws.load_client(root_arg, client_name)
        elif initiative:
            scope, _, _ = ws.load_engagement(root_arg, initiative, "initiative")
        elif (Path(root_arg).expanduser() / "client.json").is_file():
            # An inherited context is already client-scoped; validate it through its firm root.
            scope = _inherited_client(root_arg)
        elif lessons or route == "advisory":
            # No client or initiative: the firm's lessons (the workspace root) and the platform's.
            scope, _ = ws.load_workspace(root_arg)
        else:
            ws.load_workspace(root_arg)
    stateful = route in {"qa", "revert", "browser"}
    stateful = stateful or (route == "ai-regression" and args[:1] in (["replay"], ["replay-all"]))
    # Neither reads a client's state or an org: one scans a script, one deletes a session file.
    local_browser = route == "browser" and args[:1] in (["sanitize-replay"], ["logout"])
    if not help_only and stateful and not local_browser and scope is None:
        # Name the command the user typed (deploy, data, org, recover), not the internal route.
        public = (args[0] if route == "revert" and args[:1] in (["deploy"], ["data"], ["org"])
                  else display.split()[1] if display and len(display.split()) > 1 else route)
        raise ws.WorkspaceError(f"{public} needs a selected client for its private state; "
                                "provide --workspace PATH --client NAME", code="no_client_selected",
                                next_command=f"torque {public} --workspace PATH --client NAME ...")
    if not help_only and lessons and scope is None and args[0] in LESSON_NEEDS_WORKSPACE:
        raise ws.WorkspaceError(f"lesson {args[0]} needs a workspace: provide --workspace PATH with --client NAME "
                                "or --initiative NAME (a firm lesson needs only --workspace PATH --scope firm)")
    if not help_only and route == "meeting":
        args = _meeting_args(scope, args)
    with delegated_context(scope, route, args, display):
        try:
            module = importlib.import_module(DELEGATES[route])
        except ModuleNotFoundError as exc:
            raise ws.WorkspaceError(f"{route} dependency is unavailable ({exc.name}). "
                                    "Install Torque's packaged workflows and the relevant optional extra; "
                                    "see the installation guide.") from exc
        parameters = inspect.signature(module.main).parameters
        result = module.main(argv=args) if "argv" in parameters else module.main()
        return result if isinstance(result, int) else 0


def _data_text(relative: str) -> str | None:
    candidates = (f"data/workflows/{relative}", f"data/{relative}", f"data/commands/{relative}")
    for name in candidates:
        try:
            item = resources.files("torque").joinpath(name)
            if item.is_file():
                return item.read_text(encoding="utf-8")
        except (OSError, TypeError, ModuleNotFoundError):
            pass
    root = Path(__file__).resolve().parents[2]
    candidate = root / "workflows" / relative
    return candidate.read_text(encoding="utf-8") if candidate.is_file() else None


def _workflow_text(workspace: Path | None, slug: str, layout: hosts.Host | None = None) -> str | None:
    """The recipe `slug` as the selected workspace's host runs it. Claude Code's copy is
    .claude/commands/NAME.md and Antigravity's .agents/skills/NAME/SKILL.md, each under
    the name that host gives it (torque-NAME for one named like its own commands), then
    under the catalogue name a workspace not yet upgraded still has; a local copy is
    shown as it is, customizations included. Without one, the packaged recipe written
    for that host. Without a workspace, the packaged recipe with its catalogue names."""
    packaged = _data_text(f"{slug}.md")
    if workspace is None and layout is None:
        return packaged
    host = layout or hosts.for_workspace(ws.load_workspace(workspace)[1])
    if workspace is not None:
        for name in dict.fromkeys((hosts.recipe_name(host, slug), slug)):
            relative = (f".agents/skills/{name}/SKILL.md" if host is hosts.ANTIGRAVITY
                        else f".claude/commands/{name}.md")
            local = ws._inside(workspace, workspace.joinpath(*relative.split("/")))
            if local.exists():
                if not local.is_file():
                    raise ws.WorkspaceError("selected local workflow must be a regular Markdown file")
                return local.read_text(encoding="utf-8")
    if packaged is None:
        return None
    if host is hosts.ANTIGRAVITY:
        from . import antigravity
        return antigravity.skill(slug, packaged) or hosts.rename_mentions(host, packaged)
    return ws.claude_copy("commands", f"{slug}.md", packaged)[1]


_SKILL_NAME = re.compile(r"[a-z0-9][a-z0-9-]*\Z")
_REFERENCE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*\Z")


def _packaged_skills() -> dict[str, str]:
    """{name: one-line description} of the practice skills shipped in the package."""
    found = {}
    try:
        folder = resources.files("torque").joinpath("data", "skills")
        items = sorted(folder.iterdir(), key=lambda item: item.name) if folder.is_dir() else []
    except (OSError, TypeError, ModuleNotFoundError):
        items = []
    for item in items:
        page = item.joinpath("SKILL.md")
        if not (_SKILL_NAME.match(item.name) and page.is_file()):
            continue
        meta = re.match(r"\A---\n(.*?)\n---\n", page.read_text(encoding="utf-8-sig"), re.S)
        line = next((row.partition(":")[2].strip().strip("\"'") for row in (meta.group(1).splitlines() if meta else [])
                     if row.startswith("description:")), "")
        first = re.split(r"(?<=[.;:])\s", line, maxsplit=1)[0]
        found[item.name] = first if len(first) <= 110 else first[:107].rsplit(" ", 1)[0].rstrip(",;") + " ..."
    return found


def _skill_text(workspace: Path | None, spec: str) -> tuple[str, str] | None:
    """The text of a practice skill (`NAME`) or one of its references (`NAME/REF`,
    `NAME/references/REF`, with or without `.md`), and where it was read: the selected
    workspace's `.agents/skills/` copy when there is one, else the packaged skill.
    None when `spec` names no skill."""
    parts = spec.strip().replace("\\", "/").strip("/").split("/")
    if parts[1:2] == ["references"]:
        parts = [parts[0], *parts[2:]]
    if len(parts) > 2 or not _SKILL_NAME.match(parts[0]):
        return None
    if len(parts) == 2:
        reference = parts[1] if parts[1].endswith(".md") else parts[1] + ".md"
        if not _REFERENCE_NAME.match(reference):
            return None
        relative = ["references", reference]
    else:
        relative = ["SKILL.md"]
    if workspace is not None:
        local = ws._inside(workspace, workspace.joinpath(".agents", "skills", parts[0], *relative))
        try:
            mode = local.stat().st_mode
        except FileNotFoundError:
            pass
        else:
            if not stat.S_ISREG(mode):
                raise ws.WorkspaceError("selected local skill must be a regular Markdown file")
            return local.read_text(encoding="utf-8"), "/".join([".agents/skills", parts[0], *relative])
    try:
        item = resources.files("torque").joinpath("data", "skills", parts[0], *relative)
        if item.is_file():
            return item.read_text(encoding="utf-8"), "/".join(["torque/data/skills", parts[0], *relative])
    except (OSError, TypeError, ModuleNotFoundError):
        pass
    return None


def _workflow_layout(args: argparse.Namespace):
    """The host whose recipe copy to read: --host, then the environment (empty means unset), else None."""
    requested = args.host if args.host is not None else (os.environ.get(hosts.WORKFLOW_HOST_ENV) or "").strip()
    try:
        return hosts.workflow_layout(requested) if requested else None
    except hosts.UnknownHost as exc:
        raise ws.WorkspaceError(str(exc)) from None


def _workflows(args: argparse.Namespace) -> int:
    if args.host is not None:
        _workflow_layout(args)  # a mistyped --host is reported whatever the action
    raw = _data_text("catalogue.json")
    if raw is None:
        raise ws.WorkspaceError("workflow catalogue is not installed; reinstall the complete Torque package")
    try:
        entries = json.loads(raw, object_pairs_hook=ws._unique_json_object)
        if isinstance(entries, dict):
            entries = entries.get("workflows", [])
        if not entries or not isinstance(entries, list):
            raise ValueError("invalid workflow entries")
        names = set()
        for row in entries:
            name = row.get("name") if isinstance(row, dict) else None
            if (not isinstance(name, str) or ws.slug_for(name) != name or name in names
                    or any(not isinstance(row.get(key, ""), str) for key in ("description", "use_when"))):
                raise ValueError("invalid workflow entry")
            names.add(name)
    except (ValueError, RecursionError) as exc:
        raise ws.WorkspaceError("installed workflow catalogue is invalid") from exc
    if args.action == "show":
        if not args.name:
            raise ws.WorkspaceError("workflows show needs a workflow name")
        entry = next((e for e in entries if e["name"] == args.name), None)
        selected = getattr(args, "workspace", None) or os.environ.get("TORQUE_WORKSPACE")
        workspace = None
        if selected:
            candidate = Path(selected).expanduser().resolve()
            if (candidate / "client.json").is_file():
                workspace = _inherited_client(selected).parent.parent
            else:
                workspace, _ = ws.load_workspace(candidate)
        if entry is None:
            # A practice skill, or one of its references, read the same way on every host.
            skill = _skill_text(workspace, args.name)
            if skill is None:
                raise ws.WorkspaceError(f"unknown workflow or skill: {args.name}; run torque workflows")
            if args.json:
                _print_json({"name": args.name, "kind": "skill", "source": skill[1], "text": skill[0]})
            else:
                print(skill[0], end="" if skill[0].endswith("\n") else "\n")
            return 0
        if args.json:
            # Catalogue JSON remains stable; workspace precedence selects text.
            _print_json(entry)
        else:
            recipe = _workflow_text(workspace, ws.slug_for(args.name), _workflow_layout(args))
            if recipe is None:
                raise ws.WorkspaceError(f"workflow {args.name} is missing. Reinstall the complete Torque package")
            print(recipe)
    elif args.json:
        _print_json(entries)
    else:
        # One short line per recipe; the description and kind are in --json and in the recipe itself.
        print("Recipes and when to use each (torque workflows show NAME prints one; --json has the catalogue):")
        for entry in entries:
            print(f"  {entry['name']:22} {entry.get('use_when') or entry.get('description', '')}")
        skills = _packaged_skills()
        if skills:
            # Skills are not recipes: the catalogue and its --json stay as they are.
            print("\nPractice skills (read one before that kind of work; every workspace also has them in "
                  ".agents/skills/NAME/SKILL.md):")
            for name, description in skills.items():
                print(f"  {name:32} {description}")
            print("Read a skill: torque workflows show NAME; one of its references: "
                  "torque workflows show NAME/REFERENCE")
    return 0


# `session add` fields that `--input FILE|-` can also give: field -> (kind, default).
# The keys of the document are the option names, with - or _ (`learned-from`, `learned_from`).
SESSION_FIELDS = {"summary": ("text", None), "status": ("text", "prepared"), "evidence": ("list", []),
                  "learned": ("list", []), "learned_scope": ("text", "client"), "learned_from": ("text", "agent"),
                  "check": ("list", None), "as_user": ("text", None), "in_org": ("text", None),
                  "not_covered": ("text", None), "accepted_by": ("text", None), "corrects": ("text", None),
                  "resolves": ("text", None), "change": ("text", None)}
INPUT_LIMIT = 1_000_000


def _read_input(source: str, owner: Path | None = None) -> dict:
    """The fields of a `--input` document: a JSON or YAML mapping, from a file or `-`."""
    where = "standard input" if source == "-" else source
    try:
        if source == "-":
            stream = getattr(sys.stdin, "buffer", None)
            if stream is None:
                text = sys.stdin.read(INPUT_LIMIT + 1)
            else:
                reader = io.TextIOWrapper(stream, encoding="utf-8-sig")
                try:
                    text = reader.read(INPUT_LIMIT + 1)
                finally:
                    reader.detach()  # stdin still owns the buffer
        else:
            path = Path(source).resolve(strict=True)
            if owner is not None and ws.foreign_engagement(owner, path):
                raise ws.WorkspaceError("--input belongs to a different client or initiative")
            if not stat.S_ISREG(path.stat().st_mode):
                raise ws.WorkspaceError("--input needs a regular file or - for standard input")
            with path.open(encoding="utf-8-sig") as handle:
                text = handle.read(INPUT_LIMIT + 1)
    except FileNotFoundError as exc:
        raise ws.WorkspaceError(f"--input file does not exist: {source}") from exc
    except (OSError, UnicodeError, RuntimeError) as exc:
        raise ws.WorkspaceError(f"cannot read --input {where} as UTF-8 text ({type(exc).__name__})") from exc
    if len(text) > INPUT_LIMIT:
        raise ws.WorkspaceError(f"--input {where} is longer than {INPUT_LIMIT:,} characters")
    try:
        value = json.loads(text, object_pairs_hook=ws._unique_json_object)
    except json.JSONDecodeError:
        import yaml
        from .checks.config import ConfigError, yaml_document

        try:
            value = yaml_document(text)
        except ConfigError as exc:
            raise ws.WorkspaceError(f"{exc} in --input {where}") from None
        except (yaml.YAMLError, ValueError, OverflowError, RecursionError, AttributeError, LookupError) as exc:
            raise ws.WorkspaceError(f"--input {where} is neither JSON nor YAML ({type(exc).__name__})") from exc
    except RecursionError as exc:
        raise ws.WorkspaceError(f"--input {where} is nested too deeply") from exc
    if not isinstance(value, dict):
        raise ws.WorkspaceError(f"--input {where} must hold one mapping of fields, such as "
                                '{"summary": "...", "status": "executed"}')
    fields, seen = {}, set()
    for key, item in value.items():
        name = str(key).strip().replace("-", "_")
        if name not in SESSION_FIELDS:
            raise ws.WorkspaceError(f"unknown field in --input {where}. The fields are "
                                    + ", ".join(sorted(SESSION_FIELDS)))
        if name in seen:
            raise ws.WorkspaceError(f"duplicate field in --input {where}: {name}")
        seen.add(name)
        kind = SESSION_FIELDS[name][0]
        if item is None:
            continue
        if kind == "list":
            item = [item] if isinstance(item, str) else item
            if not isinstance(item, list) or any(not isinstance(part, str) for part in item):
                raise ws.WorkspaceError(f"--input field {key} must be text or a list of texts")
        elif not isinstance(item, str):
            raise ws.WorkspaceError(f"--input field {key} must be text (put it in quotes)")
        fields[name] = item
    return fields


def _session_fields(parsed: argparse.Namespace) -> dict:
    """The `session add` fields: each option given on the command line, else the
    `--input` document's value, else the default."""
    owner = (ws.load_engagement(parsed.workspace, *_scope(parsed))[0]
             if parsed.input and parsed.input != "-" else None)
    document = _read_input(parsed.input, owner) if parsed.input else {}
    fields = {}
    for name, (_, default) in SESSION_FIELDS.items():
        given = getattr(parsed, name, None)
        fields[name] = given if given is not None else document.get(name, default)
    if not isinstance(fields["summary"], str) or not fields["summary"].strip():
        raise ws.WorkspaceError("session summary must be nonempty: give --summary TEXT, or a summary field in "
                                "--input FILE")
    return fields


def _init_target_check(target: Path, force: bool) -> None:
    """`workspace init` into a folder that already holds other files would add Torque's
    files beside them and, without a .gitignore there, one that ignores everything; it
    does so only with --force. A new folder, an empty one, and one holding only .git and
    .gitignore are fine."""
    target = target.expanduser()
    if force or not target.is_dir() or (target / ws.CONFIG).exists():
        return
    others = sorted(child.name for child in target.iterdir() if child.name not in (".git", ".gitignore"))
    if others:
        shown = ", ".join(others[:5]) + (f" and {len(others) - 5} more" if len(others) > 5 else "")
        raise ws.WorkspaceError(
            f"{target} already holds other files ({shown}). A workspace there adds Torque's folders and files beside "
            "them and, where there is no .gitignore, one that keeps everything in the folder out of git. Choose a new "
            "or empty folder, or run this again with --force to set up the workspace here anyway (your files are "
            "kept; an existing AGENTS.md or CLAUDE.md is not replaced, so add Torque's instructions to it yourself)",
            code="folder_not_empty", next_command=ws.command_text(["torque", "workspace", "init", str(target),
                                                                   "--name", "NAME", "--force"]))


def _init_next_steps(path: Path) -> list[str]:
    where = str(path)
    return [ws.command_text(["torque", "client", "add", "CLIENT", "--workspace", where])
            + " (add --org ALIAS when the client has a Salesforce org)",
            ws.command_text(["torque", "doctor", "--workspace", where]) + " (what is ready and what is not)",
            f"start your agent in {where} and ask it to resume a client: torque context --workspace . --client CLIENT"]


def _change(args: argparse.Namespace) -> int:
    from . import changes
    name, kind = _scope(args)
    common = (args.workspace, name)
    action = args.action
    # Reading skips a stray or damaged record and names it (ws.record_problem_lines).
    problems: list[dict] = []
    if action == "create":
        result = changes.create_change(*common, args.title, args.outcome, args.criterion, args.org,
                                       engagement_kind=kind)
    elif action == "list":
        result = changes.list_changes(*common, engagement_kind=kind, problems=problems)
    elif action == "criterion":
        if args.criterion_action == "add":
            result = changes.add_criterion(*common, args.change_id, args.text, engagement_kind=kind)
        else:
            result = changes.retire_criterion(*common, args.change_id, args.criterion_id, args.reason,
                                              engagement_kind=kind)
        if args.json:
            _print_json(result)
        else:
            verb = "Added" if args.criterion_action == "add" else "Retired"
            print(f"{verb} {result['criterion']} in {args.change_id}: {result['summary']}")
        return 0
    elif action in ("show", "handoff"):
        result = changes.get_change(*common, args.change_id, engagement_kind=kind, problems=problems)
        _, records = ws.read_sessions(*common, kind=kind, problems=problems)
        linked = [{key: entry[key] for key in ("id", "created_at", "status", "summary", "check", "accepted_by",
                                               "corrects", "corrected_by", "resolves", "resolved_by", "hints")
                   if key in entry}
                  | ({"basis": ws.basis_text(entry)} if ws.basis_text(entry) else {})
                  for entry in records if entry.get("change") == args.change_id]
        result["linked_sessions"] = linked
        result["record_problems"] = problems
        if not args.json:
            text = changes.render_change_text(result, kind)
            empty = ("No readable linked sessions. The history is incomplete." if ws.skipped_sessions(problems)
                     else f"None yet. Link one with torque session add ... --change {args.change_id}")
            text += "\n## Linked session records\n\n" + ("\n".join(
                f"- {item['created_at']} [{item['status']}, user-reported] {item['id']}: {item['summary']}"
                + "".join("\n  " + line for line in ws.session_link_lines(item)) for item in linked)
                or empty) + "\n"
            if problems:
                text += "\n" + "\n".join(["## Records not shown", "", *ws.record_problem_lines(problems)]) + "\n"
            if action == "handoff" and args.output:
                written = ws.replace_output(ws.client_output_path(*common, args.output, kind=kind), text,
                                            ws.load_engagement(*common, kind)[0], force=args.force)
                print("\n".join(ws.output_lines(written)))
            else:
                print(text, end="")
            return 0
        if action == "handoff" and args.output:
            written = ws.replace_output(ws.client_output_path(*common, args.output, kind=kind),
                                        json.dumps(result, indent=2) + "\n", ws.load_engagement(*common, kind)[0],
                                        force=args.force)
            if written["kept"]:
                # stdout equals the file written, except when an edited file was kept: then it says so.
                result = {**result, "export": {**ws.output_report(written), "message": ws.output_lines(written)[1]}}
    elif action == "note":
        result = changes.add_note(*common, args.change_id, args.text, args.kind, engagement_kind=kind)
    elif action == "check":
        result = changes.add_check(*common, args.change_id, args.criterion, args.result, args.summary,
                                   args.evidence, engagement_kind=kind)
    else:
        result = changes.verify_deploy(*common, args.change_id, args.org, args.job_id, args.component,
                                       args.manifest, engagement_kind=kind)
    if args.json:
        _print_json(result)
        if action == "list" and problems:
            print("\n".join(ws.record_problem_lines(problems)), file=sys.stderr)
    elif action == "list":
        for item in result:
            print(f"{item['id']}: {item['title']}")
        if not result and not problems:
            print("No changes yet. Use torque change create --help.")
        for line in ws.record_problem_lines(problems):
            print(line)
    else:
        print(f"Recorded {result['id']}: {result.get('summary', result.get('title', ''))}")
    return 3 if action == "verify-deploy" and result.get("result") != "pass" else 0


def _upgrade(args: argparse.Namespace) -> int:
    """`torque workspace upgrade`: a short summary by default, the whole report with --json."""
    from . import permissions
    from . import template_updates as updates
    if args.diff is not None and not args.diff.strip():
        raise ws.WorkspaceError("--diff needs a file name")
    if args.diff:
        for option in ("accept", "check", "json", "no_hook", "move_hook", "overlay", "overlay_rollback", "dry_run"):
            if getattr(args, option):
                raise ws.WorkspaceError(f"--diff cannot be used with --{option.replace('_', '-')}")
        print(updates.template_diff(Path(args.path), args.diff), end="")
        return 0
    if args.overlay or args.overlay_rollback:
        return _overlay_upgrade(args)
    if args.dry_run:
        raise ws.WorkspaceError("--dry-run goes with --overlay; today's upgrade previews with --check")
    if args.accept:
        if args.check:
            raise ws.WorkspaceError("--accept records your choice in the workspace manifest; run it without --check")
        report = updates.accept_templates(Path(args.path), args.accept)
        if args.json:
            _print_json(report)
            return 0
        accepted = [row["path"] for row in report["actions"] if row["action"] == "accepted"]
        for path in accepted:
            print(f"Accepted: {path} is kept as your version. It is a conflict again only when its packaged "
                  "text changes.")
        if len(report["actions"]) > len(accepted):
            print(f"{len(report['actions']) - len(accepted)} other file(s) named there needed nothing.")
        return 0
    report = updates.update_templates(Path(args.path), check=args.check)
    if ws.connected_rule_stale(args.path):
        report["connected_rule"] = (
            "`.claude/rules/production-approval.md` is from another version of Torque, and this "
            "command does not update it. The owner rewrites it with `torque workspace ai-access "
            "connected --approval required --path W` (with the --verify the workspace uses).")
    root, config = ws.load_workspace(args.path)
    mode = ws.access_mode(config)
    if mode == "build-only" and not args.no_hook:
        # Build-only mode is enforced by the hook, so a missing one is added, for both hosts.
        report["hooks"] = permissions.wire_gate_hooks(root, antigravity=True, check=args.check)
    elif mode == "full" and not args.no_hook:
        # In full mode the hook is the owner's choice (init and `ai-access full` add it): a missing one is
        # reported, and Torque's own shell-form entry is converted to exec form.
        report["hooks"] = permissions.wire_gate_hooks(root, check=args.check, add=False)
    if mode != "build-only" and not args.no_hook:
        # Torque's own older entry is renewed in every mode; a missing one stays as reported elsewhere.
        renewed = [row for row in permissions.wire_gate_hooks(root, claude=False, antigravity=True, check=args.check,
                                                              add=False)
                   if row["status"] in ("converted", "to_convert")]
        if renewed:
            report["hooks"] = [*report.get("hooks", []), *renewed]
    if args.move_hook and not args.check and mode != "connected":
        report["hooks_moved"] = permissions.move_gate_hooks(root)
    report["other_gates"] = permissions.other_gates(root)
    if args.json:
        _print_json(report)
    else:
        print(_upgrade_summary(report, args.path, mode))
        for path in report.get("hooks_moved", []):
            print(f"The gate in {path} now runs this Torque, {__version__}.")
        for line in _other_gate_lines(root, mode):
            print(line)
    return 3 if any(row["status"] == "failed" for row in report.get("hooks", [])) else 0


def _overlay_upgrade(args: argparse.Namespace) -> int:
    """`torque workspace upgrade --overlay [--dry-run]` and `--overlay-rollback` (src/torque/overlay.py). Gate
    hooks are only reported here, so a rollback restores everything the run wrote."""
    from . import overlay
    from . import permissions
    if args.overlay and args.overlay_rollback:
        raise ws.WorkspaceError("choose --overlay or --overlay-rollback, not both")
    if args.diff or args.accept:
        raise ws.WorkspaceError("--diff and --accept belong to today's upgrade; with --overlay, compare "
                                "overlay/PATH with .torque/build/PATH")
    if args.overlay_rollback:
        if args.check or args.dry_run:
            raise ws.WorkspaceError("--overlay-rollback cannot preview changes. Omit --check and --dry-run to roll back.")
        report = overlay.rollback(Path(args.path))
        if args.json:
            _print_json(report)
        else:
            print(overlay.rollback_summary(report))
        return 3 if report["conflicts"] else 0
    report = overlay.upgrade(Path(args.path), dry_run=args.dry_run or args.check)
    root, _config = ws.load_workspace(args.path)
    if not args.no_hook:
        report["hooks"] = permissions.wire_gate_hooks(root, antigravity=report["mode"] == "build-only", check=True,
                                                      add=report["mode"] == "build-only")
    if args.json:
        _print_json(report)
    else:
        print(overlay.summary(report, args.path))
        for line in _other_gate_lines(root, report["mode"]):
            print(line)
        rows = report.get("hooks", [])
        hooks = _hook_lines(rows, report["mode"], args.path)
        if hooks:
            print("\n".join(hooks))
        if any(row["status"] == "to_convert" or (row["status"] == "missing" and report["mode"] == "build-only")
               for row in rows):
            print("The overlay upgrade does not write hooks; " + ws.command_text(
                ["torque", "workspace", "upgrade", args.path]) + " does.")
    return 3 if report["failed"] else 0


def _upgrade_summary(report: dict, path: str, mode: str) -> str:
    """One line of counts, then only the files that need something, each with its next command."""
    check = report["check"]
    actions = report["actions"]

    def command(*words: str) -> str:
        return ws.command_text(["torque", "workspace", "upgrade", path, *words])
    labels = {"current": "current", "adopt": "recorded as current", "customized": "customized and kept",
              "update": "to update" if check else "updated", "add": "to add" if check else "added",
              "renamed": "to rename" if check else "renamed", "accepted": "accepted",
              "preserve": "conflicts", "retired": "retired"}
    counts = report["counts"]
    lines = [f"{'Checked' if check else 'Upgraded'} {report['workspace']} against Torque {report['package_version']}"
             + ("; nothing was written." if check else "."),
             f"{len(actions)} files: " + ", ".join(f"{counts[key]} {label}" for key, label in labels.items()
                                                    if counts.get(key)) + "."]
    why = {"modified_local": "edited here, and the packaged text changed since it was recorded",
           "unmanaged_local": "a local file at a path Torque installs, which Torque never recorded",
           "changed_during_update": "it changed while the upgrade ran; rerun it"}
    for row in actions:
        name, action = row["path"], row["action"]
        if action == "update":
            lines.append(f"{'Update' if check else 'Updated'}: {name}"
                         + (" (now imports AGENTS.md)" if name == "CLAUDE.md" else
                            " (unchanged here; the packaged text changed)"))
        elif action == "add":
            lines.append(f"{'Add' if check else 'Added'}: {name}")
        elif action == "renamed":
            command_name = name.rsplit("/", 1)[-1][:-len(".md")]
            lines.append(f"{'Rename' if check else 'Renamed'}: {name} -> {row['renamed_to']} (Claude Code answers "
                         f"/{command_name} itself)" + ("; your edits move with it" if row["reason"] == "local_edit" else ""))
        elif action == "preserve" and row.get("reason") != "missing":
            if row.get("reason") == "renamed_both_present":
                lines.append(f"Conflict: {name}: {row['suggestion']} Compare: "
                             + command("--diff", row["renamed_to"]))
                continue
            line = f"Conflict: {name}: {why.get(row.get('reason'), row.get('suggestion', ''))}."
            if row.get("reason") in ("modified_local", "unmanaged_local"):
                line += f" Compare: {command('--diff', name)}; keep yours: {command('--accept', name)}"
            lines.append(line)
        elif action == "retired":
            lines.append(f"Retired: {name}: {row['suggestion']}")
    if counts.get("customized"):
        lines.append("Customized files are kept as they are and are not listed; --json lists every file.")
    lines += _floor_lines(report.get("floor"), check)
    for key in ("connected_rule", "claude_md"):
        if key in report:
            lines.append("Note: " + report[key])
    lines += _hook_lines(report.get("hooks", []), mode, path)
    return "\n".join(lines)


OWN_TEXT_NOTE = ("Note: AGENTS.md holds instructions of its own beside the Torque block. Read the two together "
                 "once and settle anything in yours that contradicts the block; the upgrade never changes your text.")


def _floor_lines(row: dict | None, check: bool) -> list[str]:
    """What the upgrade did, or would do, to the Torque block in AGENTS.md, in one line, and
    one more when the file also holds its own instructions; nothing when the block is current."""
    if not row or row["status"] == "current":
        return []
    line = _floor_line(row, check)
    return [line] + ([OWN_TEXT_NOTE] if row.get("own_text") and row["status"] != "damaged" else [])


def _floor_line(row: dict, check: bool) -> str:
    version, previous = row["version"], row.get("previous_version")
    verb = (lambda now, later: later if check else now)
    lines = {
        "added": verb("Added", "Add") + f": AGENTS.md with the Torque block (version {version}).",
        "legacy": verb("Replaced", "Replace") + f": AGENTS.md, which held the unchanged text an earlier Torque "
                  f"wrote, with the current text and the Torque block (version {version}).",
        "appended": verb("Appended", "Append") + f": the Torque block (version {version}) at the end of AGENTS.md, "
                    "which had none; your text above it is unchanged.",
        "replaced": verb("Updated", "Update") + f": the Torque block in AGENTS.md from version {previous} to "
                    f"{version}; text outside its markers is unchanged.",
        "edited": verb("Replaced", "Replace") + f": edits inside the Torque block in AGENTS.md with the packaged "
                  f"text (version {version}). Keep firm text outside the markers; the upgrade never changes it.",
        "damaged": f"Not changed: AGENTS.md has {row.get('problem') or 'damaged Torque markers'}. Leave one "
                   "<!-- torque:floor:begin N --> line and one <!-- torque:floor:end --> line after it, or remove "
                   "both, then run the upgrade again.",
        "unreadable": "Not changed: AGENTS.md is not UTF-8 text, so the Torque block was not added. Save it as "
                      "UTF-8, then run the upgrade again.",
        "changed_during_update": "Not changed: AGENTS.md changed while the upgrade ran; run it again.",
    }
    return lines.get(row["status"], f"AGENTS.md: {row['status']}.")


def _other_gate_lines(root, mode: str) -> list[str]:
    """One line for each gate hook that still runs another version of Torque, with the way to change it."""
    from . import permissions
    lines = []
    for row in permissions.other_gates(root):
        text = (f"The gate for {row['host']} still runs Torque {row['version']} ({row['python']}), not this "
                f"{__version__}. ")
        if mode == "connected":
            text += "The owner points it here with `torque approval permissions --write --with-hooks`."
        elif row["movable"]:
            text += "Point it here with " + ws.command_text(["torque", "workspace", "upgrade", str(root), "--move-hook"]) + "."
        else:
            text += f"You wrote that entry in {row['path']}, so change its interpreter yourself: {sys.executable}"
        lines.append(text)
    return lines


def _hook_lines(rows: list[dict], mode: str, path: str = ".") -> list[str]:
    """What wire_gate_hooks did, in plain lines; a hook already in place says nothing."""
    lines = []
    for row in rows:
        host, where = row["host"], row["path"]
        if row["status"] == "added":
            lines.append(f"Gate hook for {host}: added to {where}.")
        elif row["status"] == "converted":
            lines.append(f"Gate hook for {host}: Torque's entry in {where} now "
                         + ("refuses the call itself when the gate cannot start." if host == hosts.ANTIGRAVITY.name
                            else "runs in exec form, with no shell."))
        elif row["status"] == "to_convert":
            lines.append(f"Gate hook for {host}: Torque's entry in {where} "
                         + ("does not answer when the gate cannot start; without --check it is renewed so that it "
                            "refuses the call then." if host == hosts.ANTIGRAVITY.name else
                            "is in shell form; without --check it is converted to exec form, which needs no shell."))
        elif row["status"] == "missing" and mode == "full":
            lines.append(f"Record protection: NOT IN FORCE; no gate hook for {host} in {where}. Wire it with "
                         + ws.command_text(["torque", "workspace", "ai-access", "full", "--path", str(path)]) + ".")
        elif row["status"] == "missing":
            lines.append(f"Gate hook for {host}: missing from {where}; the upgrade without --check adds it.")
        elif row["status"] == "failed":
            lines += [f"Gate hook for {host}: NOT ADDED ({row['reason']}). Add this entry to {where} yourself:",
                      json.dumps(row["entry"], ensure_ascii=False)]
    if mode == "full" and any(row["status"] == "added" for row in rows):
        lines.append("In full mode the hook only keeps tools from changing a client's consent, approval and "
                     "control records. --no-hook leaves it out.")
    return lines


def _hook_verification(root: Path, rows: list[dict]) -> list[str]:
    """Whether the hooks just wired pass doctor's standalone probes."""
    if not any(row["status"] in ("added", "present", "converted") for row in rows):
        return []
    access = _gate_hook_report(Path(root))
    doctor = ws.command_text(["torque", "doctor", "--workspace", str(root)])
    lines = []
    for host, report in (("Claude Code", access["hook"]), ("Antigravity", access["antigravity_hook"])):
        if any(row["host"] == host for row in rows) and report["configured"]:
            lines.append(f"{host} hook: " + ("blocked a standalone probe; host enforcement not tested."
                                             if report["verified"] else f"did not pass its standalone probe; run {doctor}."))
    return lines


# The gate blocks tools it does not recognise, so the hook must see every tool
# call. A matcher is a regular expression over the tool name ("" and "*" match
# all); it covers the tools when it matches each of these, including a made-up
# name standing for tools a host adds later.
_HOOK_COVERAGE_PROBES = ("Bash", "Read", "Edit", "Write", "MultiEdit", "NotebookEdit", "NotebookRead", "LS",
                         "Grep", "Glob", "Monitor", "PowerShell", "WebFetch", "Task", "mcp__server__tool",
                         "FutureTool")
# The same for Antigravity's hook, in its tool names (1.3.1's, and 1.4.9's file and connector tools).
_AGY_COVERAGE_PROBES = ("run_command", "manage_task", "send_command_input", "view_file", "list_dir", "grep_search",
                        "find_by_name", "write_to_file", "replace_file_content", "multi_replace_file_content",
                        "read_file", "write_file", "edit_file", "call_mcp_tool", "mcp_server_tool",
                        "open_browser_url", "invoke_subagent", "future_tool")


def _matcher_covers(matchers: list[str], probes: tuple[str, ...] = _HOOK_COVERAGE_PROBES) -> bool:
    """True when the union of the hook entries' matchers matches every probe name."""
    def matches(matcher: str, name: str) -> bool:
        if matcher.strip() in ("", "*"):
            return True
        try:
            return re.fullmatch(matcher, name) is not None
        except re.error:
            return False
    return bool(matchers) and all(any(matches(m, name) for m in matchers) for name in probes)


def _managed_settings_dir(platform: str | None = None, environ=None) -> Path:
    """Where Claude Code reads its file-based managed settings: managed-settings.json
    and a managed-settings.d folder beside it (code.claude.com/docs/en/managed-settings)."""
    platform = sys.platform if platform is None else platform
    environ = os.environ if environ is None else environ
    if platform == "darwin":
        return Path("/Library/Application Support/ClaudeCode")
    if platform.startswith("win"):
        return Path(environ.get("ProgramW6432") or environ.get("ProgramFiles") or "C:\\Program Files") / "ClaudeCode"
    return Path("/etc/claude-code")


def _legacy_managed_settings(environ=None) -> Path | None:
    """The Windows managed-settings file of older Claude Code versions, which current
    versions do not read; None elsewhere."""
    environ = os.environ if environ is None else environ
    if os.name != "nt":
        return None
    return Path(environ.get("ProgramData") or "C:\\ProgramData") / "ClaudeCode" / "managed-settings.json"


def _registry_policy() -> dict | None:
    """Claude Code's policy in the Windows registry (the Settings value under
    HKLM\\SOFTWARE\\Policies\\ClaudeCode), an admin source above the managed files;
    None when there is none or it cannot be read."""
    if os.name != "nt":
        return None
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Policies\ClaudeCode") as key:
            value, _kind = winreg.QueryValueEx(key, "Settings")
        data = json.loads(value)
    except (OSError, ValueError, TypeError):
        return None
    return data if isinstance(data, dict) else None


# The two settings that keep Claude Code from running the workspace's hook.
_HOOK_SWITCHES = ("disableAllHooks", "allowManagedHooksOnly")
# Keys that do not make a managed source the one Claude Code applies.
_CONTROL_KEYS = ("wslInheritsWindowsSettings", "managedSourcesBehavior")


def _settings_file(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _managed_policy() -> tuple[dict, dict, list[str]]:
    """The managed values of the hook switches doctor can see, with the source of
    each, and the managed files it read. Claude Code applies the highest admin source
    that sets a policy key: server-managed settings (not visible to doctor), then the
    registry or a macOS configuration profile (the registry is read here, a profile is
    not), then managed-settings.json merged with managed-settings.d/*.json in name
    order, a later file's value replacing an earlier one. Only true or false counts."""
    registry = _registry_policy()
    if registry and any(key not in _CONTROL_KEYS for key in registry):
        label = r"HKLM\SOFTWARE\Policies\ClaudeCode (Settings)"
        values = {key: registry[key] for key in _HOOK_SWITCHES if isinstance(registry.get(key), bool)}
        return values, {key: label for key in values}, []
    folder = _managed_settings_dir()
    files = [folder / "managed-settings.json"]
    drop_ins = folder / "managed-settings.d"
    if drop_ins.is_dir():
        files += sorted((path for path in drop_ins.iterdir()
                         if path.suffix == ".json" and not path.name.startswith(".") and path.is_file()),
                        key=lambda path: path.name)
    values, sources, read = {}, {}, []
    for path in files:
        data = _settings_file(path)
        if data is None:
            continue
        read.append(str(path))
        for key in _HOOK_SWITCHES:
            if isinstance(data.get(key), bool):
                values[key], sources[key] = data[key], str(path)
    return values, sources, read


def _user_settings() -> Path:
    configured = os.environ.get("CLAUDE_CONFIG_DIR")
    return (Path(configured) if configured else Path.home() / ".claude") / "settings.json"


def _hooks_disabled_by(root: Path) -> list[str]:
    """The settings that keep Claude Code from running this workspace's hook, by the
    documented precedence: a managed allowManagedHooksOnly, and the disableAllHooks
    of the highest level that sets it (managed, then the workspace's local and
    shared settings, then the user's)."""
    values, sources, _ = _managed_policy()
    found = []
    if values.get("allowManagedHooksOnly"):
        found.append(f"{sources['allowManagedHooksOnly']} (allowManagedHooksOnly)")
    if "disableAllHooks" in values:
        if values["disableAllHooks"]:
            found.append(f"{sources['disableAllHooks']} (disableAllHooks)")
        return found
    for path in (root / ".claude" / "settings.local.json", root / ".claude" / "settings.json", _user_settings()):
        value = (_settings_file(path) or {}).get("disableAllHooks")
        if isinstance(value, bool):
            if value:
                found.append(f"{path} (disableAllHooks)")
            break
    return found


def _managed_settings_report(root: Path) -> dict:
    """What doctor read of the managed policy, and what it cannot see."""
    _, _, read = _managed_policy()
    legacy = _legacy_managed_settings()
    return {"files_read": read, "ignored": [str(legacy)] if legacy is not None and legacy.is_file() else [],
            "not_checked": "server-managed settings and macOS configuration profiles"}
# The interpreter path, then an option group containing I (isolated mode).
_HOOK_ISOLATED_RE = re.compile(
    r"""^\s*(?:(?:"[^"]*"|'[^']*'|[^\s"'])+|\S+)\s+(?:-[A-Za-z]+\s+)*-[A-Za-z]*I[A-Za-z]*\s""")


def _hook_shell() -> str | None:
    """On Windows, the Git Bash that Claude Code runs hooks through, or None.
    Elsewhere None: the probe runs through the default POSIX shell."""
    if os.name != "nt":
        return None
    configured = os.environ.get("CLAUDE_CODE_GIT_BASH_PATH")
    if configured and Path(configured).is_file():
        return configured
    candidates = []
    git = shutil.which("git")
    if git:
        git_dir = Path(git).resolve().parent
        candidates += [git_dir.parent / "bin" / "bash.exe", git_dir.parent.parent / "bin" / "bash.exe"]
    for base in (os.environ.get("ProgramFiles"), os.environ.get("ProgramW6432"), os.environ.get("LOCALAPPDATA")):
        if base:
            candidates += [Path(base) / "Git" / "bin" / "bash.exe", Path(base) / "Programs" / "Git" / "bin" / "bash.exe"]
    return next((str(c) for c in candidates if c.is_file()), None)


def _probe_seconds(limit) -> float:
    """How long a test call may take: the entry's own limit, as the host applies it, and a minute at most."""
    return limit if isinstance(limit, (int, float)) and not isinstance(limit, bool) and 0 < limit < 60 else 60


def _run_hook_probe(command, root: Path, event: str, limit=None) -> tuple[int | None, str]:
    """Run one hook the way Claude Code runs it: an exec-form argument vector (a tuple)
    directly, with no shell; a shell-form command line through Git Bash on Windows and
    the default shell elsewhere. The project's folder is in CLAUDE_PROJECT_DIR, and stands
    for ${CLAUDE_PROJECT_DIR} in an argument vector. (exit code or None, stderr)."""
    seconds = _probe_seconds(limit)
    how = {"cwd": root, "input": event, "capture_output": True, "text": True, "timeout": seconds,
           "env": {**os.environ, "CLAUDE_PROJECT_DIR": str(root)}}
    try:
        if isinstance(command, tuple):
            run = subprocess.run([word.replace("${CLAUDE_PROJECT_DIR}", str(root)) for word in command], **how)
            return run.returncode, run.stderr
        shell = _hook_shell()
        run = subprocess.run([shell, "-c", command], **how) if shell else subprocess.run(command, shell=True, **how)
        return run.returncode, run.stderr
    except subprocess.TimeoutExpired:
        return None, f"the hook did not finish within {seconds:g} seconds"
    except OSError as exc:
        return None, f"the hook could not start: {exc}"


def _isolated_call(call) -> bool:
    """The hook's Python runs isolated: -I, alone or in an option group, before -c or -m."""
    if isinstance(call, str):
        return bool(_HOOK_ISOLATED_RE.match(call))
    for word in call[1:]:
        if word in ("-c", "-m") or not word.startswith("-"):
            return False
        if re.fullmatch(r"-[A-Za-z]*I[A-Za-z]*", word):
            return True
    return False


# The first Claude Code version that honours "onFailure" on a hook entry.
ON_FAILURE_VERSION = (2, 1, 295)


_CLAUDE_VERSIONS: dict[str, tuple[int, ...] | None] = {}


def _claude_code_version(environ=None) -> tuple[int, ...] | None:
    """The installed Claude Code's version, from `claude --version`, or None when it is
    not on PATH or does not say. Only PATH's absolute folders are searched: Windows
    would also look in the current folder, which can be the workspace. Asked once per
    process for each program found."""
    from jsc_common import tools
    names = ("claude.exe", "claude.cmd", "claude.bat") if os.name == "nt" else ("claude",)
    folders = [folder for folder in ((os.environ if environ is None else environ).get("PATH") or "").split(os.pathsep)
               if folder and os.path.isabs(folder)]
    path = next((candidate for folder in folders for candidate in (os.path.join(folder, name) for name in names)
                 if os.path.isfile(candidate) and os.access(candidate, os.X_OK)), None)
    if path is None:
        return None
    if path not in _CLAUDE_VERSIONS:
        try:
            run = tools.run([path, "--version"], capture_output=True, text=True, timeout=10)
            match = re.search(r"\b(\d+)\.(\d+)\.(\d+)\b", run.stdout or "") if run.returncode == 0 else None
        except (OSError, subprocess.TimeoutExpired):
            match = None
        _CLAUDE_VERSIONS[path] = tuple(int(part) for part in match.groups()) if match else None
    return _CLAUDE_VERSIONS[path]


_ON_FAILURE_ADVICE = ('Set "onFailure": "block" on the torque.gate hook entry (Claude Code 2.1.295 and later). '
                      "Without it, a hook that cannot start, for example because its interpreter moved, lets "
                      "every call run ungated.")


def _hook_problem(hook: dict, consequence: str, probe: str = "client-path") -> str:
    """Why a wired Claude Code hook is not in force; the caller appends the entry that fixes it."""
    error = hook["probe_error"]
    if hook["blocks_every_call"]:
        return ("The torque.gate hook could not run the gate (" + (error or "it did not start") + "), so Claude "
                "Code blocks every tool call, ordinary work included. Point the hook at an interpreter with Torque "
                "installed, using this entry: ")
    if hook["allow_probe_exit"] not in (0, 2, None):
        return ("The torque.gate hook could not start (" + (error or f"exit {hook['allow_probe_exit']}") + "), and "
                'without "onFailure": "block" Claude Code then runs each call ungated, ' + consequence + ". Point "
                "the hook at an interpreter with Torque installed, using this entry: ")
    return (f"The torque.gate hook did not block a {probe} probe (exit {hook['probe_exit']}), {consequence}. Point "
            "the hook at an interpreter with Torque installed, using this entry: ")


def _synced_folder(path, environ=None) -> str | None:
    """The file-sync service whose folder holds `path`, judged by folder names and
    Windows' OneDrive variables; None when none is recognised. A sync service can
    evict a file to save space, and an evicted interpreter cannot start a hook."""
    environ = os.environ if environ is None else environ
    folded = os.path.normcase(str(path))
    for variable in ("OneDrive", "OneDriveCommercial", "OneDriveConsumer"):
        base = environ.get(variable)
        if base and folded.startswith(os.path.normcase(base.rstrip("\\/")) + os.sep):
            return "OneDrive"
    for part in (path if isinstance(path, PurePath) else PurePath(path)).parts:
        name = part.casefold()
        if name.startswith("onedrive"):
            return "OneDrive"
        if name.startswith("dropbox"):
            return "Dropbox"
        if name in ("google drive", "my drive") or name.startswith("googledrive"):
            return "Google Drive"
        if name in ("icloud drive", "mobile documents", "com~apple~clouddocs") or name.startswith("icloud"):
            return "iCloud Drive"
    return None


def _has_client_records(root: Path) -> bool:
    """Whether a client of this workspace has a consent or approval record, which the hook keeps tools from
    changing. A folder that cannot be read counts as having one: the advice then stays."""
    try:
        for entry in os.scandir(root / "clients"):
            for name in ("consent.json", "consent-evidence", "approvals") if entry.is_dir() else ():
                try:
                    os.lstat(os.path.join(entry.path, name))    # os.path.lexists says no when it may not look
                    return True
                except FileNotFoundError:
                    continue
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return False


def _gate_hook_rows(settings: dict) -> list[tuple[str, object, str, dict]]:
    """(file, call, matcher, item) for each entry that runs the gate before a call, from
    Claude Code's settings by file name."""
    from . import permissions
    rows = []
    for name, data in settings.items():
        hooks = data.get("hooks") if isinstance(data, dict) else None
        entries = hooks.get("PreToolUse") if isinstance(hooks, dict) else None
        for entry in entries if isinstance(entries, list) else []:
            for item in permissions.hook_calls(entry):
                # Exec form (an argument vector) or shell form (a command line); both run the gate.
                call = permissions.gate_hook_call(item)
                if call is not None:
                    rows.append((name, call, str(entry.get("matcher") or ""), item))
    return rows


def _antigravity_hook_rows(data) -> list[tuple[str, str, dict, bool]]:
    """(command, matcher, item, switched on) for each entry of Antigravity's hook file that runs the gate."""
    from . import gate_antigravity as agy, permissions
    rows = []
    for spec in (data.values() if isinstance(data, dict) else []):
        entries = spec.get("PreToolUse") if isinstance(spec, dict) else None
        for entry in entries if isinstance(entries, list) else []:
            for item in permissions.hook_calls(entry):
                command = str(item.get("command") or "") if isinstance(item, dict) else ""
                if agy.HOOK_MODULE in command:
                    rows.append((command, str(entry.get("matcher") or ""), item, spec.get("enabled") is not False))
    return rows


def _gate_hook_report(root: Path, launching: bool = False) -> dict:
    """Inspect the workspace's own Claude Code hook and, in full and build-only mode,
    run it on two synthetic calls: one it must block (a client-path Read in build-only
    mode, a write to a client's consent record in full mode) and an ordinary Read it
    must allow, so a hook that cannot start or blocks everything is told apart from
    one in force. Makes no org call and reads no client file. `launching`: hook_check asks
    before a connected session starts, with full mode's two calls and for Claude Code only."""
    from . import gate, permissions
    mode_root, mode, known = gate._workspace_mode(root)
    python = sys.executable.replace("\\", "/")
    hook: dict = {"configured": False, "commands": [], "matcher_covers_tools": False, "exec_form": False,
                  "convertible": False, "ungated": [],
                  "fail_closed_shim": False, "fails_closed_on_start": False, "isolated": False, "disabled_by": [],
                  "verified": None, "probe_exit": None, "allow_probe_exit": None, "blocks_every_call": False,
                  "timeouts": [], "probe_error": "", "recommended_command": gate.hook_command(python),
                  "recommended_entry": {"hooks": {"PreToolUse": [{"matcher": ".*", "hooks": [
                      permissions.gate_hook_item(python)]}]}}}
    settings = {}
    for name in ("settings.json", "settings.local.json"):
        try:
            settings[name] = json.loads((root / ".claude" / name).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
    rows = _gate_hook_rows(settings)
    hook["configured"] = bool(rows)
    hook["commands"] = [call for _, call, _, _ in rows]
    hook["timeouts"] = [item.get("timeout") for *_, item in rows]
    hook["ungated"] = [f"the torque.gate hook in .claude/{name} {why}" for name, _, _, item in rows
                       if (why := permissions.ungated(item))]
    hook["convertible"] = any(isinstance(call, str) and permissions.torque_hook_python(item) is not None
                              for _, call, _, item in rows)
    hook["matcher_covers_tools"] = _matcher_covers([matcher for _, _, matcher, _ in rows])
    on_failure = [item.get("onFailure") for *_, item in rows]
    hook["disabled_by"] = _hooks_disabled_by(root)
    hook["managed_settings"] = _managed_settings_report(root)
    hook["fail_closed_shim"] = bool(hook["commands"]) and all(
        "sys.excepthook" in (c if isinstance(c, str) else " ".join(c)) for c in hook["commands"])
    # Claude Code 2.1.295 and later: a hook that cannot start blocks the call instead of letting it run.
    hook["fails_closed_on_start"] = bool(on_failure) and all(value == "block" for value in on_failure)
    hook["isolated"] = bool(hook["commands"]) and all(_isolated_call(c) for c in hook["commands"])
    hook["exec_form"] = bool(hook["commands"]) and all(isinstance(c, tuple) for c in hook["commands"])
    if mode == "build-only":
        hook["verified"] = False
    if (mode in ("build-only", "full") or launching) and hook["commands"]:
        target = {"file_path": "clients/.torque-doctor-probe/probe.md"} if mode == "build-only" else {
            "file_path": "clients/.torque-doctor-probe/consent.json", "content": "{}"}
        blocked = json.dumps({"tool_name": "Read" if mode == "build-only" else "Write", "cwd": str(root),
                              "tool_input": target})
        ordinary = json.dumps({"tool_name": "Read", "cwd": str(root), "tool_input": {"file_path": "AGENTS.md"}})
        # The entry's own time limit, where it is shorter than the probe's.
        limits = [(limit,) if _probe_seconds(limit) < 60 else () for limit in hook["timeouts"]]
        results = [_run_hook_probe(command, root, blocked, *limit) for command, limit in zip(hook["commands"], limits)]
        allowed = [_run_hook_probe(command, root, ordinary, *limit) for command, limit in zip(hook["commands"], limits)]
        hook["failed_commands"] = [command for command, (code, err), (free, _) in zip(hook["commands"], results, allowed)
                                   if code != 2 or "could not" in err or free != 0]
        hook["probe_exit"], hook["allow_probe_exit"] = results[0][0], allowed[0][0]
        hook["verified"] = (all(code == 2 and "could not" not in err for code, err in results)
                            and all(code == 0 for code, _ in allowed))
        # Exit 2 blocks the call; a hook that cannot start blocks it only with onFailure "block".
        hook["blocks_every_call"] = any(code == 2 or (code != 0 and hook["fails_closed_on_start"])
                                        for code, _ in allowed)
        failed = ([err for code, err in results if code == 2 and "could not" in err]
                  + [err for code, err in allowed if code != 0])
        failed += [err for code, err in results if code is None]
        if failed:
            hook["probe_error"] = (failed[0].strip().splitlines() or [""])[-1][:300]
    return {"mode": mode, "mode_known": known, "governing_workspace": str(mode_root), "hook": hook,
            "antigravity_hook": None if launching else _antigravity_hook_report(root, mode)}


def _agy_failure(hook: dict) -> str:
    """What a hook that does not work means in an Antigravity session."""
    if hook["blocks_every_call"]:
        return "it blocks every tool call, ordinary work included"
    return "its calls are not checked: Antigravity runs a call whose hook gives no valid answer"


def _antigravity_hook_report(root: Path, mode: str, launching: bool = False) -> dict:
    """The same for Antigravity, which reads `.agents/hooks.json` and never
    `.claude/`: whether the gate is registered there for every tool and, in
    build-only mode, whether it blocks a synthetic client-path read when run
    the way Antigravity runs a hook (through the shell, from `.agents/`).
    `launching`: hook_check asks before a connected session starts, with full mode's
    two probes, which connected mode answers the same way."""
    from . import gate_antigravity as agy, permissions
    hook: dict = {"configured": False, "commands": [], "matcher_covers_tools": False, "isolated": False,
                  "convertible": False, "disabled": False, "verified": None, "probe_decision": None, "probe_error": "",
                  "blocks_every_call": False, "recommended_command": agy.hook_command(sys.executable),
                  "recommended_entry": agy.hook_entry(sys.executable)}
    try:
        data = json.loads((root / hosts.ANTIGRAVITY.hook_file).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = None
    rows = _antigravity_hook_rows(data)
    hook["configured"] = bool(rows)
    # Entries are judged one by one: a disabled one is not run, here or by Antigravity,
    # and hides no enabled one. Commands, coverage and isolation are the enabled entries'.
    rows = [row for row in rows if row[3]]
    hook["commands"] = [command for command, *_ in rows]
    limits = {command: _probe_seconds(item.get("timeout")) for command, _, item, _ in rows}
    hook["matcher_covers_tools"] = _matcher_covers([matcher for _, matcher, _, _ in rows], _AGY_COVERAGE_PROBES)
    hook["isolated"] = bool(hook["commands"]) and all(_HOOK_ISOLATED_RE.match(c) for c in hook["commands"])
    # Disabled: registered, and no enabled entry remains.
    hook["disabled"] = hook["configured"] and not hook["commands"]
    # Torque's own command from before 2.0.0a29, which gives no answer when the gate cannot start.
    hook["convertible"] = any((agy.torque_hook(command) or ("", True))[1] is False for command in hook["commands"])
    active = hook["commands"]
    if (mode in ("build-only", "full") or launching) and active:
        # The same two probes as Claude Code's: a client-path read in build-only mode, a write to a
        # client's consent record in full mode, each under the tool names of 1.3.1 and of 1.4.9, and an
        # ordinary read inside the session that must not be refused (a hook that blocks it blocks all work).
        folder = root / "clients" / ".torque-doctor-probe"
        if mode == "build-only":
            blocked = [{"name": "view_file", "args": {"AbsolutePath": str(folder / "probe.md")}},
                       {"name": "read_file", "args": {"Path": str(folder / "probe.md")}}]
        else:
            blocked = [{"name": "write_to_file", "args": {"TargetFile": str(folder / "consent.json"),
                                                          "CodeContent": "{}"}},
                       {"name": "write_file", "args": {"Path": str(folder / "consent.json"), "Content": "{}"}}]
        ordinary = [{"name": "view_file", "args": {"AbsolutePath": str(root / "AGENTS.md")}},
                    {"name": "read_file", "args": {"Path": str(root / "AGENTS.md")}}]

        def ask(call):
            probe = json.dumps({"toolCall": call, "workspacePaths": [str(root)], "conversationId": "torque-doctor"})
            rows = []
            nonlocal late
            for command in active:
                try:
                    run = subprocess.run(command, shell=True, cwd=root / ".agents", input=probe, capture_output=True,
                                         text=True, timeout=limits[command])
                    answer = json.loads(run.stdout)
                    answer = answer if isinstance(answer, dict) else {}
                    # Antigravity does not use the answer of a hook that exits non-zero.
                    rows.append((answer.get("decision") if run.returncode == 0 else None,
                                 str(answer.get("reason") or "")))
                except subprocess.TimeoutExpired:
                    late = late or f"the hook did not finish within {limits[command]:g} seconds"
                    rows.append((None, ""))
                except (OSError, ValueError):
                    rows.append((None, ""))
            return rows
        late = ""
        stopped = [row for call in blocked for row in ask(call)]
        let_through = [row for call in ordinary for row in ask(call)]
        hook["failed_commands"] = [
            command for at, command in enumerate(active)
            if any(d != "deny" or "could not" in r for d, r in stopped[at::len(active)])
            or any(d not in ("allow", "ask") for d, _ in let_through[at::len(active)])]
        hook["probe_decision"] = stopped[0][0]
        hook["verified"] = (all(d == "deny" and "could not" not in r for d, r in stopped)
                            and all(d in ("allow", "ask") for d, _ in let_through))
        # No usable answer (None) blocks nothing: Antigravity then runs the call.
        hook["blocks_every_call"] = any(d == "deny" for d, _ in let_through)
        failed = [r for d, r in stopped + let_through if d == "deny" and "could not" in r]
        if failed:
            hook["probe_error"] = ("the gate did not start there" if failed[0] == agy.CANNOT_START else failed[0][:300])
        elif late:
            hook["probe_error"] = late
    return hook


# The hook timeout the documentation gives, in seconds (Claude Code's default).
HOOK_TIMEOUT = 600
# The most entries doctor's link scan reads before it stops and reports an
# incomplete scan.
LINK_SCAN_LIMIT = 200_000
_LINK_SCAN_SKIP = {"node_modules", ".git"}


def _links_out(root: Path) -> dict:
    """Symbolic links (and Windows junctions) in the workspace, outside clients/
    and skipping node_modules and .git folders, that lead to clients/, into it,
    to the workspace root or to a folder above it. Each link is resolved fully
    (realpath). A link to a folder outside the workspace is followed there too,
    so one that reaches clients/ through an outside folder is reported as
    `path (via outside-link)`. A recursive tool that follows links (rg -L,
    grep -R, find -L, macOS cp -r, ...) would read clients/ through any of
    them. Run once by doctor; the gate itself does not walk the tree."""
    from . import gate
    root = Path(os.path.realpath(str(root)))
    clients = Path(os.path.realpath(str(root / "clients")))
    found: list[str] = []
    budget = LINK_SCAN_LIMIT
    queue: list[tuple[Path, str | None]] = [(root, None)]
    scanned: set[str] = set()
    while queue:
        start, origin = queue.pop(0)
        key = gate._cf(str(start))
        if key in scanned:
            continue
        scanned.add(key)
        for folder, dirs, files in os.walk(start):
            here = Path(folder)
            budget -= 1 + len(dirs) + len(files)
            if budget < 0:
                return {"found": sorted(found), "complete": False}
            keep = []
            for name in dirs:
                path = here / name
                if name in _LINK_SCAN_SKIP or (here == root and name == "clients"):
                    continue
                if ws.is_link(path):
                    files.append(name)
                    continue
                keep.append(name)
            dirs[:] = keep
            for name in files:
                path = here / name
                if not ws.is_link(path):
                    continue
                real = Path(os.path.realpath(str(path)))
                label = origin or path.relative_to(root).as_posix()
                if origin is not None:
                    label = f"{origin} (via {path.as_posix()})"
                if gate._reaches(real, clients):
                    found.append(label)
                elif real.is_dir() and not gate._is_within(real, root):
                    queue.append((real, origin or path.relative_to(root).as_posix()))
    return {"found": sorted(dict.fromkeys(found)), "complete": True}


def _playwright_browser() -> str | None:
    """The folder of a Chromium build that Playwright downloaded, or None. Read from the
    file system only: no driver and no browser is started. Playwright keeps its browsers
    in PLAYWRIGHT_BROWSERS_PATH (0 means inside its own package) or in a per-user cache
    folder named ms-playwright."""
    configured = os.environ.get("PLAYWRIGHT_BROWSERS_PATH")
    if configured == "0":
        spec = importlib.util.find_spec("playwright")
        if spec is None or not spec.origin:
            return None
        root = Path(spec.origin).parent / "driver" / "package" / ".local-browsers"
    elif configured:
        root = Path(configured).expanduser()
    elif sys.platform == "win32":
        root = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "ms-playwright"
    elif sys.platform == "darwin":
        root = Path.home() / "Library" / "Caches" / "ms-playwright"
    else:
        root = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "ms-playwright"
    try:
        found = sorted(entry for entry in root.iterdir()
                       if entry.is_dir() and entry.name.startswith(("chromium-", "chromium_headless_shell-")))
    except OSError:
        return None
    names = {"chrome", "chrome.exe", "chrome-headless-shell", "chrome-headless-shell.exe",
             "headless_shell", "headless_shell.exe", "Chromium", "Google Chrome for Testing"}
    for build in reversed(found):
        try:
            for pattern in ("*/*", "*/*.app/Contents/MacOS/*"):
                if any(path.name in names and path.is_file() and os.access(path, os.X_OK)
                       for path in build.glob(pattern)):
                    return str(build)
        except OSError:
            continue
    return None


def _lessons_doctor(folder: Path | None) -> dict:
    """What doctor says about lessons, for the firm and the selected client: counts by
    state, unreadable files, the last capture and the last time a lesson was shown,
    whether the loop is live or idle, and a self-check that writes a lesson in a temporary
    folder and finds it again. Reads lesson files only; never stops doctor."""
    try:
        from jsc_memory import review, storage
        report = review.health(storage.scopes_for(folder))
        check = report["selfcheck"] = review.selfcheck()
        failed = [step["step"] for step in check["steps"] if not step["passed"]]
        report["lines"] = [*review.health_lines(report),
                           "Lessons self-check: " + ("passed (wrote a lesson and found it again by type, by "
                                                     "command and through the context block)" if check["passed"]
                                                     else "FAILED at: " + ", ".join(failed))]
        unreadable = [problem for part in (report["firm"], report["engagement"], report["platform"]) if part
                      for problem in part["unreadable"]]
        report["next_actions"] = []
        if unreadable:
            shown = "; ".join(f"{problem['path']} ({problem['reason']})" for problem in unreadable[:5])
            report["next_actions"].append(
                f"{len(unreadable)} lesson file(s) could not be read and are skipped everywhere: {shown}"
                + (" ..." if len(unreadable) > 5 else "") + ". Fix the file or move it out of the lessons folder.")
        if failed:
            report["next_actions"].append(
                "The lessons self-check failed (" + ", ".join(failed) + "), so lessons may not be saved or shown. "
                "Run `torque lesson selfcheck` for the detail and reinstall Torque if it keeps failing.")
        return report
    except Exception as exc:  # Lessons are an aid: doctor reports the rest whatever happens here.
        return {"problem": f"lessons could not be checked ({type(exc).__name__})",
                "lines": [f"Lessons: could not be checked ({type(exc).__name__})"], "next_actions": []}


def _workspace_around() -> Path | None:
    """The workspace the working folder is in. For a hint only: no command selects one by itself."""
    try:
        here = Path.cwd().resolve()
        return next((folder for folder in (here, *here.parents) if (folder / ws.CONFIG).is_file()), None)
    except OSError:
        return None


def _doctor(args: argparse.Namespace) -> int:
    from jsc_common import tools

    live = getattr(args, "live", False)
    if live and not (args.workspace and args.client):
        raise ws.WorkspaceError("doctor --live needs --workspace PATH and --client NAME in connected mode")
    if args.client and not args.workspace:
        raise ws.WorkspaceError("doctor --client requires --workspace")
    report = {"python": sys.version.split()[0], "torque_version": __version__,
              "installation": {"package": str(Path(__file__).resolve().parent),
                               "python_executable": sys.executable},
              "executables": {"sf": tools.which("sf"), "git": shutil.which("git"), "ffmpeg": shutil.which("ffmpeg")},
              "optional_modules": {name: importlib.util.find_spec(name) is not None
                                   for name in ("yaml", "playwright", "PIL")},
              "org_calls": False, "workspace": None, "client": None, "workspace_not_checked": None}
    in_use = hosts.DEFAULT
    if args.workspace:
        root, firm = ws.load_workspace(args.workspace)
        if live and ws.access_mode(firm) != "connected":
            raise ws.WorkspaceError("doctor --live needs a connected workspace")
        report["workspace"] = {"path": str(root), "name": firm["name"], "profile": firm["profile"]}
        # The host workspace.json names is the one whose hook decides readiness.
        in_use = hosts.for_workspace(firm)
        report["ai_access"] = {**_gate_hook_report(Path(root)), "host": in_use.key,
                               "client_records": _has_client_records(Path(root))}
        if args.client:
            client, _, data = ws.load_client(root, args.client)
            # Reading the selected journal also checks its local format, without evaluating claims.
            skipped: list[dict] = []
            entries = ws.list_sessions(root, args.client, limit=None, problems=skipped)
            from .changes import get_change, list_changes
            changes = [get_change(root, args.client, change["id"], problems=skipped)
                       for change in list_changes(root, args.client, problems=skipped)]
            evidence_problems = sum(entry["evidence_integrity"] in ("missing", "changed", "unavailable")
                                    for entry in entries)
            evidence_problems += sum(change["assessment"]["evidence_problems"] for change in changes)
            report["client"] = {"path": str(client), "name": data["name"],
                                "recent_sessions": min(len(entries), 20), "sessions_checked": len(entries),
                                "changes_checked": len(changes), "evidence_problems": evidence_problems,
                                "record_problems": len(skipped), "skipped_records": skipped}
        report["synced_folders"] = {"workspace": _synced_folder(root), "interpreter": _synced_folder(sys.executable)}
        # The always-loaded instructions (the Torque block in AGENTS.md) and which hosts load them.
        report["instructions"] = ws.floor_report(Path(root))
    report["lessons"] = _lessons_doctor(Path(report["client"]["path"]) if report["client"] else
                                        Path(report["workspace"]["path"]) if report["workspace"] else None)
    # Browser work has two modes with different needs, reported separately: signing a host
    # browser tab in (`torque browser login`) needs only the Salesforce CLI; Torque's own
    # Playwright browser needs the playwright module and a browser Playwright downloaded.
    # The module alone is not a browser, so it no longer counts as browser-ready.
    report["playwright_browser"] = _playwright_browser() if report["optional_modules"]["playwright"] else None
    if report["optional_modules"]["playwright"] and not report["playwright_browser"] and (
            os.environ.get("TORQUE_BROWSER_CDP") or os.environ.get("JSC_BROWSER_CDP")):
        # An attached browser the operator started stands in for a downloaded one.
        report["playwright_browser"] = "attached browser (TORQUE_BROWSER_CDP)"
    requirements = {"workspace": (), "salesforce": ("sf",), "browser-login": ("sf",),
                    "browser": ("sf", "playwright", "playwright browser"), "meeting": ("ffmpeg", "PIL")}
    available = {**{name: bool(path) for name, path in report["executables"].items()}, **report["optional_modules"],
                 "playwright browser": bool(report["playwright_browser"])}

    def missing(deps):
        # A browser cannot be looked for without the module; name the module only.
        return [dep for dep in deps if not available.get(dep, False)
                and not (dep == "playwright browser" and not available["playwright"])]
    report["capabilities"] = {name: {"local_dependencies_ready": all(available.get(dep, False) for dep in deps),
                                            "missing": missing(deps),
                                            "live_verified": False}
                              for name, deps in requirements.items()}
    report["capabilities"]["browser-login"]["covers"] = \
        "torque browser login in a host browser tab; needs only the Salesforce CLI"
    report["capabilities"]["browser"]["covers"] = \
        ("Torque's own Playwright browser (torque browser browser, multiprofile, login --storage-state); needs the "
         "Salesforce CLI, the playwright module and a Playwright browser")
    selected = getattr(args, "capability", "workspace")
    report["requested_capability"] = selected
    report["ready"] = report["capabilities"][selected]["local_dependencies_ready"]
    report["next_actions"] = []
    if not args.workspace and (around := _workspace_around()):
        report["workspace_not_checked"] = str(around)
        report["next_actions"].append(
            f"You are inside the Torque workspace {around}. It was not checked: this looked at the installation "
            "only. To check the workspace, its hook and its AI access, run "
            + ws.command_text(["torque", "doctor", "--workspace", str(around)]) + ".")
    access = report.get("ai_access")
    claude_in_use = in_use is hosts.CLAUDE

    def claude_finding(text: str, blocks: bool = True) -> None:
        """A finding about Claude Code's hook. It decides readiness only when Claude
        Code is the workspace's host; under another host it is advice."""
        if claude_in_use:
            if blocks:
                report["ready"] = False
            report["next_actions"].append(text)
        else:
            report["next_actions"].append("Claude Code (not this workspace's host): " + text)

    wire = ws.command_text(["torque", "workspace", "ai-access", access["mode"] if access else "full",
                            "--path", str(args.workspace or ".")])
    claude_entry = json.dumps(access["hook"]["recommended_entry"], ensure_ascii=False) if access else ""
    if access:
        report["next_actions"] += _other_gate_lines(Path(access["governing_workspace"]), access["mode"])
    if access and access["mode"] == "build-only":
        hook = access["hook"]
        if not hook["verified"]:
            if not hook["configured"]:
                if claude_in_use:
                    claude_finding(
                        "Build-only mode is set but no torque.gate hook is wired in this workspace's "
                        ".claude/settings.json, so nothing is blocked. Wire it with " + wire + ", or add this "
                        "entry to .claude/settings.json (docs/ai-access.md): " + claude_entry)
                else:
                    report["next_actions"].append(
                        "Claude Code reads .claude/settings.json, never .agents/hooks.json, and no torque.gate "
                        "hook is wired there, so a session started with Claude Code in this workspace is not "
                        "gated. If Claude Code is used here, wire it with " + wire + ", or add this entry to "
                        ".claude/settings.json: " + claude_entry)
            else:
                claude_finding(_hook_problem(hook, "so build-only mode is not in force") + claude_entry)
        else:
            if not hook["fail_closed_shim"]:
                claude_finding(
                    "The torque.gate hook works, but fails open if its interpreter later loses Torque. "
                    "Switch to the fail-closed hook entry: " + claude_entry, blocks=False)
            if not hook["isolated"]:
                claude_finding(
                    "The torque.gate hook runs Python without -I (isolated mode), so a torque/ folder or "
                    "sitecustomize.py written into the workspace can replace the gate. Switch to: " + claude_entry)
            if not hook["fails_closed_on_start"]:
                claude_finding(_ON_FAILURE_ADVICE, blocks=False)
        slow = [t for t in hook["timeouts"] if not isinstance(t, (int, float)) or isinstance(t, bool)
                or t > HOOK_TIMEOUT]
        if hook["configured"] and slow:
            from . import gate
            claude_finding(
                f'Set "timeout": {HOOK_TIMEOUT} on the torque.gate hook entry (it has '
                + ("none" if slow[0] is None else repr(slow[0])) + "). A hook that times out lets the call "
                f"proceed; the gate blocks by itself once its {gate.GATE_TIME_BUDGET:g}-second budget runs out, "
                "well inside that timeout.", blocks=False)
        agy = access["antigravity_hook"]
        entry = ("the torque-gate entry docs/ai-access.md shows, with this command: " + agy["recommended_command"])
        if not agy["configured"]:
            if in_use is hosts.ANTIGRAVITY:
                report["ready"] = False
                report["next_actions"].append(
                    "workspace.json names Antigravity as this workspace's host, but no torque.gate_antigravity "
                    "hook is registered in .agents/hooks.json, so a session started with Antigravity here is "
                    "not gated and build-only mode is not in force. Add to .agents/hooks.json " + entry)
            elif (Path(root) / ".agents").is_dir():
                report["next_actions"].append(
                    "Antigravity reads .agents/hooks.json, never .claude/settings.json, and no "
                    "torque.gate_antigravity hook is registered there, so a session started with Antigravity "
                    "in this workspace is not gated. If Antigravity is used here, add to .agents/hooks.json "
                    + entry)
        elif agy["disabled"]:
            # A disabled entry is not run, here or by Antigravity.
            report["ready"] = False
            report["next_actions"].append(
                "The Antigravity hook is disabled, so Antigravity does not run it and some calls are not gated. "
                "Use " + entry)
        elif not agy["verified"]:
            report["ready"] = False
            if agy["probe_error"] or agy["probe_decision"] is None or agy["blocks_every_call"]:
                report["next_actions"].append(
                    "The Antigravity hook could not run the gate ("
                    + (agy["probe_error"] or "it printed no decision") + "), so " + _agy_failure(agy)
                    + ". Point it at an interpreter with this Torque version installed. Use " + entry)
            else:
                report["next_actions"].append(
                    f"The Antigravity hook did not block a client-path probe (decision {agy['probe_decision']}), "
                    "so build-only mode is not in force in Antigravity. Point it at an interpreter with Torque "
                    "installed. Use " + entry)
        else:
            if not agy["matcher_covers_tools"]:
                report["ready"] = False
                report["next_actions"].append(
                    "The Antigravity hook works but does not see every tool call (its matcher "
                    "is narrower than \"*\"), so some calls are not gated. Use " + entry)
            if not agy["isolated"]:
                report["ready"] = False
                report["next_actions"].append(
                    "The Antigravity hook runs Python without -I (isolated mode), so a torque/ folder or "
                    "sitecustomize.py written into the workspace can replace the gate. Use " + entry)
        links = _links_out(Path(root))
        access["links_out"] = links
        if links["found"]:
            report["ready"] = False
            shown = ", ".join(links["found"][:10]) + (" ..." if len(links["found"]) > 10 else "")
            report["next_actions"].append(
                f"{len(links['found'])} link(s) in the workspace lead to clients/ or above it: {shown}. A recursive "
                "tool that follows links (rg -L, grep -R, find -L, macOS cp -r and others) would read client "
                "files through them, and the gate does not walk the tree. Remove or repoint them.")
        elif not links["complete"]:
            report["ready"] = False
            report["next_actions"].append(
                f"The link scan stopped after {LINK_SCAN_LIMIT} entries (node_modules and .git are skipped), so "
                "links that lead to clients/ or above it may remain. Check large folders for such links.")
        from . import gate
        count = gate.clients_index_count(root)
        access["clients_in_git"] = "unknown" if count is None else count
        if count is None:
            report["ready"] = False
            report["next_actions"].append(
                "Torque could not check whether files under clients/ are tracked in Git (git failed, timed out "
                "or is missing), so the gate blocks every git command here except git status without "
                "-v/--verbose and git rm --cached of paths under clients/. Check that git works in this workspace.")
        elif count:
            report["ready"] = False
            report["next_actions"].append(
                f"{access['clients_in_git']} file(s) under clients/ are tracked in Git or staged. Client files "
                "must stay untracked: low-level git commands can read them, so the gate blocks every git "
                "command here except git status without -v/--verbose and git rm --cached of paths under "
                "clients/. Run git rm -r --cached clients and keep clients/ ignored.")
        if hook["disabled_by"] and (claude_in_use or hook["configured"]):
            claude_finding(
                "Claude Code will not run this workspace's hook: " + "; ".join(hook["disabled_by"])
                + ". Remove disableAllHooks (or allowManagedHooksOnly) so the torque.gate hook runs.")
        if hook["configured"] and not hook["matcher_covers_tools"]:
            claude_finding(
                'The hook matcher does not cover every tool call. Set it to ".*": the gate checks '
                "command-running tools such as Monitor and blocks tools it does not recognise, but only "
                "for the calls the matcher sends it.")
        if hook["ungated"]:
            claude_finding("Build-only mode is not in force for every call: " + "; ".join(hook["ungated"])
                           + ". Replace that entry with: " + claude_entry)
    if access and access["mode"] == "full":
        # In full mode the hook only keeps tools from changing a client's consent, approval
        # and control records; a missing one is advice, one that blocks every call is not.
        # Without a record to protect, a missing hook is the owner's choice (--no-hook) and no next action.
        hook = access["hook"]
        if not hook["configured"] and access["client_records"]:
            report["next_actions"].append(
                "Record protection: NOT IN FORCE. No torque.gate hook is wired in .claude/settings.json, so "
                "nothing stops a Claude Code tool from changing a client's consent, approval or control "
                "records. Wire it with " + wire + ".")
        elif hook["configured"] and not hook["verified"]:
            claude_finding(_hook_problem(hook, "so record protection is not in force", "record")
                           + claude_entry, blocks=hook["blocks_every_call"])
        elif hook["configured"] and not hook["fails_closed_on_start"]:
            claude_finding(_ON_FAILURE_ADVICE, blocks=False)
        if hook["configured"] and hook["disabled_by"]:
            claude_finding("Claude Code will not run this workspace's hook: " + "; ".join(hook["disabled_by"])
                           + ", so record protection is not in force.", blocks=False)
        if hook["ungated"]:
            claude_finding("Record protection is not in force for every call: " + "; ".join(hook["ungated"])
                           + ". Replace that entry with: " + claude_entry, blocks=False)
        agy = access["antigravity_hook"]
        if not agy["configured"]:
            if not claude_in_use and access["client_records"]:
                report["next_actions"].append(
                    "Record protection under Antigravity: NOT IN FORCE. No torque.gate_antigravity hook is "
                    "registered in .agents/hooks.json. Wire it with " + wire + ".")
        elif agy["disabled"]:
            # Antigravity does not run a disabled entry, and neither does doctor: the owner's choice, advice only.
            report["next_actions"].append(
                "Record protection under Antigravity: NOT IN FORCE. The torque.gate_antigravity hook in "
                ".agents/hooks.json is disabled. Enable it, or leave it off if that is intended.")
        elif not agy["verified"]:
            # An active hook that cannot run the gate protects nothing, or refuses ordinary work.
            report["ready"] = False
            startup = agy["probe_error"] or agy["probe_decision"] is None or agy["blocks_every_call"]
            report["next_actions"].append(
                "Record protection under Antigravity: NOT IN FORCE. The torque.gate_antigravity hook in "
                ".agents/hooks.json did not block a probe write to a client's consent record"
                + (" (the hook could not run the gate, exited non-zero or refused an ordinary read"
                   + (": " + agy["probe_error"] if agy["probe_error"] else "") + "), so " + _agy_failure(agy)
                   if startup else "")
                + ". Point it at an interpreter with this Torque version installed. Use the torque-gate entry "
                "docs/ai-access.md shows, with this command: " + agy["recommended_command"])
        elif not agy["matcher_covers_tools"] or not agy["isolated"]:
            # Chosen on purpose or still working: advice only in full mode.
            report["next_actions"].append(
                "Record protection under Antigravity: NOT IN FORCE for some calls. The torque.gate_antigravity "
                "hook in .agents/hooks.json covers fewer tools than \"*\" or runs Python without -I. Use "
                "the torque-gate entry docs/ai-access.md shows, with this command: " + agy["recommended_command"])
    if access and access["mode"] in ("full", "build-only") and access["hook"]["configured"] \
            and not access["hook"]["exec_form"] and os.name == "nt":
        fix = ("convert Torque's own entry with "
               + ws.command_text(["torque", "workspace", "upgrade", str(args.workspace)])
               if access["hook"]["convertible"] else "use this exec-form entry instead: " + claude_entry)
        claude_finding("The torque.gate hook is in shell form, which Claude Code runs through Git Bash on Windows, "
                       "and through PowerShell, which cannot run it, when Git Bash is not installed. Exec form "
                       "(command and args) needs no shell: " + fix + ".", blocks=False)
    if access and access["hook"]["configured"] and access["hook"]["fails_closed_on_start"]:
        # The entries rely on "onFailure", which older versions ignore.
        version = _claude_code_version()
        report["claude_code"] = {"version": ".".join(map(str, version)) if version else None}
        if version and version < ON_FAILURE_VERSION:
            claude_finding(f"Claude Code {'.'.join(map(str, version))} is older than 2.1.295 and ignores "
                           '"onFailure": "block", so a gate hook that cannot start lets every call run. Update '
                           "Claude Code.", blocks=False)
    if access:
        for path in access["hook"]["managed_settings"]["ignored"]:
            report["next_actions"].append(
                f"{path} is the managed-settings location of older Claude Code versions; current versions do not "
                f"read it, so nothing in it applies. An administrator moves it to {_managed_settings_dir()}.")
    synced = report.get("synced_folders") or {}
    if synced.get("workspace"):
        report["next_actions"].append(
            f"The workspace is in a {synced['workspace']} folder. A sync service can evict files to save space, "
            "and an evicted record or recipe then reads as missing. Keep the folder downloaded on this device, or "
            "move the workspace to a folder that is not synced.")
    if synced.get("interpreter") and access and (access["hook"]["configured"] or access["antigravity_hook"]["configured"]):
        report["next_actions"].append(
            f"Torque's interpreter ({sys.executable}) is in a {synced['interpreter']} folder. When the sync service "
            "evicts it, the gate hook cannot start, and Claude Code then blocks every call (with onFailure "
            "\"block\") or runs every call ungated. Install Torque in a folder that is not synced.")
    if report["client"] and report["client"]["record_problems"]:
        report["ready"] = False
        skipped = report["client"]["skipped_records"]
        shown = ", ".join(problem["path"] for problem in skipped[:5]) + (" ..." if len(skipped) > 5 else "")
        report["next_actions"].append(
            f"{len(skipped)} record(s) in this client's folder could not be read, so context and handoff skip them "
            f"and say so: {shown}. Torque never rewrites a record: check each file, then move it out of the "
            "folder or delete it.")
    attempted = 0
    if access and access["mode"] == "connected":
        from . import doctor_connected
        connected = doctor_connected.report(Path(root), args.client, live=live)
        attempted = len((connected.get("client") or {}).get("orgs", []))
        report["org_calls"] = bool(attempted)
        access["connected"] = connected
        if not connected["ready"]:
            report["ready"] = False
        report["next_actions"] += [f"Connected mode: {problem.rstrip('.')}." for problem in connected["problems"]]
        report["next_actions"] += [f"Connected mode (advice): {note.rstrip('.')}." for note in connected["advice"]]
        if not claude_in_use:
            # doctor_connected reads Claude Code's hook, its permission rules and its
            # answer format; nothing above says an Antigravity session is gated.
            report["ready"] = False
            agy = access["antigravity_hook"]
            if not agy["configured"]:
                report["next_actions"].append(
                    "workspace.json names Antigravity as this workspace's host, but no torque.gate_antigravity "
                    "hook is registered in .agents/hooks.json, so a session started with Antigravity here is "
                    "not gated. Add to .agents/hooks.json the torque-gate entry docs/ai-access.md shows, with "
                    "this command: " + agy["recommended_command"])
            report["next_actions"].append(
                f"workspace.json names {in_use.name} as this workspace's host. Doctor checks connected mode for "
                "Claude Code only (its hook, its permission rules and the probes above), so it cannot say this "
                "workspace is ready and reports it as not ready. See docs/hosts.md.")
    elif report["client"]:
        from . import consent
        try:
            item = consent.load_consent(root, args.client)
            warnings = consent.agreement_problems(client, item)
        except (OSError, ws.WorkspaceError):
            warnings = ["the agreement record could not be read"]
        if warnings:
            report["client"]["agreement_problems"] = warnings
            report["next_actions"] += [f"Check the agreement: {message}." for message in warnings]
    if report["client"] and report["client"]["evidence_problems"]:
        report["next_actions"].append(
            f"Review {report['client']['evidence_problems']} missing, changed or unavailable evidence references "
            "in this client's handoff before relying on the recorded checks.")
    report["next_actions"] += report["lessons"].get("next_actions", [])
    report["next_actions"] += (report.get("instructions") or {}).get("next_actions", [])
    if not available["sf"]:
        report["next_actions"].append("Install the official Salesforce CLI before live org work; context and the offline demo remain usable.")
    if not available["playwright"]:
        report["next_actions"].append("Browser testing needs Torque's browser extra and a configured browser runtime. See docs/installation.md."
                                      " Signing a host browser tab in with `torque browser login` needs only the Salesforce CLI.")
    elif not available["playwright browser"]:
        report["next_actions"].append("The playwright module is installed but no Playwright browser was found, so Torque's own "
                                      "browser cannot start: run `python -m playwright install chromium`. Signing a host "
                                      "browser tab in with `torque browser login` works without it.")
    from . import host_checks
    report["host"] = host_checks.report()      # report only; never decides readiness or changes a setting
    if args.workspace:
        private_paths = ["workspace.json", "profile.md", ".torque", f"clients/{ws.slug_for(args.client)}" if args.client else "clients",
                         "initiatives"]
        try:
            from . import gate
            tracked = gate._git_run(root, ["ls-files", "--", *private_paths])
            ok = tracked is not None and tracked[0] == 0
            report["git_tracking"] = {"checked": ok, "tracked_private_paths": tracked[1].splitlines() if ok else []}
            if report["git_tracking"]["tracked_private_paths"]:
                report["next_actions"].append("Some private paths are already tracked by Git. Ignore rules do not untrack existing files; review their repository visibility.")
        except (FileNotFoundError, subprocess.TimeoutExpired):
            report["git_tracking"] = {"checked": False, "tracked_private_paths": []}
    if args.json:
        _print_json(report)
    else:
        print(f"Torque {__version__}; Python {report['python']}")
        print(f"Installation: {report['installation']['package']}")
        for name, path in report["executables"].items():
            print(f"{name}: {path or 'not on PATH'}")
        for name, found in report["optional_modules"].items():
            print(f"{name}: {'available' if found else 'not installed'}")
        if report["workspace"]:
            print(f"Workspace: {report['workspace']['name']}")
            access = report["ai_access"]
            if access["mode"] == "build-only":
                h = access["hook"]
                ok = (h["verified"] and h["isolated"] and h["matcher_covers_tools"] and not h["disabled_by"]
                      and not h["ungated"])
                a = access["antigravity_hook"]
                a_ok = a["verified"] and a["isolated"] and a["matcher_covers_tools"] and not a["disabled"]
                if claude_in_use:
                    state = ("hook command blocked a standalone probe; settings checked, host enforcement "
                             "not tested" if ok else "HOOK NOT IN FORCE")
                    print(f"AI access: build-only ({state})")
                    if not a["configured"]:
                        print("Antigravity hook: not registered in .agents/hooks.json")
                    elif a_ok:
                        print("Antigravity hook: blocked a standalone probe; host enforcement not tested")
                    else:
                        print("Antigravity hook: NOT IN FORCE")
                else:
                    state = ("hook command blocked a standalone probe; host enforcement not tested"
                             if a["configured"] and a_ok else "HOOK NOT IN FORCE")
                    print(f"AI access: build-only, host {in_use.name} ({state})")
                    if not h["configured"]:
                        print("Claude Code hook: not wired in .claude/settings.json")
                    elif ok:
                        print("Claude Code hook: blocked a standalone probe; settings checked, host enforcement "
                              "not tested")
                    else:
                        print("Claude Code hook: NOT IN FORCE")
            elif access["mode"] == "connected":
                connected = access["connected"]
                state = "ready" if connected["ready"] else "NOT READY"
                if not claude_in_use:
                    state = f"NOT CHECKED under {in_use.name}; the checks below are Claude Code's"
                print(f"AI access: connected, approval required ({connected['approval_verify']}; {state})")
                from . import doctor_connected
                doctor_connected.print_report(connected)
            else:
                print("AI access: full (build-only mode off)")
                h = access["hook"]
                # NOT IN FORCE is for records that need the hook; without one, leaving it out is a choice.
                off = lambda what: (f"NOT IN FORCE (no {what})" if access["client_records"] else
                                    f"off (no {what}; no consent or approval record to protect)")
                if not h["configured"]:
                    print("Record protection: " + off("torque.gate hook in .claude/settings.json"))
                elif h["verified"] and not h["disabled_by"] and not h["ungated"]:
                    print("Record protection: hook command blocked a standalone record probe; host enforcement "
                          "not tested")
                else:
                    print("Record protection: NOT IN FORCE ("
                          + ("the hook blocks every call" if h["blocks_every_call"] else "see the next actions") + ")")
                a = access["antigravity_hook"]
                if a["configured"]:
                    if a["verified"] and a["isolated"] and a["matcher_covers_tools"] and not a["disabled"]:
                        print("Record protection (Antigravity): hook command blocked a standalone record probe; "
                              "host enforcement not tested")
                    else:
                        print("Record protection (Antigravity): NOT IN FORCE (see the next actions)")
                elif not claude_in_use:
                    print("Record protection (Antigravity): "
                          + off("torque.gate_antigravity hook in .agents/hooks.json"))
        if report.get("instructions"):
            floor = report["instructions"]
            state = {"present": f"version {floor['version']}" + ("" if floor["current"] else
                                                                 f", not the packaged version {floor['packaged_version']}"),
                     "absent": "MISSING (AGENTS.md has none)", "missing": "MISSING (no AGENTS.md)",
                     "damaged": f"DAMAGED markers ({floor.get('problem')})",
                     "unreadable": "AGENTS.md is not readable UTF-8"}[floor["state"]]
            print(f"Torque block in AGENTS.md: {state}. In the files, loaded by "
                  + "; ".join(f"{host}: {'yes' if row['loads'] else 'NO'} ({row['how']})"
                              for host, row in floor["hosts"].items()))
            if floor.get("own_text") and floor["state"] == "present":
                print("AGENTS.md also holds instructions of its own beside the Torque block; read the two "
                      "together once and settle anything that contradicts the block.")
        if report["client"]:
            print(f"Client: {report['client']['name']}")
        for name, label in (("browser-login", "Browser sign-in in a host tab (torque browser login)"),
                            ("browser", "Torque's own Playwright browser")):
            mode = report["capabilities"][name]
            print(f"{label}: " + ("local dependencies ready" if mode["local_dependencies_ready"]
                                  else "missing " + ", ".join(mode["missing"])))
        for line in report["lessons"].get("lines", []):
            print(line)
        for line in host_checks.lines(report["host"]):
            print("Host: " + line)
        problem = "missing local dependencies" if report["capabilities"][selected]["missing"] else "needs attention"
        print(f"{selected}: {'local dependencies ready' if report['ready'] else problem}")
        for action in report["next_actions"]:
            print(f"Next: {action}")
        if attempted:
            print(f"Attempted live org identity checks for {attempted} approved alias(es).")
        else:
            print("Local inspection only. No org authentication, API calls or runtime tests were performed.")
    return 0 if report["ready"] else 3


def _recover_text(text: str) -> str:
    """Rewrite the delegate's `revert <show|preview|exec|discard>` grammar into the
    public `torque recover <show|preview|run|discard>` grammar, keeping argparse's
    usage continuation lines aligned under the shorter prog."""
    out: list[str] = []
    indent_shift = 0
    for line in text.split("\n"):
        for old, new in (("torque recover revert exec", "torque recover run"),
                         ("torque recover revert", "torque recover")):
            if old in line:
                if line.startswith("usage: "):
                    indent_shift = len(old) - len(new)
                line = line.replace(old, new)
                break
        else:
            if indent_shift and line.startswith(" " * (len("usage: ") + indent_shift)):
                line = line[indent_shift:]
            elif not line.strip():
                indent_shift = 0
        line = line.replace("{show,preview,exec,discard}", "{show,preview,run,discard}")
        line = line.replace("'exec'", "'run'")
        line = re.sub(r"^(\s+)exec(\s{2,})", lambda m: f"{m.group(1)}run {m.group(2)}", line)
        out.append(line)
    return "\n".join(out)


@contextmanager
def _recover_grammar():
    original = argparse.ArgumentParser._print_message

    def _print_message(self, message, file=None):
        return original(self, _recover_text(message) if message else message, file)

    argparse.ArgumentParser._print_message = _print_message
    try:
        yield
    finally:
        argparse.ArgumentParser._print_message = original


# The words this process was invoked with, for a connected-mode wrapper to find
# the approval the gate consumed for this exact command.
INVOCATION: tuple[str, list[str]] | None = None


def _utf8_output() -> None:
    """Windows gives a redirected stdout or stderr the ANSI code page, which cannot
    encode much of what notes, summaries and recipes hold, and an agent host reads
    the output as UTF-8. A console window and an explicit PYTHONIOENCODING stay as
    they are."""
    if os.name != "nt" or os.environ.get("PYTHONIOENCODING"):
        return
    for stream in (sys.stdout, sys.stderr):
        try:
            if not stream.isatty() and (stream.encoding or "").lower().replace("-", "") != "utf8":
                stream.reconfigure(encoding="utf-8")
        except (AttributeError, OSError, ValueError):
            pass


def main(argv: list[str] | None = None) -> int:
    global INVOCATION
    _utf8_output()
    args = list(sys.argv[1:] if argv is None else argv)
    INVOCATION = ("torque", list(args))
    parsed = None
    # --json anywhere before a `--` asks for JSON, failures included (torque.error/1).
    as_json = "--json" in (args[:args.index("--")] if "--" in args else args)
    try:
        if args and args[0] in PUBLIC_ROUTES:
            delegate, prefix = PUBLIC_ROUTES[args[0]]
            rest = args[1:]
            # The delegate's own subcommand name becomes the next argparse prog
            # token automatically; only rename the prog here when the public
            # route name differs from that underlying subcommand (e.g. recover/revert).
            display = "torque" if prefix[:1] == [args[0]] else f"torque {args[0]}"
            if args[0] == "recover":
                native, scope = _scope_options(rest)
                if native[:1] == ["run"]:
                    rest = ["exec", *(f"{k}={v}" for k, v in scope.items()), *native[1:]]
                with _recover_grammar():
                    return _dispatch(delegate, [*prefix, *rest], display=display)
            return _dispatch(delegate, [*prefix, *rest], display=display)
        if args and args[0] in DELEGATES:
            return _dispatch(args[0], args[1:])
        args, tail = cli_approval.split_tail(args)
        parser = build_parser()
        parsed, extras = parser.parse_known_args(args)
        if extras:
            # Name the subcommand the words belong to, with its own usage (not the top level's).
            raise UsageError(_subparser_for(parser, args), "unrecognized arguments: " + " ".join(extras))
        # argparse keeps the last value of a repeated option. Reject ambiguous destinations
        # before doing any work, just as delegated commands do. The command tail is separate.
        selectors = ("--workspace", "--path", "--client", "--initiative", "--target-org", "--change",
                     "--input", "--output", "--since", "--host", "--before-state", "--before-state-object", "--mcp")
        if parsed.command == "check":
            selectors += ("--baseline", "--changed-from", "--source-dir")
        if args[:3] != ["client", "consent", "record"]:  # consent can cover several orgs
            selectors += ("--org",)
        _scope_options(args, selectors)
        if parsed.command in ("workspace", "demo") and not parsed.path.strip():
            raise ws.WorkspaceError("the workspace path must be nonempty")
        if parsed.command is None:
            parser.print_help()
            return 0
        if parsed.command == "workspace":
            if parsed.action == "init":
                _init_target_check(Path(parsed.path), parsed.force)
                path = ws.init_workspace(parsed.path, parsed.name, parsed.profile)
                from . import permissions
                # Full mode: the hook keeps tools from changing consent, approval and control records.
                hooks = [] if parsed.no_hook else permissions.wire_gate_hooks(path, antigravity=True)
                steps = _init_next_steps(path)
                if parsed.json:
                    _print_json({"workspace": str(path), "org_calls": False, "hooks": hooks, "next_steps": steps})
                else:
                    print(path)
                    for line in _hook_lines(hooks, "full"):
                        print(line)
                    print("Next:")
                    for number, step in enumerate(steps, 1):
                        print(f"  {number}. {step}")
                return 3 if any(row["status"] == "failed" for row in hooks) else 0
            elif parsed.action == "ai-access":
                root = ws.set_ai_access(parsed.path, parsed.mode, parsed.approval, parsed.verify,
                                        parsed.approver_uid, delegated=parsed.delegated,
                                        model_id=parsed.model_id)
                from . import permissions
                hooks, verified = [], []
                if parsed.mode != "connected" and not parsed.no_hook:
                    # Connected mode wires both hosts' hooks with `torque approval permissions --write --with-hooks`,
                    # and `torque launch` tests the one it needs.
                    wired = permissions.wire_gate_hooks(root, antigravity=True)
                    hooks += wired
                    verified = _hook_verification(root, wired)
                shown = "connected (approval required)" if parsed.mode == "connected" else parsed.mode
                if parsed.json:
                    _print_json({"workspace": str(root), "ai_access": parsed.mode,
                                 **({"approval": parsed.approval} if parsed.approval else {}), "hooks": hooks})
                else:
                    print(shown)
                    for line in [*_hook_lines(hooks, parsed.mode), *verified, *_other_gate_lines(root, parsed.mode)]:
                        print(line)
                return 3 if any(row["status"] == "failed" for row in hooks) else 0
            elif parsed.action == "guarded-reads":
                ws.set_guarded_reads(parsed.path, parsed.value)
                print(f"guarded reads: {parsed.value}")
            elif parsed.action == "delegate":
                root = delegation.set_delegate(parsed.path, parsed.role, parsed.account, parsed.uid, parsed.kind)
                config = ws.load_workspace(root)[1]
                if parsed.json:
                    _print_json({"workspace": str(root), "delegates": config["delegates"]})
                else:
                    print(f"{parsed.role} delegate: {parsed.account} (uid {parsed.uid}, {parsed.kind})")
            else:
                return _upgrade(parsed)
        elif parsed.command == "demo":
            from .demo import create_demo
            # Installed with uv or pipx there is no `python -m torque`; from a ZIP on Windows it can be the only one.
            command = "python -m torque" if Path(sys.argv[0]).name == "__main__.py" else "torque"
            result = create_demo(Path(parsed.path), command=command)
            if parsed.json:
                _print_json(result)
            else:
                print(f"Synthetic demo ready: {result['workspace']}")
                print(f"Start here: {result['start_here']}")
                print("No Salesforce org, browser, model or paid account was used.")
                print("Next (skip the first line if you are in that folder already):\n"
                      f"  {ws.command_text(['cd', parsed.path])}\n"
                      f"  {command} check metadata training/proposed --baseline training/before --analyzer off")
        elif parsed.command in ("approval", "launch"):
            return cli_approval.run(parsed, tail)
        elif parsed.command == "guarded":
            from . import guarded
            return guarded.run(parsed)
        elif parsed.command == "mask":
            from .masking import command as mask_command
            return mask_command.run(parsed)
        elif parsed.command == "check":
            from .checks import command as check_command
            return check_command.run(parsed)
        elif parsed.command == "client":
            if parsed.action == "consent":
                return cli_approval.run_consent(parsed)
            if parsed.action == "set-org":
                result = ws.set_client_org(parsed.workspace, parsed.client, parsed.target_org)
                if parsed.json:
                    _print_json(result)
                else:
                    print(f"{result['client']}: org alias {result['from'] or 'none'} -> {result['to']} "
                          f"(recorded as session {result['session']}; no org call)")
                    for note in result["notes"]:
                        print("Note: " + note)
            elif parsed.action == "add":
                path = ws.add_client(parsed.workspace, parsed.name, parsed.org)
                _print_json({"client_root": str(path), "org_calls": False}) if parsed.json else print(path)
            else:
                records = ws.list_clients(parsed.workspace)
                if parsed.json:
                    _print_json(records)
                else:
                    for record in records:
                        print(f"{record['slug']}: {record['name']} (org: {record.get('org') or 'not configured'})")
                    if not records:
                        print("No clients yet. Use torque client add NAME --workspace PATH.")
        elif parsed.command == "initiative":
            from . import engagements as eng
            if parsed.action == "add":
                path = eng.add_initiative(parsed.workspace, parsed.name, parsed.owner)
                _print_json({"initiative_root": str(path), "org_calls": False}) if parsed.json else print(path)
            elif parsed.action == "list":
                rows = eng.list_engagements(parsed.workspace, "initiative")
                if parsed.json:
                    _print_json(rows)
                else:
                    for row in rows:
                        print(f"{row['slug']}: {row['name']} ({row['state']}, owner: {row['owner'] or 'not set'})")
                    if not rows:
                        print("No initiatives yet. Use torque initiative add NAME --workspace PATH.")
            else:
                config = (eng.load_initiative(parsed.workspace, parsed.name)[2] if parsed.action == "show"
                          else eng.set_state(parsed.workspace, parsed.name, parsed.state, reason=parsed.reason,
                                             review_date=parsed.review_date, outcome=parsed.outcome))
                if parsed.json:
                    _print_json(config)
                else:
                    print(f"{config['slug']}: {config['name']} ({config['state']}, owner: {config['owner'] or 'not set'})")
        elif parsed.command == "engagement":
            from . import engagements as eng
            rows = eng.list_engagements(parsed.workspace, parsed.kind)
            if parsed.json:
                _print_json(rows)
            else:
                for row in rows:
                    print(f"{row['kind']:<10} {row['slug']}: {row['name']} ({row['state']})")
        elif parsed.command == "change":
            return _change(parsed)
        elif parsed.command == "context":
            name, kind = _scope(parsed)
            # JSON is complete unless --max-chars is given; the text fits its budget and says what it cut.
            context = ws.get_context(parsed.workspace, name, kind=kind, shown_via="context",
                                     max_chars=parsed.max_chars if parsed.json else None, **_window(parsed))
            if parsed.json:
                _print_json(context)
            else:
                print(ws.context_text(context, kind, ws.CONTEXT_BUDGET if parsed.max_chars is None else parsed.max_chars,
                                      workspace=parsed.workspace), end="")
        elif parsed.command == "session":
            name, kind = _scope(parsed)
            if parsed.action == "add":
                fields = _session_fields(parsed)
                entry = ws.add_session(parsed.workspace, name, fields["summary"], fields["status"],
                                       fields["evidence"], kind=kind, learned=fields["learned"],
                                       learned_scope=fields["learned_scope"], learned_from=fields["learned_from"],
                                       check=fields["check"], as_user=fields["as_user"], org=fields["in_org"],
                                       not_covered=fields["not_covered"], accepted_by=fields["accepted_by"],
                                       corrects=fields["corrects"], resolves=fields["resolves"], change=fields["change"])
                hints = ws.session_hints(entry)
                retry = None
                if entry.get("lesson_problems"):
                    retry = ws.command_text(["torque", "lesson", "add", "--workspace", str(parsed.workspace),
                                             "--" + kind, name, "--session", entry["id"],
                                             *(["--source", "consultant"] if fields["learned_from"] == "consultant"
                                               else []),
                                             *(["--scope", "firm"] if fields["learned_scope"] == "firm" else []),
                                             "When: ... Do: ... Because: ..."])
                if parsed.json:
                    _print_json({**entry, "hints": hints,
                                 **({"recorded": True, "do_not_add_again": True, "lesson_retry_command": retry}
                                    if retry else {})})
                else:
                    print(f"Recorded {entry['id']} [{entry['status']}, user-reported]")
                    if ws.basis_text(entry):
                        print("Basis: " + ws.basis_text(entry))
                    if entry.get("corrects"):
                        print(f"Corrects {entry['corrects']} (that record is kept as it is and shown as corrected)")
                    if entry.get("resolves"):
                        print(f"Resolves {entry['resolves']} (reported, original record kept)")
                    for hint in hints:
                        print("Hint: " + hint)
                    for line in ws.learned_lines(entry):
                        print(line)
                if entry.get("lesson_problems"):
                    # The session record stands; only the lesson was not saved.
                    print(f"torque: session {entry['id']} is recorded; do not add it again (the record IS saved; "
                          "running this session add again would record the same session twice). "
                          f"{len(entry['lesson_problems'])} lesson(s) were not saved; fix the text and save each "
                          f"with: {retry}", file=sys.stderr)
                    return 4
            else:
                problems: list[dict] = []
                entries = ws.list_sessions(parsed.workspace, name, limit=None, kind=kind, problems=problems)
                if parsed.action == "show":
                    entry = next((e for e in entries if e["id"] == parsed.entry_id), None)
                    if entry is None:
                        raise ws.WorkspaceError("session entry was not found for the selected client"
                                                + ("; some records could not be read: "
                                                   + ", ".join(p["path"] for p in problems) if problems else ""))
                    entries = [entry]
                if parsed.json:
                    _print_json(entries[0] if parsed.action == "show" else entries)
                    if problems:
                        print("\n".join(ws.record_problem_lines(problems)), file=sys.stderr)
                else:
                    for entry in entries:
                        print(f"{entry['id']} [{entry['status']}, user-reported] {entry['summary']}")
                        for line in ws.session_link_lines(entry):
                            print("  " + line)
                        if entry["evidence_integrity"] in ("missing", "changed", "unavailable"):
                            print(f"Evidence: {entry['evidence_integrity']} since recording.")
                    if not entries and not problems:
                        print(f"No session entries for this {'initiative' if kind == 'initiative' else 'client'}.")
                    for line in ws.record_problem_lines(problems):
                        print(line)
        elif parsed.command == "handoff":
            name, kind = _scope(parsed)
            json_body = parsed.format == "json" or (parsed.json and not parsed.output)
            data = ws.handoff_data(parsed.workspace, name, kind=kind, change=parsed.change,
                                   everything=parsed.everything, _markdown=not json_body, **_window(parsed))
            body = (json.dumps(data, indent=2, ensure_ascii=False) + "\n" if json_body
                    else ws.render_handoff_markdown(data, parsed.workspace, name, kind=kind))
            if parsed.output:
                output = ws.client_output_path(parsed.workspace, name, parsed.output, kind=kind)
                engagement = ws.load_engagement(parsed.workspace, name, kind)[0]
                result = ws.replace_output(output, body, engagement, force=parsed.force)
                if parsed.json:
                    _print_json({**ws.output_report(result), "format": "json" if json_body else "markdown"})
                else:
                    print("\n".join(ws.output_lines(result)))
            else:
                print(body, end="")
        elif parsed.command == "doctor":
            return _doctor(parsed)
        elif parsed.command == "workflows":
            return _workflows(parsed)
        return 0
    except delegation.Refusal as exc:
        # F37: a delegated setup verb (workspace ai-access, client consent record
        # or sign-off) refuses the same way cli_approval's delegated grant/deny
        # will: exit 3, with --json a machine-readable reason_class and message,
        # instead of falling into the generic WorkspaceError exit 2 below.
        if getattr(parsed, "json", False) or as_json:
            _print_json({"refused": True, "reason_class": exc.reason_class, "message": str(exc),
                         "schema": ERROR_SCHEMA, "ok": False, "code": "refused", "next_command": None,
                         "exit_code": 3})
        else:
            print(f"torque: refused ({exc.reason_class}): {exc}", file=sys.stderr)
        return 3
    except UsageError as exc:
        prog = exc.parser.prog
        return _failure(as_json, "usage", f"{prog}: error: {exc.message}", usage=exc.parser.format_usage().strip(),
                        next_command=f"{prog} --help")
    except ws.WorkspaceError as exc:
        return _failure(as_json, exc.code, str(exc), next_command=exc.next_command)
    except OSError as exc:
        return _failure(as_json, "os_error", _os_error_text(exc))
    except RuntimeError as exc:
        # pathlib raises RuntimeError for expanduser and, before 3.13, resolve loops.
        if not str(exc).startswith(("Symlink loop from ", "Could not determine home directory")):
            raise
        return _failure(as_json, "invalid_input", str(exc))
    except ValueError as exc:
        return _failure(as_json, "invalid_input", str(exc))


if __name__ == "__main__":
    raise SystemExit(main())
