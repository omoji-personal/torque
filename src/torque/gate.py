"""Build-only mode: keep an AI session away from client orgs and client context.

This is a best-effort guard for an assistant following normal tool use. It scans
recognized tool calls (a Claude Code PreToolUse hook) for shapes that would reach a
Salesforce org, read or write client context, or disable the guard itself. It is not
a sandbox: a runtime-constructed command, an arbitrary script, a network tool, or a
host that does not wire up the hook can still get through. See docs/ai-access.md.
"""
from __future__ import annotations
import base64
import errno
import glob
import itertools
import json
import os
import re
import shlex
import string
import subprocess
import sys
import threading
import time
import urllib.parse
from collections.abc import Iterator, Sequence
from functools import cached_property, lru_cache
from pathlib import Path
from typing import NamedTuple

# sf/sfdx leading command words that stay local and never touch an org, as long as
# no org flag (_sf_org_flags) also appears on the line. This is the one classifier
# both modes use: connected_routes.SF_LOCAL is this same set. `cmdt generate fromorg`
# is the exception (it exports an org's records), so it is NOT local. A command with
# a `-h`/`--help`/`--version` flag describes itself and is local too (_sf_is_local).
SF_LOCAL_COMMANDS = {("project", "generate"), ("project", "convert"), ("project", "list", "ignored"),
                     ("template", "generate"), ("schema", "generate"), ("cmdt", "generate"),
                     ("lightning", "generate"), ("apex", "generate"), ("agent", "generate"),
                     # the template generators' own aliases (sf static-resource generate is
                     # template generate static-resource; generate metadata is schema generate)
                     ("static-resource", "generate"), ("visualforce", "generate"), ("analytics", "generate"),
                     ("generate", "metadata"),
                     ("version",), ("help",), ("commands",), ("whatsnew",), ("which",), ("search",), ("info",),
                     ("doctor",), ("autocomplete",), ("config", "list"), ("config", "get"),
                     ("plugins",), ("plugins", "inspect")}
SF_CMDT_FROMORG = ("cmdt", "generate", "fromorg")
# code-analyzer runs local static analysis (no org); build-only allows it with its
# roots scoped away from clients/ (SF_TREE_READERS). It is not in the shared local
# set because connected mode asks the consultant about it (it can run rules plugins).
SF_CODE_ANALYZER = {("code-analyzer", "run"), ("code-analyzer", "rules")}
# Local sf commands that read a directory tree, with the flags naming their roots.
# With no such flag the root is the current directory. The roots must not reach
# clients/.
SF_TREE_READERS = {("code-analyzer", "run"): {"--workspace", "-w", "--target", "-t"},
                   ("code-analyzer", "rules"): {"--workspace", "-w", "--target", "-t"},
                   ("project", "convert"): {"--root-dir", "-r", "--rootdir", "--source-dir", "-p",
                                            "--sourcepath", "--metadata-dir"}}
# Flags that make a tree reader resolve components from the project's package
# directories (under the current directory), so "." is read too.
SF_PACKAGE_DIR_FLAGS = {("project", "convert"): {"--manifest", "-x", "--metadata", "-m"}}
ORG_FLAGS = {"-o", "--target-org", "--from-org", "-u", "--targetusername",
             "--target-dev-hub", "-v"}
TORQUE_ALLOWED = {"demo", "workflows", "doctor", "--version", "--help", "-h"}
# Every console script this distribution installs ([project.scripts] in
# pyproject.toml), classified. "torque" is checked against TORQUE_ALLOWED. Every
# other script is a legacy delegate (the same code `torque data/deploy/org/qa/...`
# forwards to) that reaches an org or client state, so only its help and version
# forms are allowed. tests/test_gate.py fails when pyproject gains a script that
# is not classified here.
CONSOLE_SCRIPTS = {
    "torque": "torque",
    "jsc": "delegate",
    "jsc-advisory": "delegate",
    "jsc-qa": "delegate",
    "jsc-browser-tests": "delegate",
    "jsc-memory": "delegate",
    "jsc-loganalyzer": "delegate",
    "jsc-probes": "delegate",
    "meeting-processor": "delegate",
    "jsc-ai-prompt-regression": "delegate",
}
DELEGATE_ALLOWED = {"--help", "-h", "--version"}
# Top-level packages behind the delegate scripts (and their shared library).
# `python -m` on any module under one of them is treated as a delegate call.
DELEGATE_MODULE_RE = re.compile(r"^(jsc_[A-Za-z0-9_]+|meeting_processor)(\.|$)")
# `python -m torque` / `python -m torque.cli` follow TORQUE_ALLOWED; the hook
# module itself is harmless; any other torque submodule run as a script is blocked.
TORQUE_MAIN_MODULES = {"torque", "torque.cli"}
TORQUE_HARMLESS_MODULES = {"torque.gate"}
# A group of CPython single-letter flags that take no argument, ending in -m,
# with the module either joined (-mtorque, -Imtorque) or as the next token.
_PY_M_FLAG_RE = re.compile(r"^-[bBdEhiIOPqsSuvx]*m(.*)$")
_PY_VALUE_GROUP_RE = re.compile(r"^-[bBdEhiIOPqsSuvx]+[WX]$")
_PY_ARG_FLAGS = {"-W", "-X", "--check-hash-based-pycs"}
# MCP tool names ("mcp__<server>__<tool>") that indicate Salesforce org access.
_MCP_SF_SUBSTRINGS = ("salesforce", "sfdx", "sf_", "_sf", "soql", "sosl", "sobject", "apex")
_MCP_SF_TOKEN_RE = re.compile(r"(^|[_\-.])sf([_\-.]|$)")
# Argument names under which an MCP call names the server it reads from (a resource
# read: ReadMcpResourceTool's `server`, Antigravity's `ServerName`).
_MCP_SERVER_KEYS = ("server", "servername", "server_name")
# Salesforce org and login hosts, by suffix. An MCP server whose name does not say
# Salesforce is still org access when a string argument names one of these hosts.
# SF_PUBLIC_HOSTS are Salesforce's own public sites under those suffixes; they hold
# no org. Connected mode's network check keeps its own, looser pattern (SF_HOSTS).
SF_HOST_SUFFIXES = ("salesforce.com", "force.com", "my.site.com", "salesforce-setup.com", "salesforce-sites.com",
                    "cloudforce.com", "database.com", "visualforce.com", "documentforce.com", "lightning.com",
                    "sfdc.net")
SF_PUBLIC_HOSTS = frozenset({"salesforce.com", "www.salesforce.com", "help.salesforce.com",
                             "developer.salesforce.com", "trailhead.salesforce.com", "appexchange.salesforce.com",
                             "status.salesforce.com", "architect.salesforce.com", "admin.salesforce.com",
                             "resources.docs.salesforce.com", "releasenotes.docs.salesforce.com"})
# A whole host name ending in one of the suffixes: workforce.com, website.com and
# example.salesforce.com.example.org do not match.
_SF_HOST_RE = re.compile(r"(?<![A-Za-z0-9.-])((?:[A-Za-z0-9-]+\.)*(?:"
                         + "|".join(re.escape(suffix) for suffix in SF_HOST_SUFFIXES) + r"))(?!\.?[A-Za-z0-9-])",
                         re.IGNORECASE)
# MCP servers that drive a browser or the desktop, by server name. The gate cannot see
# which page or window such a tool acts on, so build-only mode blocks them and
# connected mode refuses them (connected_routes classifies with these same patterns).
BROWSER_SERVER = re.compile(r"(chrome|playwright|puppeteer|browser|firefox|safari|webdriver|selenium)",
                            re.IGNORECASE)
DESKTOP_SERVER = re.compile(r"(computer[-_]?use|desktop|applescript|automation)", re.IGNORECASE)
BROWSER_TOOL_REASON = ("Build-only mode: browser and desktop control tools are blocked, because the gate cannot "
                       "see which page or window such a tool acts on, so it cannot keep an org or client page "
                       "out of the session. Do that step yourself outside the AI session; for a public page, "
                       "use web fetch or web search.")
PATH_TOOLS = {"Read": "file_path", "Edit": "file_path", "Write": "file_path",
              "MultiEdit": "file_path", "NotebookEdit": "notebook_path", "NotebookRead": "notebook_path",
              "LS": "path"}
READ_TOOLS = {"Read", "NotebookRead", "LS"}
# LSP operations that answer about one file. The others (workspaceSymbol,
# findReferences, goToImplementation, the call hierarchy) return results from the
# language server's whole index, which is rooted at the workspace and covers
# clients/.
LSP_FILE_OPERATIONS = {"documentSymbol", "hover", "goToDefinition"}
# Claude Code creates EnterWorktree worktrees here, and copies the gitignored
# files that .worktreeinclude names into each one.
WORKTREES_DIR = (".claude", "worktrees")
WORKTREE_INCLUDE = ".worktreeinclude"
# Tools that name no path and run no command, allowed as they are. Any other tool
# that carries a `command` string (Monitor, PowerShell, ...) is scanned like Bash,
# and a tool this list and the checks below do not recognise is blocked.
SAFE_TOOLS = {"TodoWrite", "TodoRead", "TaskCreate", "TaskUpdate", "TaskList", "TaskGet",
              "Task", "Agent", "TaskOutput", "TaskStop", "BashOutput", "KillShell", "KillBash",
              "WebSearch", "WebFetch", "ExitPlanMode", "EnterPlanMode", "AskUserQuestion",
              "Skill", "SlashCommand", "ToolSearch", "ListMcpResourcesTool", "SendMessage",
              "ExitWorktree"}
# Tools whose string arguments are checked like an MCP tool's.
MCP_LIKE_TOOLS = {"ReadMcpResourceTool"}
# Argument names that hold a command string, in a host tool or an MCP tool (at any depth).
COMMAND_KEYS = ("command", "cmd", "script")
SHELL_HEADS = {"bash", "sh", "zsh", "dash", "ksh", "ash", "rbash", "rzsh", "rksh", "mksh", "lksh", "pdksh", "oksh",
               "yash", "fish", "csh", "tcsh"}
# Tools that read (and by default enumerate) an entire directory tree.
ALWAYS_RECURSIVE_HEADS = {"rg", "ag", "ack", "find", "fd", "tree"}
GREP_HEADS = {"grep", "egrep", "fgrep"}
# grep/rg/ag/ack/fd take PATTERN [PATH...]: their first non-flag argument is the
# search pattern, not a path. find/tree/ls take PATH[...] directly.
PATTERN_FIRST_HEADS = {"grep", "egrep", "fgrep", "rg", "ag", "ack", "fd"}
DESTRUCTIVE_VERBS = {"rm", "mv", "cp", "truncate", "shred", "unlink", "rmdir"}
PY_LAUNCHER_RE = re.compile(r"^(python[23]?(\.\d+)?|pythonw|py)$")
# Hook configuration: Claude Code's settings files and Antigravity's hooks.json.
SETTINGS_RE = re.compile(r"(^|[/\\])(\.claude[/\\]settings[^/\\]*\.json|\.agents[/\\]hooks\.json)$", re.IGNORECASE)
# Copy and archive tools that read a whole directory tree when given a recursive flag
# (tar always does).
RECURSIVE_COPY_HEADS = {"cp", "scp", "rsync", "zip"}
TAR_HEADS = {"tar", "bsdtar", "gtar", "gnutar"}
# Short options that take a value, per copy tool: in a cluster (-rA2, -9r, -rtDIR)
# the first of them takes the rest, so letters after it are not options. Digits
# (zip's compression level) are allowed anywhere in a cluster.
_COPY_VALUE_LETTERS = {"cp": "tS", "scp": "cFiJloPSD", "rsync": "efBMT", "zip": "bntOxi"}
_GLOB_CHARS = frozenset("*?[")
_HOME_TOKEN_RE = re.compile(r"\$\{HOME\}|\$HOME")
CASEFOLD_PLATFORMS = ("darwin", "win32")
_SPLIT_KEEP_RE = re.compile(r"(&&|\|\||;|\||\n|&|\(|\)|\{|\}|`)")
_GROUPING_CHARS = frozenset("(){}`")
# A shell redirection operator attached to its target: <file, 0<file, >file,
# 2>>file, &>file, <>file, <<<word.
_REDIRECT_RE = re.compile(r"^(?:\d+|&)?(?P<op><<<|<<-?|<>|<&|>&|>>|>\||<|>)(?P<rest>.*)$")
# NAME=value (a shell assignment, including after export/declare/local).
_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
# Brace expansion: prefix{a,b}suffix within one shell word. The group is matched
# on its own, and the prefix and suffix are found by a scan (see _expand_braces), so
# expansion takes linear time on any input. The group's first part stops at the
# first comma, which keeps the match itself from backtracking over later commas.
_BRACE_GROUP_RE = re.compile(r"\{([^{}\s,]*,[^{}\s]*)\}")
# Characters that end a brace word's prefix or suffix.
_BRACE_WORD_STOP = frozenset(" \t\n\r\f\v{}'\"")
# The longest command, or other string the gate parses, that it reads. A longer one
# is blocked before any pattern runs: one regular-expression call holds the GIL, so
# the watchdog cannot interrupt it, and some shapes take time that grows with the
# square of the length.
MAX_INPUT_CHARS = 20_000
# Count work before expanding or descending further. Document data is bounded
# by length, while shell words count once per folder. Time is the last fallback.
MAX_EXPANDED_CHARS = 4 * MAX_INPUT_CHARS
MAX_COMMAND_DEPTH = 6
MAX_COMMAND_TEXTS = 64
MAX_COMMAND_SEGMENTS = 768
MAX_SHELL_WORDS = 3072
MAX_SHELL_OPERATORS = 2048
MAX_COMMAND_WORDS = 15_360
MAX_SEGMENT_WORDS = 256
MAX_RESOLVED_PATHS = 15_360
MAX_OVERLAPPING_ARGUMENTS = 320_000
PLAIN_LINE = ("Write one plain line with the program and paths spelled out, "
              "without substitutions or a shell inside a shell.")
_PWD_BRACED_RE = re.compile(r"\$\{PWD\}")
_PWD_TOKEN_RE = re.compile(r"\$PWD(?![A-Za-z0-9_])")
_GLOB_LIMIT = 2000
# Package installers, and the verbs that change what is installed.
_INSTALLER_RE = re.compile(r"^(pip[0-9.]*|pipx|uv)$")
_INSTALL_VERBS = {"install", "uninstall", "remove", "reinstall", "upgrade", "sync", "add", "inject",
                  "uninject"}
_INSTALL_ALL_VERBS = {"reinstall-all", "uninstall-all", "upgrade-all"}
# Installed-distribution metadata for Torque (dist-info, editable .pth or finder).
_TORQUE_INSTALL_RE = re.compile(r"__editable__[^/\\]*torque|torque_salesforce[^/\\]*\.(dist-info|egg-info|pth|egg-link)",
                                re.IGNORECASE)
# MCP tool names that walk a directory tree from the path they are given.
_MCP_RECURSIVE_MARKERS = ("tree", "search", "find", "grep", "glob", "walk", "recursive")
_CD_HEADS = {"cd", "pushd", "popd"}
_CD_PREFIXES = {"builtin", "command", "time", "noglob", "nocorrect"}
# Reserved words that can start a segment holding a cd: if cd ..; then cd ..; do cd ..
_SHELL_KEYWORDS = {"if", "then", "else", "elif", "do", "while", "until", "!"}
# A parameter expansion the gate cannot know: $NAME, ${...}, $1, $@, and a bare $
# left where the splitter cut $(...) apart.
_PARAM_RE = re.compile(r"\$(?:\{[^}]*\}|[A-Za-z_][A-Za-z0-9_]*|[0-9@*#?!$-]|$)")
_BRACED_PARAM_RE = re.compile(r"\$\{[^{}]*\}")
_UNBRACED_PARAM_RE = re.compile(r"\$(?!PWD(?![A-Za-z0-9_]))[A-Za-z_][A-Za-z0-9_]*")
_MAX_CWDS = 32
# Short options taking a value, and which options name output files.
_OUTPUT_OPTIONS = {
    "sort": ("koStT", ("-o", "--output")),
    "curl": ("AbcCdDeEFHKoPmQrtTuwxXyYz", ("-o", "--output", "-D", "--dump-header", "-c", "--cookie-jar")),
    "wget": ("aeilotOTUP", ("-O", "--output-document", "-o", "--output-file", "-a", "--append-output")),
}
# Commands that write, create or replace files, for the checks that only apply
# to a write (a planted torque package, the hook interpreter's binaries).
_AWK_HEADS = {"awk", "gawk", "mawk", "nawk"}
_FILTERS = _AWK_HEADS | {"sed", "gsed"}
_WRITE_VERBS = DESTRUCTIVE_VERBS | TAR_HEADS | set(_OUTPUT_OPTIONS) | _FILTERS | {
    "ln", "tee", "install", "chmod", "chown", "touch", "dd", "patch", "mkdir", "rsync", "scp",
    "unzip", "7z", "7za", "7zr", "7zz", "compress-archive", "ditto", "perl", "ruby", "ex", "vim"}
# Files an interpreter runs or imports at startup when found next to it or on sys.path.
_STARTUP_NAMES = {"sitecustomize.py", "usercustomize.py", "torque.py"}
# Git Bash (MSYS) and Cygwin drive paths: /c/Users/..., /cygdrive/c/Users/...
_MSYS_DRIVE_RE = re.compile(r"^/(?:cygdrive/)?([A-Za-z])(?=/|$)")
# Windows forms that name a file on this machine without its drive path (_drive_form): a device path
# (\\?\C:\x, \\.\C:\x, \\?\UNC\host\share\x), an administrative share (\\host\C$\x) and a named share.
_DEVICE_DRIVE_RE = re.compile(r"^[/\\]{2}[?.][/\\]([A-Za-z]:)(?=[/\\]|$)")
_DEVICE_UNC_RE = re.compile(r"^[/\\]{2}[?.][/\\]UNC[/\\]", re.I)
_ADMIN_SHARE_RE = re.compile(r"^[/\\]{2}[^/\\]+[/\\]([A-Za-z])\$(?=[/\\]|$)")
# A network path, \\host\share\rest (not a device path).
_UNC_RE = re.compile(r"^[/\\]{2}(?![?.][/\\])[^/\\]+[/\\]([^/\\]+)")
_SHARES_KEY = r"SYSTEM\CurrentControlSet\Services\LanmanServer\Shares"
# ANSI-C quoting ($'\x63') and locale quoting ($"...").
_ANSI_C_RE = re.compile(r"\$'((?:[^'\\]|\\.)*)'")
# A zsh glob group or qualifier inside a word, c(l)ients or notes(.), and a brace
# group with no comma, c{l..l}ients. $(...) and ${...} are not groups.
_WORD_GROUP_RE = re.compile(r"(?<=[^\s$<>=(|&;`'\"])(\([^()\s]*\)|\{[^{}\s,]*\})"
                            r"|(\([^()\s]*\)|\{[^{}\s,]*\})(?=[^\s)}|&;<>`'\"])")
# Each hook call gets one wall-clock budget, in seconds, for everything it reads from
# the disk (path resolution, glob expansion, git queries), and one budget of glob
# matches. Past either the call is blocked, so the hook answers long before Claude
# Code's own hook timeout, which would let the call run.
GATE_TIME_BUDGET = 5.0
GLOB_MATCH_LIMIT = 10_000
# The watchdog in main() ends the hook process this long after the budget if the
# cooperative checks have not already blocked the call.
WATCHDOG_GRACE = 0.5
_deadline: float | None = None
_glob_matches = 0
# Each distinct glob pattern is expanded, and charged, once per call.
_glob_cache: dict[str, tuple[list[Path], list[Path]]] = {}
# The record and build-only readers resolve the same operands during one call.
_path_cache: dict[tuple[str, Path, Path | None], tuple[list[Path], list[Path]]] = {}
_resolved_paths: dict[Path, Path] = {}
# clients_index_count runs two git subprocesses; its answer for a workspace does not
# change within one call, so it is memoized per call (keyed by the resolved workspace).
# This keeps a connected session with many client folders, whose guarded-folder passes
# all ask about the same workspace, from spawning a git pair per folder.
_index_cache: dict[str, int | None] = {}


class BudgetExceeded(Exception):
    """The call used up the gate's path, glob or time budget."""


class _Unreadable(ValueError):
    """The reader cannot account for the rest of the command."""


def _unreadable(problem: str) -> str:
    return f"{problem.rstrip('.')}. {PLAIN_LINE}"


def _spend(matches: int = 0) -> None:
    """Charge the current call's budgets; raise BudgetExceeded past either."""
    global _glob_matches
    if _deadline is not None and time.monotonic() > _deadline:
        raise BudgetExceeded(f"the gate's {GATE_TIME_BUDGET:g}-second time budget for one call ran out")
    if matches:
        _glob_matches += matches
        if _glob_matches > GLOB_MATCH_LIMIT:
            raise BudgetExceeded(f"globs in this call match more than {GLOB_MATCH_LIMIT} paths")


def _remaining() -> float | None:
    """Seconds left in the current call's time budget, or None outside a call."""
    return None if _deadline is None else max(0.0, _deadline - time.monotonic())


def _budget_reason(exc: BudgetExceeded) -> str:
    # Neutral prefix: a spent budget can be hit during workspace discovery, before
    # the governing mode (build-only or connected) is known, as well as inside a
    # build-only or connected check. The cause is named by `exc`.
    return _unreadable(f"Torque gate: {exc}, so the call could not be checked in time; blocking to fail closed. "
                       "Name fewer paths or narrower globs, such as project/src/*.py.")


NARROW_PATH_HINT = " Pass a narrower path, such as project/ or src/, instead of the workspace root."
# Markers that a block already names an in-session next step (narrow the scope, name
# paths under project/, preview with git clean -n, untrack with git rm --cached): a
# scope block the consultant's rule lets the assistant retry, not a handoff.
_SCOPE_BLOCK_MARKERS = ("project/", "git clean -n", "--cached")


def _command_block_message(reason: str) -> str:
    """The build-only message for a blocked Bash or PowerShell command. A scope block
    (one that already tells how to narrow the call) is left as its own guidance, so it
    does not also say to stop and hand off; a boundary block (org access, client
    context, configuration or the gate) keeps the handoff. The period is never doubled."""
    core = f"Build-only mode: {reason}"
    if not core.rstrip().endswith((".", "!", "?")):
        core += "."
    if not reason.endswith(PLAIN_LINE) and not any(marker in reason for marker in _SCOPE_BLOCK_MARKERS):
        core += " Run it yourself outside the AI session."
    return core


def _home_value() -> str:
    """The actual HOME, in forward-slash form.

    The substituted value is spliced into a Bash command string that later
    goes through shlex.split(..., posix=True), where backslash is an escape
    character: "C:\\w/clients" splits as ["C:w/clients"], silently eating the
    separator between the drive and the rest of the path. Windows itself
    accepts forward slashes in paths, so normalizing here keeps the result
    valid POSIX-shell syntax without changing what path it names.
    """
    home = os.environ.get("HOME") or os.path.expanduser("~")
    # Only on Windows: on POSIX a backslash is a legal filename character, and
    # rewriting it would silently name a different path.
    return home.replace("\\", "/") if os.name == "nt" else home


def _native_path(raw: str, windows: bool | None = None, drives: str | None = None) -> str:
    """On Windows, turn a Git Bash or Cygwin drive path (/c/Users/..., or
    /cygdrive/c/Users/...) into the C:/Users/... form the filesystem uses. Claude
    Code runs Bash through Git Bash there, and `pwd` prints the MSYS form. Like
    Git Bash, only a drive that exists is mapped (drives: the letters to treat as
    existing, for tests); otherwise /w stays a rooted path on the current drive."""
    if windows is None:
        windows = os.name == "nt"
    if not windows:
        return raw
    raw = _drive_form(raw)
    m = _MSYS_DRIVE_RE.match(raw)
    if not m:
        return raw
    letter = m.group(1).upper()
    exists = letter in drives.upper() if drives is not None else os.path.isdir(f"{letter}:/")
    if not exists:
        return raw
    return f"{letter}:" + (raw[m.end():] or "/")


@lru_cache(maxsize=None)
def _local_shares() -> dict[str, str]:
    """This machine's named file shares, casefolded name to folder, read from the registry (readable without
    elevation); empty off Windows or when the key cannot be read. Administrative shares (C$) are not listed
    there; _drive_form reads them by their name."""
    if os.name != "nt":
        return {}
    try:
        import winreg
        shares: dict[str, str] = {}
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, _SHARES_KEY) as key:
            for i in range(winreg.QueryInfoKey(key)[1]):
                name, value, _kind = winreg.EnumValue(key, i)
                for line in value if isinstance(value, list) else str(value).splitlines():
                    if isinstance(line, str) and line.startswith("Path="):
                        shares[name.casefold()] = line[len("Path="):]
        return shares
    except OSError:
        return {}


def _drive_form(raw: str) -> str:
    r"""raw with a Windows form that names a file on this machine without its drive path written as that drive
    path. A device path names what follows its prefix (\\?\C:\x and \\.\C:\x are C:\x; \\?\UNC\h\s\x is
    \\h\s\x). An administrative share (\\h\C$\x) is C:\x and a share this machine offers (\\h\NAME\x) is its
    folder joined with x, whichever host h names: localhost, 127.0.0.1 and the machine's own name and
    addresses all reach this machine, and the same path on another machine is only refused, never let
    through. Any other text is returned as it is."""
    m = _DEVICE_DRIVE_RE.match(raw)
    if m:
        return m.group(1).upper() + (raw[m.end():] or "/")
    m = _DEVICE_UNC_RE.match(raw)
    if m:
        raw = "//" + raw[m.end():]
    m = _ADMIN_SHARE_RE.match(raw)
    if m:
        return m.group(1).upper() + ":" + (raw[m.end():] or "/")
    m = _UNC_RE.match(raw)
    if m:
        folder = _local_shares().get(m.group(1).casefold())
        if folder:
            return folder.replace("\\", "/").rstrip("/") + (raw[m.end():] or "/")
    return raw


def _expand_home(raw: str) -> str:
    """Expand a leading ~ and any $HOME/${HOME} the same way a shell would, using
    the actual HOME so a real symlinked or nonstandard home still resolves."""
    raw = _native_path(raw)
    home = _home_value()
    if raw == "~" or raw.startswith("~/"):
        raw = home + raw[1:]
    elif raw == "~+" or raw.startswith("~+/"):
        raw = "." + raw[2:]
    elif raw.startswith("/proc/self/cwd/"):
        raw = "./" + raw[len("/proc/self/cwd/"):]
    # A callable replacement is used literally; a string replacement is parsed
    # as a regex template, where backslashes are special (\1, \g<...>). A
    # Windows HOME is full of backslashes, so re.sub(pattern, home, raw) would
    # raise "bad escape" there.
    return _HOME_TOKEN_RE.sub(lambda _m: home, raw)


def _expand_home_in_command(command: str) -> str:
    """Expand $HOME/${HOME} in a whole Bash command string before it is split
    into segments. This must happen before the legacy split: the segment
    splitter also splits on bare { and } (for brace-grouping), which would
    otherwise tear a ${HOME} reference apart before it could be recognized."""
    if not _HOME_TOKEN_RE.search(command):
        return command
    home = _home_value()
    if "\\" in home:
        # POSIX only (Windows HOME was normalized above): a literal backslash
        # would be eaten by shlex after splicing and name a different path.
        # Fail closed rather than evaluate the wrong path.
        raise ValueError("HOME contains a backslash; cannot evaluate $HOME safely")
    return _HOME_TOKEN_RE.sub(lambda _m: home, command)


def _network_path(path: str | Path) -> bool:
    """A Windows network path that names no share of this machine (_drive_form): it cannot name a file here,
    so it is read by its spelling and never looked up, resolved or listed. A host that does not answer would
    hold the gate for seconds."""
    return os.name == "nt" and bool(_UNC_RE.match(str(path)))


def _resolve(base: Path, raw: str) -> Path:
    """Join a possibly relative tool path to the hook's cwd, then resolve symlinks
    and '..' the same way the filesystem would, so a symlinked, relative, or
    ~/$HOME-prefixed route into clients/ cannot slip past a raw string comparison."""
    raw = _expand_home(raw)
    raw = _PWD_TOKEN_RE.sub(lambda _m: str(base), raw)
    target = Path(raw)
    if not target.is_absolute():
        target = base / target
    if _network_path(target):
        return Path(os.path.normpath(str(target)))
    _spend()
    # Different variable and working-folder readings often reach the same absolute
    # spelling. Keep ".." intact so a symlink can still change where it leads.
    if target in _resolved_paths:
        return _resolved_paths[target]
    if _deadline is not None and len(_resolved_paths) >= MAX_RESOLVED_PATHS:
        raise BudgetExceeded(f"this call names more than {MAX_RESOLVED_PATHS:,} distinct paths")
    resolved = os.path.realpath(str(target))
    # A device path that realpath reads to its volume (\\?\Volume{...}\x) comes back as \\?\C:\x.
    path = Path(_drive_form(resolved) if os.name == "nt" else resolved)
    if _deadline is not None:
        _resolved_paths[target] = path
    return path


def _cf(text: str) -> str:
    return text.casefold() if sys.platform in CASEFOLD_PLATFORMS else text


def _is_within(target: Path, guarded: Path) -> bool:
    """True when target is guarded itself, or anything under it."""
    t, g = _cf(str(target)), _cf(str(guarded))
    return t == g or t.startswith(_with_sep(g))


def _in_guarded_tree(target: Path, guarded: Path) -> bool:
    # Even a case-sensitive host can have a case-insensitive workspace mount.
    return _with_sep(str(target).casefold()).startswith(_with_sep(str(guarded).casefold()))


def _reaches(root: Path, guarded: Path) -> bool:
    """True when root is guarded itself, an ancestor of guarded (so a recursive
    operation rooted at root could reach it), or already inside it."""
    a, b = _cf(str(root)), _cf(str(guarded))
    return a == b or b.startswith(_with_sep(a)) or a.startswith(_with_sep(b))


def _with_sep(path: str) -> str:
    """path with one trailing separator. A filesystem root (/, C:\\) already ends
    in one, and adding another would make nothing look inside it."""
    return path if path.endswith(("/", "\\")) else path + os.sep


# Connected mode's consent and approval records, and the tier 1 approval key.
APPROVAL_FILE_RE = re.compile(r"(^|[/\\])clients[/\\][^/\\]+[/\\](consent\.json|consent-evidence([/\\]|$)|"
                              r"approvals([/\\]|$))", re.IGNORECASE)
APPROVAL_KEY_RE = re.compile(r"(^|[/\\])torque[/\\]approval\.key$", re.IGNORECASE)


def _targets_guarded_file(text: str) -> bool:
    """True if text (a raw Bash token, or a resolved path) names workspace.json,
    a .claude/settings*.json hook config or .worktreeinclude, a client's consent
    or approval records, or the approval key, case-insensitively. Only the owner
    changes these; an AI session must not be able to switch the mode off, grant
    its own approvals, or list clients/ for copying into a new worktree."""
    folded = text.casefold()
    if "workspace.json" in folded or WORKTREE_INCLUDE in folded:
        return True
    if APPROVAL_FILE_RE.search(text) or APPROVAL_KEY_RE.search(text):
        return True
    return bool(SETTINGS_RE.search(text))


# The same program under another name: Homebrew puts a g before the GNU tools, Debian calls fd
# fdfind, and vim has many. gsed, gtar and gawk have entries of their own.
_OTHER_NAMES = {"g" + name: name for name in """cat chmod chown cp cut dd diff dir du egrep env fgrep find grep head
    install ln ls mkdir mv nice nohup patch realpath rm rmdir shred sort split stat stdbuf tail tee timeout touch
    truncate uniq unlink wc xargs""".split()} | {"fdfind": "fd", "exa": "eza", "lsd": "eza", "batcat": "bat"} | dict.fromkeys(
        ("vi", "view", "nvim", "gvim", "mvim", "rvim", "vimdiff"), "vim")


def _written_name(tok: str) -> str:
    name = re.split(r"[/\\]", tok)[-1].lower()
    if tok.startswith("="):
        name = re.sub(r"\A=(?=[a-z0-9_])", "", name)  # zsh reads `=sf` as sf's full path; `./=sf` is a file
    return re.sub(r"\.(cmd|exe|bat|ps1)$", "", name)


def _basename(tok: str) -> str:
    name = _written_name(tok)
    return _OTHER_NAMES.get(name, name)


# Where a ! in a vim command hands the rest to the shell: at the start, after a space, a |, a : or a +, a range or
# after :r and :w. The first few are enough for any line a person writes.
_VIM_SHELL = re.compile(r"(?:^|[\s|:+])(?:r|re|read|w|wr|write|%|\.|\d+(?:,(?:\d+|\$))?)?\s*!")
_VIM_SHELL_MOST = 8


# The Salesforce CLI's own entry script, as `node .../@salesforce/cli/bin/run.js` starts it.
_SF_ENTRY_RE = re.compile(r"(^|[/\\])(@salesforce[/\\]cli|sfdx-cli)[/\\]bin[/\\](run|dev)(\.js|\.cmd)?$",
                          re.IGNORECASE)


def _is_sf_token(tok: str) -> bool:
    folded = tok.casefold()
    return (folded.startswith(("@salesforce/cli@", "sfdx-cli@")) or folded in ("@salesforce/cli", "sfdx-cli")
            or bool(_SF_ENTRY_RE.search(tok)) or _basename(tok) in ("sf", "sfdx"))


# Other programs that reach a Salesforce org on their own, and the calls of CumulusCI that only
# show or start a local project.
SALESFORCE_TOOLS = {"cci", "cumulusci", "force", "vlocity", "jsforce", "sfdmu", "sfp", "sfpowerscripts",
                    "sfdx-hardis", "hardis"}
_CCI_LOCAL = {("version",)} | {(topic, action) for topic in ("task", "flow", "plan")
                               for action in ("list", "info", "doc")} | {
    ("project", "init"), ("project", "info"), ("project", "doc")}


_INSTALLS = {"install", "add", "upgrade", "reinstall", "uninstall", "remove", "inject"}


def _salesforce_tool_reason(name: str, args: list[str]) -> str:
    if _sf_is_help(args) or args[:1] == ["--version"] or (
            name in ("cci", "cumulusci") and (tuple(args[:1]) in _CCI_LOCAL or tuple(args[:2]) in _CCI_LOCAL)):
        return ""
    return f"{name} can reach a Salesforce org"


# Commands whose arguments are data, never a program they run. A word such as sf, patch,
# tar or tree that is one of these commands' arguments (which sf, rg sfdx, echo patch,
# mkdir tree) is not a call. Every other position keeps reading such a word as a call, so
# one behind a runner (cmd /c, Start-Process, node .../run.js, env, time, sudo, xargs,
# npx, then/do/else) or a command the gate does not know is still caught: it fails closed
# and exempts only these.
_LOOKUPS = {"which", "where", "whereis", "type", "get-command", "gcm"}
_PRINTERS = {"echo", "printf", "write-output", "write-host"}
_READERS = {"rg", "grep", "egrep", "fgrep", "ack", "ag", "select-string", "sls", "findstr", "cat", "head", "tail",
            "less", "more", "test", "[", "[[", "find", "fd"}
_DATA_HEADS = _LOOKUPS | _PRINTERS | _READERS | {
    "man", "sort", "ls", "cd", "pushd", "pwd", "mkdir", "rmdir",
    "touch", "cp", "mv", "rm", "wc", "diff", "cmp", "jq", "stat", "file", "basename", "dirname", "realpath", "du",
    "curl", "http", "https", "xh", "xhs", "jest", "vitest", "mocha", "export", "declare", "local", "readonly", "open", "code", "vim", "say",
    "terminal-notifier", "markdownlint", "prettier", "for", "case", "make", "pip", "pip3", "pytest", "chmod",
    "sed", "tee", "get-content", "gc", "test-path", "get-item"}
# Where the system and the package managers keep them. The same name in another folder can be any program.
_SYSTEM_PROGRAM_RE = re.compile(r"(?:/usr(?:/local)?)?/s?bin/[\w.-]+$|/opt/homebrew/(?:opt/[\w.@-]+/)?bin/[\w.-]+$|"
                                r"[A-Za-z]:[/\\](?:Windows|Program Files(?: \(x86\))?)[/\\]", re.IGNORECASE)
# Options that run a program for each match, as a preprocessor or as a pager, so a word
# after the command is not merely data: find -exec, fd -x, rg --pre. With one of these the
# word is read as a call, as everywhere else. A long one counts cut short too.
_EXEC_OPTIONS = {"find": ("-exec", "-execdir", "-ok", "-okdir"),
                 "fd": ("--exec", "--exec-batch"),
                 "rg": ("--pre", "--hostname-bin"),
                 "ag": ("--pager",), "ack": ("--pager",),
                 "man": ("--pager", "--html", "--preprocessor"),
                 "sort": ("--compress-program",),
                 "git": ("--exec", "--upload-pack", "--receive-pack", "--open-files-in-pager"),
                 "pip": ("--editor", "--python"), "pip3": ("--editor", "--python"),
                 "npm": ("--script-shell", "--git"), "pnpm": ("--script-shell", "--git"),
                 "gh": ("--",), "vim": ("--cmd", "--remote-expr")}
# The same as single letters, which can share a word with others (fd -Hx).
_EXEC_LETTERS = {"fd": "xX", "man": "PHp", "git rebase": "x", "git grep": "O", "vim": "cS"}
# Programs that run other programs in some of their subcommands: only these subcommands
# take plain words (git commit -m patch, npm version patch, gh api -X PATCH).
_DATA_VERBS = {
    "go": {"test"}, "playwright": {"test"},
    "git": {"add", "blame", "branch", "checkout", "cherry-pick", "commit", "describe", "diff", "fetch", "grep",
            "init", "log", "ls-files", "merge", "mv", "pull", "push", "rebase", "remote", "reset", "restore",
            "revert", "rev-parse", "rm", "shortlog", "show", "stash", "status", "switch", "tag", "worktree"},
    "gh": {"api", "auth", "browse", "cache", "gist", "issue", "label", "pr", "release", "repo", "ruleset", "run",
           "search", "secret", "status", "variable", "workflow"},
    "brew": {"info", "install", "list", "ls", "outdated", "reinstall", "search", "uninstall", "upgrade"},
}
# npm/pnpm/yarn subcommands that only list or describe packages (npm ls @salesforce/cli),
# or take package names and version steps.
_PKG_LIST_VERBS = {"ls", "list", "la", "ll", "view", "info", "show", "outdated", "why", "explain", "search",
                   "find", "s", "se", "v"}
_PKG_VERBS = _PKG_LIST_VERBS | {"version", "install", "i", "add", "uninstall", "remove", "rm", "un", "update", "up"}
_DATA_VERBS.update(npm=_PKG_VERBS, pnpm=_PKG_VERBS, yarn=_PKG_VERBS)
# Options written before the subcommand: those that take a value, and those that do not.
_BEFORE_VERB = {"git": ({"-C"}, {"--no-pager", "--no-optional-locks", "--literal-pathspecs"}),
                "npm": ({"--prefix"}, {"--silent", "-s"}), "pnpm": ({"-C", "--dir", "--filter"}, {"--silent"}),
                "gh": ({"-R", "--repo"}, set())}


class _Line(NamedTuple):
    """What the whole command line can do with its words, for _command_position."""
    strict: bool = False      # a runner can turn data elsewhere on the line into a program
    printed: bool = False     # what it prints can reach a shell (echo ... | sh)
    looked_up: bool = False   # it runs a program that a lookup found: $(which sf) org list


# A definition can change what a name means for the rest of the command.
_DEFINERS = {"eval", "iex", "invoke-expression", "function", "alias", "set-alias", "new-alias", "sal", "nal",
             "doskey", "hash"}
_TEXT_RUNNERS = _DEFINERS | {"pwsh", "powershell", "cmd", "invoke-command", "source", "xargs", "parallel", "watch", "ssh"}
_STRING_RUNNERS = SHELL_HEADS | _TEXT_RUNNERS
# name() begins a function, whatever its body looks like; zsh keeps its functions, aliases and commands in arrays.
_FUNCTION_RE = re.compile(r"\(\s?\)|\b(?:functions|aliases|galiases|saliases|commands)(?:\[|\+?=)")
_INTERPRETER_RE = re.compile(r"(?:python|node|perl|ruby|php|osascript|[gmn]?awk)[\d.]*")
# Programs that start the program after their own options, and how many plain words come before it.
_WRAPPERS = {"exec": 0, "env": 0, "sudo": 0, "doas": 0, "time": 0, "nohup": 0, "nice": 0, "command": 0, "builtin": 0,
             "stdbuf": 0, "caffeinate": 0, "setsid": 0, "ionice": 0, "arch": 0, "noglob": 0, "nocorrect": 0, "chrt": 0,
             "timeout": 1, "gtimeout": 1, "taskset": 1, "flock": 1, "chroot": 1, "unbuffer": 0}
_PS_STARTERS = {"start-process", "saps", "start"}


def _names(text: str) -> set[str]:
    """Every word of the text that could name a program: the last part of a path, also with quotes or backslashes
    inside the word (s"h", b\\ash)."""
    found = {word for word, folder in re.findall(r"([\w.-]+)(/?)", text) if not folder}
    found.update(re.split(r"[\s;&|(){}<>`$=,:\[\]]+", re.sub(r"[\"'\\]", "", text)))
    return {_basename(word) for word in found}


def _check_expansions(text: str) -> None:
    """Bound the recursive parts of the shared quote scanner before it starts."""
    if text.count("$(") + text.count("`") // 2 > MAX_COMMAND_TEXTS or text.count("${") > MAX_SEGMENT_WORDS:
        raise _Unreadable("too many substitutions or parameter expansions in one command")


def _join_lines(command: str, powershell: bool = False) -> str:
    """Remove only continued line ends. Quotes and here-documents keep their own rules."""
    if powershell:
        command = re.sub(r"\r\n?", "\n", command)
        if "`\n" not in command:
            return command
        cuts, quote, i = [], "", 0
        while i < len(command):
            c = command[i]
            if not quote and c == "#" and (not i or command[i - 1].isspace()):
                end = command.find("\n", i)
                i = len(command) if end < 0 else end
            elif quote != "'" and c == "`":
                if command.startswith("`\n", i):
                    cuts.append(i)
                i += 1
            elif c in "'\"" and (not quote or c == quote):
                quote = "" if quote else c
            i += 1
    else:
        if "\\\n" not in command:
            return command
        from .connected_routes import _scan
        if "<<" not in command and "#" not in command:
            _check_expansions(command)
        cuts = []
        try:
            _scan(command, _join=True, _continuations=cuts)
        except RecursionError:
            raise _Unreadable("the continued line is nested too deeply to read") from None
    parts, start = [], 0
    for cut in cuts:
        parts.append(command[start:cut])
        start = cut + 2
    return "".join([*parts, command[start:]])


def _line_of(command: str, powershell: bool = False) -> _Line:
    flat = re.sub(r"\s+", lambda run: "\n" if "\n" in run[0] else " ", command)
    built, runs = _found_at_run_time(flat, powershell)
    piped = runs and "|" in flat
    names = _names(flat)
    defines = bool(names & _DEFINERS or _FUNCTION_RE.search(flat))
    runs = runs or defines or bool(names & _STRING_RUNNERS)
    # Direct pipes to shells are followed at the segment that receives the text.
    return _Line(strict=runs or built or bool(re.search(r"\r(?!\n)", command)) or (powershell and "`" in command),
                 printed=defines or built or piped, looked_up=built)


def _found_at_run_time(flat: str, powershell: bool) -> tuple[bool, bool]:
    """(a simple command's program is a variable or a substitution: `$SF ...`, `$(which sf) ...`, `& (gcm sf) ...`;
    a file is sourced or something is piped to an interpreter). A program known only at run time can be any word the
    line prints. Quotes are not followed, which can only find too much."""
    if re.search(r"&\s?\(|(?:^|[\s;|&({])\.\s?\(", flat):
        return True, False
    runs = piped = False
    for part in re.split(r"(\|\|?|[;&\n(){}])", flat):
        if part in ("|", "||", ";", "&", "\n", "(", ")", "{", "}"):
            piped = part == "|" or (piped and part in "&\n({")
            continue
        words = part.split()
        if powershell and words and words[0].startswith("$"):       # $x = ...: what follows is the command
            words = part.split("=", 1)[1].split() if re.match(r"\s?\$[\w:]+\s?[-+*/]?=", part) else words
        wrapped, skip = False, 0
        for word in words:
            bare = word.lstrip("\"'")
            if _ASSIGN_RE.match(bare):
                if bare.count('"') % 2 or bare.count("'") % 2:
                    skip = -1                                        # A="x y": the value goes on in the next word
                continue
            if skip < 0:
                skip = 0 if '"' in word or "'" in word else -1
                continue
            if word in _SHELL_KEYWORDS:
                continue
            if "$" in bare or "`" in bare:
                return True, runs
            name = _basename(bare.strip("\"'"))
            if name in _PS_STARTERS:
                return True, runs
            if name == "." or (piped and (_INTERPRETER_RE.fullmatch(name) or name in _TEXT_RUNNERS)):
                runs = True
            if name in _WRAPPERS:
                wrapped, skip = True, _WRAPPERS[name]
            elif not wrapped or not (skip or re.match(r"[-\d]", word)):
                break
            else:                               # an option can take the next word as its value
                skip = 1 if word.startswith("-") else max(skip - 1, 0)
        piped = piped and not words
    return False, runs


def _looks_up(between: list[str]) -> bool:
    """command -v sf looks the program up, like which; `command env -v sf` runs it."""
    return all(re.fullmatch(r"-[pvV]+", b) for b in between) and any("v" in b.lower() for b in between)


class _LaunchOptions(NamedTuple):
    runs: bool = False
    letters: frozenset[str] = frozenset()
    torque: int | None = None


def _launch_options(words: list[str], head: int) -> _LaunchOptions:
    """Find options that can start programs once, even in a long list of command names."""
    name = _basename(words[head])
    if CONSOLE_SCRIPTS.get(name) == "torque":
        marker = next((i for i in range(head + 1, len(words))
                       if words[i] in ("launch", "--") or words[i].startswith("--hook")), None)
        return _LaunchOptions(torque=marker)
    if name not in _EXEC_OPTIONS and name not in _EXEC_LETTERS:
        return _LaunchOptions()
    letters = set()
    for word in words[head + 1:]:
        if name == "vim" and word.startswith("+"):
            return _LaunchOptions(runs=True)        # vim +COMMAND is vim -c COMMAND
        if not word.startswith("-"):
            continue
        option = word.partition("=")[0]
        if any(run == option or (len(option) > 2 and option.startswith("--") and run.startswith(option))
               for run in _EXEC_OPTIONS.get(name, ())):
            return _LaunchOptions(runs=True)
        if not option.startswith("--"):
            letters.update(option)
    return _LaunchOptions(letters=frozenset(letters))


def _command_position(words: list[str], index: int, line: _Line = _Line(), head: int = 0,
                      options: _LaunchOptions | None = None) -> bool:
    """Check the program, then its arguments unless they are known data. A runner
    can use options to select another program. An unknown runner gets no exemption."""
    while head < len(words) and (_ASSIGN_RE.match(words[head]) or words[head] in _SHELL_KEYWORDS):
        head += 1
    if head >= index:
        return True
    name = _basename(words[head])
    if name in _PRINTERS and not line.printed and name == words[head].casefold():
        return False
    if line.strict and not _is_sf_token(words[index]):
        return True
    if (line.printed and name in _PRINTERS) or (line.looked_up and (
            name in _LOOKUPS or name in ("command", "find", "fd"))):
        return True
    if re.search(r"[/\\]", words[head]) and CONSOLE_SCRIPTS.get(name) != "torque" and not _is_sf_token(words[head]) \
            and not _SYSTEM_PROGRAM_RE.match(words[head]):
        return True  # ./make, project/cat: a file of that name can be any program
    verb = head + 1
    valued, bare = _BEFORE_VERB.get(name, ((), ()))
    while verb < index and (words[verb] in valued or words[verb] in bare):
        verb += 2 if words[verb] in valued else 1
    subcommand = words[verb].casefold() if verb < index else ""
    options = options or _launch_options(words, head)
    letters = _EXEC_LETTERS.get(name) or _EXEC_LETTERS.get(f"{name} {subcommand}", "")
    if options.runs or not options.letters.isdisjoint(letters):
        return True  # find -exec sf, rg --pre sf, git grep -O sf, fd -Hx sf
    if name in ("find", "fd", "rg", "ag", "ack", "sort") and set("$`") & set(words[index - 1]) and index - 1 > head:
        return True  # find project $X tree .: the word before can turn out to be -exec
    if name in ("command", "builtin"):
        return not _looks_up(words[head + 1:index])
    if line.strict:
        return not (name in _LOOKUPS | _PRINTERS | _READERS
                    or (name in ("npm", "pnpm", "yarn") and subcommand in _PKG_LIST_VERBS))
    if name in ("cp", "mv", "ln") and _is_sf_token(words[index]):
        return True  # cp bin/sf x && ./x org list
    if name in _DATA_HEADS:
        return False  # which sf, rg sfdx, echo sf, find . -name sf: data, not a call
    if name in ("npm", "pnpm") and subcommand in ("run", "run-script"):
        # `run NAME` starts a script of the project. npm's built-in `env` runs what follows it.
        return not (verb + 1 == index and index == len(words) - 1 and not _is_sf_token(words[index])
                    and _basename(words[index]) not in CONSOLE_SCRIPTS)
    if name in _DATA_VERBS:
        return subcommand not in _DATA_VERBS[name]
    if _is_sf_token(words[head]):
        return False  # sf project generate --name patch
    if CONSOLE_SCRIPTS.get(name) == "torque":
        # Each can be followed by a program of its own.
        return options.torque is not None and options.torque < index
    return True


# The message of a commit or a pull request is text, however many lines and command words
# it holds: the plain quoted string, or the here-document an assistant writes it with. Read
# only where the quoting before it is certain (nothing quoted or built at run time), and only
# when nothing in the text itself could end it or run.
_MESSAGE_RE = re.compile(
    r"\A(?P<before>(?:[^'\"`\\$#<>(){}\u2018-\u201f]*[;&|\n])?[ \t]*"
    r"(?:git(?:[ \t]+-C[ \t]+[\w./-]+|[ \t]+--no-pager)*[ \t]+(?:commit|tag|stash|merge)(?P<git>)"
    r"|gh[ \t]+(?:pr|issue|release)[ \t]+(?:create|edit|comment))"
    r"(?:[ \t]+(?:[\w./:=@,+~-]+|\"[^\"$`\\\u201c-\u201f]*\"|'[^'\u2018-\u201b]*'))*?"
    r"[ \t]+(?(git)(?:-[aefiknopqsuvz]*m|--message)|(?:--body|-b|--title|-t|--notes|-n))(?:[ \t]+|=))"
    r"(?:\"[^\"$`\\\u201c-\u201f]*\"|'[^'\u2018-\u201b]*'"
    r"|\"\$\(cat[ \t]+<<[ \t]*'(?P<tag>\w+)'\n(?P<body>(?:(?!(?P=tag)\n)[^\n]*\n)*)(?P=tag)\n[ \t]*\)\")")


def _without_message(command: str) -> str:
    """command with each commit or pull request message replaced by one word."""
    if len(command) > 20_000:
        return command
    for _ in range(8):
        match = _MESSAGE_RE.match(command)
        if match is None or not _only_text(match.group("body") or "") or _names(match.group("before")) & _DEFINERS \
                or _FUNCTION_RE.search(match.group("before")):
            break
        command = match.group("before") + "message" + command[match.end():]
    return command


def _only_text(body: str) -> bool:
    """Whether no shell can run a part of this here-document. Bash 3.2 (macOS) looks for the end of $(...) in its text
    too: a lone parenthesis there puts the rest inside the outer quotes, where a backtick, a dollar sign, a quote or
    a backslash means something. With one of those, each line needs its quotes, backticks and parentheses in pairs."""
    if not set("\"$`\\") & set(body):
        return True
    if set("'\\") & set(body) or "${" in body or "$(" in body or '$"' in body:
        return False
    spans = re.compile(r"`[^`\"]*`|\"[^\"`]*\"")
    for line in body.split("\n"):
        rest = spans.sub("", line)
        if set("`\"") & set(rest) or not all(map(_paired, (rest, *spans.findall(line)))):
            return False
    return True


def _paired(text: str) -> bool:
    depth = 0
    for char in text:
        depth += (char == "(") - (char == ")")
        if depth < 0:
            return False
    return depth == 0


def _sf_topic(rest: list[str]) -> tuple[str, ...]:
    """The leading command words of an sf line (the words before the first flag)."""
    words: list[str] = []
    for tok in rest:
        if tok.startswith("-"):
            break
        words.append(tok)
    return tuple(words)


def _sf_org_flags(topic: tuple[str, ...]) -> set[str]:
    """The flags that name an org for this sf command. `-v` names the Dev Hub only
    for package and org commands; elsewhere it carries a value (code-analyzer's `-v`
    is `--view`). Connected mode uses this same flag set.
    code-analyzer's `-o` is `--target-org` ("Target org username or alias for remote
    analysis engines", `sf code-analyzer run --help`, plugin 5.x), so it counts;
    its output file is `-f`/`--output-file`, a path checked like any other."""
    if topic[:1] in (("package",), ("package1",), ("org",)):
        return set(ORG_FLAGS)
    return ORG_FLAGS - {"-v"}


def _sf_has_org_flag(rest: list[str], topic: tuple[str, ...]) -> bool:
    flags = _sf_org_flags(topic)
    return any(tok.split("=", 1)[0] in flags or (tok[:2] in flags and tok[:2] != "--") for tok in rest)


def _sf_is_help(rest: list[str]) -> bool:
    """oclif shows help, and runs nothing, when -h or --help appears among the
    arguments before a `--` (its help check reads every argument)."""
    for tok in rest:
        if tok == "--":
            return False
        if tok in ("-h", "--help"):
            return True
    return False


def _sf_is_version(rest: list[str]) -> bool:
    """oclif prints its version, and runs nothing, only when the first argument is
    --version or -v. A command's own --version (sf package1 version create --version
    1.0) is that command's operand."""
    return rest[:1] in (["--version"], ["-v"])


def _sf_doctor_command(rest: list[str]) -> str | None:
    """The command `sf doctor` is told to run, as the installed doctor reads it, or
    None. oclif takes the value of a flag as the next word (`-c X`, `--command X`) or
    attached (`-cX`, `-c=X`, `--command=X`), a short flag may share a word with doctor's
    other short flags (`-lc X`), and `--` ends the options. The doctor puts `sf` in front
    of a command that lacks it, so that is the command returned (several -c flags are
    joined, so each is judged). `sf doctor --command X` runs X, so it reaches whatever
    X reaches; both modes read it as X (build-only blocks it as non-local, connected
    judges it as X). The caller reads help first (_sf_is_help): `--help` runs nothing."""
    if _sf_topic(rest)[:1] != ("doctor",):
        return None
    found: list[str] = []
    i = 0
    while i < len(rest):
        tok = rest[i]
        i += 1
        if tok == "--":
            break
        value = None
        if tok.startswith("--command"):
            name, eq, attached = tok.partition("=")
            if name == "--command":
                value = attached if eq else (rest[i] if i < len(rest) else "")
                i += 0 if eq else 1
        elif tok.startswith("-") and not tok.startswith("--"):
            for at, letter in enumerate(tok[1:], 2):
                if letter == "c":
                    value = tok[at:]
                    if value.startswith("="):
                        value = value[1:]
                    elif not value:
                        value = rest[i] if i < len(rest) else ""
                        i += 1
                    break
                if letter in "pd":         # doctor's other value flags take the rest
                    if at == len(tok):
                        i += 1
                    break
        if value is not None:
            words = value.split(None, 1)
            found.append(value if words and _is_sf_token(words[0]) else ("sf " + value if words else ""))
    return "; ".join(found) if found else None


# sf commands that reach the configured default org with no org flag on the line, so
# they are not local in either mode. `agent generate` (agent-spec defaults to the
# configured org); `doctor --command` runs the command it is given (_sf_doctor_command).
def _sf_reaches_org_without_flag(rest: list[str]) -> bool:
    return _sf_topic(rest)[:2] == ("agent", "generate") or _sf_doctor_command(rest) is not None


def _sf_is_local(rest: list[str]) -> bool:
    """True when an sf/sfdx command stays local (no org), by the shared classifier: a
    leading command in SF_LOCAL_COMMANDS or SF_CODE_ANALYZER, but never `cmdt generate
    fromorg`, a `plugins` subcommand other than `inspect`, or a command that reaches an
    org with no org flag (_sf_reaches_org_without_flag). Help and the global version
    flag are read before this (_sf_is_help, _sf_is_version)."""
    topic = _sf_topic(rest)
    if topic[:3] == SF_CMDT_FROMORG:
        return False
    if topic[:1] == ("plugins",) and topic[1:2] not in ((), ("inspect",)):
        # plugins install/link/update/uninstall/reset change what is installed.
        return False
    if _sf_reaches_org_without_flag(rest):
        return False
    return any(topic[:len(key)] == key for key in SF_LOCAL_COMMANDS | SF_CODE_ANALYZER)


@lru_cache(maxsize=1)
def _package_dir() -> Path:
    """The installed torque package directory (this file's folder), resolved."""
    return Path(os.path.realpath(str(Path(__file__).parent)))


@lru_cache(maxsize=1)
def _interpreter_paths() -> tuple[tuple[Path, ...], tuple[Path, ...]]:
    """What this (the hook's) interpreter loads at startup, resolved, as (always
    guarded, guarded against writes). Always guarded: its site-packages
    directories, where a .pth file, sitecustomize.py or a torque/ folder would
    replace the gate, and a virtual environment's pyvenv.cfg. Guarded against
    writes: the interpreter binary and, in a virtual environment, its scripts
    directory, which may still be run."""
    import site
    import sysconfig
    always: list[str] = []
    for key in ("purelib", "platlib"):
        always.append(sysconfig.get_paths().get(key) or "")
    try:
        always.extend(site.getsitepackages())
    except AttributeError:
        pass
    try:
        always.append(site.getusersitepackages())
    except AttributeError:
        pass
    # site.getsitepackages() also lists the installation prefix itself on
    # Windows; only the site directories are guarded outright.
    always = [p for p in always if p and os.path.basename(os.path.normpath(p)).casefold()
              in ("site-packages", "dist-packages")]
    writes = [sys.executable]
    if sys.prefix != sys.base_prefix:
        always.append(os.path.join(sys.prefix, "pyvenv.cfg"))
        writes.append(sysconfig.get_paths().get("scripts") or "")
    resolve = lambda items: tuple(dict.fromkeys(Path(os.path.realpath(p)) for p in items if p))
    return resolve(always), resolve(writes)


def _in_interpreter(target: Path, write: bool) -> bool:
    always, writes = _interpreter_paths()
    return any(_is_within(target, p) for p in always) or (write and any(_is_within(target, p) for p in writes))


def _is_shadow_path(target: Path, workspace: Path) -> bool:
    """True for a file that could stand in for Torque or run at interpreter
    startup, anywhere in the workspace: a torque/ folder or anything in it,
    torque.py, sitecustomize.py, usercustomize.py or a .pth file."""
    t, w = _cf(str(target)), _cf(str(workspace))
    if not t.startswith(w + os.sep):
        return False
    parts = re.split(r"[/\\]", t[len(w) + 1:])
    name = parts[-1]
    return "torque" in parts or name in _STARTUP_NAMES or name.endswith(".pth")


def _token_operand(tok: str) -> str:
    """The part of a raw Bash token that can name a file: the target of an
    attached redirection (<file, 2>file), the value of --flag=value, or the
    value of a NAME=value assignment. A bare flag has none, except curl's
    attached `-d@file`. A leading @ or < on a value (curl's `@file` and
    `-F name=<file` forms) is dropped, since the rest is read as a file."""
    m = _REDIRECT_RE.match(tok)
    if m:
        return m.group("rest")
    if tok.startswith("-"):
        if "=" in tok:
            value = tok.split("=", 1)[1]
        elif "@" in tok and not tok.startswith("--"):
            value = tok.split("@", 1)[1]
        elif not tok.startswith("--") and (flag := re.search(r"[fF]", tok[1:])):
            # A file value attached to -f or -F in a short-option group (git commit
            # -Fmsg, -qFmsg, sed/awk/grep -fscript): the rest of the group.
            value = tok[1 + flag.end():]
            if not value:
                return ""
        else:
            return ""
    elif _ASSIGN_RE.match(tok):
        value = tok.split("=", 1)[1]
    else:
        value = tok
    return value[1:] if value[:1] in ("@", "<") and len(value) > 1 else value


def _split_attached_redirections(toks: list[str]) -> list[str]:
    """Split a redirection glued to the word before it (cat<file, x>>file) into
    the word and the redirection, as the shell does. Quotes are already gone, so
    a quoted < or > is split too, which only adds words to check."""
    out: list[str] = []
    for tok in toks:
        if _REDIRECT_RE.match(tok) or "=" in tok.split("<", 1)[0].split(">", 1)[0]:
            out.append(tok)
            continue
        # Try a run of descriptor digits only once, even when no redirect follows.
        m = re.search(r"(?:(?<!\d)\d+|&)?(?:<<<|<<-?|<>|<&|>&|>>|>\||<|>)", tok)
        if m and m.start() > 0 and m.end() < len(tok):
            out.extend([tok[:m.start()], tok[m.start():]])
        else:
            out.append(tok)
    return out


def _glob_fixed_prefix(pattern: str) -> str:
    """The leading path components of pattern that contain no glob character."""
    parts = re.split(r"[/\\]", pattern)
    fixed = []
    for part in parts:
        if _has_glob_char(part):
            break
        fixed.append(part)
    if not fixed:
        return "."
    joined = "/".join(fixed)
    return joined or "/"


def _glob_paths(operand: str, cwd: Path) -> tuple[list[Path], list[Path]]:
    """Expand a glob operand the way a shell would. Returns (matches, roots):
    matches are the concrete paths it names; roots are directories a recursive
    (**) or too-broad-to-list glob could reach below, to be treated like the
    root of a recursive search."""
    if not _has_glob_char(operand):
        return [], []
    expanded = _PWD_TOKEN_RE.sub(lambda _m: str(cwd), _expand_home(operand))
    try:
        prefix = _resolve(cwd, _glob_fixed_prefix(expanded))
    except (OSError, ValueError):
        return [], []
    if "**" in expanded:
        # zsh (and bash with globstar) recurse on **: treat it as a recursive
        # search rooted at the fixed prefix.
        return [], [prefix]
    pattern = expanded if os.path.isabs(expanded) else os.path.join(str(cwd), expanded)
    if _network_path(pattern):
        return [], []
    if pattern in _glob_cache:
        cached_paths, cached_roots = _glob_cache[pattern]
        return list(cached_paths), list(cached_roots)
    result = _expand_glob(pattern, prefix)
    if _deadline is not None:
        _glob_cache[pattern] = result
    return list(result[0]), list(result[1])


def _expand_glob(pattern: str, prefix: Path) -> tuple[list[Path], list[Path]]:
    """Expand one absolute glob pattern, charging each match to the call's glob
    budget. Over _GLOB_LIMIT matches it is read as a recursive root (prefix)."""
    found: list[str] = []
    try:
        for match in glob.iglob(pattern):
            _spend(1)
            found.append(match)
            if len(found) > _GLOB_LIMIT:
                return [], [prefix]
    except (OSError, ValueError, re.error):
        return [], [prefix]
    out: list[Path] = []
    for match in found:
        _spend()
        out.append(Path(os.path.realpath(match)))
    return out, []


# A word holding more parameter expansions than this is not read: the command reader refuses it with its own
# reason (_read_commands), and _token_paths reads it as reaching the workspace root. Below it, each expansion is
# tried in turn (_dollar_variants), so the work grows with the count, and no variant holds more than one folder
# path per expansion: thousands of them made strings of 170,000 characters whose resolution on macOS ran past
# the gate's budget.
_MAX_TOKEN_PARAMS = 64
# Values an unknown expansion takes besides a folder: unset or empty, and the relative folders. An unset
# variable in ${A}clients/acme expands to nothing, so the word names clients/acme.
_RELATIVE_VALUES = ("", ".", "..")
# A leading run of two or more separators: //host/share or \\host\share is a network path on Windows.
_LEADING_SEPS_RE = re.compile(r"^[/\\]{2,}")
_ROOTED_RE = re.compile(r"^(?:[/\\]|[A-Za-z]:)")


_PWD_REPLACE = re.compile(r"\$\{PWD(/+)([\w.-]+)/([\w.-]+)\}")


def _dollar_variants(operand: str, cwd: Path, workspace: Path | None) -> list[tuple[str, bool]] | None:
    """operand with every parameter expansion the gate cannot know ($R, ${R%x},
    $1) replaced by the values it could stand for, as (text, lexical) pairs: every
    expansion the same value (the current directory, each folder up to the
    workspace root, the root itself, nothing, `.` and `..`), and, for more than
    one expansion, each in turn a folder, `.` or `..` while the others are empty
    ($A/${B}clients with A the root and B unset). So a path or search root built
    from a variable counts as reaching the workspace root, as a cd to one already
    does, and an unset variable in front of a client path does not hide it.

    `lexical` marks a text that is absolute only because an expansion in front of
    it was empty: it is compared as text and never resolved or listed, so the gate
    touches no other drive, network share or drive root for it. A leading run of
    separators becomes one /, never a network path. Without a workspace, operand
    as it is. None when the word holds more than _MAX_TOKEN_PARAMS expansions."""
    if workspace is None:
        return [(operand, False)]
    # A literal substitution on PWD can name a sibling of the current directory.
    expanded = _PWD_REPLACE.sub(lambda m: cwd.as_posix().replace(m[2], m[3], 1 if m[1] == "/" else -1), operand)
    expanded = _PWD_TOKEN_RE.sub(lambda _m: str(cwd), _expand_home(expanded))
    matches = list(_PARAM_RE.finditer(expanded))
    if not matches:
        return [(expanded, False)]
    if len(matches) > _MAX_TOKEN_PARAMS:
        return None
    anchors = [cwd]
    if _is_within(cwd, workspace):
        anchors += [p for p in cwd.parents if _is_within(p, workspace)]
    anchors.append(workspace)
    folders = [a.as_posix() for a in dict.fromkeys(anchors)]
    rooted = bool(_ROOTED_RE.match(expanded))
    out: dict[str, bool] = {}

    def add(text: str, from_folder: bool) -> None:
        text = _LEADING_SEPS_RE.sub("/", text)
        out.setdefault(text, not rooted and not from_folder and bool(_ROOTED_RE.match(text)))

    for value in folders:
        add(_PARAM_RE.sub(lambda _m, v=value: v, expanded), True)
    for value in _RELATIVE_VALUES:
        add(_PARAM_RE.sub(lambda _m, v=value: v, expanded), False)
    if len(matches) > 1:
        for m in matches:
            head = _PARAM_RE.sub("", expanded[:m.start()])
            tail = _PARAM_RE.sub("", expanded[m.end():])
            for value in folders:
                add(head + value + tail, True)
            for value in (".", ".."):
                add(head + value + tail, False)
    return list(out.items())


def _lexical_path(cwd: Path, text: str) -> Path:
    """text as a path, by its spelling only: a Git Bash drive path mapped to its
    drive without asking whether the drive exists, `..` and `.` folded, nothing
    resolved, listed or opened."""
    native = _native_path(text, drives=string.ascii_uppercase)
    return Path(os.path.normpath(os.path.join(str(cwd), native)))


def _token_paths(tok: str, cwd: Path, workspace: Path | None = None) -> tuple[list[Path], list[Path]]:
    """Every path a raw Bash token can name from cwd, as (paths, recursive roots).
    With a workspace, an unknown parameter expansion is read as the values it
    could stand for (_dollar_variants)."""
    operand = _token_operand(tok)
    if not operand or operand.startswith("-"):
        return [], []
    # When trying unknown values, the two splits differ only in the parameter's name.
    if "$" not in operand:
        workspace = None
    key_word = _UNBRACED_PARAM_RE.sub("$0", operand) if workspace and "$HOME" not in operand else operand
    key = (key_word, cwd, workspace)
    if key in _path_cache:
        return _path_cache[key]
    paths: list[Path] = []
    roots: list[Path] = []
    variants = _dollar_variants(operand, cwd, workspace)
    if variants is None:
        # Too many expansions to try in turn: the same-value relative readings, which do not lengthen the
        # word (the full-mode record check reads only paths), and anything below the workspace root.
        expanded = _PWD_TOKEN_RE.sub(lambda _m: str(cwd), _expand_home(operand))
        variants = [(_LEADING_SEPS_RE.sub("/", _PARAM_RE.sub(lambda _m, v=value: v, expanded)), True)
                    for value in _RELATIVE_VALUES]
        roots.append(workspace)
    for variant, lexical in variants:
        if lexical:
            paths.append(_lexical_path(cwd, variant))
            continue
        try:
            paths.append(_resolve(cwd, variant))
        except (OSError, ValueError):
            pass
        matches, found = _glob_paths(variant, cwd)
        paths += matches
        roots += found
    if _deadline is not None:
        _path_cache[key] = paths, roots
    return paths, roots


def _is_recursive_search(tok: str, rest: list[str]) -> bool:
    head = _basename(tok)
    if head in ALWAYS_RECURSIVE_HEADS:
        return True
    if head in GREP_HEADS:
        return (any(t == "--recursive" or _grep_long_recursive(t) or _short_flag_has(t, "rR", _GREP_VALUE_LETTERS + "d")
                    for t in rest) or _grep_directories_recurse(rest))
    if head == "ls":
        return any(t == "--recursive" or _short_flag_has(t, "R", "wTI") for t in rest)
    if head == "eza":
        return any(t in ("--tree", "--recurse", "--recursive") or _short_flag_has(t, "TR", "LsIt") for t in rest)
    if head == "du":
        return not any(t in ("--summarize", "--max-depth=0", "--max-depth=1") or _short_flag_has(t, "s", "dtBIX")
                       or ((t == "--max-depth" or re.fullmatch(r"-[A-Zac-su-z]*d", t)) and after in ("0", "1"))
                       or re.fullmatch(r"-[A-Zac-su-z]*d[01]", t)
                       for t, after in zip(rest, [*rest[1:], ""]))
    if head == "where":
        return _where_folder(rest) is not None
    if head in ("robocopy", "xcopy"):
        return any(t.lstrip("/").casefold() in _ROBOCOPY_TREE for t in rest if t.startswith("/"))
    if head in TAR_HEADS:
        return True
    if head in RECURSIVE_COPY_HEADS:
        return any(t in ("--recursive", "--archive") or _short_flag_has(t, "rRa", _COPY_VALUE_LETTERS[head])
                   for t in rest)
    if head == "diff":
        return any(t == "--recursive" or _short_flag_has(t, "r", "xXSFLCUDWI") for t in rest)
    return False


# /MIR and /PURGE delete in the target what the source does not have, /MOV and /MOVE empty the source.
_ROBOCOPY_TREE = frozenset({"s", "e", "mir", "purge", "mov", "move"})


def _where_folder(rest: list[str]) -> str | None:
    """The folder `where /R FOLDER PATTERN` looks through (Windows)."""
    for word, after in zip(rest, rest[1:]):
        if word.casefold() in ("/r", "//r"):
            return after
        if not word.startswith("/"):
            break
    return None


def _grep_long_recursive(tok: str) -> bool:
    """grep's --recursive and --dereference-recursive, and the abbreviations
    getopt accepts for them (--recur, --deref)."""
    name = tok.split("=", 1)[0]
    return name.startswith("--") and (_is_long_flag(name, "--recursive", 5)
                                       or _is_long_flag(name, "--dereference-recursive", 5))


# grep's short options that take a value, other than -d.
_GREP_VALUE_LETTERS = "ABCmDef"


def _grep_directories_recurse(rest: list[str]) -> bool:
    """grep -d recurse, -drecurse, --directories=recurse (and abbreviations of the
    option and of `recurse`), which search a tree like -r."""
    for j, tok in enumerate(rest):
        if tok == "--":
            break
        value = None
        if tok.startswith("--"):
            name, eq, val = tok.partition("=")
            if _is_long_flag(name, "--directories", 4):
                value = val if eq else (rest[j + 1] if j + 1 < len(rest) else "")
        elif tok.startswith("-") and len(tok) > 1:
            for index, letter in enumerate(tok[1:], start=1):
                if letter in _GREP_VALUE_LETTERS:
                    break
                if letter == "d":
                    value = tok[index + 1:] or (rest[j + 1] if j + 1 < len(rest) else "")
                    break
        if value is not None and len(value) >= 3 and "recurse".startswith(value):
            return True
    return False


# find's options that come before its paths: the traversal options -H, -L and -P
# (GNU and BSD), BSD's -E, -X, -s and -x, GNU's -D DEBUGOPTS and -OLEVEL. BSD's -f PATH
# names a path itself.
_FIND_LEADING_SWITCHES = frozenset({"-H", "-L", "-P", "-E", "-X", "-s", "-x"})


def _find_roots(rest: list[str]) -> list[str]:
    """find's path operands. Its leading options (_FIND_LEADING_SWITCHES, -D VALUE,
    -O LEVEL, BSD's -f PATH, and the `--` that ends them) are read first; then, by the POSIX grammar, the paths are
    the words before the expression, which starts at the first operand that begins
    with `-`, or is `(` or `!`. With no path, find searches the current directory, so
    the caller's default (.) applies (an empty list here)."""
    roots: list[str] = []
    j = 0
    while j < len(rest):
        tok = rest[j]
        if tok in _FIND_LEADING_SWITCHES or re.fullmatch(r"-O\d*", tok):
            j += 1
        elif tok in ("-D", "-f") and j + 1 < len(rest):
            if tok == "-f":
                roots.append(rest[j + 1])
            j += 2
        else:
            if tok == "--":
                j += 1               # the option terminator: the paths follow it
            break
    for tok in rest[j:]:
        if tok.startswith("-") or tok in ("(", "!"):
            break
        roots.append(tok)
    return roots


def _recursive_search_targets(head: str, rest: list[str]) -> list[str]:
    """The path arguments a recursive search tool will actually read, as best we
    can tell from its usual grammar. grep/rg/ag/ack/fd take PATTERN [PATH...], so
    their first non-flag argument is the search pattern, not a path; tree and ls
    take PATH[...] directly (their value options, -L/-I/-w and the like, do not name
    a path); find takes PATH[...] before its expression (_find_roots). With no path,
    the caller defaults to the current directory, so these never read as rooted at a
    stray option value."""
    if head == "find":
        return _find_roots(rest)
    if head == "where":
        return [_where_folder(rest) or "."]
    if head in ("robocopy", "xcopy"):
        return [t for t in rest if not t.startswith("/")]
    value_flags = _SEARCH_VALUE_FLAGS.get(head, set())
    pattern_flags = _SEARCH_PATTERN_FLAGS.get(head, set())
    root_flags = _SEARCH_ROOT_FLAGS.get(head, set())
    no_pattern_flags = _SEARCH_NO_PATTERN_FLAGS.get(head, set())
    pattern_value_flags = _SEARCH_PATTERN_VALUE_FLAGS.get(head, set())
    # Short options that take a value: the rest of a group (-A2, -eERROR) or the next word.
    value_letters = {f[1] for f in value_flags | pattern_flags if len(f) == 2 and f[0] == "-"}
    pattern_letters = {f[1] for f in pattern_flags if len(f) == 2 and f[0] == "-"}
    getopt_long = head in GREP_HEADS
    non_flags: list[str] = []
    roots: list[str] = []
    explicit_pattern = False
    no_pattern = False
    j = 0
    while j < len(rest):
        tok = rest[j]
        name, eq, _ = tok.partition("=")
        if tok == "--":
            non_flags.extend(rest[j + 1:])
            break
        if name in root_flags:
            if eq:
                roots.append(tok.split("=", 1)[1])
            elif j + 1 < len(rest):
                roots.append(rest[j + 1])
                j += 1
        elif name in pattern_flags or (getopt_long and name.startswith("--")
                                       and (_is_long_flag(name, "--regexp", 5) or name == "--file")):
            # -e PATTERN, --regexp=PATTERN, and grep's abbreviations (--reg).
            explicit_pattern = True
            j += 0 if eq else 1
        elif name in no_pattern_flags:
            # rg --files, ack -f: list files; every word is a path.
            no_pattern = True
        elif name in value_flags:
            if name in pattern_value_flags:
                explicit_pattern = True
            j += 0 if eq else 1
        elif tok.startswith("-") and not tok.startswith("--") and len(tok) > 2:
            # A short-option group: -rn, -rneERROR, -uuu, -A2. The first letter that
            # takes a value takes the rest of the group, or else the next word.
            for index, letter in enumerate(tok[1:], start=1):
                if letter in value_letters:
                    if letter in pattern_letters:
                        explicit_pattern = True
                    if index == len(tok) - 1:
                        j += 1
                    break
        elif not tok.startswith("-"):
            non_flags.append(tok)
        j += 1
    if head in PATTERN_FIRST_HEADS and non_flags and not explicit_pattern and not no_pattern:
        non_flags = non_flags[1:]
    return roots + non_flags


# Options that take a value, per search tool, so the value is not read as the
# pattern or a path. Pattern options (-e, -f) mean every other word is a path.
_GREP_VALUE_FLAGS = {"-A", "-B", "-C", "-m", "-d", "-D", "--after-context", "--before-context", "--context",
                     "--max-count", "--directories", "--devices", "--include", "--exclude", "--exclude-dir",
                     "--exclude-from", "--label", "--binary-files", "--color", "--colour", "--group-separator"}
_SEARCH_VALUE_FLAGS = {
    "grep": _GREP_VALUE_FLAGS, "egrep": _GREP_VALUE_FLAGS, "fgrep": _GREP_VALUE_FLAGS,
    "rg": {"-A", "-B", "-C", "-m", "-g", "-t", "-T", "-E", "-M", "-d", "-j", "-r", "--after-context",
           "--before-context", "--context", "--max-count", "--glob", "--iglob", "--type", "--type-not",
           "--type-add", "--type-clear", "--encoding", "--max-columns", "--max-depth", "--maxdepth",
           "--max-filesize", "--threads", "--replace", "--pre", "--pre-glob", "--sort", "--sortr",
           "--colors", "--color", "--context-separator", "--field-match-separator",
           "--field-context-separator", "--path-separator", "--ignore-file", "--dfa-size-limit",
           "--regex-size-limit", "--engine", "--hostname-bin", "--hyperlink-format", "--generate"},
    "ag": {"-A", "-B", "-C", "-m", "-G", "-g", "-p", "--after", "--before", "--context", "--max-count",
           "--file-search-regex", "--ignore", "--ignore-dir", "--depth", "--pager", "--path-to-ignore",
           "--workers", "--color-line-number", "--color-match", "--color-path"},
    "ack": {"-A", "-B", "-C", "-m", "-g", "--after-context", "--before-context", "--context", "--max-count",
            "--type", "--type-set", "--type-add", "--type-del", "--ignore-dir", "--noignore-dir",
            "--ignore-file", "--output", "--pager", "--color-filename", "--color-match", "--color-lineno"},
    "fd": {"-e", "-t", "-E", "-d", "-S", "-j", "-x", "-X", "-c", "-o", "--extension", "--type", "--exclude",
           "--max-depth", "--min-depth", "--exact-depth", "--size", "--threads", "--exec", "--exec-batch",
           "--color", "--owner", "--changed-within", "--changed-before", "--ignore-file", "--max-results",
           "--path-separator", "--batch-size", "--format"},
    # tree and ls take PATH[...] directly; these options take a value, so it is not
    # read as a path (tree -L 2, tree -I node_modules, ls -I '*.tmp' -w 80).
    "tree": {"-L", "-P", "-I", "-o", "-H", "-T", "--charset", "--filelimit", "--sort", "--timefmt",
             "--fromfile", "--matchdirs"},
    "ls": {"-w", "-T", "-I", "--block-size", "--format", "--time-style", "--tab-size", "--sort",
           "--quoting-style", "--indicator-style"},
    "eza": {"-L", "-s", "-I", "-t", "-w", "--level", "--depth", "--sort", "--ignore-glob", "--time", "--width"},
    "du": {"-d", "-t", "-B", "-I", "-X", "--max-depth", "--threshold", "--block-size", "--exclude", "--exclude-from"},
}
_SEARCH_PATTERN_FLAGS = {
    "grep": {"-e", "-f", "--regexp", "--file"}, "egrep": {"-e", "-f", "--regexp", "--file"},
    "fgrep": {"-e", "-f", "--regexp", "--file"}, "rg": {"-e", "-f", "--regexp", "--file"},
    "ack": {"--match"},
}
# Options naming a directory to search, as a root.
_SEARCH_ROOT_FLAGS = {"fd": {"--search-path", "--base-directory"}}
# Modes that take no pattern, so every word is a path.
_SEARCH_NO_PATTERN_FLAGS = {"rg": {"--files", "--type-list"}, "ack": {"-f"}}
# Value options whose value is the pattern (file-name regex modes).
_SEARCH_PATTERN_VALUE_FLAGS = {"ag": {"-g"}, "ack": {"-g"}}
# tar's short options that take a value, and its --directory option.
_TAR_VALUE_LETTERS = "bCfFgHKLNTVX"
_TAR_MODE_RE = re.compile(r"^[A-Za-z]*[ctxruAd][A-Za-z]*$")


def _tar_rewrite(value: str) -> bool:
    """BSD tar's -s takes a delimited expression. GNU tar's -s takes no value."""
    return bool(value and not value[0].isalnum() and value.count(value[0]) >= 3)


def _tar_arguments(args: list[str]) -> list[str]:
    if args and not args[0].startswith("-") and _TAR_MODE_RE.match(args[0]):
        # Old-style keys (tar cCf .. - .): each key letter that takes a value takes
        # the next word, in order, not the rest of the bundle.
        expanded: list[str] = []
        words = iter(args[1:])
        for letter in args[0]:
            expanded.append("-" + letter)
            if letter in _TAR_VALUE_LETTERS:
                word = next(words, None)
                if word is not None:
                    expanded.append(word)
        return expanded + list(words)
    return args


def _tar_operands(args: list[str], cwd: Path, dirs: list[Path] | None = None) -> list[tuple[str, Path]] | None:
    """tar's operands, each with the directory it is read from. -C DIR, -CDIR and
    --directory=DIR apply, in order, to the operands after them; each one is
    relative to the one before. None when a directory is only known at run time."""
    args = _tar_arguments(args)
    base = cwd
    out: list[tuple[str, Path]] = []
    j = 0
    while j < len(args):
        tok = args[j]
        if tok == "--":
            out.extend((t, base) for t in args[j + 1:])
            break
        value, is_dir = None, False
        if tok.startswith("--"):
            name, eq, val = tok.partition("=")
            if _is_long_flag(name, "--directory", 5):
                is_dir = True
                if eq:
                    value = val
                elif j + 1 < len(args):
                    value = args[j + 1]
                    j += 1
        elif tok.startswith("-") and len(tok) > 1:
            for index, letter in enumerate(tok[1:], start=1):
                if letter == "s" and _tar_rewrite(tok[index + 1:] or (args[j + 1] if j + 1 < len(args) else "")):
                    j += int(index + 1 == len(tok))
                    break
                if letter in _TAR_VALUE_LETTERS:
                    value = tok[index + 1:]
                    if not value and j + 1 < len(args):
                        value = args[j + 1]
                        j += 1
                    is_dir = letter == "C"
                    break
        else:
            out.append((tok, base))
        if value is not None:
            if is_dir:
                if not value or "$" in value or "`" in value:
                    return None
                try:
                    base = _resolve(base, value)
                except (OSError, ValueError):
                    return None
                if dirs is not None:
                    dirs.append(base)
            else:
                out.append((value, base))
        j += 1
    return out or [(".", base)]


def _recursive_search_reaches(head: str, rest: list[str], clients: Path, cwd: Path, workspace: Path) -> bool:
    """A recursive search tool's target defaults to cwd when it names no path
    argument at all (e.g. `rg foo`, bare `tree`, `find -name x`)."""
    roots = _recursive_search_targets(head, rest) or ["."]
    return any(_root_reaches(raw, clients, cwd, workspace) for raw in roots)


def _root_reaches(raw: str, clients: Path, cwd: Path, workspace: Path) -> bool:
    """True when a recursive operation rooted at raw (a raw token, glob allowed)
    could reach clients/. A root built from a variable counts as reaching the
    workspace root, so `workspace` must be the real root."""
    if raw.startswith("~-"):
        return True
    paths, roots = _token_paths(raw, cwd, workspace)
    return any(_reaches(p, clients) for p in paths + roots)


LN_REASON = ("a link to client context, the workspace root or a folder above it would let a later command "
             "reach clients/. Link to a path inside project/")


_LINK_ITEM_TYPES = {"symboliclink", "junction", "hardlink"}


def _link_target_reaches(target: str, link: str, clients: Path, cwd: Path, workspace: Path) -> bool:
    """A link target, read both from the current directory and from the folder
    the link is made in (Windows reads a relative symbolic target from there),
    reaching clients/ or above it."""
    if not target or _PARAM_RE.search(target) or "`" in target:
        return True
    try:
        link_dir = _resolve(cwd, os.path.dirname(link) or ".") if link else cwd
    except (OSError, ValueError):
        return True
    return any(_root_reaches(target, clients, base, workspace) for base in dict.fromkeys([cwd, link_dir]))


def _mklink_reaches(rest: list[str], clients: Path, cwd: Path, workspace: Path) -> bool:
    """cmd's `mklink [/D|/H|/J] LINK TARGET`."""
    operands = [t for t in rest if not re.match(r"^/{1,2}[A-Za-z]$", t)]
    if len(operands) < 2:
        return False
    return _link_target_reaches(operands[1], operands[0], clients, cwd, workspace)


def _new_item_reaches(rest: list[str], clients: Path, cwd: Path, workspace: Path) -> bool:
    """PowerShell's `New-Item -ItemType SymbolicLink|Junction|HardLink -Path P
    -Target T` (or -Value, -Name, -Type)."""
    values: dict[str, str] = {}
    for tok, following in zip(rest, [*rest[1:], ""]):
        if tok.startswith("-"):
            name, _, attached = tok[1:].partition(":")
            name = name.casefold()
            for full in ("itemtype", "type", "path", "name", "target", "value"):
                if full.startswith(name) and len(name) >= 2:
                    values.setdefault("itemtype" if full == "type" else full, attached or following)
                    break
    if values.get("itemtype", "").casefold() not in _LINK_ITEM_TYPES:
        return False
    target = values.get("target", values.get("value", ""))
    return _link_target_reaches(target, values.get("path", values.get("name", "")), clients, cwd, workspace)


def _ln_reaches(rest: list[str], clients: Path, cwd: Path, workspace: Path) -> bool:
    """True when `ln` (symbolic or hard) would make a link whose target is
    clients/, inside it, the workspace root or any folder above it. A relative
    symbolic target is read from the folder the link is made in; a hard link's,
    or one made with -r/--relative, from the current directory."""
    symbolic = relative = False
    target_dir: str | None = None
    operands: list[str] = []
    ended = False
    j = 0
    while j < len(rest):
        tok = rest[j]
        if ended or not tok.startswith("-") or tok == "-":
            operands.append(tok)
        elif tok == "--":
            ended = True
        elif tok.startswith("--"):
            name, eq, value = tok.partition("=")
            if _is_long_flag(name, "--symbolic", 4):
                symbolic = True
            elif _is_long_flag(name, "--relative", 3):
                relative = True
            elif _is_long_flag(name, "--target-directory", 3):
                target_dir = value if eq else (rest[j + 1] if j + 1 < len(rest) else "")
                j += 0 if eq else 1
            elif _is_long_flag(name, "--suffix", 4) and not eq:
                j += 1
        else:
            group = tok[1:]
            for index, letter in enumerate(group):
                if letter == "s":
                    symbolic = True
                elif letter == "r":
                    relative = True
                elif letter in "tS":
                    value = group[index + 1:]
                    if not value:
                        value = rest[j + 1] if j + 1 < len(rest) else ""
                        j += 1
                    if letter == "t":
                        target_dir = value
                    break
        j += 1
    if target_dir is not None:
        targets, link_dir = operands, target_dir
    elif len(operands) >= 2:
        targets, last = operands[:-1], operands[-1]
        try:
            folder = _resolve(cwd, last)
            link_dir = last if not _network_path(folder) and os.path.isdir(folder) else (os.path.dirname(last) or ".")
        except (OSError, ValueError):
            return True
    else:
        targets, link_dir = operands, "."
    if not targets:
        return False
    if symbolic and not relative:
        if _PARAM_RE.search(link_dir) or "`" in link_dir:
            return True
        try:
            base = _resolve(cwd, link_dir or ".")
        except (OSError, ValueError):
            return True
    else:
        base = cwd
    return any(_root_reaches(raw, clients, base, workspace) for raw in targets)


def _flag_values(args: list[str], flags: set[str]) -> list[str] | None:
    """The values given to any of flags (as --flag VALUE or --flag=VALUE), or
    None when none of them appears."""
    found: list[str] = []
    seen = False
    for j, tok in enumerate(args):
        name, eq, value = tok.partition("=")
        if name in flags:
            seen = True
            if eq:
                found.append(value)
            elif j + 1 < len(args):
                found.append(args[j + 1])
    return found if seen else None


def _sf_tree_reader_reaches(rest: list[str], clients: Path, cwd: Path, workspace: Path) -> bool:
    """A local sf command that reads a directory tree (code-analyzer, project
    convert) must not be rooted at or above clients/. Its root defaults to the
    current directory."""
    head2 = tuple(t for t in rest[:2] if not t.startswith("-"))
    flags = SF_TREE_READERS.get(head2[:2])
    if flags is None:
        return False
    roots = _flag_values(rest, flags) or ["."]
    if _flag_values(rest, SF_PACKAGE_DIR_FLAGS.get(head2[:2], set())) is not None:
        roots.append(".")
    return any(_root_reaches(raw, clients, cwd, workspace) for raw in roots)


def _options(args: Sequence[str], valued: str, long_valued: tuple[str, ...] = (),
             attached: str = "") -> Iterator[tuple[str, str]]:
    """Yield (flag, value) pairs. A plain operand has an empty flag, including after --.
    Short flags can be grouped. A valued flag takes the rest of its word or the next word.
    An attached flag takes only the rest of its own word. Long flags accept --name=value."""
    words = iter(args)
    for tok in words:
        if tok == "--":
            for operand in words:
                yield "", operand
            return
        if tok.startswith("--"):
            name, eq, value = tok.partition("=")
            if not eq and any(_is_long_flag(name, flag, 4) for flag in long_valued):
                value = next(words, "")
            yield name, value
        elif tok.startswith("-") and len(tok) > 1:
            for index, letter in enumerate(tok[1:], start=2):
                if letter in valued or letter in attached:
                    value = tok[index:]
                    if not value and letter in valued:
                        value = next(words, "")
                    yield "-" + letter, value
                    break
                yield "-" + letter, ""
        else:
            yield "", tok


def _is_long_flag(tok: str, flag: str, shortest: int) -> bool:
    """True when tok is flag or an abbreviation git would accept for it (any
    prefix at least `shortest` characters long; git rejects an ambiguous one)."""
    name = tok.split("=", 1)[0]
    return len(name) >= shortest and flag.startswith(name)


def _reads_untracked(tok: str) -> bool:
    return _is_long_flag(tok, "--untracked", 3) or _is_long_flag(tok, "--no-index", 6)


def _git_reaches(rest: list[str], clients: Path, cwd: Path, workspace: Path) -> bool:
    """`git grep --untracked`, `git grep --no-index` and `git diff --no-index`
    read files Git does not track, and clients/ is git-ignored, so none of them
    may be rooted at or above clients/. Git accepts any unambiguous prefix of a
    long option (--untr, --no-ind), so prefixes count too. Plain `git grep` and
    `git diff` read tracked content only."""
    try:
        base, _, sub, args = _git_parse(rest, cwd)
    except (OSError, ValueError):
        return True
    if sub not in ("grep", "diff"):
        return False
    if sub == "diff":
        if not any(_is_long_flag(t, "--no-index", 6) for t in args):
            return False
        paths = args[args.index("--") + 1:] if "--" in args else [t for t in args if not t.startswith("-")]
        return any(_root_reaches(raw, clients, base, workspace) for raw in paths)
    if not any(_reads_untracked(t) for t in args):
        return False
    # Without -e/-f the pattern is the first plain word, before or (git grep -- PATTERN)
    # just after `--`; every other plain word is a path.
    read = list(_options(args, "efABCm", _GIT_GREP_LONG_VALUED, attached="O"))
    paths = [value for name, value in read if not name]
    if not any(name in ("-e", "-f") or _is_long_flag(name, "--regexp", 5) or name == "--file" for name, _ in read if name):
        paths = paths[1:]
        # With a separate pager word, what looks like the only path can be the pattern.
        if len(paths) == 1 and any(not value and (name == "-O" or _is_long_flag(name, "--open-files-in-pager", 4))
                                   for name, value in read):
            paths.append(".")
    return any(_root_reaches(raw, clients, base, workspace) for raw in (paths or ["."]))


_GIT_GREP_LONG_VALUED = ("--regexp", "--file", "--after-context", "--before-context", "--context", "--max-count",
                         "--max-depth", "--threads")
_STASH_ACTIONS = {"push", "save", "show", "list", "apply", "pop", "drop", "branch", "clear", "create", "store"}
# A stash's untracked files are its third parent: stash^3, stash@{0}^3, refs/stash^3.
_STASH_UNTRACKED_REF_RE = re.compile(r"(?<![A-Za-z0-9_.-])(?:refs/)?stash(?:@\{[^}]*\}|~\d*)*\^3")
GIT_STAGE_REASON = ("git add, git stage, git update-index --add or git hash-object -w at or above client "
                    "context, the .claude hook configuration or the hook's environment would copy them into "
                    "git. Name paths such as project/")
GIT_WIPE_REASON = ("git clean, or git stash of untracked files, run at or above client context, the .claude "
                   "hook configuration or the hook's environment can delete them or copy them into git. "
                   "Use git clean -n to preview, or name paths such as project/")


def _git_parse(rest: list[str], cwd: Path) -> tuple[Path, list[Path], str | None, list[str]]:
    """Split the words after `git` into (directory after any -C, work trees named
    by --work-tree or --git-dir, subcommand, its arguments). Raises when a -C
    or work-tree path cannot be resolved."""
    base = cwd
    trees: list[Path] = []
    j = 0
    while j < len(rest):
        tok = rest[j]
        if tok == "-C" and j + 1 < len(rest):
            base = _resolve(base, rest[j + 1])
            j += 2
            continue
        name, eq, value = tok.partition("=")
        if name in ("--work-tree", "--git-dir"):
            if not eq:
                value = rest[j + 1] if j + 1 < len(rest) else ""
                j += 1
            if value:
                path = _resolve(base, value)
                trees.append(path if name == "--work-tree" else path.parent)
            j += 1
            continue
        if tok in ("-c", "--namespace") and j + 1 < len(rest):
            j += 2
            continue
        if tok.startswith("-"):
            j += 1
            continue
        break
    sub = rest[j] if j < len(rest) else None
    return base, trees, sub, rest[j + 1:]


_CLIENT_SPEC = ":(icase)clients"
GIT_TRACKED_REASON = ("client files are in git's index in this workspace, so git commands other than git "
                      "status and git rm --cached of clients/ are blocked. Client files must stay untracked: "
                      "run git rm -r --cached clients")
# When git itself could not answer (missing, timed out, or an error), the fix is not
# to untrack but to make git work; naming that keeps the agent from running the wrong
# remedy (claude-A2a#14).
GIT_UNKNOWN_REASON = ("git could not confirm whether client files are tracked in this workspace (git is "
                      "missing, timed out, or errored), so git commands are blocked to fail closed. Check that "
                      "git is on PATH and the repository is readable, outside the AI session")


def _git_add_roots(args: list[str]) -> list[str] | None:
    """The pathspecs `git add`/`git stage` covers. A pathspec file, or no pathspec
    with -A, --all or -u (the whole tree), give None: the repository top."""
    options = args[:args.index("--")] if "--" in args else args
    if any(_is_long_flag(t, "--pathspec-from-file", 12) for t in options):
        return None
    specs = _git_pathspecs(args, {"--chmod"})
    whole = any((_is_long_flag(t, "--all", 3) or _is_long_flag(t, "--no-ignore-removal", 6)
                 or _is_long_flag(t, "--update", 3)) if t.startswith("--") else _short_flag_has(t, "Au", "")
                for t in options)
    if not specs and whole:
        return None
    return specs


def _clients_in_index(workspace: Path) -> bool:
    """True when git's index for the workspace holds a file under clients/, or when
    git cannot say. Outside a repository there is none."""
    count = clients_index_count(workspace)
    return count is None or count > 0


def _git_stage_reason(rest: list[str], clients: Path, claude_dir: Path, cwd: Path, workspace: Path) -> str:
    """Client files enter git through `git add`/`git stage`, `git update-index
    --add` and `git hash-object -w`. Each is blocked when its paths reach
    clients/, .claude/ or the hook's environment. And while client files are in
    the index (or git cannot say), every git command is blocked except git status
    without -v/--verbose and git rm --cached of paths under clients/."""
    try:
        base, trees, sub, args = _git_parse(rest, cwd)
    except (OSError, ValueError):
        return GIT_STAGE_REASON
    protected = _git_protected(clients, claude_dir)
    if sub in ("add", "stage"):
        specs = _git_add_roots(args)
        if specs is None:
            reaches = bool(trees) or _toplevel_reaches(base, protected)
        else:
            reaches = bool(specs) and (bool(trees) or _pathspecs_reach(specs, base, protected))
        if reaches:
            return GIT_STAGE_REASON
    elif sub in ("update-index", "hash-object"):
        writes = (any(_is_long_flag(t, "--add", 4) or _is_long_flag(t, "--force-remove", 4)
                      or _is_long_flag(t, "--index-info", 4) for t in args)
                  if sub == "update-index" else "-w" in args)
        if writes:
            if any(t in ("--stdin", "--index-info", "--stdin-paths", "-z") or t.startswith("--index-info")
                   for t in args):
                return GIT_STAGE_REASON
            paths = [t.rsplit(",", 1)[-1] for t in _git_pathspecs(args, {"--cacheinfo", "-t", "--path",
                                                                          "--chmod"}) if t]
            cacheinfo = [args[i + 3] for i, t in enumerate(args) if t == "--cacheinfo" and i + 3 < len(args)
                         and "," not in args[i + 1]]
            cacheinfo += [args[i + 1].rsplit(",", 1)[-1] for i, t in enumerate(args)
                          if t == "--cacheinfo" and i + 1 < len(args) and "," in args[i + 1]]
            if (paths or cacheinfo) and (bool(trees) or _pathspecs_reach(paths + cacheinfo, base, protected)):
                return GIT_STAGE_REASON
    if sub is not None:
        count = clients_index_count(workspace)
        if count is None or count > 0:
            verbose = any(_is_long_flag(t, "--verbose", 3) if t.startswith("--") else _short_flag_has(t, "v", "")
                          for t in args)
            if sub != "status" or verbose:
                # None means git could not answer: a different fix than untracking.
                return GIT_UNKNOWN_REASON if count is None else GIT_TRACKED_REASON
    return ""


# Options for every git query Torque runs itself (the gate and doctor): no pager,
# no fsmonitor or untracked-cache helper, English messages, no GIT_* overrides.
GIT_QUERY_OPTIONS = ("--no-pager", "-c", "core.fsmonitor=false", "-c", "core.untrackedCache=false",
                     "-c", "core.pager=cat")


def _git_run(base: Path, args: list[str]) -> tuple[int, str, str] | None:
    """Run a read-only git query in base: (exit code, stdout, stderr), or None when
    git could not run or timed out."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env["LC_ALL"] = "C"
    _spend()
    left = _remaining()
    try:
        done = subprocess.run(["git", *GIT_QUERY_OPTIONS, "-C", str(base), *args],
                              capture_output=True, text=True, timeout=15 if left is None else min(15, left),
                              env=env, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    return done.returncode, done.stdout, done.stderr


def _git_output(base: Path, args: list[str]) -> str | None:
    """stdout of a read-only git query in base; None when git fails or is missing."""
    done = _git_run(base, args)
    return done[1] if done is not None and done[0] == 0 else None


def clients_index_count(workspace: Path) -> int | None:
    """How many files under workspace/clients/ are in git's index: 0 when the
    workspace is not in a repository, None when git errors, times out or is missing.
    initiatives/ is internal (not client-confidential) and is deliberately not
    counted here: counting it would lock the agent out of ordinary git commands
    (git log, git diff, git rm --cached) whenever an initiative file is tracked.
    Memoized per call (_index_cache), so repeated guarded-folder passes that ask
    about the same workspace spawn the git query once, not once per folder."""
    key = _cf(str(workspace)) if _deadline is not None else None
    if key is not None and key in _index_cache:
        return _index_cache[key]
    count = _clients_index_count(workspace)
    if key is not None:
        _index_cache[key] = count
    return count


def _clients_index_count(workspace: Path) -> int | None:
    if not workspace.is_dir():
        return 0
    probe = _git_run(workspace, ["rev-parse", "--is-inside-work-tree"])
    if probe is None:
        return None
    if probe[0] != 0:
        return 0 if "not a git repository" in probe[2].casefold() else None
    listed = _git_run(workspace, ["ls-files", "--", _CLIENT_SPEC])
    if listed is None or listed[0] != 0:
        return None
    return len(listed[1].splitlines())


def _git_toplevel(base: Path) -> Path | None:
    out = _git_output(base, ["rev-parse", "--show-toplevel"])
    if not out or not out.strip():
        return None
    return Path(os.path.realpath(out.strip()))


def _git_protected(clients: Path, claude_dir: Path) -> list[Path]:
    """What git clean or an untracked stash must not reach: clients/, .claude/,
    the installed Torque package and the hook interpreter's environment."""
    always, writes = _interpreter_paths()
    return [clients, claude_dir, _package_dir(), *always, *writes]


def _git_pathspecs(args: list[str], value_flags: set[str]) -> list[str]:
    """The pathspecs among a git subcommand's arguments: every word after `--`,
    and before it every word that is not a flag or a flag's value."""
    out: list[str] = []
    j = 0
    while j < len(args):
        tok = args[j]
        if tok == "--":
            return out + args[j + 1:]
        if tok in value_flags:
            j += 2
            continue
        if not tok.startswith("-"):
            out.append(tok)
        j += 1
    return out


def _pathspecs_reach(raws: list[str], base: Path, protected: list[Path]) -> bool:
    """True when a pathspec, read from base, reaches a protected path. Git matches
    a wildcard across directories, so a pathspec with one is rooted at its fixed
    prefix. A magic pathspec (`:/` is the repository's top) is not interpreted."""
    for raw in raws:
        if raw.startswith(":") or _PARAM_RE.search(raw) or "`" in raw:
            return True
        root = _resolve(base, _glob_fixed_prefix(raw) if _has_glob_char(raw) else raw)
        if any(_reaches(root, p) for p in protected):
            return True
    return False


def _toplevel_reaches(base: Path, protected: list[Path]) -> bool:
    """True when the repository base belongs to reaches a protected path, or when
    git cannot say which repository that is."""
    top = _git_toplevel(base)
    return top is None or any(_reaches(top, p) for p in protected)


def _short_flag_has(tok: str, letters: str, value_letters: str = "") -> bool:
    """True when a short-option group (-fdx) holds one of letters, before any
    letter that takes the rest of the group as its value."""
    if not tok.startswith("-") or tok.startswith("--") or len(tok) < 2:
        return False
    group = tok[1:]
    for index, ch in enumerate(group):
        if ch in value_letters:
            group = group[:index]
            break
    return any(ch in group for ch in letters)


def _stash_reads_untracked(args: list[str], action: str) -> bool:
    for tok in args:
        if tok == "--":
            break
        if tok.startswith("--"):
            if _is_long_flag(tok, "--include-untracked", 3) or _is_long_flag(tok, "--only-untracked", 3):
                return True
            if action != "show" and _is_long_flag(tok, "--all", 3):
                return True
        elif _short_flag_has(tok, "u" if action == "show" else "ua", "m"):
            return True
    return False


def _git_wipe_reaches(rest: list[str], words: list[str], clients: Path, claude_dir: Path, cwd: Path) -> bool:
    """`git clean` (other than a dry run) and `git stash` of untracked files (-u,
    --include-untracked, -a, --all) delete or copy files git does not track,
    clients/, .claude/ and a virtual environment among them. Either is blocked
    when run at or above those, or the hook's environment. `git stash show -u`
    and a stash's untracked parent (stash^3) read such a copy back. git clean
    works from the current directory down; a stash covers its whole repository
    unless pathspecs narrow it."""
    try:
        base, trees, sub, args = _git_parse(rest, cwd)
        for word in words:
            name, eq, value = word.partition("=")
            if eq and value and name in ("GIT_WORK_TREE", "GIT_DIR"):
                path = _resolve(cwd, value)
                trees.append(path if name == "GIT_WORK_TREE" else path.parent)
    except (OSError, ValueError):
        return any(t in ("clean", "stash") for t in rest) or any(_STASH_UNTRACKED_REF_RE.search(t) for t in rest)
    protected = _git_protected(clients, claude_dir)
    tree_reaches = any(_reaches(t, p) for t in trees for p in protected)
    if any(_STASH_UNTRACKED_REF_RE.search(t) for t in args):
        return tree_reaches or _toplevel_reaches(base, protected)
    if sub == "clean":
        dry = False                     # the last of -n, --dry-run and --no-dry-run counts
        for name, _value in _options(args, "e", ("--exclude",)):
            if name == "-n" or _is_long_flag(name, "--dry-run", 3):
                dry = True
            elif _is_long_flag(name, "--no-dry-run", 5):
                dry = False
        if dry:
            return False
        roots = _git_pathspecs(args, {"-e", "--exclude"}) or ["."]
        return tree_reaches or _pathspecs_reach(roots, base, protected)
    if sub != "stash":
        return False
    action = args[0] if args and args[0] in _STASH_ACTIONS else "push"
    action_args = args[1:] if args and args[0] in _STASH_ACTIONS else args
    if action not in ("push", "save", "show") or not _stash_reads_untracked(action_args, action):
        return False
    if tree_reaches:
        return True
    specs: list[str] = []
    if action == "push" and not any(_is_long_flag(t, "--pathspec-from-file", 12) for t in action_args):
        specs = _git_pathspecs(action_args, {"-m", "--message"})
    if specs:
        return _pathspecs_reach(specs, base, protected)
    return _toplevel_reaches(base, protected)


GIT_LISTING_REASON = ("git status --ignored and git ls-files --others/--ignored list the names of files under "
                      "client context." + NARROW_PATH_HINT)


def _git_listing_reaches(rest: list[str], clients: Path, cwd: Path) -> bool:
    """`git status --ignored` and `git ls-files -o/-i/--others/--ignored` print
    the names of files git does not track, clients/ among them. Blocked when
    their scope reaches clients/: status covers the whole repository unless
    pathspecs narrow it; ls-files covers the current directory (or -C) down."""
    try:
        base, trees, sub, args = _git_parse(rest, cwd)
    except (OSError, ValueError):
        return True
    options = args[:args.index("--")] if "--" in args else args
    if sub == "status":
        if not any(t.split("=", 1)[0] == "--ignored" and t != "--ignored=no" for t in options):
            return False
        specs = _git_pathspecs(args, set())
        if trees:
            return True
        return _pathspecs_reach(specs, base, [clients]) if specs else _toplevel_reaches(base, [clients])
    if sub == "ls-files":
        listing = any((_is_long_flag(t, "--others", 4) or _is_long_flag(t, "--ignored", 4)) if t.startswith("--")
                      else _short_flag_has(t, "oi", "xX") for t in options)
        if not listing:
            return False
        specs = _git_pathspecs(args, {"-x", "--exclude", "-X", "--exclude-from", "--exclude-per-directory",
                                      "--with-tree", "--format"}) or ["."]
        return bool(trees) or _pathspecs_reach(specs, base, [clients])
    return False


PATCH_REASON = ("applying a patch outside project/ (git apply, git am, patch), or one whose paths climb out "
                "with .. or are absolute, could overwrite workspace.json, the hook configuration or client "
                "files. Run it from project/ with a patch file whose paths stay inside it")
EXTRACT_REASON = ("extracting an archive at or above the workspace root, into clients/, or with absolute or "
                  "rewritten member names could overwrite workspace.json, the hook configuration or client "
                  "files. Extract into project/ or a folder under it")
# The most of a patch file the gate reads to check its paths.
_PATCH_READ_LIMIT = 5_000_000


def _patch_file_safe(raw: str, cwd: Path) -> bool:
    """True when a patch file can be read and every path it names is relative
    and has no `..` segment (/dev/null aside)."""
    try:
        path = _resolve(cwd, raw)
        if path.stat().st_size > _PATCH_READ_LIMIT:
            return False
        text = path.read_text(encoding="utf-8", errors="replace")
    except (OSError, ValueError):
        return False
    names: list[str] = []
    for line in text.splitlines():
        if line.startswith(("--- ", "+++ ")):
            names.append(line[4:].split("\t", 1)[0].strip())
        elif line.startswith("diff --git "):
            names += line[len("diff --git "):].split()
        elif line.startswith(("rename from ", "rename to ", "copy from ", "copy to ", "Index: ")):
            names.append(line.split(" ", 2)[-1].strip())
    for name in names:
        name = name.strip('"')
        if name == "/dev/null":
            continue
        if name.startswith(("/", "\\", "~")) or re.match(r"^[A-Za-z]:", name):
            return False
        if ".." in re.split(r"[/\\]", name):
            return False
    return True


def _git_patch_reason(rest: list[str], workspace: Path, cwd: Path) -> str:
    """git apply and git am write the files a patch names. git apply run inside
    project/ changes only paths under the current directory and rejects `..`
    and absolute paths; git am applies from the repository's top. So git apply
    must run inside project/ (or at the root with a --directory inside project/),
    and git am needs a repository whose top is inside project/. A named patch
    file must name no absolute path and no `..`; --unsafe-paths is blocked."""
    try:
        base, trees, sub, args = _git_parse(rest, cwd)
    except (OSError, ValueError):
        return PATCH_REASON if any(t in ("apply", "am") for t in rest) else ""
    if sub not in ("apply", "am"):
        return ""
    project = Path(os.path.realpath(str(workspace / "project")))
    if sub == "am":
        if args and all(t in ("--abort", "--quit", "--show-current-patch") or t.startswith("--show-current-patch=")
                        for t in args):
            return ""
        top = _git_toplevel(base)
        if top is None or not _is_within(top, project) or trees:
            return PATCH_REASON
        files = [t for t in args if not t.startswith("-")]
        return "" if all(_patch_file_safe(f, base) for f in files if os.path.isfile(_resolve(base, f))) else PATCH_REASON
    options = args[:args.index("--")] if "--" in args else args
    names = [t.split("=", 1)[0] for t in options if t.startswith("--")]
    if any(_is_long_flag(n, "--unsafe-paths", 4) for n in names):
        return PATCH_REASON
    writes = (any(_is_long_flag(n, "--apply", 4) or _is_long_flag(n, "--index", 4) or _is_long_flag(n, "--cached", 4)
                  for n in names)
              or not any(_is_long_flag(n, flag, 4) for n in names for flag in ("--check", "--stat", "--numstat",
                                                                                  "--summary")))
    if not writes:
        return ""
    directory = None
    files: list[str] = []
    j = 0
    while j < len(args):
        tok = args[j]
        name, eq, value = tok.partition("=")
        if tok == "--":
            files += args[j + 1:]
            break
        if tok.startswith("--") and _is_long_flag(name, "--directory", 5):
            directory = value if eq else (args[j + 1] if j + 1 < len(args) else "")
            j += 0 if eq else 1
        elif tok.startswith("--") and not eq and name in ("--exclude", "--include", "--whitespace",
                                                          "--build-fake-ancestor"):
            j += 1
        elif tok in ("-p", "-C"):
            j += 1
        elif not tok.startswith("-"):
            files.append(tok)
        j += 1
    if directory is not None:
        if not directory or directory.startswith(("/", "\\", "~")) or re.match(r"^[A-Za-z]:", directory) \
                or ".." in re.split(r"[/\\]", directory) or _PARAM_RE.search(directory):
            return PATCH_REASON
        try:
            confined = _is_within(_resolve(base, directory), project)
        except (OSError, ValueError):
            return PATCH_REASON
    else:
        confined = _is_within(base, project)
    if not confined or trees:
        return PATCH_REASON
    if any(f != "-" and not _patch_file_safe(f, base) for f in files):
        return PATCH_REASON
    return ""


_PATCH_LONG_VALUED = ("--directory", "--input", "--strip", "--output", "--reject-file", "--prefix", "--suffix",
                      "--basename-prefix", "--fuzz", "--version-control", "--ifdef", "--quoting-style", "--get",
                      "--reject-format", "--read-only")


def _patch_options(args: list[str]) -> list[tuple[str, str]] | None:
    """Both the source and destination checks need to recognize a dry run."""
    options = list(_options(args, "dioprBDFVYzgx", _PATCH_LONG_VALUED))
    return None if any(flag in ("--dry-run", "-C", "--check") for flag, _ in options) else options


def _patch_reason(toks: list[str], words: list[str], index: int, workspace: Path, cwd: Path) -> str:
    """`patch` writes the files its patch names, relative to its directory
    (-d/--directory, else the current one). It must run inside project/, and
    its patch must come from a file the gate can read (-i, --input, a `<` file
    or the second operand) whose paths are relative with no `..`. A dry run
    writes nothing."""
    options = _patch_options(words[index + 1:])
    if options is None:
        return ""
    directory = None
    source = None
    operands: list[str] = []
    for name, value in options:
        if name == "-d" or _is_long_flag(name, "--directory", 4):
            directory = value
        elif name == "-i" or _is_long_flag(name, "--input", 4):
            source = value
        elif not name:
            operands.append(value)
    if source is None and len(operands) >= 2:
        source = operands[1]
    if source is None:
        for op, path in _invocation(toks).redirects:
            if op == "<":
                source = path
    if not source or source == "-":
        return PATCH_REASON
    project = Path(os.path.realpath(str(workspace / "project")))
    try:
        base = _resolve(cwd, directory) if directory else cwd
    except (OSError, ValueError):
        return PATCH_REASON
    if (directory and _PARAM_RE.search(directory)) or not _is_within(base, project):
        return PATCH_REASON
    return "" if _patch_file_safe(source, cwd) else PATCH_REASON


def _tar_extracts(rest: list[str]) -> bool:
    if rest and not rest[0].startswith("-") and _TAR_MODE_RE.match(rest[0]) and "x" in rest[0]:
        return True
    for tok in rest:
        if tok == "--":
            break
        if tok.startswith("--"):
            name = tok.split("=", 1)[0]
            if _is_long_flag(name, "--extract", 5) or _is_long_flag(name, "--get", 4):
                return True
        elif _short_flag_has(tok, "x", _TAR_VALUE_LETTERS):
            return True
    return False


def _tar_extract_reason(rest: list[str], clients: Path, cwd: Path) -> str:
    """tar/bsdtar extraction writes under the current directory and each -C
    directory. Blocked when one of those is the workspace root, above it or in
    clients/, and for absolute member names (-P) or rewritten names
    (--transform, -s: macOS's tar is bsdtar)."""
    if not _tar_extracts(rest):
        return ""
    for tok in rest:
        if tok == "--":
            break
        name = tok.split("=", 1)[0]
        if tok.startswith("--"):
            if (_is_long_flag(name, "--absolute-names", 4) or _is_long_flag(name, "--transform", 4)
                    or _is_long_flag(name, "--xform", 3)):
                return EXTRACT_REASON
        elif _short_flag_has(tok, "P", _TAR_VALUE_LETTERS):
            return EXTRACT_REASON
    if rest and not rest[0].startswith("-") and _TAR_MODE_RE.match(rest[0]) and "P" in rest[0]:
        return EXTRACT_REASON
    # GNU tar uses -s for ordering. BSD tar takes a substitution, which must
    # neither climb out of the extraction folder nor make a name absolute.
    for name, value in _options(rest, _TAR_VALUE_LETTERS + "s"):
        if name == "-s" and value:
            if ".." in value or "$" in value or "\\" in value:
                return EXTRACT_REASON
            if _tar_rewrite(value) and value.split(value[0], 3)[2].startswith("/"):
                return EXTRACT_REASON
    dirs: list[Path] = []
    operands = _tar_operands(rest, cwd, dirs)
    if operands is None:
        return EXTRACT_REASON
    # Members extract into the directory in effect: the current one when no -C
    # is given, or when words besides the archive come before the first -C.
    if not dirs or sum(1 for _, base in operands if base == cwd) > 1:
        dirs.append(cwd)
    return EXTRACT_REASON if any(_reaches(d, clients) for d in dirs) else ""


def _compress_paths(args: list[str]) -> tuple[list[str], list[str]]:
    """PowerShell accepts source lists and a separate destination in either parameter order."""
    words = iter(args)
    sources, output, plain = [], [], []
    for word in words:
        if not word.startswith("-"):
            plain.extend(word.split(","))
            continue
        flag, _, attached = word[1:].partition(":")
        flag = flag.casefold()
        if "destinationpath".startswith(flag):
            output.append(attached or next(words, ""))
        elif "path".startswith(flag) or "literalpath".startswith(flag):
            sources.extend((attached or next(words, "")).split(","))
        elif not attached and ("compressionlevel".startswith(flag) or flag in _GCI_VALUE_PARAMS):
            next(words, None)
    if not output and plain and (sources or len(plain) > 1):
        output.append(plain.pop())
    return sources + plain or ["."], output


def _zip_outputs(name: str, args: list[str]) -> tuple[list[str], list[str]]:
    """Extraction roots and explicit writes. The archive itself is input, the selected members are outputs."""
    if name == "unzip":
        options = list(_options(args, "dPIO"))
        flags = {f for f, _ in options}
        if "-:" in flags:
            return [""], []  # Member names can climb out of the extraction directory.
        if flags.intersection({"-l", "-t", "-p", "-c", "-Z"}):
            return [], []
        dirs = [v for f, v in options if f == "-d"]
        files = [v for f, v in itertools.takewhile(lambda o: o[0] != "-x", options) if not f]
    else:
        dirs, files = [], []
        words = iter(args)
        for word in words:
            if word == "-so":
                return [], []
            if word.startswith("-o"):
                dirs.append(word[2:] or next(words, ""))
            elif not word.startswith("-"):
                files.append(word)
        if not files or files.pop(0).lower() not in ("x", "e"):
            return [], []
    return dirs or ["."], dirs + files[1:]


def _ditto_reason(rest: list[str], clients: Path, cwd: Path, workspace: Path) -> str:
    """ditto copies whole folders; with -x it extracts an archive into its last operand."""
    operands = [t for t in rest if not t.startswith("-")]
    if not any(_short_flag_has(t, "x") for t in rest):
        return _RECURSIVE_REASON if any(_root_reaches(t, clients, cwd, workspace) for t in operands[:-1]) else ""
    if len(operands) < 2:
        return EXTRACT_REASON
    return EXTRACT_REASON if _root_reaches(operands[-1], clients, cwd, workspace) else ""


def _installer_reason(name: str, args: list[str]) -> str:
    """pip / uv / pipx changing an installed Torque (or every tool at once)."""
    if name == "uv" and "tool" in args and args[args.index("tool") + 1:][:1] == ["run"]:
        return ""
    if any(t in _INSTALL_ALL_VERBS for t in args) or ("tool" in args and "--all" in args):
        return f"{name} {' '.join(args[:2])} can remove or replace the installed Torque gate"
    if any(t in _INSTALL_VERBS for t in args) and any("torque" in t.casefold() for t in args):
        return f"{name} {' '.join(args[:2])} can remove or replace the installed Torque gate"
    return ""


def _has_glob_char(tok: str) -> bool:
    return any(c in _GLOB_CHARS for c in tok)


def _glob_targets_root(tok: str, workspace: Path, cwd: Path) -> bool:
    if not _has_glob_char(tok):
        return False
    parent_raw = tok.rsplit("/", 1)[0] if "/" in tok else "."
    try:
        parent = _resolve(cwd, parent_raw)
    except (OSError, ValueError):
        return False
    return _cf(str(parent)) == _cf(str(workspace))


def _python_module(rest: list[str]) -> tuple[str | None, int]:
    """For the arguments after a python launcher, return (module, index of the
    first argument after the module) when the call is `python ... -m MODULE`,
    including the joined `-mMODULE` and grouped `-Im MODULE` forms. Returns
    (None, -1) for a script path, -c code, or no -m at all."""
    j = 0
    while j < len(rest):
        tok = rest[j]
        if tok in _PY_ARG_FLAGS or _PY_VALUE_GROUP_RE.match(tok):
            j += 2
            continue
        m = _PY_M_FLAG_RE.match(tok)
        if m:
            if m.group(1):
                return m.group(1), j + 1
            if j + 1 < len(rest):
                return rest[j + 1], j + 2
            return None, -1
        if tok == "-c" or not tok.startswith("-"):
            return None, -1
        j += 1
    return None, -1


# `torque lesson for` (and its old name `recall`) with the workspace named and no client
# or initiative reads the firm's lessons (the workspace's own lessons/ folder, which
# tools may read in this mode) and the lessons shipped with Torque, and writes only its
# own events log: no client context. Build-only mode allows that one form.
LESSON_VERBS = {"for", "recall"}
# Not --include-candidates: it would show the firm's lessons that nobody has reviewed yet.
LESSON_OPTIONS = {"--workspace", "--task", "--type", "--command", "--error", "--limit", "--json"}
LESSON_REASON = ("torque lesson can read client context; only `torque lesson for [WORDS] --workspace .` is allowed "
                 "here (with --task, --type, --command, --error, --limit, --json): it reads the firm's lessons "
                 "and those shipped with Torque, never a client's.")


def _lesson_reason(args: list[str], workspace: Path | None, cwd: Path | None, copy: bool = False) -> str:
    """"" when `torque ARGS` (ARGS starting with `lesson`) can read only firm and shipped
    lessons. The workspace must be named, so that no selection inherited from the
    environment applies, and be this workspace itself: Torque reads a folder that holds a
    client.json as that client, so no other folder is accepted, inside the workspace or
    outside it. A client or an initiative is never named, not even inside another word;
    no other option is accepted. `torque lesson --help` and `torque lesson for --help`
    (or recall, or -h) exactly print help and read no lesson."""
    if args[-1:] in (["-h"], ["--help"]) and (len(args) == 2 or (len(args) == 3 and args[1] in LESSON_VERBS)):
        return ""
    if len(args) < 3 or args[1] not in LESSON_VERBS or workspace is None or cwd is None:
        return LESSON_REASON
    words = args[2:]
    if any("--client" in word or "--initiative" in word for word in words):
        return LESSON_REASON
    if sum(word.count("--workspace") for word in words) != 1:
        return LESSON_REASON
    named = ""
    for index, word in enumerate(words):
        if not word.startswith("-"):
            continue
        name, attached, value = word.partition("=")
        if name not in LESSON_OPTIONS:
            return LESSON_REASON
        if name == "--workspace":
            named = value if attached else (words[index + 1] if index + 1 < len(words) else "")
    if not named or named.startswith("-") or any(char in named for char in "$`*?[]{}~%!"):
        return LESSON_REASON
    try:
        target = _resolve(cwd, named)
    except (OSError, ValueError):
        return LESSON_REASON
    # A worktree copy's own pass has nothing to add: the folder is checked against the
    # workspace the session works in, which is never one of its copies.
    if not copy and _cf(str(target)) != _cf(str(workspace)):
        return LESSON_REASON
    return ""


# `torque check metadata` and `torque check result` read local files only (docs/checks.md):
# the metadata under each PATH (default: the current folder), a saved deploy result, a
# baseline folder, and `torque-check.yml` above the first PATH. `check metadata` also reads
# the whole project folder (the nearest folder with sfdx-project.json at or above the first
# PATH) when it is given only files, and starts Salesforce Code Analyzer with no org on the
# in-scope files, in that folder as its workspace (or, without one, the folder the files
# share), where the analyzer reads its own code-analyzer.yml. It writes only temporary files
# and stdout. Its lessons come from the engagement TORQUE_WORKSPACE selects. Build-only
# mode allows the two forms on their own, with their own parser's options, from a folder
# outside clients/, when none of those folders and files reaches clients/. `torque check
# deployed` reads an org and stays blocked.
CHECK_OPTIONS = {
    # option: False (a flag), None (any value) or the values the parser accepts
    "metadata": {"--changed-from": None, "--baseline": None, "--only": None, "--ignore": None,
                 "--analyzer": ("auto", "off", "required"), "--fail-on": ("never", "error", "warning"),
                 "--json": False},
    "result": {"--json": False, "--counts-only": False},
}
CHECK_PATH_OPTIONS = ("--changed-from", "--baseline")
CHECK_LOOSE_CHARS = frozenset("$`*?[]{}~%!()@")
CHECK_FORMS = ("`torque check metadata PATH ...` (with --changed-from, --baseline, --only, --analyzer, --ignore, "
               "--fail-on, --json) and `torque check result RESULT.json` (with --json, --counts-only)")
CHECK_REASON = ("torque check runs here only as " + CHECK_FORMS + ", with no other option, no client and no org")
CHECK_DEPLOYED_REASON = ("torque check deployed reads an org, which build-only mode keeps out of the session. "
                         "Two forms run here: " + CHECK_FORMS)
CHECK_ALONE_REASON = ("torque check runs here only as the whole command: nothing before or after it, no pipe, "
                      "redirection or wrapper, because another command on the line could change what it reads "
                      "(a redirection can create the sfdx-project.json it looks for). Run it on its own, with "
                      "paths such as project/force-app")
CHECK_LITERAL_REASON = ("torque check's paths must be written out here: no variable, glob, `~` or other "
                        "character the shell expands, so that the gate reads the paths the command reads")
CHECK_PATH_REASON = ("torque check would read client context (a client's folder, or a whole initiative folder)."
                     + NARROW_PATH_HINT)
CHECK_NO_PATH_REASON = ("torque check metadata needs its folders or files named here, such as project/force-app: "
                        "without a PATH it reads the whole current folder")
CHECK_PROJECT_REASON = ("torque check metadata would read the whole Salesforce project folder around its paths "
                        "(the nearest folder with sfdx-project.json at or above the first PATH), where it runs "
                        "Code Analyzer, and that folder reaches clients/. Keep the Salesforce project under "
                        "project/, or pass --analyzer off with folders as paths")
CHECK_ANALYZER_FOLDER_REASON = ("torque check metadata runs Code Analyzer here only inside a Salesforce project "
                                "folder (sfdx-project.json at or above the first PATH) that holds every PATH: "
                                "elsewhere it runs in whatever folder the files share, and reads the analyzer "
                                "configuration there. Name paths inside one project, such as project/force-app, "
                                "or pass --analyzer off")
CHECK_SELECTED_REASON = ("this session's TORQUE_WORKSPACE selects a folder other than this workspace, so torque "
                         "check metadata would read and mark the lessons of the engagement it selects. Start the "
                         "session without TORQUE_WORKSPACE (or with it set to this workspace)")


CHECK_CWD_REASON = ("torque check runs here only from a folder outside clients/." + NARROW_PATH_HINT)
CHECK_ANALYZER_CONFIG_REASON = ("Code Analyzer would read {name} in the folder it runs in, and that file names a "
                                "path outside that folder (an absolute path, `..`, `~` or a variable), a path "
                                "that reaches clients/, or could not be read. Pass --analyzer off, or keep the "
                                "analyzer's configuration to paths inside the project")
# The files Code Analyzer reads on its own from the folder it runs in (`sf code-analyzer run --help`).
CHECK_ANALYZER_CONFIGS = ("code-analyzer.yml", "code-analyzer.yaml")
CHECK_ANALYZER_CONFIG_BYTES = 256 * 1024


def _check_analyzer_config(folder: Path, clients: Path) -> str:
    """"" when Code Analyzer's own configuration in `folder` (the folder it runs in)
    names only paths inside that folder; else the reason. Every string in the file
    counts (a key such as config_root or log_folder, a ruleset or ESLint file)."""
    for name in CHECK_ANALYZER_CONFIGS:
        path = folder / name
        _spend()
        if not os.path.lexists(str(path)):
            continue
        reason = CHECK_ANALYZER_CONFIG_REASON.format(name=name)
        try:
            import yaml
            if path.stat().st_size > CHECK_ANALYZER_CONFIG_BYTES:
                return reason
            data = yaml.safe_load(path.read_text(encoding="utf-8-sig"))
        except Exception:  # noqa: BLE001 - unreadable, not YAML, PyYAML missing: fail closed
            return reason
        strings, stack = [], [data]
        while stack:
            item = stack.pop()
            if isinstance(item, dict):
                stack.extend(item.keys())
                stack.extend(item.values())
            elif isinstance(item, (list, tuple)):
                stack.extend(item)
            elif isinstance(item, str):
                strings.append(item)
        for text in strings:
            if (os.path.isabs(text) or text.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:", text)
                    or re.search(r"(^|[/\\])\.\.([/\\]|$)", text) or set("~$%`") & set(text)):
                return reason
            _spend()
            if _reaches(Path(os.path.realpath(str(folder / text))), clients):
                return reason
    return ""


def _check_lexical(cwd: Path, raw: str) -> Path:
    """A path the way torque check reads it: made absolute and normalized as text first
    (os.path.abspath, so `link/..` is the current folder), then resolved by the system."""
    _spend()
    lexical = os.path.abspath(os.path.join(str(cwd), _native_path(raw)))
    return Path(lexical if _network_path(lexical) else os.path.realpath(lexical))


def _check_project_root(first: str, cwd: Path) -> Path | None:
    """checks.components.find_project from the gate: the nearest folder holding
    sfdx-project.json at or above the first PATH (its folder when it is a file), as the
    command names it (made absolute as text, links not resolved)."""
    here = Path(os.path.abspath(os.path.join(str(cwd), _native_path(first))))
    _spend()
    if here.is_file():
        here = here.parent
    for folder in (here, *here.parents):
        _spend()
        if (folder / "sfdx-project.json").is_file():
            return folder
    return None


def _check_reason(args: list[str], clients: Path | None, workspace: Path | None, cwd: Path | None,
                  copy: bool, alone: bool) -> str:
    """"" when `torque ARGS` (ARGS starting with `check`) reads only files outside clients/:
    `check metadata` or `check result`, the whole command on its own (alone), with options
    from its parser, every path written out and every folder it reads (each PATH, the
    baseline, the result, the project folder and Code Analyzer's workspace) clear of
    clients/. `--help` alone, after `check` or one of its actions, shows help only."""
    action = args[1] if len(args) > 1 else ""
    if args[-1:] in (["-h"], ["--help"]) and (len(args) == 2 or (len(args) == 3 and action in
                                                                    ("metadata", "result", "deployed"))):
        return ""
    if action == "deployed":
        return CHECK_DEPLOYED_REASON
    options = CHECK_OPTIONS.get(action)
    if options is None or clients is None or workspace is None or cwd is None:
        return CHECK_REASON
    if not alone:
        return CHECK_ALONE_REASON
    if _is_within(cwd, clients):
        return CHECK_CWD_REASON
    words, positionals, values, i = args[2:], [], {}, 0
    while i < len(words):
        word = words[i]
        i += 1
        if not word.startswith("-"):
            positionals.append(word)
            continue
        name, attached, value = word.partition("=")
        if name not in options:
            return CHECK_REASON            # `--`, an option cut short, --client, an org option, -h among others
        spec = options[name]
        if spec is False:
            if attached:
                return CHECK_REASON
            continue
        if not attached:
            if i >= len(words):
                return CHECK_REASON
            value, i = words[i], i + 1
        if not value or value.startswith("-") or (isinstance(spec, tuple) and value not in spec):
            return CHECK_REASON
        values.setdefault(name, []).append(value)
    if action == "result" and len(positionals) != 1:
        return CHECK_REASON
    if not positionals:
        return CHECK_NO_PATH_REASON
    roots = positionals
    paths = roots + [value for name in CHECK_PATH_OPTIONS for value in values.get(name, [])]
    try:
        initiatives = [Path(os.path.realpath(str(folder))) for folder in (workspace / "initiatives").iterdir()
                       if folder.is_dir()]
    except OSError:
        initiatives = []
    _spend()
    for raw in paths:
        if CHECK_LOOSE_CHARS & set(raw):
            return CHECK_LITERAL_REASON
        if _root_reaches(raw, clients, cwd, workspace) or _reaches(_check_lexical(cwd, raw), clients):
            return CHECK_PATH_REASON
        # A folder that is, or holds, a whole initiative folder (its binding.json with it), as
        # for every other recursive read in this mode.
        if any(_is_within(folder, target) for folder in initiatives
               for target in (_check_lexical(cwd, raw), *_token_paths(raw, cwd, workspace)[0])):
            return CHECK_PATH_REASON
    if action == "result":
        return ""
    analyzer = values.get("--analyzer", ["auto"])[-1] != "off"
    lexical = [Path(os.path.abspath(os.path.join(str(cwd), _native_path(raw)))) for raw in roots]
    project = None
    if analyzer or not all(path.is_dir() for path in lexical):
        project = _check_project_root(roots[0], cwd)
        if project is not None and _reaches(_check_lexical(cwd, str(project)), clients):
            return CHECK_PROJECT_REASON
    if analyzer:
        # Code Analyzer runs in, and takes as its workspace, the project folder when it holds
        # every file in scope (checks.analyzer._workspace), so every PATH must lie inside it
        # as text; otherwise it runs in the folder the files share, which the gate cannot
        # know without walking the tree (and its code-analyzer.yml with it).
        if project is None or not all(_is_within(path, project) for path in lexical):
            return CHECK_ANALYZER_FOLDER_REASON
        reason = _check_analyzer_config(_check_lexical(cwd, str(project)), clients)
        if reason:
            return reason
    if not copy:
        # A worktree copy's pass has nothing to add: the variable names the real workspace.
        selected = os.environ.get("TORQUE_WORKSPACE")
        if selected and _cf(os.path.realpath(selected)) != _cf(str(workspace)):
            return CHECK_SELECTED_REASON
    return ""


CHECK_CONNECTED_REASON = ("torque check would read a folder that is kept from this session (another client's "
                          "folder or an internal initiative): a path, the baseline, the result, the source folder, "
                          "the Salesforce project folder or Code Analyzer's folder reaches it." + NARROW_PATH_HINT)
_CHECK_VALUE_WORDS = {"--changed-from", "--baseline", "--only", "--ignore", "--analyzer", "--fail-on", "--source-dir",
                      "--target-org", "--as-permission-set", "--workspace", "--client", "--initiative"}


def _check_connected_reason(args: list[str], guarded: Path, cwd: Path, workspace: Path) -> str:
    """Connected mode reads Torque's own commands itself (connected_routes), but not the
    folders `torque check` reads: here they must not reach `guarded` (another client's
    folder or an initiative), as for sf code-analyzer and sf project convert. Options and
    words the shell builds are connected_routes' to judge; help reads nothing."""
    action = args[1] if len(args) > 1 else ""
    words = args[2:]
    if action not in ("metadata", "result", "deployed") or any(word in ("-h", "--help") for word in words):
        return ""
    positionals, values, i = [], {}, 0
    while i < len(words):
        word = words[i]
        i += 1
        if not word.startswith("-"):
            positionals.append(word)
            continue
        name, attached, value = word.partition("=")
        if name in _CHECK_VALUE_WORDS and not attached:
            value, i = (words[i] if i < len(words) else ""), i + 1
        values.setdefault(name, []).append(value)
    if action == "deployed":
        roots = values.get("--source-dir") or ["."]
    else:
        roots = positionals or (["."] if action == "metadata" else [])
    paths = roots + values.get("--changed-from", []) + values.get("--baseline", [])
    if _is_within(cwd, guarded):
        return CHECK_CONNECTED_REASON
    for raw in paths:
        if raw and (_root_reaches(raw, guarded, cwd, workspace) or _reaches(_check_lexical(cwd, raw), guarded)):
            return CHECK_CONNECTED_REASON
    if action != "metadata":
        return ""
    lexical = [Path(os.path.abspath(os.path.join(str(cwd), _native_path(raw)))) for raw in roots]
    analyzer = (values.get("--analyzer") or ["auto"])[-1] != "off"
    project = _check_project_root(roots[0], cwd)
    if project is not None and _reaches(_check_lexical(cwd, str(project)), guarded) and (
            analyzer or not all(path.is_dir() for path in lexical)):
        return CHECK_CONNECTED_REASON
    if analyzer:
        if project is None or not all(_is_within(path, project) for path in lexical):
            try:
                shared = os.path.commonpath([str(path if path.is_dir() else path.parent) for path in lexical])
            except ValueError:
                return CHECK_CONNECTED_REASON
            if _reaches(_check_lexical(cwd, shared), guarded):
                return CHECK_CONNECTED_REASON
        elif _check_analyzer_config(_check_lexical(cwd, str(project)), guarded):
            return CHECK_CONNECTED_REASON
    return ""


def _torque_reason(args: list[str], workspace: Path | None = None, cwd: Path | None = None,
                   copy: bool = False, clients: Path | None = None, alone: bool = False) -> str:
    """The torque allowlist, shared by the console script and `python -m torque`. `alone`:
    the torque command is the whole call (see _check_reason)."""
    sub = args[0] if args else None
    if sub == "lesson":
        return _lesson_reason(args, workspace, cwd, copy)
    if sub == "check":
        return _check_reason(args, clients, workspace, cwd, copy, alone)
    if sub is not None and sub not in TORQUE_ALLOWED:
        return f"torque {sub} reads client context or an org"
    if sub == "doctor" and any(_is_long_flag(t, "--client", 3) for t in args[1:]):
        # The CLI rejects abbreviated options, but an older install may not.
        return "torque doctor --client reads client context"
    return ""


def _delegate_reason(name: str, args: list[str]) -> str:
    """A legacy delegate script or module: only help and version forms pass."""
    sub = args[0] if args else None
    if sub in DELEGATE_ALLOWED:
        return ""
    shown = f"{name} {sub}" if sub else name
    return f"{shown} can reach a Salesforce org or client context"


def _mount_sources(args: list[str]):
    """Only a mount's source is on this machine. Ignore the path inside the container."""
    words = iter(args)
    for word in words:
        option, eq, value = word.partition("=")
        if option in ("--mount", "--volume", "-v"):
            if not eq:
                value = next(words, "")
        elif word.startswith("-v"):
            value = word[2:]
        else:
            continue
        if option == "--mount":
            for field in value.split(","):
                name, _, source = field.partition("=")
                if name in ("src", "source"):
                    yield source
        elif ":" in value:
            # Keep a Windows drive letter with its path.
            colon = value.find(":", 2 if re.match(r"^[A-Za-z]:[/\\]", value) else 0)
            if colon > 0:
                yield value[:colon]


def _recursive_permissions(args: list[str]) -> bool:
    return any(_short_flag_has(t, "R") or t == "--recursive" for t in args)


# Attached patterns and separators are not path operands. Other programs may
# take a filename with the very same option letter (awk -F vs git commit -F).
_PATTERN_OPTIONS = {"rg": "g", "tree": "IP", "cut": "d", "awk": "F", "gawk": "F", "mawk": "F",
                    "nawk": "F", "diff": "x", "zip": "x"}


def _data_option(name: str, word: str) -> bool:
    return (len(word) > 2 and word.startswith("-") and
            (word[1] in _PATTERN_OPTIONS.get(name, "") or
             bool(PY_LAUNCHER_RE.match(name) and _PY_M_FLAG_RE.fullmatch(word))))


_EMBEDDED_WORDS = re.compile(r"""[^\s'"`,;=()[\]<>]+""")
_PROTECTED_PART = re.compile(r"(?:^|[/\\])(?:clients|\.claude)(?:[/\\]|$)", re.I)


def _embedded_paths(word: str):
    """Read filename arguments inside code, an import statement or another option."""
    lower = word.casefold()
    if "clients" not in lower and ".claude" not in lower and "file:" not in lower:
        return
    for path in _EMBEDDED_WORDS.findall(_without_client_names(word)):
        if path.casefold().startswith("file:"):
            raw = _uri_path(path)
            yield raw
            # A file URI can name the workspace under a different path or host.
            match = _PROTECTED_PART.search(raw)
            if match:
                yield "$0/" + raw[match.start():].lstrip("/\\")
        elif ":" in path and _PROTECTED_PART.match(path.partition(":")[2]) and ":/" not in path:
            # A git object name (REV:path) is relative to the repository root.
            yield "$0/" + path.partition(":")[2]
        elif path != word and _PROTECTED_PART.search(path):
            yield path


# A simple command keeps its argument words separate from its redirections.
# Only real operators supply targets. Keep the original quoting for decisions
# about command position and never reuse a decision across working folders.
class _Invocation:
    def __init__(self, tokens: list[str]):
        self.words: list[str] = []
        self.redirects: list[tuple[str, str]] = []
        rest = iter(tokens)
        for word in rest:
            match = None if getattr(word, "quoted", False) else _REDIRECT_RE.match(word)
            if match:
                self.redirects.append((match["op"], match["rest"] or next(rest, "")))
            else:
                self.words.append(word)

    @cached_property
    def head(self) -> int | None:
        return _program(self.words)

    @cached_property
    def options(self) -> _LaunchOptions | None:
        return _launch_options(self.words, self.head) if self.head is not None else None

    @cached_property
    def writes(self) -> set[str]:
        return _write_targets(self)


_invocations: dict[tuple, _Invocation] = {}


def _invocation(tokens: list[str]) -> _Invocation:
    if _deadline is None:
        return _Invocation(tokens)
    key = tuple((word, getattr(word, "written", None)) for word in tokens)
    if key not in _invocations:
        _invocations[key] = _Invocation(tokens)
    return _invocations[key]


def _without_redirections(toks: list[str]) -> list[str]:
    return _invocation(toks).words


_RSYNC_OUTPUTS = ("--backup-dir", "--partial-dir", "--temp-dir", "--log-file", "--write-batch",
                  "--only-write-batch")


def _copy_targets(name: str, args: list[str]) -> list[str]:
    """Account for directory creation, source removal and outputs besides the destination."""
    letters = "gmotS" if name == "install" else _COPY_VALUE_LETTERS.get(name, "tS")
    extra = _RSYNC_OUTPUTS if name == "rsync" else ()
    options = list(_options(args, letters, ("--target-directory", "--suffix", *extra)))
    paths = [v for f, v in options if not f]
    into = [v for f, v in options if v and (f == "-t" or _is_long_flag(f, "--target-directory", 3))]
    flags = {f for f, _ in options}
    if (name == "mv" or (name == "install" and flags & {"-d", "--directory"})
            or (name == "rsync" and "--remove-source-files" in flags)):
        targets = paths + into
    else:
        targets = into or paths[-1:]
    if name == "rsync":
        targets += [v for f, v in options if v and (f == "-T" or f in extra)]
    return targets


_EX_SAVE = re.compile(r"(?:^|[|\n])\s*:?\s*(?:%|\d+(?:,\d+)?)?(w(?:rite|q|qall|all)?|x(?:it)?|up(?:date)?)"
                      r"!?(?=\s|[|\n]|$)([^|\n]*)")


def _editor_targets(args: list[str]) -> list[str]:
    """Ex can save the current buffer or write a named file. A print or quit writes neither."""
    files, commands, targets = [], [], []
    for flag, value in _options(args, "cSTu", ("--cmd",)):
        if flag in ("-c", "--cmd") or (not flag and value.startswith("+")):
            commands.append(value.lstrip("+"))
        elif not flag:
            files.append(value)
    for command in commands:
        for save in _EX_SAVE.finditer(command):
            path = save[2].strip()
            if path:
                targets.append(path)
            else:
                targets.extend(files)
    return targets


def _write_operands(name: str, args: list[str]) -> list[str]:
    """A copy changes the destination, a move changes both sides, a listing writes neither."""
    if name in _OUTPUT_OPTIONS:
        letters, flags = _OUTPUT_OPTIONS[name]
        return [v for f, v in _options(args, letters, flags) if f in flags and v]
    if name == "patch":
        options = _patch_options(args) or []
        targets = [v for f, v in options if f in ("-d", "-o", "-r", "-B") or any(
            _is_long_flag(f, flag, 4) for flag in ("--directory", "--output", "--reject-file", "--prefix"))]
        # The second plain operand supplies the patch text.
        return targets + [v for f, v in options if not f][:1]
    if name in ("cp", "install", "ln", "mv", "rsync", "scp", "ditto"):
        return _copy_targets(name, args)
    if name in _FILTERS:
        return _filter_actions(name, tuple(args)).writes
    if name in ("ex", "vim"):
        return _editor_targets(args)
    if name in ("perl", "ruby"):
        options = list(_options(args, "eEI" if name == "perl" else "erIC", attached="i"))
        return [v for f, v in options if not f] if any(f == "-i" for f, _ in options) else []
    if name == "dd":
        return [a[3:] for a in args if a.startswith("of=")]
    if name == "touch":
        return [v for f, v in _options(args, "rdt", ("--reference", "--date")) if not f]
    if name in TAR_HEADS:
        options = list(_options(_tar_arguments(args), _TAR_VALUE_LETTERS, ("--directory", "--file")))
        if _tar_extracts(args):
            if any(f in ("-O", "--to-stdout") for f, _ in options):
                return []
            return [v for f, v in options if f in ("", "-C") or _is_long_flag(f, "--directory", 5)]
        if any(f in ("-t", "-d", "--list", "--diff", "--compare") for f, _ in options):
            return []
        return [v for f, v in options if f == "-f" or _is_long_flag(f, "--file", 4)]
    if name == "unzip" or name in _SEVEN_ZIP:
        return _zip_outputs(name, args)[1]
    if name == "compress-archive":
        return _compress_paths(args)[1]
    if name in _REMOVE_VERBS:
        return _removal_targets(name, args)
    return args


def _writer_commands(command: _Invocation):
    """Each find action is a separate command with its own destination."""
    words, program = command.words, command.head
    if program is None:
        return
    if _FIND_EXEC.intersection(words[:program]) and any(_basename(w) == "find" for w in words[:program]):
        rest = iter(words)
        for word in rest:
            if word in _FIND_EXEC:
                action = _invocation(list(itertools.takewhile(lambda arg: arg not in (";", "+"), rest)))
                if action.head is not None:
                    yield action
    else:
        yield command


def _write_targets(command: _Invocation) -> set[str]:
    """Check the actual targets of redirections and writing programs before the older split loses quotes."""
    targets = {path for op, path in command.redirects if ">" in op and path}
    for writer in _writer_commands(command):
        words, head = writer.words, writer.head
        for i in range(head, len(words)):
            name = _basename(words[i])
            if name in _WRITE_VERBS and _command_position(words, i, head=head, options=writer.options):
                targets.update(_write_operands(name, words[i + 1:]))
                break
    for path in list(targets):
        if _BRACE_GROUP_RE.search(getattr(path, "raw", path)):
            targets.update(_expand_braces(path).split())
    return targets


# Check each possible program in one working folder. Both modes protect the
# filesystem. Connected mode makes its own org decision in connected_routes.
# What a web request shows of itself: whether it can change something, and whether the
# host it goes to stands in the command. A variable, another command's output, a config
# file or a list of addresses is filled in after the gate has read the line, so an org
# address in it is never seen (docs/ai-access.md, "What the gate cannot see").
_CURL_LETTERS = frozenset("AbcCdDeEFHKmoPQrtTuUwxXyYz")
_CURL_VALUES = tuple("""abstract-unix-socket alt-svc aws-sigv4 cacert capath cert cert-type ciphers config
    connect-timeout connect-to continue-at cookie cookie-jar create-file-mode crlfile curves data data-ascii
    data-binary data-raw data-urlencode delegation dns-interface dns-ipv4-addr dns-ipv6-addr dns-servers doh-url
    dump-header ech egd-file engine etag-compare etag-save expect100-timeout form form-string ftp-account
    ftp-alternative-to-user ftp-method ftp-port ftp-ssl-ccc-mode happy-eyeballs-timeout-ms haproxy-clientip header
    hostpubmd5 hostpubsha256 hsts interface ip-tos ipfs-gateway json keepalive-cnt keepalive-time key key-type krb
    libcurl limit-rate local-port login-options mail-auth mail-from mail-rcpt max-filesize max-redirs max-time
    netrc-file noproxy oauth2-bearer output output-dir parallel-max parallel-max-host pass pinnedpubkey preproxy
    proto proto-default proto-redir proxy proxy-cacert proxy-capath proxy-cert proxy-cert-type proxy-ciphers
    proxy-crlfile proxy-header proxy-key proxy-key-type proxy-pass proxy-pinnedpubkey proxy-service-name
    proxy-tls13-ciphers proxy-tlsauthtype proxy-tlspassword proxy-tlsuser proxy-user proxy1.0 pubkey quote
    random-file range rate referer request request-target resolve retry retry-delay retry-max-time sasl-authzid
    service-name sigalgs socks4 socks4a socks5 socks5-gssapi-service socks5-hostname speed-limit speed-time stderr
    telnet-option tftp-blksize time-cond tls-max tls13-ciphers tlsauthtype tlspassword tlsuser trace trace-ascii
    trace-config unix-socket upload-file upload-flags url url-query user user-agent variable vlan-priority
    write-out""".split())
_WGET_LETTERS = frozenset("aABDeiIloOPQRtTUwX")
_WGET_VALUES = tuple("""accept accept-regex append-output base bind-address body-data body-file ca-certificate
    ca-directory certificate certificate-type ciphers config connect-timeout crl-file cut-dirs default-page
    directory-prefix dns-servers dns-timeout domains exclude-directories exclude-domains execute follow-tags
    ftp-password ftp-user header hsts-file http-password http-user ignore-tags include-directories input-file level
    limit-rate load-cookies local-encoding max-redirect method output-document output-file password post-data
    post-file prefer-family private-key private-key-type progress proxy-password proxy-user quota read-timeout
    referer regex-type reject reject-regex rejected-log remote-encoding report-speed restrict-file-names
    save-cookies secure-protocol timeout tries use-askpass user user-agent wait waitretry warc-dedup warc-file
    warc-header warc-max-size warc-tempdir""".split())
_HTTPIE_LETTERS = frozenset("aAopPs")
_HTTPIE_VALUES = tuple("""auth auth-type bearer boundary cert cert-key cert-key-pass ciphers compress-level
    default-scheme format-options generate history-print http-version interface max-headers max-redirects output
    pretty print proxy raw resolve response-charset response-mime session session-read-only ssl
    style timeout unix-socket verify""".split())
_PS_WEB_SWITCHES = tuple("""allowinsecureredirect allowunencryptedauthentication disablekeepalive followrellink
    noproxy passthru preserveauthorizationonredirect preservehttpmethodonredirect proxyusedefaultcredentials resume
    skipcertificatecheck skipheadervalidation skiphttperrorcheck usebasicparsing usedefaultcredentials
    verbose""".split())
_PS_WEB_OPTION_RE = re.compile(r"-(?:met|meth|metho|method|uri|body|infile|custommethod)(?::.*)?", re.I | re.S)
_WEB_SCHEME_RE = re.compile(r"(?:[a-z][a-z0-9+.-]*://+|(?:https?|ftps?|wss?):/*)", re.I)
# A complete name with a common ending also counts when a variable follows it directly:
# `https://api.example.com$ENDPOINT` holds the path there.
_WEB_HOST_RE = re.compile(r"[A-Za-z0-9._-]+|\[[0-9A-Fa-f:.]+\]|(?:[A-Za-z0-9-]+\.)+(?:com|org|net|io|dev|edu|gov|ai)\$(?:\w+|\{\w+\})")
# `"$@"` and `"${LIST[@]}"` stand for any number of words, options included.
_WEB_MORE_WORDS_RE = re.compile(r"\$[@*]|\$\{[@*]|\$\{\w+\[[@*]\]")
_WEB_ONE_NAME_RE = re.compile(r"\$(?:\w+|\{[^}]*\})")
_SF_API_PATH_RE = re.compile(r"/services/(?:data|async|apexrest|soap|oauth2|wave)\b", re.I)
_READING_METHODS = {"get", "head", "options", "default"}
_SEVEN_ZIP = ("7z", "7za", "7zr", "7zz")                 # one program, as its own and p7zip's packages name it
WEB_READERS = {"curl": "curl", "wget": "wget", "wget2": "wget", "http": "httpie", "https": "httpie", "xh": "httpie",
               "xhs": "httpie", "curlie": "curlie", "invoke-webrequest": "powershell",
               "invoke-restmethod": "powershell", "iwr": "powershell", "irm": "powershell"}


class _WebRequest:
    """What one request says: its method, whether it sends a body, and its addresses."""

    def __init__(self):
        self.method: str | None = None
        self.body = self.query = self.implied = self.elsewhere = False
        self.addresses: list[str] = []

    def writes(self) -> bool:
        if self.elsewhere or any(_WEB_MORE_WORDS_RE.search(a) for a in self.addresses):
            return True
        unseen = [a for a in self.addresses if not _web_host_shown(a)]
        if self.method is None and len(unseen) > 1 and any(map(_WEB_ONE_NAME_RE.fullmatch, unseen)):
            return True                               # `curl $OPTIONS "$ADDRESS"`: the first may hold the method
        if self.method is not None:
            return self.method.strip("'\"").casefold() not in _READING_METHODS
        return self.implied or (self.body and not self.query)

    def hidden(self) -> bool:
        return self.elsewhere or not self.addresses or not all(map(_web_host_shown, self.addresses))


def _web_host_shown(address: str) -> bool:
    """The host of this address stands in the command as plain characters. What follows it
    (a port, a path, a query) may be filled in."""
    address = address.strip("'\"")
    if address[:5].casefold() == "file:":
        return True
    if address.startswith("://"):
        address = address[3:]
    rest = _WEB_SCHEME_RE.sub("", address, count=1) if _WEB_SCHEME_RE.match(address) else address
    host = re.split(r"[/?#\\]", rest, maxsplit=1)[0].rsplit("@", 1)[-1]
    if host.startswith(":") and rest == address:
        return True                                   # HTTPie's `:3000/path` is this computer
    host = re.sub(r":[^\]]*\Z", "", host) if host.startswith("[") else host.partition(":")[0]
    return _WEB_HOST_RE.fullmatch(host) is not None


# Complete options without a value whose name also begins a longer one that takes a value.
_WEB_SWITCHES = frozenset("compress cookies crlf get head hsts keepalive netrc parallel proxy ssl".split())


def _web_words(args: list[str], letters: frozenset, values: tuple):
    """(option name or "", value) for each option and each plain word of a web client's line.
    A long option may be shortened, as curl and wget allow."""
    i, plain = 0, False
    while i < len(args):
        word = args[i]
        i += 1
        if plain or not word.startswith("-") or word == "-":
            yield "", word
        elif word == "--":
            plain = True
        elif word.startswith("--"):
            name, joined, value = word[2:].partition("=")
            expand = name.startswith("expand-")
            name = name[7:] if expand else name
            full = name if name in values else "" if name in _WEB_SWITCHES else next(
                (v for v in values if v.startswith(name)), "")
            if full and not joined:
                value, i = (args[i] if i < len(args) else ""), i + 1
            # curl fills `{{NAME}}` in the value of an `--expand-` option
            yield full or name, "$" if expand and "{{" in value else value
        else:
            for at, letter in enumerate(word[1:], 2):
                if letter in letters:
                    value = word[at:]
                    if not value:
                        value, i = (args[i] if i < len(args) else ""), i + 1
                    yield letter, value
                    break
                yield letter, ""


def _curl_requests(args: list[str]) -> list[_WebRequest]:
    now = _WebRequest()
    found = [now]
    for name, value in _web_words(args, _CURL_LETTERS, _CURL_VALUES):
        if name in ("", "url"):
            now.addresses.append("$" if name and value.startswith("@") else value)   # `--url @FILE` is a list
        elif name in ("X", "request"):
            now.method = value
        elif name in ("d", "F", "T", "json", "upload-file") or re.match(r"(?:data|form)(?:-|\Z)(?!escape)", name):
            now.body = True
        elif name in ("G", "get", "I", "head"):
            now.query = True
        elif name in ("K", "config"):
            now.elsewhere = True
        elif name == "connect-to" and re.search(r"[$`]", value):
            now.addresses.append("$")
        elif "$" in name or "`" in name:
            now.implied = True
        elif name in (":", "next"):
            now = _WebRequest()
            found.append(now)
    return found


def _wget_requests(args: list[str]) -> list[_WebRequest]:
    now = _WebRequest()
    for name, value in _web_words(args, _WGET_LETTERS, _WGET_VALUES):
        if name in ("e", "execute"):
            # a line of wget's start-up file: `-e method=DELETE`
            name, _, value = value.partition("=")
            name = name.strip().casefold().replace("_", "-")
            name = {"input": "input-file"}.get(name, name)
        if name == "":
            now.addresses.append(value)
        elif name == "method":
            now.method = value
        elif name in ("post-data", "post-file", "body-data", "body-file"):
            now.body = True
        elif name in ("i", "input-file"):
            now.addresses.append("$")
        elif name == "config":
            now.elsewhere = True
        elif "$" in name or "`" in name:
            now.implied = True
    return [now]


# FIELD@FILE and Header:@FILE of HTTPie, and what curl's --data-urlencode, --url-query and
# --variable take. In NAME=user@example.com the = comes first: no file.
_SENT_FILE = re.compile(r"(?:--[a-z-]+=)?(?![A-Za-z][A-Za-z0-9+.-]*://)[^-=@][^=@]*@([^;]+)")


def sent_file(program: str, word: str) -> list[str]:
    """The file a web request sends that stands behind a name in the same word, or none."""
    sent = _SENT_FILE.match(word) if WEB_READERS.get(program) in ("httpie", "curlie", "curl") else None
    return [sent[1]] if sent else []


def _httpie_requests(args: list[str]) -> list[_WebRequest]:
    now = _WebRequest()
    words = [value for name, value in _web_words(args, _HTTPIE_LETTERS, _HTTPIE_VALUES) if name == ""]
    if len(words) > 1 and re.fullmatch(r"[A-Za-z]+|\$\w+|\$\{\w+\}", words[0]):
        now.method = words.pop(0)
        if now.method.startswith("$"):
            now.addresses.append("$")                 # the method or the address: it cannot be told
    now.implied = True                                # with data, or text piped in, HTTPie posts
    now.addresses += words[:1]
    return [now] if now.addresses else []             # `src/http` as another program's last word


def _curlie_requests(args: list[str]) -> list[_WebRequest]:
    """curl's options, then HTTPie's words: METHOD ADDRESS ITEM..."""
    found = _curl_requests(args)
    for now in found:
        words = now.addresses
        if len(words) > 1 and re.fullmatch(r"[A-Za-z]+|\$\w+|\$\{\w+\}", words[0]):
            now.method = words.pop(0)
            if now.method.startswith("$"):
                words.insert(0, "$")
        now.implied = True
        now.addresses = words[:1]
    return [now for now in found if now.addresses or now.elsewhere]


def _powershell_requests(args: list[str]) -> list[_WebRequest]:
    now = _WebRequest()
    i = 0
    while i < len(args):
        word = args[i]
        i += 1
        if word.startswith("@"):
            now.elsewhere = True                      # a splatted table holds the address and the method
            continue
        if not re.match(r"-[A-Za-z]", word):
            if not now.addresses:
                now.addresses.append(word)
            continue
        name, joined, value = word[1:].partition(":")
        name = name.casefold()
        if any(switch.startswith(name) for switch in _PS_WEB_SWITCHES) and not "uri".startswith(name):
            continue
        if not joined:
            value, i = (args[i] if i < len(args) else ""), i + 1
        if "uri".startswith(name):
            now.addresses.insert(0, value)
        elif "method".startswith(name) or "custommethod".startswith(name):
            now.method = value
    return [now]


_READS_A_FILE_RE = re.compile(r"(?:\A|[\s;&|({])(?:source|\.|eval)\s")


def _set_once(text: str, name: str) -> bool:
    """The variable's name stands in the text once without a `$`: where it gets its value.
    `read NAME`, a loop, a second value or a sourced file could give it another."""
    named = re.findall(rf"(?<![\w$])(\$\{{)?{re.escape(name)}(?!\w)(:?=)?", text)
    return sum(not braces or bool(default) for braces, default in named) == 1 and not _READS_A_FILE_RE.search(text)


def _calls_web_client(toks: list[str]) -> bool:
    command = _invocation(toks)
    return command.head is not None and _basename(command.words[command.head]) in WEB_READERS


def web_request_hidden(name: str, args: list[str]) -> str:
    """Why this web request needs its address written out, or "": it can change something
    (another method than a read, a body, an upload), or it asks for a path of Salesforce's
    interface, and the host it goes to does not stand in the command."""
    kind = WEB_READERS.get(name)
    if kind is None:
        return ""
    if args and (args[0] in ("--help", "--version", "-V") or (args[0] == "-h" and kind != "httpie")):
        return ""                                     # HTTPie's -h shows only the headers of the answer
    requests = {"curl": _curl_requests, "wget": _wget_requests, "httpie": _httpie_requests,
                "curlie": _curlie_requests, "powershell": _powershell_requests}[kind](args)
    if kind in ("curl", "wget") and any(_PS_WEB_OPTION_RE.fullmatch(a) for a in args):
        requests += _powershell_requests(args)        # Windows PowerShell's own `curl` and `wget`
    for request in requests:
        if not request.hidden():
            continue
        if request.writes():
            return "can change data at an address the command does not show"
        if any(_SF_API_PATH_RE.search(a) for a in request.addresses):
            return "asks for a path of Salesforce's interface at an address the command does not show"
    return ""


class _CommandCheck(NamedTuple):
    clients: Path
    claude_dir: Path
    workspace: Path
    cwd: Path
    org_rules: bool
    copy: bool
    alone: bool

    def salesforce(self, name: str, args: list[str]) -> str:
        if _sf_is_help(args) or _sf_is_version(args):
            return ""
        shown = f"{name or 'sf'} {' '.join(args[:2])}"
        if self.org_rules:
            topic = _sf_topic(args)
            has_org = _sf_has_org_flag(args, topic)
            if has_org and topic[:1] == ("code-analyzer",):
                return (f"{shown} names an org (-o is --target-org, the org "
                        "its remote analysis engines reach). Run it without -o and --target-org for a local "
                        "analysis; -f/--output-file names the output file")
            if has_org or not _sf_is_local(args):
                return f"{shown} can reach a Salesforce org"
        if _sf_tree_reader_reaches(args, self.clients, self.cwd, self.workspace):
            return f"{shown} would read client context." + NARROW_PATH_HINT
        return ""

    def git(self, args: list[str], words: list[str]) -> str:
        if _git_reaches(args, self.clients, self.cwd, self.workspace):
            return "git grep or git diff over untracked files can read client context." + NARROW_PATH_HINT
        if _git_wipe_reaches(args, words, self.clients, self.claude_dir, self.cwd):
            return GIT_WIPE_REASON
        if _git_listing_reaches(args, self.clients, self.cwd):
            return GIT_LISTING_REASON
        if _git_patch_reason(args, self.workspace, self.cwd):
            return PATCH_REASON
        return _git_stage_reason(args, self.clients, self.claude_dir, self.cwd, self.workspace)

    def entry(self, name: str, args: list[str], first: bool) -> str:
        """The console script and its Python module share the same allowlist."""
        if not self.org_rules:
            if name == "torque" and args[:1] == ["check"]:
                return _check_connected_reason(args, self.clients, self.cwd, self.workspace)
            return ""
        if name != "torque":
            return _delegate_reason(name, args)
        return _torque_reason(args, self.workspace, self.cwd, self.copy, self.clients, self.alone and first)

    def python(self, rest: list[str], first: bool) -> str:
        module, after = _python_module(rest)
        if not module:
            return ""
        args = rest[after:]
        if self.org_rules and module in ("cumulusci", "cumulusci.cli.cci"):
            return _salesforce_tool_reason("cumulusci", args)
        if module in TORQUE_MAIN_MODULES:
            return self.entry("torque", args, first)
        if module == "pip":
            return _installer_reason("python -m pip", args)
        if self.org_rules and module == "webbrowser" and _salesforce_host(args):
            return "this opens a page of a Salesforce org or its login"
        if DELEGATE_MODULE_RE.match(module):
            return self.entry(f"python -m {module}", args, first)
        if module.startswith("torque.") and module not in TORQUE_HARMLESS_MODULES:
            return f"python -m {module} is not an allowed torque entry point"
        return ""

    def program(self, tokens: list[str], words: list[str], index: int, name: str) -> str:
        tok, args = words[index], words[index + 1:]
        if self.org_rules and name in _WEB_CLIENTS:
            if _salesforce_host(args):
                return "this web request reaches a Salesforce org or login host"
            # The second, rougher reading can cut a quoted body in pieces, so only the exact one counts.
            exact = any(hasattr(word, "raw") for word in words)
            hidden = web_request_hidden(name, args) if exact else ""
            if hidden:
                return (f"this web request {hidden}, and it could be an org. Write the address out "
                        "in the command (https://api.example.com/...); the path after the host can stay a variable")
        if self.org_rules and name in _OPENERS and _salesforce_host([a for a in args if not _SF_NEWS_RE.match(a)]):
            return "this opens a page of a Salesforce org or its login"
        if _is_sf_token(tok):
            return self.salesforce(name, args)
        if name in SALESFORCE_TOOLS:
            # Installing one runs nothing, and "force" is also an everyday word: that one counts
            # only where the program stands.
            named = _INSTALLS.intersection(words[:index]) or (
                (name == "force" or re.search(r"(?<!bin)[/\\]", tok)) and index != _invocation(tokens).head)
            return "" if named or not self.org_rules else _salesforce_tool_reason(name, args)
        if name == "git":
            return self.git(args, words)
        if _INSTALLER_RE.match(name) or name == "brew":
            return _installer_reason(name, args)
        if name in CONSOLE_SCRIPTS:
            first = index == 0 or (PY_LAUNCHER_RE.match(_basename(words[0])) is not None
                                   and _python_module(words[1:]) == (tok, index))
            return self.entry("torque" if CONSOLE_SCRIPTS[name] == "torque" else name, args, first)
        if PY_LAUNCHER_RE.match(name):
            return self.python(args, index == 0)
        if name == "patch":
            return _patch_reason(tokens, words, index, self.workspace, self.cwd)
        return self.filesystem(tok, name, args)

    def filesystem(self, tok: str, name: str, args: list[str]) -> str:
        clients, workspace, cwd = self.clients, self.workspace, self.cwd
        if name in _LINK_CHECKS:
            return LN_REASON if _LINK_CHECKS[name](args, clients, cwd, workspace) else ""
        if name in ("docker", "podman"):
            if any(_root_reaches(source, tree, cwd, workspace)
                   for source in _mount_sources(args) for tree in (clients, self.claude_dir)):
                return "this mount exposes client context or the hook configuration"
        elif name in ("chmod", "chown") and _recursive_permissions(args):
            if any(_root_reaches(path, tree, cwd, workspace)
                   for path in _removal_targets(name, args) for tree in (clients, self.claude_dir)):
                return "this recursive permission change includes client context or the hook configuration"
        elif name == "compress-archive":
            sources, _ = _compress_paths(args)
            if any(_root_reaches(source, clients, cwd, workspace) for source in sources):
                return "this archive can include client context." + NARROW_PATH_HINT
        elif name == "unzip" or name in _SEVEN_ZIP:
            packed = [a for a in args if not a.startswith("-")]
            if name in _SEVEN_ZIP and packed[:1] and packed[0].casefold() in ("a", "u"):
                included = [m[1] for a in args if (m := re.match(r"-i[rR]?[-0]?!(.+)", a))]
                sources = packed[2:] + included or ["."]
                if any(re.fullmatch(r"-[rR]0?", a) for a in args):      # a pattern is looked for in every folder
                    sources += [os.path.dirname(source) or "." for source in sources if _has_glob_char(source)]
                if any(_root_reaches(source, clients, cwd, workspace) for source in sources):
                    return _RECURSIVE_REASON
            roots, _ = _zip_outputs(name, args)
            if any(not d or _root_reaches(d, clients, cwd, workspace) for d in roots):
                return EXTRACT_REASON
        elif name == "ditto":
            return _ditto_reason(args, clients, cwd, workspace)
        elif name in TAR_HEADS:
            reason = _tar_extract_reason(args, clients, cwd)
            if reason:
                return reason
            operands = _tar_operands(args, cwd)
            if operands is None or any(_root_reaches(raw, clients, base, workspace) for raw, base in operands):
                return _RECURSIVE_REASON
        elif _is_recursive_search(tok, args) and _recursive_search_reaches(name, args, clients, cwd, workspace):
            return _RECURSIVE_REASON
        return ""

    def paths(self, tokens: list[str], words: list[str], name: str, writes: set[str]) -> str:
        for tok in _removal_operands(words):
            if any(_holds_gate(path) for path in _token_paths(tok, self.cwd)[0]):
                return ("this command would remove or replace the environment that holds the Torque gate "
                        "or the hook's Python")
        for tok in dict.fromkeys([*tokens, *writes]):
            if tok not in writes and (_data_option(name, tok) or re.fullmatch(r"[^/\\]*\w\[clients\][^/\\]*", tok)):
                continue
            for part in (tok, *_attached_values(tok), *_embedded_paths(tok), *sent_file(name, tok)):
                reason = _token_reason(part, self.clients, self.claude_dir, self.workspace, self.cwd, tok in writes)
                if reason:
                    if _has_glob_char(_token_operand(tok) or tok):
                        return (f"the glob {tok} expands to paths that include client context, the hook "
                                "configuration or the Torque installation." + NARROW_PATH_HINT)
                    return reason
        if name in ("rm", "mv"):
            for tok in _removal_operands(words):
                # A target only the shell knows has a rule of its own (_unknown_target).
                if not _PARAM_RE.search(re.sub(r"\$(?:PWD\b|\{PWD\})", "", tok)) and any(
                        _root_reaches(tok, tree, self.cwd, self.workspace) for tree in (self.clients, self.claude_dir)):
                    return "this command would remove or move the whole workspace, or client context in it"
        return ""


_LINK_CHECKS = {"ln": _ln_reaches, "mklink": _mklink_reaches, "new-item": _new_item_reaches}
_RECURSIVE_REASON = "this command can search client context recursively." + NARROW_PATH_HINT


def _block_command(toks: list[str], clients: Path, claude_dir: Path, workspace: Path, cwd: Path,
                   org_rules: bool = True, copy: bool = False, alone: bool = False, line: _Line = _Line(),
                   actual: bool = True, work: _CommandWork | None = None) -> str:
    """Check candidate programs first, then paths in every word, including data arguments."""
    command = _invocation(toks)
    words, program = command.words, command.head
    program_name = _basename(words[program]) if program is not None else ""
    writes = command.writes if actual else set()
    for target in writes:
        if _glob_targets_root(_token_operand(target) or target, workspace, cwd):
            return ("this command uses a glob at the workspace root that could remove or "
                    "overwrite workspace.json or the hook configuration")
    if _is_git_rm_cached_of_clients(toks, words, clients, cwd):
        # The way out of a tracked clients/: it only removes index entries.
        return ""
    check = _CommandCheck(clients, claude_dir, workspace, cwd, org_rules, copy, alone)
    git_paths = []
    for i, tok in enumerate(words):
        if tok.startswith(("GIT_DIR=", "GIT_WORK_TREE=", "GIT_COMMON_DIR=", "GIT_INDEX_FILE=")):
            git_paths.append(tok.partition("=")[2])
        base = _basename(tok)
        if (base not in _CHECKED_PROGRAMS and not (base in _OPENERS and i <= (program or 0)) and not _is_sf_token(tok) and not PY_LAUNCHER_RE.match(base)
                and not _INSTALLER_RE.match(base) and not _GIT_CORE_PROGRAM_RE.match(base)):
            continue
        if base in SALESFORCE_TOOLS and (not actual or "://" in tok):
            continue                    # a name in a text or an address calls nothing
        if _GIT_CORE_PROGRAM_RE.match(base) and re.search(r"[/\\]", tok):
            return ("git's own programs (git-add, git-diff, ...) run from the git-core directory skip the "
                    "checks on git; use git")
        if base == "git" and (git_paths or (i + 1 < len(words) and words[i + 1].startswith("-"))):
            reason = _git_location_reason(words[i + 1:], git_paths, workspace, cwd)
            if reason:
                return reason
        if not _command_position(words, i, line, program or 0, command.options):
            continue
        if work is not None and i > (program or 0):
            work.recheck(len(words) - i - 1)
        reason = check.program(toks, words, i, base)
        if reason:
            return reason
    return check.paths(toks, words, program_name, writes)


_GIT_CORE_PROGRAM_RE = re.compile(r"^git-[a-z0-9][a-z0-9-]*$")
_GIT_RM_OPTIONS = {"--cached", "-r", "-q", "--quiet", "-f", "--force", "--ignore-unmatch", "-rf", "-fr", "--"}


def _is_git_rm_cached_of_clients(toks: list[str], words: list[str], clients: Path, cwd: Path) -> bool:
    """`git rm --cached [-r -q -f] PATHS` where every path is under clients/ and
    nothing else is on the line."""
    if toks != words or len(words) < 4 or _basename(words[0]) != "git" or words[1] != "rm":
        return False
    args = words[2:]
    options = [t for t in args if t.startswith("-")]
    paths = [t for t in args if not t.startswith("-")]
    if "--cached" not in options or not set(options) <= _GIT_RM_OPTIONS or not paths:
        return False
    if any(_has_glob_char(p) or p.startswith(":") for p in paths):
        return False
    try:
        return all(_is_within(_resolve(cwd, p), clients) for p in paths)
    except (OSError, ValueError):
        return False


def _git_location_reason(rest: list[str], git_paths: list[str], workspace: Path, cwd: Path) -> str:
    """git run against another repository or work tree (-C, --git-dir, --work-tree,
    -c core.worktree=, GIT_DIR=, GIT_WORK_TREE=) must stay inside project/: the
    gate's checks read the workspace's own repository."""
    targets = [(value, cwd) for value in git_paths]
    base = cwd
    j = 0
    while j < len(rest):
        tok = rest[j]
        name, eq, value = tok.partition("=")
        if tok == "-C" and j + 1 < len(rest):
            targets.append((rest[j + 1], base))
            try:
                base = _resolve(base, rest[j + 1])
            except (OSError, ValueError):
                return "git -C with a directory the gate cannot resolve"
            j += 2
            continue
        if name in ("--git-dir", "--work-tree"):
            if not eq:
                value = rest[j + 1] if j + 1 < len(rest) else ""
                j += 1
            targets.append((value, base))
        elif tok == "-c" and j + 1 < len(rest):
            key, _, val = rest[j + 1].partition("=")
            if key.casefold() == "core.worktree":
                targets.append((val, base))
            j += 1
        elif not tok.startswith("-"):
            break
        j += 1
    for raw, where in targets:
        if not raw or "$" in raw or "`" in raw:
            return "git pointed at a repository or work tree the gate cannot resolve"
        try:
            target = _resolve(where, raw)
        except (OSError, ValueError):
            return "git pointed at a repository or work tree the gate cannot resolve"
        if not _is_within(target, _resolve(workspace, "project")):
            return ("git -C, --git-dir, --work-tree, core.worktree, GIT_DIR and GIT_WORK_TREE must stay inside "
                    "project/ in this mode. Run git from the directory instead")
    return ""


def _env_cwds(toks: list[str], current: list[Path], workspace: Path) -> list[Path]:
    """Keep the starting folder and every directory named by env -C. A wrapper
    changes where its arguments run, never the next command's directory."""
    bases = list(current)
    depth = 0
    for i, tok in enumerate(toks):
        if _basename(tok) != "env":
            continue
        for name, value in _options(toks[i + 1:], "CuSPa", ("--chdir", "--unset", "--split-string", "--argv0")):
            if name == "-C" or _is_long_flag(name, "--chdir", 3):
                depth += 1
                if depth > MAX_COMMAND_DEPTH:
                    raise _Unreadable("too many nested directory changes")
                if not value or "$" in value or "`" in value:
                    _add_cwds(bases, _widened_cwds(bases, current, workspace))
                else:
                    _add_cwds(bases, _next_cwds(bases, value))
            elif not name and value != "-" and not _ASSIGN_RE.match(value):
                break
    return bases


# Commands that delete, move away, lock or recreate what their arguments name.
_REMOVE_VERBS = {"rm", "rmdir", "unlink", "shred", "truncate", "mv", "chmod", "chown", "virtualenv"}
_REMOVE_OPTIONS = {"mv": ("tS", ("--target-directory", "--suffix")),
                   "shred": ("ns", ("--iterations", "--size", "--random-source")),
                   "truncate": ("rs", ("--reference", "--size")),
                   "chmod": ("", ("--reference",)), "chown": ("", ("--reference", "--from"))}


def _removal_targets(name: str, args: list[str]) -> list[str]:
    """Skip option values, the mode or owner, and a move's destination."""
    short, long = _REMOVE_OPTIONS.get(name, ("", ()))
    options = list(_options(args, short, long))
    paths = [value for option, value in options if not option]
    if name == "mv":
        into = any(flag == "-t" or _is_long_flag(flag, "--target-directory", 3) for flag, _ in options)
        return paths if into else paths[:-1]
    if name == "chmod" and any(re.fullmatch(r"-[rwxXstugo]+", arg) for arg in args):
        return paths  # A symbolic mode such as -w was consumed as an option.
    if name in ("chmod", "chown") and not any(_is_long_flag(f, "--reference", 4) for f, _ in options):
        return paths[1:] if len(paths) > 1 else paths
    return paths


def _removal_operands(words: list[str]) -> list[str]:
    """The words a removing command acts on (for mv, its sources): rm, rmdir,
    unlink, shred, truncate, mv, chmod, chown, find -delete/-exec, and
    recreating a virtual environment (python -m venv, virtualenv, uv venv)."""
    for i, tok in enumerate(words):
        name = _basename(tok)
        if name in _REMOVE_VERBS:
            return _removal_targets(name, words[i + 1:])
        if ((name == "find" and any(t in ("-delete", "-exec", "-execdir") for t in words[i + 1:]))
                or (name == "uv" and "venv" in words[i + 1:])):
            return [t for t in words[i + 1:] if not t.startswith("-")]
        if PY_LAUNCHER_RE.match(name):
            module, after = _python_module(words[i + 1:])
            if module in ("venv", "virtualenv"):
                return [t for t in words[i + 1 + after:] if not t.startswith("-")]
    return []


def _holds_gate(path: Path) -> bool:
    """True when path is the installed torque package, the hook interpreter's
    site-packages, scripts folder or binary, or a folder containing any of them."""
    always, writes = _interpreter_paths()
    return any(_is_within(protected, path) for protected in (_package_dir(), *always, *writes))


def _attached_values(tok: str) -> list[str]:
    """What a short option can carry in its own word (curl -Tfile, sort -uofile). Which letter
    takes a value differs from program to program, so the word is read from each of the first
    letters on."""
    named = re.match(r"-[A-Za-z]{2,}:(?=.)", tok)         # PowerShell's -LiteralPath:FILE
    long = [tok[named.end():]] if named else []
    if not re.match(r"-[A-Za-z]", tok) or "=" in tok:
        return long
    return long + [tok[start:] for start in range(2, min(len(tok), 7))]


def _token_reason(tok: str, clients: Path, claude_dir: Path, workspace: Path, cwd: Path, write: bool) -> str:
    """Why a token is blocked, or "". Only an actual write target has write=True."""
    if _targets_guarded_file(tok):
        return "this command targets workspace.json, the hook configuration, or consent and approval records"
    # Unknowns can stand for the workspace even when connected mode protects
    # only a single client. Try the same folders for .claude and clients.
    paths, roots = _token_paths(tok, cwd)
    variants, trees = _token_paths(tok, cwd, workspace)
    if any(_targets_guarded_file(p.as_posix()) for p in paths):
        return "this command targets workspace.json, the hook configuration, or consent and approval records"
    all_paths = paths if variants is paths else itertools.chain(paths, variants)
    all_roots = roots if trees is roots else itertools.chain(roots, trees)
    if any(_in_guarded_tree(p, claude_dir) for p in all_paths) or any(_reaches(r, claude_dir) for r in all_roots):
        return "this command targets the .claude hook configuration directory"
    if write and tok:
        # Protect the directory itself. Skills and worker roles inside remain editable.
        agents = _cf(os.path.realpath(str(workspace / ".agents")))
        if any(_cf(str(p)) == agents for p in paths):
            return "this command targets the .agents folder, which holds the Antigravity hook configuration"
    if _TORQUE_INSTALL_RE.search(tok) or any(_is_within(p, _package_dir()) for p in paths):
        return "this command targets the installed Torque package that enforces this mode"
    if any(_in_guarded_tree(p, clients) for p in variants) or any(_reaches(r, clients) for r in trees):
        return "this command reaches client context"
    if any(_in_interpreter(p, write) for p in paths):
        return "this command targets the Python installation that runs the build-only mode hook"
    if write and any(_is_shadow_path(p, workspace) for p in paths):
        return ("this command writes a torque package, torque.py, a .pth file or a "
                "sitecustomize/usercustomize module, which could replace the hook's gate")
    return ""


def _expand_braces(command: str) -> str:
    """Expand prefix{a,b}suffix words into separate words, as the shell would,
    before the segment splitter (which also splits on { and }) tears them apart."""
    for _ in range(8):
        expanded = _expand_braces_once(command)
        if expanded == command:
            break
        command = expanded
    if _BRACE_GROUP_RE.search(command):
        raise _Unreadable("too many nested brace expansions")
    return command


def _expand_braces_once(command: str) -> str:
    """One left-to-right pass: each {a,b} group with the run of word characters
    before it (back to the end of the previous expanded word) and after it. This
    gives the same result as matching prefix{a,b}suffix with one regular
    expression, in linear time: each character is scanned a bounded number of times."""
    out: list[str] = []
    pos = total = 0
    size = len(command)
    for match in _BRACE_GROUP_RE.finditer(command):
        if match.start() < pos:
            continue
        start = match.start()
        while start > pos and command[start - 1] not in _BRACE_WORD_STOP:
            start -= 1
        end = match.end()
        while end < size and command[end] not in _BRACE_WORD_STOP:
            end += 1
        prefix, suffix = command[start:match.start()], command[match.end():end]
        # Check the size before copying a long prefix once per alternative.
        choices = match.group(1)
        total += start - pos + len(choices) + (1 + choices.count(",")) * (len(prefix) + len(suffix))
        if total > MAX_EXPANDED_CHARS:
            raise _Unreadable(f"brace expansion makes this command longer than {MAX_EXPANDED_CHARS:,} characters")
        out.append(command[pos:start])
        out.append(" ".join(prefix + alt + suffix for alt in choices.split(",")))
        pos = end
    if not out:
        return command
    out.append(command[pos:])
    return "".join(out)


def _segments_with_separators(command: str) -> list[tuple[list[str], str]]:
    """Split command into (tokens, separator that follows) pairs. A segment
    with no words is kept so its separator still counts."""
    parts = _SPLIT_KEEP_RE.split(command)
    out: list[tuple[list[str], str]] = []
    for idx in range(0, len(parts), 2):
        text = parts[idx].strip()
        sep = parts[idx + 1] if idx + 1 < len(parts) else ""
        toks: list[str] = []
        if text:
            try:
                toks = shlex.split(text, posix=True)
            except ValueError:
                # Unbalanced quotes: the naive splitter cut inside a quoted
                # string. Keep the words, without their stray quote marks.
                toks = [t.strip("'\"") for t in text.split()]
                toks = [t for t in toks if t]
        out.append((_split_attached_redirections(toks), sep))
    return out


def _cd_target(toks: list[str]) -> str | None:
    """For a cd/pushd/popd segment (also after `builtin`, `command` or NAME=value
    prefixes), the directory it changes to ("~" for a bare cd), or "" when that
    directory cannot be known here. None when the segment is not a directory change."""
    j = 0
    while j < len(toks) and (toks[j] in _CD_PREFIXES or toks[j] in _SHELL_KEYWORDS or _ASSIGN_RE.match(toks[j])):
        j += 1
    words = _without_redirections(toks[j:])
    if not words or words[0] not in _CD_HEADS:
        return None
    args = [t for t in words[1:] if not (t.startswith("-") and t != "-")]
    if words[0] == "popd" or (words[0] == "pushd" and not args):
        # popd, and a bare pushd (which swaps the top two stack entries).
        return ""
    if not args:
        return "~"
    target = args[0]
    if len(args) > 1:
        return ""                       # zsh: cd OLD NEW puts NEW in the place of OLD in the current path
    if target == "-" or target.startswith("+") or "$" in target or "`" in target:
        # cd -, pushd +N, or a runtime-built target.
        return ""
    if target.startswith("~") and not (target == "~" or target.startswith("~/")):
        # ~- (OLDPWD), ~+ (PWD), ~user and zsh's ~N directory stack entries.
        return ""
    return target


def _widened_cwds(seen: list[Path], start: list[Path], workspace: Path) -> list[Path]:
    """Every directory the shell could be in after a cd to an unknown target:
    each one seen so far, each starting directory and its parents (which include
    the workspace root and every directory between), and the workspace root's
    own parents."""
    out = list(seen)
    for base in [*start, workspace]:
        out.extend([base, *base.parents])
    return list(dict.fromkeys(out))


def _possible_cwds(toks: list[str], cwds: list[Path]) -> list[Path]:
    """Extra words can be a comment, PowerShell options or zsh's `cd OLD NEW`.
    Keep both the plain folder and the substituted path."""
    words = [t for t in _without_redirections(toks) if not t.startswith("-")]
    at = next((i for i, word in enumerate(words) if word in _CD_HEADS), len(words))
    args = words[at + 1:]
    extra = _next_cwds(cwds, args[0]) if len(args) > 1 and "$" not in args[0] else []
    if len(args) == 2 and words[at] == "cd" and args[0]:
        extra.extend(Path(str(base).replace(*args, 1)) for base in cwds)
    return extra


def _next_cwds(cwds: list[Path], target: str) -> list[Path]:
    out: list[Path] = []
    for base in cwds:
        try:
            out.append(_resolve(base, target))
        except (OSError, ValueError):
            continue
        matches, _ = _glob_paths(target, base)
        out.extend(matches)
    return out


def _add_cwds(pool: list[Path], extra: list[Path]) -> list[Path]:
    for c in extra:
        if c not in pool:
            if len(pool) >= _MAX_CWDS:
                raise _Unreadable("this command has too many possible working folders")
            pool.append(c)
    return pool


def _one_command(command: str, tool_name: str) -> bool:
    """True when the call is one simple command, as connected mode reads it
    (connected_routes.is_simple: no chaining, pipe, redirection, substitution or line
    end; for PowerShell, in every reading). Only a call that holds `check` is read: no
    other allowance asks. Any error reads as not one command."""
    if "check" not in command.casefold():
        return False
    try:
        from .connected_routes import is_simple
        return bool(is_simple(command, tool_name))
    except Exception:  # noqa: BLE001 - fail closed: the narrow allowance then does not apply
        return False


# Resolve only values that can change the decision. Unknown program names,
# selected subcommands and destructive paths can stop a real command here.
# Ordinary arguments and paths used for a single read keep the usual path checks.
_WEB_CLIENTS = set(WEB_READERS) | {"aria2c"}
# What opens an address in the consultant's own browser, where an org may be signed in.
_OPENERS = {"open", "xdg-open", "start", "start-process", "saps", "explorer", "wslview", "cygstart", "sensible-browser",
            "google-chrome", "google-chrome-stable", "google chrome", "chrome", "chromium", "chromium-browser", "firefox",
            "msedge", "microsoft-edge", "microsoft edge", "brave-browser", "brave browser", "safari"}
# Two more of Salesforce's public pages: the service status and the ideas board.
_SF_NEWS_RE = re.compile(r"(?:https?://)?(?:trust|ideas)\.salesforce\.com(?=[/?#]|\Z)", re.I)
_CHECKED_PROGRAMS = (_WEB_CLIENTS | SALESFORCE_TOOLS | ALWAYS_RECURSIVE_HEADS | GREP_HEADS | RECURSIVE_COPY_HEADS | TAR_HEADS
                     | set(CONSOLE_SCRIPTS) | {"git", "brew", "ln", "mklink", "new-item", "docker", "podman",
                                             "chmod", "chown", "patch", "unzip", *_SEVEN_ZIP, "compress-archive",
                                             "ditto", "ls", "diff", "eza", "du", "where", "robocopy", "xcopy"})
_ASSIGNERS = {"export", "local", "readonly", "declare", "typeset"}
_RUN_TEXT_FLAGS = {"-c", "-e", "-r", "--command", "--eval", "--call", "-command", "/c"}
_COMMAND_TOPICS = {key[0] for key in SF_LOCAL_COMMANDS | SF_CODE_ANALYZER} | TORQUE_ALLOWED | {
    "org", "auth", "force", "data", "package", "package1", "api", "alias", "deploy", "retrieve", "limits",
    "sobject", "user", "env", "project", "workspace", "client", "context", "launch", "check", "qa", "lesson",
    "approval", "consent", "guarded", "revert", "recover", "browser", "advisory", "logs", "initiative", "engagement"}


_ORG_TOPICS = frozenset("""agent alias apex api auth cmdt community data deploy flow force lightning limits logic org
    package package1 project retrieve schema sobject user""".split())
_ORG_ACTIONS = frozenset("""assign bulk create delete deploy describe display export generate get import install limits
    list login logout metadata open preview query refresh request resume retrieve run search set snapshot tail test
    uninstall unset update upsert version""".split())


def _org_words(args: list[str]) -> bool:
    """`org list`, `data query`, `force:org:list` or words with `--target-org`: a Salesforce
    CLI line without its first word."""
    topic, colon, _ = "".join(args[:1]).casefold().partition(":")
    return topic in _ORG_TOPICS and (bool(colon) or "".join(args[1:2]).casefold() in _ORG_ACTIONS
                                     or any(re.match(r"-o|-u\Z|--target", w) for w in args[1:]))


def _program(words: list[str]) -> int | None:
    """Locate the program after assignments and launchers, as for inline code."""
    return _exec_index([(w, w) for w in words])[0]


def _set_values(known: dict[str, str], words: list[str]) -> None:
    """Remember only direct assignments, not a NAME=value argument or temporary environment."""
    args = words[1:] if words and words[0] in _ASSIGNERS else words
    if not args or not all(_ASSIGN_RE.match(word) for word in args):
        return
    for word in args:
        name, _, value = word.partition("=")
        value = _filled_word(value, known)
        literal = re.sub(r"^\$TMPDIR(?=/|$)", "tmp", value)
        if value and _PLAIN_VALUE_RE.fullmatch(literal.replace(" ", "")):
            known[name] = value
        else:
            known.pop(name, None)


def _filled_word(word: str, known: dict[str, str]) -> str:
    if not known or "$" not in word:
        return word
    value = _PARAM_RE.sub(lambda m: known.get(m[0][1:].strip("{}"), m[0]), word)
    if len(value) > MAX_INPUT_CHARS:
        raise _Unreadable("a variable makes a word too long to check")
    if value == word:
        return word
    if "$" not in getattr(word, "raw", "$"):
        value = _QuotedValue(value)
        value.raw = word.raw
    return value


class _QuotedValue(str):
    """A quoted word whose variables are filled in: `raw` still says that all of it stood in quotes."""
    quoted = True


def _shell_script(arguments: list[str]) -> str | None:
    """The script name, '-' for standard input, or None for -c or syntax checking."""
    args = iter(arguments)
    script, noexec, stdin = "-", False, False
    for arg in args:
        if arg in ("-o", "-O", "--init-file", "--rcfile"):
            next(args, None)
        elif arg.startswith("--command") or _short_flag_has(arg, "c"):
            return None
        elif arg == "--":
            script = next(args, "-")
            break
        elif arg == "-" or not arg.startswith(("-", "+")):
            script = arg
            break
        elif not arg.startswith("--"):
            if "n" in arg:
                noexec = arg[0] == "-"
            if "s" in arg:
                stdin = arg[0] == "-"
    return None if noexec else "-" if stdin else script


def _reads_stdin(command: _Invocation) -> bool:
    words, head = command.words, command.head
    return (head is not None and _is_shell(words[head])
            and _shell_script(words[head + 1:]) in ("-", "/dev/stdin"))


def _runs_output(toks: list[str]) -> bool:
    """A pipeline can also supply the argument of sh -c or a makefile on stdin."""
    command = _invocation(toks)
    words, head = command.words, command.head
    if head is None:
        return False
    if _is_shell(words[head]) and any(_basename(w) == "xargs" for w in words[:head]):
        return True
    if _basename(words[head]) in ("at", "batch"):
        return True
    if _basename(words[head]) == "ssh":
        # With no command of its own, the shell on the other computer reads the input.
        return sum(not flag for flag, _ in _options(words[head + 1:], "BbcDEeFIiJLlmOopQRSWw", ())) == 1
    if _basename(words[head]) in ("make", "gmake"):
        return any(w in ("-f-", "--file=-", "--makefile=-") or
                   (w in ("-f", "--file", "--makefile") and words[i + 1:i + 2] == ["-"])
                   for i, w in enumerate(words))
    return _reads_stdin(command)


_UNKNOWN_INPUT = "the gate cannot read what this program sends to the shell. Save it to a file, read it, then run the file"


# The five time fields of a crontab line, or @daily, before its command.
_SCHEDULE_RE = re.compile(r"(?m)^\s*(?:@\w+|[\d*][\d*/,-]*(?:\s+[\w*/,-]+){4})\s+")


# Editors that take their commands from their input when no terminal is there.
_LINE_EDITORS = {"ed", "red", "ex", "vim"}


def _editor_input(name: str, args: list[str], text: str):
    """What an editor hands to the shell from its input: the rest of a line after a ! that can start
    a command (`!ls`, `r !ls`, `1,$w !sort`). Every other line is the editor's own or text to insert."""
    if name == "vim" and "-" in args:
        return          # `vim -` opens its input as a text
    for line in text.split("\n"):
        for start in [m.end() for m, _ in zip(_VIM_SHELL.finditer(line), range(_VIM_SHELL_MOST))]:
            yield _Sentence(_without_client_names(line[start:]))


def _takes_schedule(toks: list[str]) -> bool:
    """crontab reads its lines from the pipe when it names no file."""
    command = _invocation(toks)
    words, head = command.words, command.head
    return head is not None and _basename(words[head]) == "crontab" and words[-1] in (words[head], "-")


def _unknown_input(toks: list[str]) -> bool:
    command = _invocation(toks)
    words, at = command.words, command.head
    if at is None:
        return True
    sender = _basename(words[at])
    if sender == "cat":
        files = [w for w in words[at + 1:] if not w.startswith("-") or w == "-"]
        return not files or any(w in ("-", "/dev/stdin", "$0") or _OUTPUT_WORD.fullmatch(w) for w in files)
    return sender not in _PRINTERS


def _unknown_target(target: str) -> bool:
    # A shell basename expansion cannot insert a slash. Keep a fixed part of
    # that component too, so it cannot become ".." or a protected folder.
    path = re.sub(r"\$(?:PWD\b|\{PWD\})", "", re.sub(r"\$(?:TMPDIR\b|\{TMPDIR\})", "/tmp", target))
    path = path.replace("$$", "0")                    # this shell's number
    fixed = re.fullmatch(r"([^$]*)/([\w.-]+)\$\{\w+##\*/\}", path)
    protected = ("..", "clients", ".claude", ".agents", "workspace.json")
    if fixed and not any(word.startswith(fixed[2].casefold()) for word in protected):
        return False
    # `"report-$DAY.csv"`: a folder called `report-` would have to exist to climb out of it, and
    # an empty value names no folder of the project. Without the quotes the value can bring
    # more names.
    begun = "$" not in getattr(target, "raw", "$") and re.match(
        r"((?:(?:/private)?(?:/var)?/tmp/+)?(?:[\w.-]+/)*)([\w.-]{2,}[-_.])\$[^/]*\Z", path)
    if begun and "../" not in begun[1] and not any(word.startswith(begun[2].casefold()) for word in protected):
        return False
    return bool(_PARAM_RE.search(path))


_XARGS_SHORT_VALUES = "ILnPsdEa"
_XARGS_LONG_VALUES = ("--max-args", "--max-procs", "--delimiter", "--max-lines", "--max-chars", "--arg-file")


def _xargs_replacement(prefix: list[str]) -> tuple[str | None, bool]:
    """The -I/-i marker (empty for appended arguments) and whether xargs reads the pipe."""
    for i, word in enumerate(prefix):
        if _basename(word) != "xargs":
            continue
        marker, pipe = "", True
        for flag, value in _options(prefix[i + 1:], _XARGS_SHORT_VALUES, _XARGS_LONG_VALUES, attached="i"):
            if flag == "-I":
                marker = value
            elif flag in ("-i", "--replace"):
                marker = value or "{}"
            elif flag in ("-a", "--arg-file"):
                pipe = False
            if not flag:
                break
        return marker, pipe
    return None, False


def _scoped_relative(path: str) -> bool:
    path = path.removeprefix("./").rstrip("/")
    return bool(re.fullmatch(r"[\w.-]+(?:/[\w.-]+)*", path) and not {".", ".."}.intersection(path.split("/")))


def _xargs_source(previous: list[str] | None) -> str:
    """A listing may supply scoped paths, single names, or arbitrary text. Only the first two help."""
    words = _without_redirections(previous or [])
    if not words:
        return ""
    name, args = _basename(words[0]), words[1:]
    if name == "find":
        if _FIND_EXEC.intersection(args) or any(a in ("-printf", "-fprintf", "-ls", "-fls") for a in args):
            return ""
        paths = list(itertools.takewhile(lambda a: not a.startswith("-"), args))
    elif name == "git" and args[:1] == ["ls-files"]:
        paths = [a for a in args[1:] if not a.startswith("-")]
        if any(a.startswith("-") and a not in ("--", "--deleted", "--cached", "--modified")
               and not re.fullmatch("-[dcmz]+", a) for a in args[1:]):
            return ""
    elif name == "ls":
        paths = [a for a in args if a not in ("-1", "-A", "-1A", "-A1")]
        if not paths or (len(paths) == 1 and not paths[0].startswith("-") and ".." not in paths[0]):
            return "names"
        return ""
    else:
        return ""
    # The source itself is checked against protected folders by the normal path checks.
    if paths and all(map(_scoped_relative, paths)):
        return "paths"
    return ""


def _xargs_operand(arg: str, marker: str, source: str) -> str:
    if source == "paths" and arg == marker:
        return "item"
    if source == "names" and marker in arg:
        fixed = arg.partition(marker)[0]
        replaced = arg.replace(marker, "item")
        if fixed.endswith("/") and _scoped_relative(fixed) and _scoped_relative(replaced):
            return replaced
    return arg.replace(marker, "$0")


def _subcommand_reason(name: str, program: str, args: list[str], cwd: Path) -> str:
    """Only these command and module names affect which gate rules apply."""
    sub = None
    if name == "git":
        try:
            sub = _git_parse(args, cwd)[2]
        except (ValueError, OSError):
            return "the git command cannot be read"
    elif _is_sf_token(program):
        sub = next((w for w in _sf_topic(args)[:2] if _PARAM_RE.search(w) or _has_glob_char(w)), None)
        if any(w == "$0" or w.startswith("-$0") or _OUTPUT_WORD.match(w.lstrip("-")) for w in args):
            return "command output could supply an org option"
    elif name == "torque" and args:
        sub = args[0]
    elif PY_LAUNCHER_RE.fullmatch(name):
        sub = _python_module(args)[0]
    if sub and (_PARAM_RE.search(sub) or _has_glob_char(sub)):
        return "the subcommand or module name is unknown"
    return ""


def _runtime_reason(toks: list[str], previous: list[str] | None, known: dict[str, str], cwd: Path) -> str:
    """Only an unknown program, command name or destructive operand needs to stop ordinary work."""
    command = _invocation(toks)
    words, head = command.words, command.head
    if head is None:
        return ""
    if previous is not None and _reads_stdin(command) and _unknown_input(previous):
        return _UNKNOWN_INPUT
    raw = words[head]
    program = _filled_word(raw, known)
    args = [_filled_word(w, known) for w in words[head + 1:]]
    marker, pipe = _xargs_replacement(words[:head])
    source = _xargs_source(previous) if pipe else ""
    if marker:
        program = program.replace(marker, "$0")
    name = _basename(program)
    if marker:
        if name == "cp" and any(marker in arg and "/" in arg for arg in args):
            return "a replacement inside a copy path can change its folder"
        scoped = source if name in _REMOVE_VERBS else ""
        args = [_xargs_operand(arg, marker, scoped) for arg in args]
    if raw != program and any(c.isspace() for c in program):
        return "a variable supplies several words in place of the program"
    if name in ("eval", "iex", "invoke-expression") and any(_PARAM_RE.search(arg) for arg in args):
        return _UNKNOWN_INPUT
    if _has_glob_char(getattr(raw, "raw", program)) and name not in ("[", "[[") and not re.match(r"^\[[\w.]+\]::", name):
        return "a wildcard chooses the program at run time"
    if _PARAM_RE.search(name) and not (name.startswith("$") and (
            "=" in name or re.fullmatch(r"(?:[-+*/%]|\?\?)?=", "".join(args[:1])))):
        quoted = getattr(raw, "quoted", False) and "$" not in getattr(raw, "raw", raw)
        topic = next((w.partition(":")[0].casefold() for w in args if not w.startswith("-")), "")
        if not quoted or topic in _COMMAND_TOPICS or any(w.casefold() in _RUN_TEXT_FLAGS for w in args):
            return "the program is not known until this line runs"
    if _is_shell(program) or _interpreter_family(name):
        # `node $(which sf) org list`: the words after the unknown script say what it is
        script = next((i for i, w in enumerate(args) if not w.startswith("-")), len(args))
        if re.fullmatch(r"\$(?:\w+|\{[^}]*\})", "".join(args[script:script + 1])) and _org_words(args[script + 1:]):
            return "the program is not known until this line runs"
    reason = _subcommand_reason(name, program, args, cwd)
    if reason:
        return reason
    if name in _REMOVE_VERBS:
        if name in ("chmod", "chown") and not _recursive_permissions(args):
            return ""
        if marker == "" and source != "paths":
            return "the paths xargs supplies to a destructive command are unknown"
        if any(map(_unknown_target, _removal_targets(name, args))):
            return "a path this command could remove, move or lock is unknown"
    return ""


# Interpreter and filter code can start a program or write a protected file.
# Keep literal values with their positions so text inside a string stays data.
# This reads simple calls and assignments, without evaluating the language.
_CODE_LITERAL_RE = re.compile(r"'((?:[^'\\\n]|\\.)*)'|\"((?:[^\"\\\n]|\\.)*)\"|`((?:[^`\\\n]|\\.)*)`")
_CODE_VALUE = r"""(?:'_*'|"_*"|`_*`|[A-Za-z_]\w*)"""


class _Code(NamedTuple):
    blank: str
    literals: list[tuple[str, int, int]]
    values: dict[int, str]


@lru_cache(maxsize=MAX_COMMAND_TEXTS)
def _read_code(code: str) -> _Code:
    """Mask string contents without changing offsets, once for all three checks."""
    literals = []

    def mask(match: re.Match) -> str:
        text = match[0]
        literals.append((re.sub(r"\\([\\'\"`])", r"\1", text[1:-1]), match.start(), match.end()))
        return text[0] + "_" * (len(text) - 2) + text[-1]

    blank = _CODE_LITERAL_RE.sub(mask, code)
    return _Code(blank, literals, {begin: value for value, begin, _ in literals})


_CODE_RUNS = re.compile(r"\b(?:system|exec\w*|(?:posix_)?spawn\w*|create_subprocess_\w+|proc_open|run|Popen|check_output|check_call|open3|"
                        r"shell_exec|passthru|Command|getoutput|call)\b|"
                        r"\bdo\s+(?:shell\s+)?script\b|\|\s*getline\b", re.I)
_CODE_PRINT = re.compile(r"\b(?:print|puts|console\.(?:log|warn|error))\s*(?:\(\s*)?$")
_CODE_ARGUMENT = re.compile(r"\s*(?:\(\s*)?(?:args\s*=\s*)?(?:\[\s*)?([A-Za-z_]\w*)")
_CODE_ASSIGN = re.compile(r"\b([A-Za-z_]\w*)\s*=\s*(?:[\[(]\s*)?$")
_CODE_CALL = re.compile(r"\b(\w+)\s*\(\s*(?:\[\s*)?$")
_CODE_GETLINE = re.compile(r"\s*\|\s*getline\b")
_CODE_ALIAS = re.compile(r"\s*(?::|\bas\b)\s*(\w+)")
_PROCESS_API = re.compile(r"\b(?:subprocess|child_process|posix_spawn\w*|proc_open|exec\w*|popen|system|shell_exec|plumbum)\b|%x\b|`", re.I)
# `sh.sf("org", "list")` and `sh.sf.org.list()` of Python's sh, Ruby's %w list of words, and Ruby's %x with a mark other than a round bracket or a brace.
_SH_MODULE_CALL = re.compile(r"(?<![\w.])sh\.((?:sf(?:dx)?|torque)(?:\.\w+)*)\s*\(")
_RUBY_WORDS = re.compile(r"(?<=[\s*(,=\[])%[wW](?:\[([^\]\n]*)\]|\(([^)\n]*)\)|\{([^}\n]*)\}|<([^>\n]*)>|\|([^|\n]*)\|)")
_ROOTED = re.compile(r"(?:[A-Za-z]:)?[\\/]")
_RUBY_COMMAND = re.compile(r"%x[\[<|!/]([^\]>|!/\n]*\s[^\]>|!/\n]*)")
_ORG_COMMAND_NAME = re.compile(r"(?<![\w.-])(?:sf|sfdx|sfdx-cli|@salesforce/cli|torque)(?:\.exe|\.cmd)?['\"]?\s+(\S*)", re.I)
# What can start another program from the front of a command line. The words of a sentence
# ("run sf org list yourself", "sf is missing") start none.
_LINE_STARTERS = frozenset(_WRAPPERS) | SHELL_HEADS | _TEXT_RUNNERS | frozenset(
    """asdf bun bunx call corepack direnv docker dlx doppler find fnm kubectl make mise nix nix-shell nodenv npm npx
    nvm op pipx pkexec pnpm pnpx podman rbenv runuser screen script start su systemd-run time tmux trap tsx uv uvx
    volta winpty wsl yarn""".split())
_LINE_KEYWORDS = frozenset("! do elif else if then until while {".split())
_SENTENCE_WORD = re.compile(r"[A-Za-z][A-Za-z'-]*[,.:!?]?")
_AFTER_A_NAME = frozenset("""and are at by can cannot cli command commands could does for from has have if in is isn't itself
    may must needs not on only or should that to version was were when which will with would""".split())


def _holds_org_command(text: str) -> bool:
    """A string that a program can run as an org command, not a sentence that mentions one."""
    for piece in re.split(r"[;|&(){}`\n]", text):
        found = _ORG_COMMAND_NAME.search(piece)
        if found is None:
            continue
        # What is joined to the name itself (a quote, a folder) says nothing.
        before = re.sub(r"[^\s]*[/\\'\"]\Z", "", piece[:found.start()]).split()
        while before and (before[0] in _LINE_KEYWORDS or before[0][:1] == "-" or not re.search(r"[A-Za-z]", before[0])
                          or _ASSIGN_RE.match(before[0])):
            before.pop(0)
        if not before:
            return True
        if _basename(before[0].strip("'\"")) in _LINE_STARTERS:
            if any(found[1].casefold().strip(",.:!?") not in _AFTER_A_NAME for found in _ORG_COMMAND_NAME.finditer(piece)):
                return True
        elif not _SENTENCE_WORD.fullmatch(before[0]):
            return True
    return False


def _quoted_words(words: list[str]) -> str:
    return ", ".join("'" + word.replace("'", "") + "'" for word in words)


def _code_commands(code: str) -> list[str]:
    """Read command strings and adjacent literal arguments, including compact argv arrays."""
    code = _SH_MODULE_CALL.sub(lambda m: f"run({_quoted_words(m[1].split('.'))}, ", code.replace("sys.executable", "'python'"))
    code = _RUBY_WORDS.sub(lambda m: _quoted_words(m[m.lastindex].split()), code)
    blank, literals, _ = _read_code(code)
    launcher = _PROCESS_API.search(blank) or "child_process" in code
    if not launcher and not _CODE_RUNS.search(blank):
        return []
    # A single subprocess call does not turn the rest of a script's literals into commands.
    variables, aliases = set(), set()
    for call in _CODE_RUNS.finditer(blank):
        arg = _CODE_ARGUMENT.match(blank, call.end())
        if arg:
            variables.add(arg[1])
        alias = _CODE_ALIAS.match(blank, call.end())
        if alias:
            aliases.add(alias[1])
    found, group, last = [], [], 0
    following = [literal for literal, _, _ in literals[1:]] + [""]
    for (literal, begin, end), after in zip(literals, following):
        gap = code[last:begin].strip()
        if group and gap == "+":
            group[-1] += literal
        else:
            if group and not re.fullmatch(r",\s*[\[(]?", gap):
                found.append(group[0] if len(group) == 1 else shlex.join(group))
                group = []
            prefix = gap.rpartition(")")[2].rpartition(";")[2]
            printed = _CODE_PRINT.search(prefix)
            variable = _CODE_ASSIGN.search(prefix)
            call = _CODE_CALL.search(prefix)
            # A launcher's alias need not resemble its original name. Keep complete
            # command strings, without treating unrelated patterns or prints as scripts.
            if launcher and not printed and _holds_org_command(literal):
                found.append(literal)
                named = _ORG_COMMAND_NAME.search(literal)
                if named and _ROOTED.match(literal) and re.search(r"\s.*[\\/]\Z", literal[:named.start()]):
                    found.append(literal[named.start():])   # C:/Program Files/sf/bin/sf.cmd org list, not quoted
            if group or (not printed and (
                    _CODE_RUNS.search(prefix) or _CODE_GETLINE.match(code, end)
                    or (variable and variable[1] in variables) or (call and call[1] in aliases)
                    # `for args in (["sf", "org", "list"], ...)`, `query(["sf", "data", ...])`
                    or (launcher and _is_sf_token(literal) and gap[-1:] in ("[", "(", ",")
                        and after.partition(":")[0].casefold() in _COMMAND_TOPICS))):
                group.append(literal)
        last = end
    if group:
        found.append(group[0] if len(group) == 1 else shlex.join(group))
    return found + [m[1] for m in _RUBY_COMMAND.finditer(code)]


# Match calls in code with the strings blanked. Their offsets still identify the
# path and mode, and code samples inside a string never become calls themselves.
_PATH_METHOD = r"write_text|write_bytes|open|touch|unlink"
_CODE_FILE = re.compile(
    r"""(?:(?P<binding>\b[A-Za-z_]\w*)\s*=\s*(?=['"`]|(?:pathlib\.)?Path\s*\()"""
    r"|\b(?P<open>open(?:Sync)?|fopen)\s*\(\s*(?:file\s*=\s*)?"
    r"|\b(?P<write>(?:write|append)File(?:Sync)?|createWriteStream|file_put_contents|File\.(?:bin)?write"
    r"|os\.(?:remove|unlink|rmdir)|(?:shutil\.)?rmtree|(?:unlink|rm|rmdir)(?:Sync)?)\s*\(\s*(?:(?:[^()'\"`]{0,80},\s*)?path\s*=\s*)?"
    r"|\b(?P<move>os\.(?:replace|rename|renames)|shutil\.move|rename(?:Sync)?)\s*\(\s*"
    r"|\b(?P<copy>shutil\.copy(?:2|file)?|copyFile(?:Sync)?)\s*\(\s*"
    r"|\b(?P<ruby>FileUtils\.(?:rmtree|remove_(?:dir|entry(?:_secure)?)|mv|move)|(?:FileUtils\.)?rm_rf?)\b\s*\(?\s*"
    rf"|(?=\b(?:pathlib\.)?Path\s*\()|(?=\b[A-Za-z_]\w*\.(?:{_PATH_METHOD})\s*\())"
    rf"(?:(?:pathlib\.)?Path\s*\(\s*)?(?P<path>{_CODE_VALUE})")
_PATH_WRITE = re.compile(rf"\s*(?:\)\s*)?\.({_PATH_METHOD})\s*\(\s*")
_FILE_MODE = re.compile(rf"(?:mode\s*=\s*)?(?P<mode>{_CODE_VALUE})")
_NEXT_MODE = re.compile(rf"\s*,\s*{_FILE_MODE.pattern}")
_NEXT_PATH = re.compile(rf"\s*(?:\)\s*)?,\s*(?:(?:pathlib\.)?Path\s*\(\s*)?(?P<path>{_CODE_VALUE})")
_OPEN_FLAGS = re.compile(r"\s*,\s*(?:(?:os\.)?O_[A-Z_]+\s*\|\s*)*(?:os\.)?O_(?:WRONLY|CREAT|TRUNC|APPEND|RDWR)\b")


_CODE_REMOVE_ALIAS = re.compile(r"\bfrom\s+shutil\s+import\s+(?:[\w\s]+,\s*)*(rmtree|move)\s+as\s+([A-Za-z_]\w*)")
_TREE_REMOVED = re.compile(r"(?:shutil\.)?rm(?:tree|(?:dir)?(?:Sync)?)\Z")


def _code_writes(code: str, removed: list[str] | None = None):
    """Literal write destinations and simple local path bindings, never a call's payload. The
    folders it deletes or moves away with all they hold are added to `removed`."""
    for name, alias in dict(map(reversed, _CODE_REMOVE_ALIAS.findall(code))).items():
        code = re.sub(rf"(?<![\w.]){re.escape(name)}(?=\s*\()", alias, code)
    blank, _, literals = _read_code(code)
    paths = {}

    def value(match, field="path"):
        return literals.get(match.start(field), paths.get(match[field], ""))

    for call in _CODE_FILE.finditer(blank):
        path = value(call)
        if call["copy"] or call["move"]:
            dest = _NEXT_PATH.match(blank, call.end())
            if dest and (target := value(dest)):
                yield target
        if not path:
            continue
        if call["binding"]:
            paths[call["binding"]] = path
        if removed is not None and (call["move"] or call["ruby"] or _TREE_REMOVED.match(call["write"] or "")):
            removed.append(path)
        if call["write"] or call["move"] or call["ruby"]:
            yield path
        elif call["open"]:
            mode = _NEXT_MODE.match(blank, call.end())
            if _OPEN_FLAGS.match(blank, call.end()) or (mode and re.search(r"[wax+]", value(mode, "mode"))):
                yield path
        elif method := _PATH_WRITE.match(blank, call.end()):
            mode = _FILE_MODE.match(blank, method.end())
            if method[1] != "open" or (mode and re.search(r"[wax+]", value(mode, "mode"))):
                yield path


# The calls with which code asks a web address, by their names in Python, Node, Ruby, PHP and Perl.
_CODE_WEB = re.compile(
    r"\b(?:requests|httpx|aiohttp|urllib(?:3|\.request)|axios|superagent|websockets?|faraday|httparty|LWP|curl_(?:init|exec|setopt)"
    r"|url(?:open|retrieve)|(?:HTTPS?Connection|XMLHttpRequest|WebSocket)|webbrowser|open_connection|create_connection)\b"
    r"|\bfrom\s+urllib\s+import\b[^\n;]*\brequest\b|\bfetch\s*\(|\bhttps?\s*\.\s*(?:get|request|client)\b|\bNet::HTTP|\bHTTP::Tiny|\bURI\.open|\bfile_get_contents\b", re.I)
# A text in triple quotes that goes into a file or gets a name.
_CODE_LONG_TEXT = re.compile(r"""(?P<into>\bwrite\w*\s*\(\s*|(?<![=!<>])=\s*)[A-Za-z]{0,2}(?P<text>\'{3}.*?\'{3}|"{3}.*?"{3})""", re.S)
_CODE_COMMENT = re.compile(r"(?:^|(?<=\s))#(?!\{)[^\n]*|^[ \t]*//[^\n]*", re.M)
# The libraries that sign in to an org need no address: these calls open the connection.
_CODE_ORG_LIBRARY = re.compile(
    r"\bSalesforce(?:Login|Bulk)?\s*\(|\bSalesforce(?:Login|Bulk)?\s+as\s+(?P<as>[A-Za-z_]\w*)\b(?=.*?\b(?P=as)\s*\()"
    r"|\bjsforce\s*\.\s*Connection\b|\bnew\s+(?:[A-Za-z_]\w*\s*\.\s*)?Connection\s*\("
    r"|\b(?:Org|Connection)\s*\.\s*create\s*\(|\bRestforce\.new\b", re.S)
_ORG_LIBRARIES = re.compile(r"simple_salesforce|salesforce_bulk|jsforce|@salesforce/core\b|restforce", re.I)
# Node's own web modules, by the text that loads them: the name they get there can be any word.
_NODE_WEB = re.compile(r"""\b(?:require|import|from)\s*\(?\s*(['"`])(?:node:)?https?\1""")
# The calls that read a whole folder tree. PATH.rglob(...) stands behind its folder, the others before it.
_CODE_WALK = re.compile(
    rf"\b(?P<walk>os\.f?walk|copytree|Find\.find|RecursiveDirectoryIterator|readdir(?:Sync)?|cp(?:Sync)?)\s*\(\s*"
    rf"(?:(?:pathlib\.)?Path\s*\(\s*)?(?P<folder>{_CODE_VALUE})?"
    rf"|(?:\bPath\s*\(\s*(?P<base>{_CODE_VALUE})?\s*\)|\bPath\.(?P<here>cwd)\s*\(\s*\)"
    r"|\b(?!(?:glob|Dir)\s*\.)(?P<name>[A-Za-z_]\w*))"
    rf"(?P<steps>(?:\s*\.\s*(?:parent\b|(?:resolve|absolute)\s*\(\s*\)|joinpath\s*\(\s*{_CODE_VALUE}\s*\)))*)"
    rf"\s*\.\s*(?P<method>rglob|walk|glob)\s*\(\s*(?P<below>{_CODE_VALUE})?"
    rf"|\b(?:i?glob(?:Sync)?\s*\(|Dir\s*(?:\.glob\s*\(|\[))\s*(?P<pattern>{_CODE_VALUE})")
_CODE_NAMES_FOLDER = re.compile(rf"\b([A-Za-z_]\w*)\s*=\s*(?:(?:pathlib\.)?Path\s*(?:\(\s*({_CODE_VALUE})?|\.cwd\b)|({_CODE_VALUE}))")
# What follows such a folder and leads on from it: / "sub", .joinpath("sub"), a second argument, .parent.
_CODE_FOLDER_STEP = re.compile(rf"\s*(?:/|,|\.\s*joinpath\s*\()\s*(?P<more>{_CODE_VALUE})\s*\)?|\s*\.\s*(?P<up>parent)\b"
                               r"|\s*\.\s*(?:resolve|absolute)\s*\(\s*\)")
_CODE_HERE = re.compile(r"(?:os\.getcwdb?|process\.cwd|getcwd)\s*\(\s*\)|Dir\.pwd\b")
_CODE_MORE = re.compile(rf"\s*\+\s*(?P<more>{_CODE_VALUE})?")
_CODE_ROOT_DIR = re.compile(rf"[^()]*?\b(?:root_dir\s*=|(?:base|cwd)\s*:)\s*(?P<folder>{_CODE_VALUE})")
_ARCHIVE_CALL = re.compile(rf"\bmake_archive\s*\(([^()]*)\)")


def _code_walks(code: str):
    """The folders whose whole tree a piece of code reads, as far as it writes them out."""
    # Three more spellings of a folder: Path(os.getcwd()), .parents[0] and (Path.cwd() / "..").
    code = re.sub(r"\bPath\s*\(\s*os\.getcwd\s*\(\s*\)\s*\)", "Path.cwd()", code)
    code = re.sub(r"\.\s*parents\s*\[\s*(\d)\s*\]", lambda m: ".parent" * (int(m[1]) + 1), code)
    code = re.sub(r"""\(\s*(Path(?:\.cwd\s*\(\s*\)|\([^()\n]*\)))\s*/\s*('[^'()\n]*'|"[^"()\n]*")\s*\)""", r"\1.joinpath(\2)", code)
    blank, _, literals = _read_code(code)
    folders: dict[str, str] = {}

    def lead(folder, at):
        """The folder that the steps written after it lead to; None when one is not written out."""
        while folder is not None and (step := _CODE_FOLDER_STEP.match(blank, at)):
            at = step.end()
            if step["more"]:
                more = literals.get(step.start("more"), folders.get(step["more"]))
                folder = None if more is None else os.path.join(folder, more)
            elif step["up"]:
                folder = os.path.join(folder, "..")
        return folder

    def joined(folder, at):
        """The same for a text put together with +."""
        while folder is not None and (more := _CODE_MORE.match(blank, at)):
            at = more.end()
            folder = folder + literals[more.start("more")] if more["more"] and more.start("more") in literals else None
        return folder

    for named in _CODE_NAMES_FOLDER.finditer(blank):
        path = "Path" in named[0].partition("=")[2]
        folder = literals.get(named.start(2) if named[2] else named.start(3), "." if path and not named[2] else None)
        if path:
            folder = lead(folder, re.compile(r"\s*(?:\(\s*)?\)?").match(blank, named.end()).end())
        if folder is not None:
            folders[named[1]] = folder

    def value(call, field):
        return literals.get(call.start(field), folders.get(call[field] or ""))

    def rest(start):
        """What still stands inside the round brackets of a call."""
        depth = 0
        for end in range(start, min(len(blank), start + 200)):
            depth += (blank[end] in "([{") - (blank[end] in ")]}")
            if depth < 0:
                return blank[start:end]
        return blank[start:start + 200]

    for call in _CODE_WALK.finditer(blank):
        if call["walk"]:
            if re.match(r"(?:readdir|cp)", call["walk"]) and "recursive" not in rest(call.end()):
                continue
            here = _CODE_HERE.match(blank, call.start("folder") if call["folder"] else call.end())
            yield joined("." if here else value(call, "folder"), (here or call).end())
        elif call["pattern"]:
            pattern = value(call, "pattern") or ""
            if below := _CODE_ROOT_DIR.match(blank, call.end(), call.end() + 200):
                # Python's glob starts at root_dir, not here.
                pattern = (value(below, "folder") or "") + "/" + pattern if value(below, "folder") else ""
            if "**" in pattern:
                yield pattern.partition("**")[0] or "."
            elif re.search(r"[*?].*/", pattern):
                yield pattern
        else:
            base = value(call, "base") if call["base"] else folders.get(call["name"]) if call["name"] else "."
            base = lead(base, call.start("steps")) if call["steps"] else base
            below = value(call, "below") or ""
            if base is not None and call["method"] != "glob":
                yield base
            elif base is not None and "**" in below:
                yield os.path.join(base, below.partition("**")[0])
            elif base is not None and re.search(r"[*?].*/", below):
                yield os.path.join(base, below)
    for call in _ARCHIVE_CALL.finditer(blank):
        given = [literals.get(call.start(1) + word.start(1)) for word in
                 re.finditer(r"(?:^|,)\s*(?:root_dir\s*=\s*)?([^\s,])", call[1])]
        yield given[2] if len(given) > 2 else "."


def _spoken_text(match: re.Match) -> str:
    """Code without a text in triple quotes that asks for nothing: what is written to a file, and a
    named text of more than one word. An address alone is what a call asks."""
    if not match["into"].startswith("write") and not re.search(r"\S\s+\S", match["text"][3:-3]):
        return match[0]
    return match["into"] + '""'


_CODE_TEXT_READ_BACK = re.compile(r"__doc__|\bget(?:doc|source)|\bredirect_stdout\b")


def _without_shown_texts(code: str) -> str:
    """Python code without its triple-quoted texts that are only shown: what is written once its margin is
    off, and, of more than one word, a note that stands alone and what is printed. Any other call may cut
    an address out of a text, and a text that makes web calls itself may be run, so those stay."""
    import ast
    import warnings
    if _CODE_TEXT_READ_BACK.search(code):
        return code
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            tree = ast.parse(code)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return code
    name = lambda call: getattr(call.func, "attr", getattr(call.func, "id", ""))
    shown, written = [], []
    for statement in ast.walk(tree):
        if not isinstance(statement, ast.Expr):
            continue
        value = statement.value
        shown.append(value)
        if isinstance(value, ast.Call):
            if isinstance(value.func, ast.Name) and value.func.id == "print":
                shown += value.args
            elif name(value).startswith("write"):
                written += [text for inner in value.args if isinstance(inner, ast.Call) and name(inner) == "dedent"
                            for text in inner.args]
    lines = code.encode("utf-8").splitlines(keepends=True)
    starts = [0]
    for line in lines:
        starts.append(starts[-1] + len(line))
    raw = b"".join(lines)
    for text in sorted((node for node in shown + written if isinstance(node, ast.Constant) and isinstance(node.value, str)),
                       key=lambda node: (node.lineno, node.col_offset), reverse=True):
        begin, end = starts[text.lineno - 1] + text.col_offset, starts[text.end_lineno - 1] + text.end_col_offset
        if re.match(rb"[A-Za-z]{0,2}(?:\'{3}|\"{3})", raw[begin:end]) and (text in written or (
                re.search(r"\S\s+\S", text.value) and not _CODE_WEB.search(text.value)
                and not re.search(r"\b(?:curl|wget)\b", text.value))):
            raw = raw[:begin] + b'""' + raw[end:]
    return raw.decode("utf-8")


def _without_comments(code: str) -> str:
    for comment in reversed(list(_CODE_COMMENT.finditer(_read_code(code).blank))):
        code = code[:comment.start()] + code[comment.end():]
    return code


def _code_reason(code: str, clients: Path, claude_dir: Path, workspace: Path, cwds: list[Path], org_rules: bool) -> str:
    """What a piece of code does by itself, without starting another program."""
    if org_rules:
        # A comment asks for nothing, nor does the text of another file that this code writes.
        code_only = _without_comments(code)

        def asks(code: str) -> bool:
            spoken = _without_comments(_CODE_LONG_TEXT.sub(_spoken_text, code))
            plain = _read_code(spoken).blank
            return bool((_CODE_WEB.search(plain) or (
                _NODE_WEB.search(spoken) and re.search(r"\b(?:get|request)\b", plain))) and _salesforce_host(spoken))
        if asks(code) and asks(_without_shown_texts(code)):
            return "this web request reaches a Salesforce org or login host"
        if _ORG_LIBRARIES.search(code_only) and _CODE_ORG_LIBRARY.search(_read_code(code_only).blank):
            return "this code signs in to a Salesforce org"
    removed: list[str] = []
    for target in _code_writes(code, removed):
        for here in cwds:
            reason = _token_reason(target, clients, claude_dir, workspace, here, True)
            if reason:
                return reason
    if any(_root_reaches(path, tree, here, workspace) for path in dict.fromkeys(removed)
           for here in cwds for tree in (clients, claude_dir)):
        return "this command would remove or move the whole workspace, or client context in it"
    if any(folder and _root_reaches(folder, clients, here, workspace) for folder in dict.fromkeys(_code_walks(code))
           for here in cwds):
        return _RECURSIVE_REASON
    return ""


# Filters can write to files and pass text to other programs. Read each
# expression once for both checks. An existing script file stays opaque.
class _Actions(NamedTuple):
    commands: list[str]
    writes: list[str]


# A sed e command or the e flag of a substitution. Match the end of the
# expression directly, never a fresh scan to the next delimiter at each byte.
_SED_RUNS_RE = re.compile(r"(?P<flag>[^\s\w][gpiImM\d]*e[gpiImM\d]*[ \t]*(?=$|[;}\n]))"
                          r"|(?:^|[;{}\n/])[IM \t\d$,~+!]*e(?=\s|$)")
_SED_ACTION = re.compile(r"[IM \t\d$,~+!]*([/swW])")
_SED_START = re.compile(r"(?:^|[;{}\n])" + _SED_ACTION.pattern)
_SED_WRITE_FLAG = re.compile(r"[gpiImM\d]*w")
_AWK_ACTION = re.compile(r"[;{}\n]|\bprintf?\b|\b([A-Za-z_]\w*)\s*=(?!=)|(?<!\|)(>>?|\|&?)")
_AWK_VALUE = re.compile(rf"\s*(?:\(\s*)?({_CODE_VALUE})")


def _sed_fields(script: str, pos: int, count: int) -> int:
    """Skip one address or both fields of a substitution, respecting escaped delimiters."""
    delimiter = script[pos]
    pos += 1
    while count and pos < len(script):
        char = script[pos]
        count -= char == delimiter
        pos += 2 if char == "\\" else 1
    return pos


def _sed_writes(script: str):
    """Skip the pattern and replacement before reading the flags of s/pattern/replacement/w file."""
    pos = 0
    while match := _SED_START.search(script, pos):
        while match and match[1] == "/":
            pos = _sed_fields(script, match.end() - 1, 1)
            match = _SED_ACTION.match(script, pos)
        if not match:
            continue
        pos = match.end()
        if match[1] == "s" and pos < len(script):
            pos = _sed_fields(script, pos, 2)
            flag = _SED_WRITE_FLAG.match(script, pos)
            if not flag:
                continue
            pos = flag.end()
        end = script.find("\n", pos)
        yield script[pos:end if end >= 0 else None].strip()
        pos = len(script) if end < 0 else end


def _awk_actions(script: str, actions: _Actions, variables: dict[str, str]) -> None:
    """Follow print and printf destinations, including simple assignments and -v names."""
    actions.commands.extend(_code_commands(script))
    blank, _, literals = _read_code(script)
    printing = False
    for action in _AWK_ACTION.finditer(blank):
        if action[0] in ("print", "printf"):
            printing = True
        elif action[0] in ";{}\n":
            printing = False
        elif arg := _AWK_VALUE.match(blank, action.end()):
            value = literals.get(arg.start(1), variables.get(arg[1], ""))
            if action[1]:
                variables[action[1]] = value
            elif printing and value:
                (actions.commands if action[2].startswith("|") else actions.writes).append(value)


@lru_cache(maxsize=64)
def _filter_actions(name: str, args: tuple[str, ...]) -> _Actions:
    """Separate expressions and input files, including in-place editing."""
    actions = _Actions([], [])
    awk = name in _AWK_HEADS
    options = list(_options(args, "efFv" if awk else "ef", ("--expression", "--source", "--file", "--assign"),
                            attached="i"))
    scripts = [v for f, v in options if f in ("-e", "--source") or _is_long_flag(f, "--expression", 4)]
    files = [v for f, v in options if not f]
    if not scripts and not any(f == "-f" or _is_long_flag(f, "--file", 4) for f, _ in options):
        # On BSD sed a separate backup suffix can come between -i and the script.
        count = 2 if any(f == "-i" and not v for f, v in options) else 1
        scripts = files[:count]
        files = files[2 if files[:1] == [""] else 1:]
    if not awk and any(f in ("-i", "--in-place") for f, _ in options):
        actions.writes.extend(files)
    variables = dict(v.split("=", 1) for f, v in options if f in ("-v", "--assign") and "=" in v)
    for script in scripts:
        if awk:
            _awk_actions(script, actions, variables)
            continue
        actions.writes.extend(_sed_writes(script))
        run = _SED_RUNS_RE.search(script)
        if run:
            command = script[run.end():].strip()
            if run["flag"] or not command:
                raise _Unreadable("sed can run the contents of its input as a command")
            actions.commands.append(command)
    return actions


# Some programs take a second command as text. Follow launcher settings,
# shell input and arguments of unknown runners, leaving ordinary data alone.
_TEXT_PREFIX_RE = re.compile(r"\A(?:--?[\w-]+[=:]|[A-Za-z_][\w.-]*=|[-/][cCkK],|-[A-Za-z](?=[^\s-]))?"
                             r"(?:!|@(?!salesforce/))?", re.I)
_PROGRAM_SETTINGS = {"GIT_SSH_COMMAND", "GIT_SSH", "GIT_EDITOR", "GIT_PAGER", "GIT_SEQUENCE_EDITOR",
                     "GIT_EXTERNAL_DIFF", "PAGER", "EDITOR", "VISUAL"}
_TORQUE_DISTRIBUTION = re.compile(r"torque[-_.]salesforce(?:@.+|[=<>!~].+)?$", re.I)


def _setting_commands(words: list[str], head: int | None, known: dict[str, str]):
    """Only environment assignments can select another program. A printed assignment is data."""
    prefix = words[:head]
    if head is not None and words[head] in _ASSIGNERS:
        prefix += words[head + 1:]
    for word in prefix:
        name, _, value = word.partition("=")
        if value and name in _PROGRAM_SETTINGS:
            yield _filled_word(value, known)


def _carried_commands(toks: list[str], known: dict[str, str], delayed: dict[str, str], printed: bool) -> list[str]:
    """What this program runs as text. Follow a wrapper to its actual program
    before deciding whether the words are data. Unknown runners still count."""
    command = _invocation(toks)
    words, head = command.words, command.head
    found = list(_setting_commands(words, head, known))
    if any(w in ("npm", "npx", "pnpm") for w in words):
        found.extend(w.partition("=")[2] for w in words if w.startswith("--call="))
    if any(_basename(w) == "env" for w in words) and any(t.startswith(("-S", "--split-string")) for t in words):
        expanded = _expand_env_split([(w, w) for w in words])
        if [w for w, _ in expanded] != words:
            found.append(shlex.join(w for w, _ in expanded))
    if head is None:
        return found
    if _TORQUE_DISTRIBUTION.fullmatch(words[head]) and any(
            _basename(word) in ("pipx", "uvx", "uv") for word in words[:head]):
        return found + [shlex.join(["torque", *words[head + 1:]])]
    words = words[head:]
    name = _basename(words[0])
    args = words[1:]
    if "<<<" in toks and (_runs_output(toks) or _command_position([*words, ""], len(words))):
        found.extend(toks[i + 1] for i, t in enumerate(toks[:-1]) if t == "<<<")
    if "<<<" in toks and name in _LINE_EDITORS:
        for word in [toks[i + 1] for i, t in enumerate(toks[:-1]) if t == "<<<"]:
            found.extend(_editor_input(name, args, _ansi_c(word)))
    if name in ("iex", "invoke-expression"):
        args = [_filled_word(arg, known) for arg in args]
    if name in _PRINTERS and printed:
        if name == "printf" and args:
            args[0] = _ansi_c(args[0])
        found.append(" ".join(args))
        found.extend(w for w in args if " " in w)
        return found
    if _is_shell(words[0]) or name == "eval":
        return found  # _nested_commands has already taken the shell's actual -c words
    if family := _interpreter_family(name):
        if family == "python":
            module, after = _python_module(args)
            if module in ("pipx", "uv", "uvx"):
                found.append(shlex.join([module, *args[after:]]))
        return found
    if name in _FILTERS:
        found.extend(_filter_actions(name, tuple(args)).commands)
    else:
        found.extend(_runner_arguments(words[0], name, args, known, delayed))
    return found


class _MaybeCommand(str):
    """An argument of a program the gate does not know, read as a command in case it runs it.
    Text whose quotes do not close is an ordinary sentence (`"It's done"`): no shell runs it."""


class _Sentence(_MaybeCommand):
    """The same for a program that is not known to run text (`sqlite3 a.db "select * from t"`,
    `claude -p "explain * in glob"`). Only what it names counts, an org command or a protected
    path; its stars and its first word say nothing."""


_RUNS_ITS_TEXT = _TEXT_RUNNERS | {"tmux", "screen", "su", "runuser", "trap", "git", "docker", "podman", "npx", "npm",
                                  "pnpm", "yarn", "make", "at", "batch", "entr", "nodemon", "concurrently", "expect",
                                  "script", "find", "fd", "env", "sudo", "start-process", "start-job", "wsl",
                                  "asciinema", "autossh", "chokidar", "doas", "gosu", "hyperfine", "mosh", "multipass",
                                  "nix-shell", "npm-run-all", "onchange", "pkexec", "pm2", "reflex", "run-p", "run-s",
                                  "runas", "sshpass", "systemd-run", "vagrant", "watchexec", "wt", "zellij"}
# A key or a table that is called "clients" is no folder: `d["clients"]`, `select name from clients`.
_CLIENTS_KEY_RE = re.compile(r"""(?<=[\w)\]])(?<!\bin)(?<!\bof)(?<!\bor)(?<!\bif)(?<!\bis)(?<!\band)(?<!\bnot)"""
                             r"""(?<!\belse)(?<!\bcase)(?<!\bawait)(?<!\byield)(?<!\breturn)(?<!\bassert)(?:\[\s*(['"])clients\1\s*\]|\.(?:get|pop)\(\s*(['"])clients\2)""")
# The form of a statement, not its first word alone: "create a table from clients" is a request.
_SQL_TEXT_RE = re.compile(
    r"\s*(?:explain\s+(?:query\s+plan\s+|analyze\s+)?)?(?:select\s+(?:(?:distinct|all)\s+)?(?:\*|\d+\s|case\s+when\b|"
    r"[\w.\"`]+(?:\s*\([^()]*\))?(?:\s+as\s+\w+)?\s*(?:,|from\b))|insert\s+(?:or\s+\w+\s+)?into\b|"
    r"update\s+\S+\s+set\b|delete\s+from\b|with\s+(?:recursive\s+)?\w+\s*(?:\([^()]*\)\s*)?as\s*\(|"
    r"(?:create|alter|drop)\s+(?:(?:temp|temporary|unique|virtual|materialized|or\s+replace)\s+)*"
    r"(?:table|index|view|trigger)\b(?!\s+(?:from|of|for|with)\b))", re.I)
_SQL_CLIENTS_RE = re.compile(r"\b(from|join|into|update|table|exists)\s+(['\"`]?)clients\2(?![\w/\\.-])", re.I)


def _without_client_names(text: str) -> str:
    if "clients" not in text.casefold():
        return text
    text = _CLIENTS_KEY_RE.sub("[0]", text)
    return _SQL_CLIENTS_RE.sub(r"\1 t", text) if _SQL_TEXT_RE.match(text) else text


def _runner_arguments(program: str, name: str, args: list[str], known: dict[str, str], delayed: dict[str, str]):
    """Look for command strings after removing options whose values are only names or data."""
    if name in ("git", "npm", "pnpm", "yarn") and args:
        if name == "git" and (args[0] == "notes" or args[:2] == ["config", "user.name"]):
            return
        if name != "git" and args[0] in ("test", "t", "run", "run-script"):
            if not any(w.split("=")[0] in _EXEC_OPTIONS.get(name, ()) for w in args):
                return
    if name == "tmux" and args:
        if args[0] == "rename-window":
            return
        if args[0] in ("new", "new-session") and "-s" in args:
            args = [w for i, w in enumerate(args) if not i or args[i - 1] != "-s"]
    words = [program, *args]
    options = _launch_options(words, 0)
    for i, word in enumerate(words):
        if not word or not (re.search(r"\s", word.strip()) or name == "alias"):
            continue
        if name == "make" and _ASSIGN_RE.match(word):
            if word.split("=", 1)[0].upper() not in ("CMD", "COMMAND", "SHELL"):
                continue
        elif name in ("docker", "podman") and i and (words[i - 1] == "--build-arg" or word.startswith("--build-arg=")):
            continue
        elif not _command_position(words, i, options=options):
            continue
        if name == "vim" and "!" in word:
            # What follows the ! goes to the shell, whatever stands before it (:silent !, :w !, :%!), but a !
            # can also belong to a vim command before that one (:w!), so each ! that can start one counts.
            # The word as a whole is read too, below.
            for start in [m.end() for m, _ in zip(_VIM_SHELL.finditer(word), range(_VIM_SHELL_MOST))]:
                yield _Sentence(_without_client_names(word[start:]))
        text = _TEXT_PREFIX_RE.sub("", word, count=1)
        if name == "trap":
            text = _filled_word(text, delayed if "EXIT" in args else known)
        if name == "git" and "submodule" in args and "foreach" in args:
            # The parent of an unknown checkout can be the workspace itself.
            yield re.sub(r"(?<![\w./-])(?:\.\./)+", "$0/", text)
        yield _MaybeCommand(text) if name in _RUNS_ITS_TEXT else _Sentence(_without_client_names(text))


def _scan_bash(command: str, clients: Path, claude_dir: Path, workspace: Path, cwd: Path | list[Path],
               org_rules: bool = True, copy: bool = False, alone: bool = False, line: _Line | None = None) -> str:
    """Check each reading and each possible directory. A Torque check must stand alone."""
    if len(command) > MAX_INPUT_CHARS:
        return _unreadable(_too_long(len(command)))
    lines = []
    checked = {}
    try:
        work = _CommandWork()
        items = _read_commands(command, workspace, cwd, carried=True, work=work)
        if alone:
            items = list(items)
            alone = sum(1 for kind, item in items if kind == "segment" and item[0]) == 1
        for kind, item in items:
            if kind == "text":
                text, start = item
                lines.append(line if not lines and line is not None else _line_of(text))
                if _STASH_UNTRACKED_REF_RE.search(text) and re.search(r"(?<![A-Za-z0-9_.-])git(?![A-Za-z0-9_-])", text):
                    protected = _git_protected(clients, claude_dir)
                    if any(_toplevel_reaches(base, protected) for base in start):
                        return GIT_WIPE_REASON
            elif kind == "end":
                lines.pop()
            elif kind == "error":
                return _unreadable(item)
            elif kind == "unreadable" and org_rules:
                return _unreadable(item)
            elif kind == "inspect" and org_rules:
                reason = _runtime_reason(*item)
                if reason:
                    return _unreadable(reason)
            elif kind == "code":
                code, cwds, _unknown = item
                reason = _code_reason(code, clients, claude_dir, workspace, cwds, org_rules)
                if reason:
                    return reason
            elif kind in ("segment", "legacy"):
                toks, _sep, cwds, _unknown = item
                if not toks:
                    continue
                key = tuple(getattr(t, "written", t) for t in toks)
                for here in cwds:
                    context = (key, here, lines[-1])
                    actual = kind == "segment"
                    if context in checked and (checked[context] or not actual):
                        continue
                    checked[context] = actual
                    reason = _block_command(toks, clients, claude_dir, workspace, here, org_rules, copy, alone,
                                            lines[-1], actual, work)
                    if reason:
                        return reason
    except _Unreadable as exc:
        return _unreadable(str(exc))
    return ""


# $IFS can separate command words.
_IFS_RE = re.compile(r"\$(?:\{IFS[^{}]*\}|IFS(?![A-Za-z0-9_]))(?:\$[0-9@*])?")


# Shell syntax is shared by both modes. Remove continued lines and separate
# document data before splitting. Leave a single placeholder in each word
# containing a substitution and read the inner text separately.
class _Document(NamedTuple):
    text: str
    quoted: bool


def _shell_source(command: str) -> tuple[str, list[_Document]]:
    """Keep the opening and closing words, but take comments and input out of the shell syntax."""
    if "<<" not in command and "#" not in command:
        return command, []
    from . import connected_routes as cr
    ranges, parts, documents, last = [], [], [], 0
    cr._scan(command, _join=True, _ranges=ranges)
    for start, end, quoted, tabs in ranges:
        parts.append(command[last:start])
        if quoted is not None:
            body = command[start:end]
            documents.append(_Document(re.sub(r"(?m)^\t+", "", body) if tabs else body, quoted))
        last = end
    return "".join([*parts, command[last:]]), documents


class _Substitution(NamedTuple):
    text: str
    value: str
    stream: bool


_OUTPUT_WORD = re.compile(r"\$\{\d+\}")
_DOCUMENT_ESCAPE = re.compile(r"\\([$`\\])")
_DOCUMENT_EXPANSION = re.compile(r"\\[$`\\]|(\$\(|`)")


def _substitution_words(command: str, body: bool = False) -> tuple[str, list[_Substitution]]:
    """Keep the two sides of a substitution in one word. Its contents run separately."""
    from . import connected_routes as cr
    if not any(mark in command for mark in ("$(", "`", "<(", ">(")):
        return command, []
    # In an unquoted document even a single quote is data, not shell quoting.
    if body:
        starts = ((m.start(), m[1]) for m in _DOCUMENT_EXPANSION.finditer(command) if m[1])
    else:
        starts = cr._scan(command, _join=True)[1]
    existing = set(_OUTPUT_WORD.findall(command))
    placeholders = ("${%d}" % n for n in itertools.count(1))
    parts, children, last = [], [], 0
    for start, mark in starts:
        if start < last or mark.startswith("${"):
            continue
        tick = mark == "`"
        end = cr._closing(command, start + 1, "`") if tick else cr._substitution_end(command, start)
        if end is None:
            raise _Unreadable("a command substitution did not close")
        inner = command[start + len(mark):end - 1]
        # A unique placeholder ties the expansion to the variables in scope where it occurs.
        value = next(p for p in placeholders if p not in existing)
        if mark != "<(" and re.fullmatch(r"\s*mktemp(?:\s+[^;&|()`\n]*)?\s*", inner):
            value = "$TMPDIR"
        children.extend(_Substitution(child, value, mark == "<(")
                        for child in (cr._backtick_readings(inner) if tick else [inner]))
        if len(children) > MAX_COMMAND_TEXTS:
            raise _Unreadable("too many substitutions in one command")
        parts.extend((command[last:start], value))
        last = end
    return "".join([*parts, command[last:]]), children


def _quoted_segments(text: str) -> list[tuple[list[str], str]] | None:
    """Use the connected reader's words, retaining redirections for the path checks."""
    from . import connected_routes as cr
    tokens = cr._tokens(text, _join=True, _shell_only="<<" in text)
    if tokens is None:
        return None
    words: list[str] = []
    segments = []
    for tok in tokens:
        if cr._is_operator(tok) and not cr._is_redirect(tok):
            segments.append((words, str(tok)))
            words = []
        else:
            words.append(tok)
    segments.append((words, ""))
    return segments


class _Reading(NamedTuple):
    text: str
    quoted: list[tuple[list[str], str]] | None
    loose: list[tuple[list[str], str]]
    inner: list[_Substitution]
    alternatives: list[tuple[str, bool]]
    bodies: list[_Document]


# Only syntax is shared across the record check and the guarded folders. Neither
# the starting folder nor the result of any permission check is cached here.
_readings: dict[str, _Reading] = {}


def _prepare(command: str) -> _Reading:
    if command in _readings:
        return _readings[command]
    shell, bodies = _shell_source(_join_lines(command))
    text = _decode_ansi_c(_expand_home_in_command(_IFS_RE.sub(" ", shell)))
    text = _PWD_BRACED_RE.sub("$PWD", text)
    # A long path or thousands of separators can require more work than a long
    # word. Bound both before splitting, walking paths or descending into quotes.
    if "<<" not in text:
        _check_expansions(text)
    outer, inner = _substitution_words(text)
    if "<<" in text:
        # A substitution can have a document of its own. Charge it when reading that command.
        _check_expansions(outer)
    if len(outer.split()) > MAX_SHELL_WORDS or sum(outer.count(c) for c in ";&|()`/\\\n") > MAX_SHELL_OPERATORS:
        raise _Unreadable("too many words, path components or shell operators in one command")
    values = _values_reading(outer)
    # Keep a variable separate from a letter that follows a quote: "$A"clients.
    loose = _UNBRACED_PARAM_RE.sub("$0", _BRACED_PARAM_RE.sub("$0", outer))
    crowded = max((len(_PARAM_RE.findall(word)) for word in loose.split()), default=0)
    if crowded > _MAX_TOKEN_PARAMS:
        raise _Unreadable(f"a word in this command holds {crowded} variable expansions, more than the "
                          f"{_MAX_TOKEN_PARAMS} the gate checks; put the text in a file or split the word")
    loose = _expand_braces(loose)
    # Empty pairs can mark an xargs replacement or a function declaration.
    globbed = _WORD_GROUP_RE.sub(lambda m: m[0] if m[0] in ("{}", "()") else "*", loose)
    other = [(t, real) for t, original, real in ((values, outer, True), (globbed, loose, False)) if t != original]
    quoted = _quoted_segments(outer)
    if quoted and len(quoted) > MAX_COMMAND_SEGMENTS:
        raise _Unreadable("too many shell segments in one command")
    legacy = _segments_with_separators(loose)
    result = _Reading(outer, quoted, legacy if quoted != legacy else [], inner, other, bodies)
    if _deadline is not None:
        _readings[command] = result
    return result


class _CommandWork:
    """Bound one traversal by distinct texts and by words checked in distinct folders."""

    def __init__(self):
        self.visited = set()
        self.checked = set()
        self.files: dict[str, set[str]] = {}
        self.revision = 0
        self.chars = self.words = self.overlap = 0

    def recheck(self, arguments: int) -> None:
        # A runner can make several words plausible programs. Bound the overlapping
        # argument lists rather than charging every word of a document.
        self.overlap += arguments
        if self.overlap > MAX_OVERLAPPING_ARGUMENTS:
            raise _Unreadable("too many overlapping argument lists to check")

    def visit(self, text: str, start: list[Path], unknown: bool, depth: int, piped: str,
              carried: bool, known: dict[str, str]) -> bool:
        if depth > MAX_COMMAND_DEPTH:
            raise _Unreadable(f"the command is nested more than {MAX_COMMAND_DEPTH} levels deep")
        key = (text, tuple(start), unknown, piped, carried, tuple(known.items()), self.revision)
        if key in self.visited:
            return False
        self.visited.add(key)
        self.chars += len(text)
        if len(self.visited) > MAX_COMMAND_TEXTS or self.chars > MAX_EXPANDED_CHARS:
            raise _Unreadable("too much nested command text to check")
        return True

    def segment(self, words: list[str], cwds: list[Path]) -> None:
        if not words:
            return
        key = tuple(words)
        for here in cwds:
            if (key, here) not in self.checked:
                self.checked.add((key, here))
                self.words += len(words) + 1
        if len(words) > MAX_SEGMENT_WORDS or self.words > MAX_COMMAND_WORDS:
            raise _Unreadable("too many words and working folders to check")


def _is_arithmetic(segments: list[tuple[list[str], str]], at: int) -> bool:
    """The `((` in this separator closes with `))`. If something stands between the two
    closing marks, it is a subshell inside a subshell, and its words are commands."""
    depth = 0
    for i in range(at, len(segments)):
        sep = segments[i][1]
        for place, mark in enumerate(sep):
            depth += (mark == "(") - (mark == ")")
            if mark == ")" and depth <= 1:
                return depth == 1 and sep[place + 1:place + 2] == ")"
    return False


def _beside_redirections(words: list[str]) -> bool:
    """Whether anything but redirections and their targets stands here."""
    i = 0
    while i < len(words):
        if re.match(r"\d*(?:[<>]|&>)", words[i]):
            i += 1 if re.search(r"[\w./~$-]\Z", words[i]) else 2
        elif words[i].isdigit() and words[i + 1:i + 2] and words[i + 1][0] in "<>":
            i += 1
        else:
            return True
    return False


def _non_commands(segments: list[tuple[list[str], str]]) -> tuple[set[int], set[int]]:
    """Operators inside tests, arrays and case patterns do not introduce programs. The second
    set holds the case patterns alone: the shell does not look for files that fit them."""
    skip, cases, patterns = set(), set(), []
    test = False
    value = 0
    for at, (words, sep) in enumerate(segments):
        first = next((w for w in words if w not in _LEADERS), "")
        if value:
            skip.add(at)
            value = max(0, value + sep.count("(") - sep.count(")"))
            continue
        if sep.startswith("(") and words and _ASSIGN_RE.fullmatch(words[-1]):
            value = sep.count("(") - sep.count(")")
        elif sep.startswith("((") and first in ("", "for") and _is_arithmetic(segments, at):
            value = sep.count("(") - sep.count(")")
        if test or (first == "[[" and not getattr(first, "quoted", False)):
            skip.add(at)
            closed = next((i for i, w in enumerate(words) if w == "]]" and not getattr(w, "quoted", False)), None)
            test = closed is None
            if closed is not None and _beside_redirections(words[closed + 1:]):
                raise _Unreadable("a command directly after ]] (write ; or && between them)")
            continue
        if not getattr(first, "quoted", False):
            if first == "esac" and patterns:
                patterns.pop()
                skip.add(at)
            elif first == "case" and words[-1] == "esac" and "in" in words[2:-1]:
                skip.add(at)            # an empty case is over at once
                continue
            elif first == "case" and not (patterns and patterns[-1]):
                patterns.append(True)
        if patterns:
            if patterns[-1]:
                skip.add(at)
                cases.add(at)
                if ")" in sep:
                    patterns[-1] = False
            # The reading without quotes cuts ;; into two.
            if ";;" in sep or ";&" in sep or (sep == ";" and not words and segments[at - 1][1] == ";"):
                patterns[-1] = True
    return skip, cases


def _script_keys(path: str, bases: list[Path]):
    """Compare names written and run in this command without opening any scripts."""
    for base in bases:
        name = _PWD_TOKEN_RE.sub(lambda _: str(base), path)
        yield _cf(os.path.normpath(os.path.join(base, name)))


def _script_language(text: str) -> str:
    """A script run directly can name its own interpreter, including via /usr/bin/env."""
    if text.startswith("#!"):
        words = text[2:].partition("\n")[0].split()
        head = _program(words)
        if head is not None and _interpreter_family(_basename(words[head])):
            return "code"
    return "shell"


_SETS_VARIABLES = {"read", "mapfile", "readarray", "printf", "getopts", "let", "eval", "source", ".", "unset", "((",
                   "vared"} | _ASSIGNERS


def _loop_values(toks: list[str], loops: list[tuple[str, list[str]]]) -> list[list[str]]:
    """The command (rm, mv, or what asks or opens an address) for each value of the loops
    around it. A value that is not written in the line (another variable, a command's
    output, a brace) leaves the word as it is, unknown."""
    found = [toks]
    for variable, values in reversed(loops):
        name = re.compile(rf"\$(?:{re.escape(variable)}(?!\w)|\{{{re.escape(variable)}\}})") if variable else None
        if name is None or not any(map(name.search, toks)):
            continue
        if not values or len(values) * len(found) > 64 or not all(re.fullmatch(r"[\w./*?~ +@:-]+", v) for v in values):
            continue
        found = [[name.sub(lambda _: value, w) for w in each] for each in found for value in values]
    return found


# Follow the input a command can actually run. Shells get another shell reading,
# interpreters get a code check, and ordinary here-documents keep only the older
# literal checks. Existing files are opaque, even when used as scripts.
class _CommandInputs:
    def __init__(self, reading: _Reading, work: _CommandWork, carried: bool, piped: str, known: dict[str, str]):
        self.work = work
        self.carried = carried
        self.has_input = carried or bool(reading.bodies or reading.inner) or ">" in reading.text
        self.segments = reading.quoted or []
        self.skip, _ = _non_commands(self.segments)
        self.piped = piped
        self.last = max((at for at, (toks, _) in enumerate(self.segments) if toks), default=-1)
        self.known = known.copy()
        # Also a group can print the lines: (crontab -l; echo "0 3 * * * ...") | crontab -
        self.scheduled = "crontab" in reading.text and any(_takes_schedule(toks) for toks, _ in self.segments)
        self.delayed = known.copy()
        self.bodies = iter(reading.bodies)
        self.documents_by_position: dict[tuple[int, int], _Document] = {}
        self.pipe: set[str] = set()
        self.bindings: dict[str, dict[str, str]] = {}
        self.streams = {sub.value for sub in reading.inner if sub.stream}
        self.outputs = {sub.value for sub in reading.inner if not sub.stream and sub.value != "$TMPDIR"}
        self.readers: dict[str, str] = {}
        self.supplied = False
        if "trap" in reading.text:
            for words, _ in self.segments:
                _set_values(self.delayed, words)

    def loop_segments(self):
        """Try each fixed name of a for loop, as the program, as what rm or mv acts on and as
        the address a web client asks or a browser opens."""
        loops: list[tuple[str, list[str]]] = []
        for at, (toks, sep) in enumerate(self.segments):
            if not toks or at in self.skip:
                yield at, (toks, sep)
                continue
            start = next((i for i, t in enumerate(toks) if t not in ("do", "then", "else", "{")), len(toks))
            words = toks[start:]
            if words[:1] == ["for"] and words[2:3] == ["in"]:
                variable = words[1]
                self.known.pop(variable, None)
                loops.append((variable, list(dict.fromkeys(words[3:]))))
            elif words and words[0] in ("for", "while", "until"):
                loops.append(("", []))
            elif words[:1] == ["done"] and loops:
                loops.pop()
            elif loops:
                head = _program(toks)
                assignments = words[1:] if words and words[0] in _ASSIGNERS else words[:1]
                candidates = []
                for variable, values in reversed(loops):
                    if any(w.startswith(variable + "=") for w in assignments):
                        values.clear()
                    if head is not None and toks[head] in ("$" + variable, "${" + variable + "}"):
                        candidates = values
                        break
                if candidates and all(re.fullmatch(r"[\w.-]+", _basename(v)) and not _has_glob_char(v)
                                      for v in candidates):
                    for value in candidates:
                        yield at, ([*toks[:head], value, *toks[head + 1:]], sep)
                    continue
                if words and words[0] in _SETS_VARIABLES:
                    for _, values in loops:
                        values.clear()
                name = _basename(toks[head]) if head is not None else ""
                if name in ("rm", "mv"):
                    yield from ((at, (each, sep)) for each in _loop_values(toks, loops))
                    continue
                if name in _WEB_CLIENTS or name in _OPENERS:
                    # Beside the command as written, whose hidden address counts too.
                    yield from ((at, (each, sep)) for each in _loop_values(toks, loops)
                                if any(map(_SF_HOST_RE.search, each)))
            yield at, (toks, sep)

    def pipes(self, at: int) -> bool:
        return self.segments[at][1].strip() in ("|", "|&")

    def handed(self, toks: list[str]) -> list[str]:
        """The org addresses that printed text gives to a web client or a browser behind xargs."""
        if not self.pipe or not {*map(_basename, toks)} & (_WEB_CLIENTS | _OPENERS) or "xargs" not in map(_basename, toks):
            return []
        return [word for text in self.pipe for word in text.split() if _SF_HOST_RE.search(word)]

    def previous(self, at: int) -> list[str] | None:
        if at and not self.pipe and self.pipes(at - 1):
            return self.segments[at - 1][0]
        return None

    def commands(self, at: int, toks: list[str]) -> list[str]:
        printed = self.piped == "shell" and at == self.last
        if printed and not self.supplied and _unknown_input(toks):
            raise _Unreadable(_UNKNOWN_INPUT)
        if self.pipes(at) and at + 1 < len(self.segments):
            printed = _runs_output(self.segments[at + 1][0])
        if self.scheduled:
            return [_SCHEDULE_RE.sub("", text) for text in _carried_commands(toks, self.known, self.delayed, True)]
        return _carried_commands(toks, self.known, self.delayed, printed)

    def saved(self, path: str, bases: list[Path]) -> set[str]:
        return {s for key in _script_keys(path, bases) for s in self.work.files.get(key, ())}

    def forward(self, at: int, stdin: set[str], outputs: list[str], bases: list[Path]):
        """Save possible file contents and forward known text through a pipe."""
        if not stdin:
            return
        for path in outputs:
            for key in _script_keys(path, bases):
                prior = self.work.files.setdefault(key, set())
                if not stdin <= prior:
                    prior.update(stdin)
                    self.work.revision += 1
        if self.pipes(at):
            self.pipe = stdin
        elif self.piped and at == self.last:
            self.supplied = True
            for text in stdin:
                yield self.piped, text

    def body(self, at: int, index: int) -> _Document:
        # Different programs in a loop receive the same document.
        if (at, index) not in self.documents_by_position:
            doc = next(self.bodies, None)
            if doc is None:
                raise _Unreadable("the here-document has no body")
            self.documents_by_position[at, index] = doc
        return self.documents_by_position[at, index]

    def documents(self, at: int, toks: list[str], bases: list[Path]):
        """Collect the redirected input before deciding which program receives it."""
        stdin, self.pipe = self.pipe, set()
        outputs, sources = [], []
        command = _invocation(toks)
        for index, (op, path) in enumerate(command.redirects):
            if op in ("<<", "<<-"):
                doc = self.body(at, index)
                text = doc.text
                yield "data", text
                if not doc.quoted:
                    text, expansions = _substitution_words(text, body=True)
                    for expansion in expansions:
                        yield "expansion", expansion.text
                    text = _DOCUMENT_ESCAPE.sub(r"\1", text)
                stdin.add(text)
            elif op == "<":
                sources.append(path)
                stdin.update(self.saved(path, bases))
            elif op in (">", ">>", ">|"):
                outputs.append(path)
        words, head = command.words, command.head
        if head is None:
            return
        program, args = words[head], words[head + 1:]
        name = _basename(program)
        family = _interpreter_family(name)
        if name in ("cat", "tee") or name in _PRINTERS:
            if name == "cat":
                for path in args:
                    if not path.startswith("-"):
                        stdin.update(self.saved(path, bases))
            elif name == "tee":
                outputs.extend(a for a in args if not a.startswith("-"))
            elif outputs or self.pipes(at):
                stdin = set(_carried_commands(toks, self.known, self.delayed, True))
            else:
                return
            yield from self.forward(at, stdin, outputs, bases)
            return
        if name in _LINE_EDITORS:
            for option, path in zip(args, args[1:]):
                if option in ("-S", "-u") and name != "ed":
                    stdin.update(self.saved(path, bases))
            for text in stdin:
                for run in _editor_input(name, args, text):
                    yield "child", run
            return
        if _is_shell(program) or name in ("source", "."):
            script, language = _shell_script(args), "shell"
        elif family:
            inline, script = _interpreter_input(family, args)
            language = "code"
            if self.carried:
                for code in inline:
                    yield "code", code
        elif "/" in program:
            script, language = program, ""
        else:
            return
        if script:
            standard = script in ("-", "/dev/stdin")
            for source in sources if standard else [script]:
                if source in self.streams:
                    self.readers[source] = language
            for text in stdin if standard else self.saved(script, bases):
                if not language and text.startswith("#!"):
                    yield "shell", text[2:].partition("\n")[0].strip()    # the system runs this line
                yield language or _script_language(text), text

    def children(self, at: int, toks: list[str], bases: list[Path], actual: bool):
        """Both splits keep the shell checks. Only real commands consume input and assign values."""
        children = _nested_commands(toks)
        if actual:
            if self.has_input or self.work.files:
                for kind, text in self.documents(at, toks, bases):
                    yield kind, text
                    if kind == "code" and self.carried:
                        children.extend(_code_commands(text))
            if self.carried:
                children.extend(self.commands(at, toks))
            _set_values(self.known, toks)
        for inner in dict.fromkeys(children):
            if actual and inner in self.outputs:
                # sh -c "$(cat <<...)" consumes the output just like a pipe.
                self.readers[inner] = "shell"
            elif inner.strip():
                yield "child", inner


def _document_literals(text: str):
    """Preserve the old checks for literal command names and protected paths in data."""
    text = _without_client_names(text)
    paths = [w for w in _EMBEDDED_WORDS.findall(text)
             if _PROTECTED_PART.search(w) or _targets_guarded_file(w)]
    if paths:
        yield ["cat", *dict.fromkeys(paths)]
    if _names(text) & (_CHECKED_PROGRAMS | {"sf", "sfdx", "sfdx-cli", "cli"}):
        for words, _ in _segments_with_separators(text):
            if any(_is_sf_token(w) or _basename(w) in _CHECKED_PROGRAMS for w in words):
                yield words


class _WorkingFolders:
    """Each split tracks its own directories. Only an ungrouped cd followed by && narrows them."""

    def __init__(self, start: list[Path], workspace: Path, unknown: bool, grouped: bool, cdpath: bool):
        self.start, self.workspace = start, workspace
        self.seen, self.current = list(start), list(start)
        self.unknown, self.grouped, self.cdpath = unknown, grouped, cdpath

    def advance(self, toks: list[str], sep: str) -> None:
        target = _cd_target(toks)
        searched = target if self.cdpath else None
        if target is not None and (not target or sep in ("`", "(") or searched):
            _add_cwds(self.seen, _possible_cwds(toks, self.current))
            self.seen = _widened_cwds(self.seen, self.start, self.workspace)
            if searched:
                _add_cwds(self.seen, _next_cwds(self.seen, searched))
            self.current, self.unknown = list(self.seen), True
            return
        moved = _next_cwds(self.current, target) if target is not None else []
        _add_cwds(self.seen, moved)
        if sep != "&&" or self.grouped:
            self.current = list(self.seen)
        elif moved:
            self.current = list(dict.fromkeys(moved))


# The record check and both hook adapters consume the same events. Each text
# has its own input and folder state. Only quote-aware segments can trigger
# runtime checks. The older split still checks literal names and paths.
def _read_commands(command: str, workspace: Path, cwd: Path | list[Path], _depth: int = 0, unknown: bool = False,
                   *, carried: bool = False, work: _CommandWork | None = None):
    """Bracket each reading with text and end events. Report a failed reading as an error."""
    try:
        yield from _walk_commands(command, workspace, cwd, _depth, unknown, carried, work or _CommandWork())
    except (ValueError, RecursionError) as exc:
        yield "error", str(exc)


# Lines from the set-up guides of common tools: their output only sets this shell's variables.
_SETUP_LINE_RE = re.compile(
    r"""(?<![\w./-])eval[ \t]+(["']?)\$\([ \t]*(?:ssh-agent(?:[ \t]+-s)?|(?:/[\w./-]+/)?brew[ \t]+shellenv(?:[ \t]+(?:ba|z)?sh)?|"""
    r"(?:pyenv|rbenv|nodenv|goenv|jenv)[ \t]+(?:virtualenv-)?init(?:[ \t]+-(?:-?\w[\w-]*)?)*(?:[ \t]+(?:ba|z)?sh)?|"
    r"fnm[ \t]+env(?:[ \t]+--\w[\w-]*(?:(?:=|[ \t]+)(?:ba|z)sh)?)*|"
    r"direnv[ \t]+(?:hook|export)[ \t]+(?:ba|z)sh|(?:mise|starship|zoxide)[ \t]+(?:activate|init)[ \t]+(?:ba|z)sh|"
    r"conda[ \t]+shell\.(?:bash|zsh|posix)[ \t]+hook)[ \t]*\)\1(?=\s|[;&|)]|\Z)")


def _walk_commands(command: str, workspace: Path, cwd: Path | list[Path], depth: int, unknown: bool,
                   carried: bool, work: _CommandWork, piped: str = "",
                   inherited: dict[str, str] | None = None):
    if not command:
        return
    start = list(cwd) if isinstance(cwd, list) else [cwd]
    if not work.visit(command, start, unknown, depth, piped, carried, inherited or {}):
        return
    # Beside an org command every `eval` stays suspect.
    setup = "eval" in command and not re.search(r"(?<![\w-])(?:sf|sfdx|torque)(?![\w-])", command)
    reading = _prepare(_SETUP_LINE_RE.sub("true", command) if setup else command)
    yield "text", (reading.text, start)
    all_dirs = list(start)
    inputs = _CommandInputs(reading, work, carried, piped, inherited or {})
    if carried and reading.quoted is None and not isinstance(command, _MaybeCommand):
        yield "unreadable", "the command's quotes do not close"
    uses_cdpath = "cdpath" in reading.text.casefold()
    for segments in (reading.quoted, reading.loose):
        if not segments:
            continue
        grouped = any(_GROUPING_CHARS.intersection(sep) for _, sep in segments)
        dirs = _WorkingFolders(start, workspace, unknown, grouped, uses_cdpath)
        primary = segments is reading.quoted
        entries = inputs.loop_segments() if primary and "for" in reading.text else enumerate(segments)
        cases = _non_commands(segments)[1] if "case" in reading.text and reading.quoted else ()
        for at, (toks, sep) in entries:
            if at in cases or isinstance(command, _Sentence):
                toks = [w for w in toks if not re.fullmatch(r"[*?]+", w)]
            bases = _env_cwds(toks, dirs.current, workspace)
            uncertain = dirs.unknown
            work.segment(toks, bases)
            actual = primary and at not in inputs.skip
            if primary and reading.inner:
                for tok in toks:
                    for marker in _OUTPUT_WORD.findall(tok):
                        inputs.bindings[marker] = inputs.known.copy()
            if actual and carried and toks and not isinstance(command, _Sentence):
                yield "inspect", (toks, inputs.previous(at), inputs.known.copy(), dirs.current[0])
            if actual:
                toks = [*toks, *inputs.handed(toks)]
            if actual and inputs.known and _calls_web_client(toks):
                certain = {n: value for n, value in inputs.known.items() if _set_once(reading.text, n)}
                toks = [_filled_word(w, certain) for w in toks]
            yield "segment" if actual else "legacy", (toks, sep, bases, uncertain)
            if toks:
                if actual and inputs.known:
                    filled = [_filled_word(w, inputs.known) for w in toks]
                    if filled != toks:
                        toks = filled
                        yield "segment", (toks, sep, bases, uncertain)
                for kind, text in inputs.children(at, toks, bases, actual):
                    if kind == "data":
                        for words in _document_literals(text):
                            yield "legacy", (words, "", bases, uncertain)
                    elif kind == "code":
                        yield "code", (text, bases, uncertain)
                        for path in _embedded_paths(text):
                            yield "legacy", (["cat", path], "", bases, uncertain)
                    elif kind != "child" or text != command:
                        scope = inputs.known if kind == "expansion" else None
                        yield from _walk_commands(text, workspace, bases, depth + 1, uncertain,
                                                  carried and actual, work, inherited=scope)
            dirs.advance(toks, sep)
        _add_cwds(all_dirs, dirs.seen)
    for inner, value, _ in reading.inner:
        yield from _walk_commands(inner, workspace, all_dirs, depth + 1, unknown, carried, work,
                                  inputs.readers.get(value, ""), inputs.bindings.get(value))
    for alternative, real in reading.alternatives:
        yield from _walk_commands(alternative, workspace, start, depth + 1, unknown, carried and real, work,
                                  inherited=inherited)
    yield "end", None


# ${NAME:-word}, ${NAME-word}, ${NAME:=word}, ${NAME=word}, ${NAME:+word} and
# ${NAME+word}: the shell can put the word in their place.
_PARAM_WORD_RE = re.compile(r"\$\{[A-Za-z_][A-Za-z0-9_]*:?[-=+]([^{}]*)\}")
# An assignment with a value that holds nothing to expand: NAME=value in Bash and
# $NAME = value in PowerShell (as _powershell_as_bash writes it), the value plain or
# in quotes; and a later $NAME or ${NAME}.
_KNOWN_VALUE_RE = re.compile(
    r"(?:^|(?<=[\s;&|(){}`'\"]))(?P<name>[A-Za-z_][A-Za-z0-9_]*)="
    r"(?P<value>'[^']*'|\"[^\"$`]*\"|[^\s;&|(){}<>`'\"$\\]*)(?=[\s;&|(){}<>`'\"]|$)"
    r"|\$(?P<psname>[A-Za-z_][A-Za-z0-9_]*)[ \t]*=[ \t]*"
    r"(?P<psvalue>'[^']*'|\"[^\"$`]*\"|[^\s;&|(){}<>`'\"$\\=][^\s;&|(){}<>`'\"$\\]*)"
    r"|\$(?:\{(?P<braced>[A-Za-z_][A-Za-z0-9_]*)\}|(?P<plain>[A-Za-z_][A-Za-z0-9_]*)(?![A-Za-z0-9_]))")
# A value written in as it is: no space, quote or character the reader splits at.
_PLAIN_VALUE_RE = re.compile(r"[\w./~:@%+,=*?\[\]-]*")


def _values_reading(command: str) -> str:
    """command with what its variables could hold written in: the word of
    ${NAME:-word} (and the -, =, :=, + and :+ forms), and for $NAME or ${NAME} the
    value an earlier assignment in the same command gave it (C=clients/acme; rm
    $C/x). The command as written is read too; this reading only adds what the
    shell could make of those words. A value with a space, a quote or anything to
    expand is left unknown."""
    text = _PARAM_WORD_RE.sub(lambda m: m.group(1), command)
    known: dict[str, str] = {}

    def fill(m: re.Match) -> str:
        name = m.group("name") or m.group("psname")
        if name:
            raw = m.group("value") if m.group("name") else m.group("psvalue")
            value = raw[1:-1] if raw[:1] in ("'", '"') and len(raw) > 1 else raw
            if os.name == "nt":
                # Windows reads a backslash as a separator, and the splitter would eat it.
                value = value.replace("\\", "/")
            if _PLAIN_VALUE_RE.fullmatch(value):
                known[name] = value
            else:
                known.pop(name, None)
            return m.group(0)
        return known.get(m.group("braced") or m.group("plain"), m.group(0))
    return _KNOWN_VALUE_RE.sub(fill, text)


def _nested_commands(toks: list[str]) -> list[str]:
    """Shell -c, eval and PowerShell commands also count in the older reading."""
    found = _shell_c_strings(toks)
    for i, tok in enumerate(toks):
        if _basename(tok) == "eval" and _command_position(toks, i):
            found.append(" ".join(toks[i + 1:]))
            break
    for i, tok in enumerate(toks[:-1]):
        name = _basename(tok)
        if name in ("powershell", "pwsh") and _command_position(toks, i):
            found.extend(_powershell_commands(shlex.join(toks[i:]))[1:])
            break
        if name == "cmd" and _command_position(toks, i):
            text = next((" ".join(toks[at + 1:]) for at in range(i + 1, len(toks))
                         if toks[at].casefold().lstrip("/") in ("c", "k") and toks[at][0] == "/"), "")
            if text:
                found.extend(_powershell_commands(text.replace("^", "")))
            break
    return found


# ksh93, bash5, bash-5.2: a shell's name with its version.
_SHELL_VERSION_RE = re.compile(r"(?<=sh)[-_]?\d[\d.]*$")
# The option letters that take the next word as their value, in one of the shells.
_SHELL_VALUED = re.compile(r"[oOATR]")


# The letter escapes of ANSI-C ($'...') quoting, as Bash decodes them.
_ANSI_C = {"a": "\a", "b": "\b", "e": "\x1b", "E": "\x1b", "f": "\f", "n": "\n", "r": "\r", "t": "\t", "v": "\v",
           "\\": "\\", "'": "'", '"': '"', "?": "?"}


def _ansi_c(text: str) -> str:
    """The text of a $'...' word as Bash decodes it: the letter escapes, one to three
    octal digits, \\x with one or two hex digits, \\u with up to four and \\U with up
    to eight, \\cX; an escape Bash does not know keeps its backslash; and a NUL ends
    the text, as it does in Bash. The one Bash-compatible decoder, which build-only's
    _decode_ansi_c and connected_routes both use, so the two gates agree with bash
    (a trailing invalid escape no longer makes the build-only gate fail open)."""
    out, i = [], 0
    while i < len(text):
        c = text[i]
        follower = text[i + 1:i + 2]
        if c != "\\" or not follower:
            out.append(c.encode("utf-8", "surrogateescape"))
            i += 1
        elif follower in _ANSI_C:
            out.append(_ANSI_C[follower].encode("utf-8"))
            i += 2
        elif follower in "01234567":
            digits = re.match(r"[0-7]{1,3}", text[i + 1:]).group()
            out.append(bytes([int(digits, 8) & 0xFF]))
            i += 1 + len(digits)
        elif follower in "xuU" and re.match(r"[0-9A-Fa-f]", text[i + 2:i + 3]):
            digits = re.match(r"[0-9A-Fa-f]{1,%d}" % {"x": 2, "u": 4, "U": 8}[follower], text[i + 2:]).group()
            value = int(digits, 16)
            if follower == "x":
                out.append(bytes([value]))
            elif value < 0x110000:
                out.append(chr(value).encode("utf-8", "surrogatepass"))
            elif value < 0x80000000:
                # Bash still writes the older five-byte and six-byte UTF-8 forms.
                length = 4 if value < 0x200000 else 5 if value < 0x4000000 else 6
                prefix = {4: 0xF0, 5: 0xF8, 6: 0xFC}[length]
                out.append(bytes([prefix | value >> (6 * (length - 1))] +
                                 [0x80 | (value >> shift) & 0x3F
                                  for shift in range(6 * (length - 2), -1, -6)]))
            i += 2 + len(digits)
        elif follower == "c" and text[i + 2:i + 3]:
            # Bash controls the first byte, then keeps the rest of a UTF-8 character.
            value = text[i + 2].encode("utf-8", "surrogateescape")
            control = 0x7F if value[0] == 0x3F else value[0] & 0x1F
            out.append(bytes([control]) + value[1:])
            i += 4 if text[i + 2:i + 4] == "\\\\" else 3
        else:
            out.append((c + follower).encode("utf-8", "surrogateescape"))
            i += 2
    return b"".join(out).split(b"\0", 1)[0].decode("utf-8", "surrogateescape")


def _decode_ansi_c(command: str) -> str:
    """Decode bash/zsh ANSI-C quoting ($'\\x63lients' is 'clients') into an ordinary
    single-quoted word, with _ansi_c (the Bash-compatible decoder), and drop the $ of
    locale quoting ($"...")."""
    return _ANSI_C_RE.sub(lambda m: shlex.quote(_ansi_c(m.group(1))), command).replace('$"', '"')


def _is_shell(tok: str) -> bool:
    return _SHELL_VERSION_RE.sub("", _basename(tok)) in SHELL_HEADS


def _shell_c_strings(toks: list[str]) -> list[str]:
    """The command strings passed to a shell with -c. The command is the first plain word
    after all options, wherever -c stands among them (-ec, -c -e, -o errexit -c, --rcfile F
    -c, +e -c, -co errexit). The shells differ in which options take a value, so each plain
    word that could be a value or the command is returned: reading one more is the safe side."""
    found: list[str] = []
    toks = _without_redirections(toks)
    for i, tok in enumerate(toks):
        if not _is_shell(tok) or not _command_position(toks, i):
            continue
        plain: list[str] = []
        room, runs, options, read_only = 1, False, True, False
        words = (toks[j] for j in range(i + 1, len(toks)))
        for word in words:
            if options and word in ("--help", "--version", "--dump-strings", "--dump-po-strings"):
                break                       # these print something and run nothing
            if options and word in ("--rcfile", "--init-file"):
                next(words, None)           # always a value, also when it reads -c
            elif options and word in ("-", "--"):
                if not runs:
                    break                   # the next word is a script, not a command
                options = False
            elif options and word.startswith("--"):
                name, eq, value = word.partition("=")
                runs = runs or name.startswith("--c")       # fish --command
                if eq:
                    plain.append(value)
                room += 1
            elif options and word[:1] in ("-", "+"):
                runs = runs or "c" in word or "$" in word   # bash $OPTS: it can be anything
                if re.fullmatch(r"[-+][a-zA-Z]*n[a-zA-Z]*", word) and word not in ("-login", "-norc", "-noprofile"):
                    read_only = word[0] == "-"              # -n reads the command without running it
                room += len(_SHELL_VALUED.findall(word))
                if any(char.isspace() for char in word):
                    plain.append(word.partition("c")[2])    # fish -c'...'
                    room += 1
            else:
                if not runs and "$" in word and not plain and not any(c.isspace() for c in word):
                    # An unknown option may supply -c. A script path alone is not code.
                    runs = True
                    continue
                if "$" in word and len(word) < 40 and not any(char.isspace() for char in word):
                    runs, room = True, room + 1
                plain.append(word)
                if runs and not read_only and len(plain) < room:
                    found.append(word)   # an ambiguous option may have taken no value
            if len(plain) >= room:
                break
        found += plain if runs and not read_only else []
    return found


# PowerShell, as far as the Bash scan reads it. Its escape character is the backtick
# (never a substitution), its names ignore case, and these cmdlets and aliases are
# commands the scan already knows under another name.
_PS_HEADS = {"set-location": "cd", "sl": "cd", "chdir": "cd", "cd": "cd",
             "push-location": "pushd", "pushd": "pushd", "pop-location": "popd", "popd": "popd",
             "get-childitem": "ls", "gci": "ls", "dir": "ls", "ls": "ls",
             "copy-item": "cp", "cpi": "cp", "copy": "cp", "cp": "cp",
             "remove-item": "rm", "ri": "rm", "del": "rm", "erase": "rm", "rd": "rm", "rmdir": "rm", "rm": "rm",
             "move-item": "mv", "mi": "mv", "move": "mv", "rename-item": "mv", "rni": "mv", "ren": "mv",
             "mv": "mv", "tree": "tree", "findstr": "grep", "xcopy": "cp", "robocopy": "cp"}
# One of those names where a command can start, then the rest of its simple command.
_PS_HEAD_RE = re.compile(r"(?<![\w./\\$-])(" + "|".join(sorted(map(re.escape, _PS_HEADS), key=len, reverse=True))
                         + r")(?![\w./\\-])([^;|&\n(){}]*)", re.IGNORECASE)
_PS_COMPUTED_ROOT = re.compile(r"\([^;|&\n()]*\)([^;|&\n(){}]*)")
# -Recurse and its abbreviations, its alias -s, and -Depth (which implies it).
_PS_RECURSE_RE = re.compile(r"(?<=\s)-(?:r(?:e(?:c(?:u(?:r(?:s(?:e)?)?)?)?)?)?|s|depth)(?=[\s:]|$)", re.IGNORECASE)
# A cmd.exe switch (/s, /q, /e:on) as its own word: /s and /e mean the whole tree.
_CMD_SWITCH_RE = re.compile(r"(?<=\s)/([a-z]{1,2})(?::\S*)?(?=\s|$)", re.IGNORECASE)
_CMD_TREE_HEADS = frozenset({"dir", "del", "erase", "findstr"})
# cmd.exe takes its switches without a space (dir/s/b), and findstr several letters in one (/si).
_CMD_GLUED_RE = re.compile(r"(?<![\w./\\$-])(dir|del|erase|rd|rmdir|tree|findstr|xcopy|copy|move)"
                           r"((?:/[a-z](?::[^\s/\"']*)?)+)(?=[\s;|&\"')]|$)", re.IGNORECASE)
_CMD_JOINED_RE = re.compile(r"(?<=\s)(?:/[a-z]){2,}(?=\s|$)", re.IGNORECASE)
_FINDSTR_LETTERS_RE = re.compile(r"(?<=\s)/[belrsixvnmop]{2,}(?=\s|$)", re.IGNORECASE)
# .NET's own calls: the web clients, and a listing of a whole folder tree.
_NET_WEB_RE = re.compile(r"\bNet\.(?:WebClient|WebRequest|HttpWebRequest|Http\.HttpClient)\b", re.IGNORECASE)
_NET_ADDRESS_RE = re.compile(r"https?://[^\s'\"()<>]+", re.IGNORECASE)
_NET_TREE_RE = re.compile(r"\[(?:System\.)?IO\.Directory\]::(?:Get|Enumerate)\w+\(\s*(?:'([^'\n]*)'|\"([^\"\n]*)\")"
                          r"[^\n;]*?\bAllDirectories\b", re.IGNORECASE)
_ROBOCOPY_SWITCH_RE = re.compile(r"(?<=\s)/(?:" + "|".join(sorted(_ROBOCOPY_TREE)) + r")(?=\s|$)", re.IGNORECASE)
# Names that run a string as a command: only a call that holds one has its quoted
# strings read as commands, so an ordinary message or query is left alone. The
# dot keeps a file extension out: sf.cmd is not cmd.
_PS_EVALUATOR_RE = re.compile(r"(?<![\w.-])(iex|invoke-expression|powershell|pwsh|cmd|invoke-command|icm|scriptblock"
                              r"|invokescript|addscript|start-process|saps|start-job|sajb|wsl)(?![\w-])", re.IGNORECASE)
_PS_ENCODED_FLAGS = frozenset({"-ec"} | {"-" + "encodedcommand"[:n] for n in range(1, 15)})
_PS_MAX_STRINGS = 64


# Get-ChildItem parameters, matched by case-insensitive prefix. -Recurse and -Depth
# are read separately (they turn on recursion); -Path/-LiteralPath name a root; the
# value params take a value that is not a root; the switches take none.
_PS_RECURSE_PARAM_RE = re.compile(r"-(?:r(?:e(?:c(?:u(?:r(?:s(?:e)?)?)?)?)?)?|s)$", re.IGNORECASE)
_PS_DEPTH_PARAM_RE = re.compile(r"-dep(?:t(?:h)?)?$", re.IGNORECASE)
_GCI_PATH_PARAMS = ("path", "literalpath")
_GCI_VALUE_PARAMS = ("filter", "include", "exclude", "attributes", "erroraction", "errorvariable", "outvariable",
                     "warningaction", "warningvariable", "informationaction", "informationvariable", "outbuffer",
                     "pipelinevariable", "progressaction", "ea", "ev", "ov", "wa", "wv", "ia", "iv", "ob", "pv")
_GCI_SWITCH_PARAMS = ("force", "name", "file", "directory", "hidden", "readonly", "system",
                      "followsymlink", "usetransaction", "verbose", "debug", "vb", "db")


def _ps_listing_rest(arg_text: str) -> str | None:
    """Translate recursive listings to ls. Keep possible roots when a parameter is
    ambiguous, discard known option values, and leave cmd.exe switches to the caller."""
    if _CMD_SWITCH_RE.search(arg_text):
        return None
    try:
        words = shlex.split(arg_text, posix=True)
    except ValueError:
        return None
    toks = [part for tok in words for part in ([tok] if tok.startswith("-") else tok.split(",")) if part]
    roots: list[str] = []
    recursive = uncertain = explicit = False
    i = 0
    while i < len(toks):
        tok = toks[i]
        i += 1
        if not tok.startswith("-") or tok == "-":
            roots.append(tok)
            continue
        head, _, attached = tok.partition(":")
        if _PS_RECURSE_PARAM_RE.fullmatch(head):
            recursive = True
            continue
        if _PS_DEPTH_PARAM_RE.fullmatch(head):
            recursive = True
            if not attached and i < len(toks) and toks[i].isdecimal():
                i += 1
            continue
        name = head[1:].casefold()
        path = any(p.startswith(name) for p in _GCI_PATH_PARAMS)
        value = any(p.startswith(name) for p in _GCI_VALUE_PARAMS)
        switch = any(p.startswith(name) for p in _GCI_SWITCH_PARAMS)
        if path and not (value or switch):
            explicit = True
            if attached:
                roots.extend(attached.split(","))
            elif i < len(toks):
                roots.append(toks[i])
                i += 1
        elif not attached and value and not switch and i < len(toks) and not toks[i].startswith("-"):
            i += 1
        elif not attached and not value and (path or not switch):
            uncertain = True
    if recursive:
        if uncertain and not explicit:
            roots.append(".")
        # With -Recurse a wildcard selects files below its parent folder.
        roots = [(os.path.dirname(r) or ".") if _has_glob_char(r) else r for r in roots]
        roots.insert(0, "--recursive")
    return "".join(" " + shlex.quote(part) for part in roots)


_PS_ESCAPED_MARKS = frozenset("\"'#$;&|()<>{}")
_PS_TOKEN_EDGES = frozenset(" \t\r\n;(){}|&,")
_PS_PLAIN_RE = re.compile(r"[^\s;|&(){}#<`'\"$@\[!?-]+")
_PS_HERE_RE = re.compile(r"@(['\"])[ \t]*\r?\n")
_PS_VARIABLE_RE = re.compile(r"\$(?:\{[^}]*\}|[?$^]|[\w:]+)")
_PS_TYPE_RE = re.compile(r"\[[\w.\[\], ]+")
_PS_ATTRIBUTE_RE = re.compile(r"\[[A-Za-z][\w.]*\([^(){}\n]*\)\][ \t]*")
# `Name = ` or `"Name" = ` in a `@{ ... }`
_PS_KEY_RE = re.compile(r"""(?:[\w.-]+|"[^"\n$`]*"|'[^'\n]*'|\$[\w:.]+)[ \t]*=(?!=)[ \t]*""")
_PS_PLAIN_SET_RE = re.compile(r"\$[\w:]+[ \t]*(?:[-+*/%]|\?\?)?=\Z")
# `$x = ...`, `$a, $b = ...`, `$x["a"] = ...`, `"key" = ...`: PowerShell compares with -eq,
# so a plain `=` in a statement sets something, and what follows it can be a command.
_PS_SETS_RE = re.compile(r"""(?:[^;|&\n{}()"'=]|"[^"\n]*"|'[^'\n]*'|\([^;|&\n{}()"'=]*\))*=""")
_PS_WEB_RE = re.compile(r"(?:irm|iwr|curl|wget|invoke-(?:restmethod|webrequest))(?:\.exe)?(?=[ \t])", re.IGNORECASE)
# `Get-ChildItem | Remove-Item`: the listing hands everything in the folder to the next command.
_PS_EMPTIES_RE = re.compile(
    r"(?<![\w./$-])(?:get-childitem|gci|dir|ls)(?:[ \t]+(?:-exclude[ \t]+\S+|(?!-(?:fi|in|exclude\b))-[\w:$]+|\.{1,2}/?|(?:\./)?\*|"
    r"\$PWD)(?![^\s|]))*[ \t]*\|[ \t]*(?:(?:where-object|where|sort-object|sort|select-object|select)(?![\w./-])"
    r"[^|;{}\n]*(?:\{[^|;{}]*\}[^|;{}\n]*)?\|[ \t]*)*(?:remove-item|ri|rm|del|erase|rd|rmdir|move-item|mi|mv|move)(?![\w./-])", re.IGNORECASE)
_PS_PROCESS_RE = re.compile(r"\[(?:System\.)?Diagnostics\.Process\]::Start\(", re.IGNORECASE)


class _PowerShellText:
    """One pass over a PowerShell line that writes it in Bash's quoting. Strings, here-strings
    and escapes become Bash strings, a comment goes, and a statement that begins with a
    value (`$x.Count`, `"text"`) begins with `echo`: PowerShell runs a variable or a string
    only after `&` or `.`, and otherwise writes it out."""

    def __init__(self, text: str):
        self.text, self.i, self.depth = text, 0, 0

    def inside(self) -> str:
        """The code of a `$( ... )`, whose first character is next."""
        return "$(" + self.nested(inner=True) + ")"

    def nested(self, **kind) -> str:
        """The statements in a pair of brackets whose first character is next."""
        self.depth += 1
        if self.depth > MAX_COMMAND_DEPTH * 4:
            raise _Unreadable("the command is nested too deep to read")
        code = self.code(**kind)
        self.depth -= 1
        return code

    def cast_end(self) -> int:
        """Where the types and attributes that begin here end (`[int]$n`, `[void][IO.File]::X()`,
        `[CmdletBinding()]`), or this place when a value begins here."""
        text, at = self.text, self.i
        while text.startswith("[", at):
            attribute = _PS_ATTRIBUTE_RE.match(text, at)
            if attribute:
                at = attribute.end()
                continue
            open_, end = 0, at
            stop = _PS_TYPE_RE.match(text, at)
            for end in range(at, stop.end() if stop else at):
                open_ += (text[end] == "[") - (text[end] == "]")
                if not open_:
                    break
            if not stop or open_:
                break
            end += 1
            while text[end:end + 1] in (" ", "\t"):
                end += 1
            if text[end:end + 1] not in tuple("$\"'(@["):
                break
            at = end
        return at

    def variable(self) -> str:
        """The variable or `$( ... )` at this place, or a plain `$`."""
        if self.text.startswith("$(", self.i):
            self.i += 2
            return self.inside()
        found = _PS_VARIABLE_RE.match(self.text, self.i)
        self.i = found.end() if found else self.i + 1
        if not found:
            return "\\$"
        return found[0] if re.fullmatch(r"\$[\w:]+|\$\{\w+\}", found[0]) else "${v}"

    def string(self, end: int | None = None) -> str:
        """A double-quoted string from its first character: to its closing quote, or to
        `end`, where a here-string closes."""
        text, out = self.text, []
        size = len(text) if end is None else end
        while self.i < size:
            c, follower = text[self.i], text[self.i + 1:self.i + 2]
            if c == "`" and follower:
                out.append("\\" + follower if follower in "\"$`" else " " if follower in "nrt0" else follower)
                self.i += 2
            elif c == '"' and end is None:
                self.i += 1
                if follower != '"':
                    return '"' + "".join(out) + '"'
                out.append('\\"')
                self.i += 1
            elif c == "$":
                out.append(self.variable())
            else:
                out.append('\\"' if c == '"' else c)
                self.i += 1
        if end is None:
            raise _Unreadable("the command's quotes do not close")
        return '"' + "".join(out) + '"'

    def quoted(self) -> str:
        """The string or here-string that begins here."""
        text = self.text
        here = _PS_HERE_RE.match(text, self.i)
        if here:
            end = text.find("\n" + here[1] + "@", here.end() - 1)
            if end < 0:
                raise _Unreadable("the command's quotes do not close")
            self.i = here.end()
            if here[1] == '"':
                written = self.string(max(end, self.i))
            else:
                written = "'" + text[self.i:max(end, self.i)].replace("'", "'\\''") + "'"
            self.i = end + 3
            return written
        if text[self.i] == '"':
            self.i += 1
            return self.string()
        found = re.compile(r"'((?:[^']|'')*)'").match(text, self.i)
        if found is None:
            raise _Unreadable("the command's quotes do not close")
        self.i = found.end()
        return "'" + found[1].replace("''", "'\\''") + "'"

    def code(self, inner: bool = False, table: bool = False) -> str:
        """Statements, to the text's end, to the `)` that closes a `$(` or, for the values of
        a `@{ ... }`, to its `}`."""
        text, size, out = self.text, len(self.text), []
        start, call, method, opened, computed, later = True, False, False, 0, [], []
        web, blocks = False, 0                  # a web client's line; open script blocks
        while self.i < size:
            i, c = self.i, text[self.i]
            edge = not i or text[i - 1] in _PS_TOKEN_EDGES
            web = web or (edge and _PS_WEB_RE.match(text, i) is not None)
            if c == "@" and text[i + 1:i + 2] == "(":
                self.i += 1                     # `@( ... )`: its statements count
                continue
            key = table and start and not blocks and not opened and _PS_KEY_RE.match(text, i)
            if key:
                # A value is a statement of its own; a string or a number is only looked at.
                self.i = key.end()
                if text[self.i:self.i + 5] in ('"*/*"', "'*/*'"):
                    self.i += 5                 # `Accept = "*/*"`: a content type, no path
                start = re.match(r"[A-Za-z_&{.]", text[self.i:self.i + 1]) is not None
                out.append("\n" if start else "\ntable-entry ")
                continue
            place = c == "@" and text[i + 1:i + 2] == "{"
            if place or c in "$'\"" or (c == "@" and _PS_HERE_RE.match(text, i)):
                sets = start and _PS_SETS_RE.match(text, i)
                if sets and not place and not _PS_PLAIN_SET_RE.match(sets[0]) and "$(" not in sets[0] and c == "$":
                    self.i = sets.end()         # `$x["a"] = ...`, `$a, $b = ...`
                    out.append("${v} =")
                    start = call = False
                    continue
                if start and not (method and c != "$") and (place or not sets):
                    before = "".join(out[-3:]).rstrip()[-1:]
                    out.append("\necho " if before in ("}", ")") else "echo ")
                if place:
                    self.i += 2                 # `-Headers @{ ... }`: one word, its values are read after the line
                    later.append(self.nested(table=True))
                    out.append("${v}")
                else:
                    out.append(self.variable() if c == "$" else self.quoted())
                start = call = False
                continue
            if c in " \t\r":
                out.append(c)
            elif c in "\n;|})":
                if (c == ")" and inner and not opened) or (c == "}" and table and not blocks):
                    self.i += 1
                    return "\n".join(["".join(out), *later])
                web, blocks = False, blocks - (c == "}")
                opened -= c == ")"
                out.append(c)
                if c == ")" and computed[-1:] == [opened]:
                    computed.pop()
                    out.append(" ${v} ")        # `& (...)`: the program is computed
                start, call, method = True, False, False
            elif c == "{":
                out.append("{\n")               # what a block holds are statements of its own
                start, call, method = True, False, False
                web, blocks = False, blocks + 1
            elif c == "(" and not start and web and text[i - 1] in " \t":
                self.i += 1                     # `irm -Uri ($base + "/x") -Method Delete`: one word
                later.append(self.nested(inner=True))
                out.append("${v} ")
                continue
            elif c == "(":
                out.append(c)
                start, call, method = True, False, bool(re.match(r"[\w\]]", text[i - 1:i]))
                computed += [opened] if text[:i].rstrip()[-1:] == "&" and text[:i].rstrip()[-2:] != "&&" else []
                opened += 1
            elif c == "&":
                both = text.startswith("&&", i)
                out.append("&&" if both else "&")
                self.i += both
                start, call = both, not both
            elif c == "#" or text.startswith("<#", i):
                block = c == "<"
                if edge:
                    end = text.find("#>" if block else "\n", i)
                    self.i = size if end < 0 else end + 2 * block
                    out.append(" ")
                    continue
                out.append("\\<\\#" if block else "\\#")
                self.i += block
                start = call = False
            elif c == "`":
                follower = text[i + 1:i + 2]
                out.append("\\" + follower if follower in _PS_ESCAPED_MARKS else follower)
                self.i += 1
                start = call = False
            elif edge and re.compile(r"--%(?=\s|\Z)").match(text, i):
                tail = re.compile(r"[^|\n]*").match(text, i + 3)
                out.append("--%" + re.sub(r"([\"'#;&()<>$`{}])", r"\\\1", tail[0]))
                self.i = tail.end()
                continue
            elif start and c == "[" and self.cast_end() > i:
                self.i = self.cast_end()
                continue
            elif c == "[" and _PS_PROCESS_RE.match(text, i):
                self.i = _PS_PROCESS_RE.match(text, i).end()
                self.depth += 1
                out.append("start-process " + self.arguments() + "\n")
                self.depth -= 1
                start = False
                continue
            elif start and (c == "!" or re.compile(r"-not\b", re.I).match(text, i)):
                out.append("! ")
                self.i += 1 if c == "!" else 4
                continue
            elif start and re.compile(r"\.[ \t]+\$[\w:]+[ \t]+[A-Za-z]").match(text, i):
                out.append("&")                 # `. $name words`: a call, as with `&`
                start, call = False, True
            elif start and c == "?" and (text[i + 1:i + 2] in " \t{"):
                out.append("where-object ")
                start = False
            else:
                found = _PS_PLAIN_RE.match(text, i)
                out.append(found[0] if found else c)
                self.i = found.end() if found else i + 1
                start = call = False
                continue
            self.i += 1
        if inner or table:
            raise _Unreadable("a parenthesis or brace in this command does not close")
        return "\n".join(["".join(out), *later])

    def arguments(self) -> str:
        """The arguments of a method call, as words: `("sf", "org list")`."""
        out, opened = [], 1
        while self.i < len(self.text):
            c = self.text[self.i]
            if c in "$'\"":
                out.append(self.variable() if c == "$" else self.quoted())
                continue
            self.i += 1
            opened += (c == "(") - (c == ")")
            if not opened:
                return "".join(out)
            out.append(" " if c in ",()" else c)
        raise _Unreadable("a parenthesis in this command does not close")


# PowerShell takes a path with the name of its provider before it: FileSystem::../notes.md.
_PS_PROVIDER_RE = re.compile(r"(?<![\w.-])(?:Microsoft\.PowerShell\.Core\\)?FileSystem::", re.IGNORECASE)


def _powershell_as_bash(command: str) -> str:
    """A PowerShell command line rewritten as far as the Bash scan needs: path
    separators as slashes, its strings, comments, escapes and values in Bash's writing
    (_PowerShellText; a backtick before a line end joins the lines), and the listing,
    copy, remove, move and directory cmdlets under the names the scan knows, with
    -Recurse (and cmd's /s and /e) as --recursive and cmd's other switches dropped, so
    they are not read as paths. A listing cmdlet (Get-ChildItem and its aliases) is read
    by _ps_listing_rest, so its -Filter/-Include/-Exclude/-Depth values are not mistaken
    for its root."""
    command = _CMD_GLUED_RE.sub(lambda m: m[1] + m[2].replace("/", " /"), _PS_PROVIDER_RE.sub("", command))

    def simple(match: re.Match) -> str:
        name = match.group(1).casefold()
        given = _CMD_JOINED_RE.sub(lambda m: m[0].replace("/", " /"), match.group(2))
        if _PS_HEADS[name] == "ls":
            listing = _ps_listing_rest(given)
            if listing is not None:
                # Parentheses end the simple prefix. A computed listing root may be ".".
                computed = _PS_COMPUTED_ROOT.match(match.string, match.end())
                if computed and _PS_RECURSE_RE.search(computed[1]):
                    return "ls --recursive ." + listing + " "
                return "ls" + listing
        # -Path:clients and a,b are -Path clients and a b.
        rest = re.sub(r"(?<=\s)(-[A-Za-z]+):(?!\$(?:true|false)\b)(?=\S)", r"\1 ", given, flags=re.IGNORECASE)
        rest = _PS_RECURSE_RE.sub("--recursive", re.sub(r"\s*,\s*", " ", rest))
        if _PS_HEADS[name] == "mv":
            rest = re.sub(r"(?i)(?<=\s)-(?:literal)?path(?=\s)", "", rest)
            rest = re.sub(r"(?i)(?<=\s)-destination(?=\s)", "--target-directory", rest)
        if name == "findstr":
            rest = _FINDSTR_LETTERS_RE.sub(lambda m: "/s" if "s" in m[0].casefold() else "", rest)
        whole_tree = re.search(r"(?<=\s)/[se](?=\s|$)", rest, re.IGNORECASE)
        if name == "robocopy":
            rest = _ROBOCOPY_SWITCH_RE.sub("--recursive", rest)
        rest = _CMD_SWITCH_RE.sub(lambda m: "--recursive" if m.group(1).casefold() in ("s", "e") else "", rest)
        if whole_tree and name in _CMD_TREE_HEADS:
            # dir /s NAME, del /s NAME and findstr /s TEXT NAME look for NAME in every
            # folder below the current one, so the current folder is searched too. A NAME
            # with a folder before it (..\\*.md) is looked for below that folder.
            rest += " ." + "".join(f" {folder}" for folder in re.findall(r"(?<=\s)([^\s/'\"-][^\s'\"]*)/[^\s/'\"]*[*?][^\s/'\"]*(?=\s|$)", rest))
        return _PS_HEADS[name] + rest
    text = _join_lines(command, powershell=True).replace("\\", "/")
    if not text.isascii():
        from .connected_routes import _PS_CHARACTERS
        text = text.translate(_PS_CHARACTERS)       # PowerShell takes curly quotes and long dashes too
    text = _PS_EMPTIES_RE.sub(lambda m: m[0] + " *", _PowerShellText(text).code())
    text = _PS_HEAD_RE.sub(simple, text)
    # A quoted literal assignment can use the same value tracking as Bash.
    return re.sub(r"""(?m)(^|[;|&])([ \t]*)\$([A-Za-z_]\w*)[ \t]*=[ \t]*(?=['"])""", r"\1\2\3=", text)


def _powershell_commands(command: str) -> list[str]:
    """Everything a PowerShell tool call can run, each as text for the Bash scan:
    the command, a decoded -EncodedCommand, and, when the call names something that
    runs a string (Invoke-Expression, powershell, cmd /c, a script block built from
    text), every quoted string of more than one word, at any nesting. ValueError
    when that cannot be read."""
    found = [_powershell_as_bash(command)]
    evaluates = bool(_PS_EVALUATOR_RE.search(command))
    if evaluates and re.search(r"`[rn]", command):
        found.append(_powershell_as_bash(re.sub(r"(?:`[rn])+", "\n", command)))     # a line end written in a string
    for text in found:
        try:
            words = shlex.split(text, posix=True)
        except ValueError:
            words = [single or double for single, double in re.findall(r"'([^']*)'|\"([^\"]*)\"", text)]
        shell = next((i for i, w in enumerate(words) if _basename(w) in ("powershell", "pwsh")), len(words))
        for i, word in enumerate(words):
            inner = None
            if word.casefold() in _PS_ENCODED_FLAGS and shell < i < len(words) - 1:
                try:
                    inner = _powershell_as_bash(base64.b64decode(words[i + 1], validate=True).decode("utf-16-le"))
                except (ValueError, UnicodeError):
                    raise ValueError("an encoded PowerShell command could not be read") from None
            elif evaluates and re.search(r"\S\s+\S", word):
                # In cmd.exe a caret only takes the meaning from the character after it.
                inner = _powershell_as_bash(word.replace("^", "") if "cmd" in map(_basename, words[:i]) else word)
            if inner and inner not in found:
                if len(found) >= _PS_MAX_STRINGS:
                    raise ValueError("this command holds more quoted strings than the gate reads")
                found.append(inner)
    if _NET_WEB_RE.search(command):
        found += ["curl " + shlex.quote(address) for address in dict.fromkeys(_NET_ADDRESS_RE.findall(command))]
    found += ["ls --recursive " + shlex.quote((single or double or ".").replace("\\", "/"))
              for single, double in _NET_TREE_RE.findall(command)]
    return found


def _direct_substitutions(command: str) -> list[str]:
    """Return the immediate contents of every top-level $(...) and `...` span."""
    found = [m.group(1) for m in re.finditer(r"`([^`]*)`", command)]
    i = 0
    while True:
        idx = command.find("$(", i)
        if idx == -1:
            break
        depth, j = 1, idx + 2
        while j < len(command) and depth:
            if command[j] == "(":
                depth += 1
            elif command[j] == ")":
                depth -= 1
            j += 1
        found.append(command[idx + 2:max(idx + 2, j - 1)])
        i = j
    return found


def _mcp_reaches_salesforce(tool_name: str) -> bool:
    """True when an MCP tool name (mcp__<server>__<tool>) indicates Salesforce
    org access, by its server or tool name. Unrelated MCP tools pass."""
    name = tool_name.casefold()
    if any(part in name for part in _MCP_SF_SUBSTRINGS):
        return True
    return any(_MCP_SF_TOKEN_RE.search(part) for part in name.split("__")[1:])


def _mcp_surface(tool_name: str) -> str:
    """"desktop" or "browser" when an MCP tool name (mcp__<server>__<tool>) drives
    the desktop or a browser, otherwise "". Read from the server's name, and for a
    browser from the tool's own name too: Antigravity's browser tools arrive as
    mcp__antigravity__open_browser_url, mcp__antigravity__browser_click_element
    and so on (gate_antigravity)."""
    parts = tool_name.split("__")
    server, tool = "__".join(parts[1:-1]), parts[-1]
    if DESKTOP_SERVER.search(server):
        return "desktop"
    if BROWSER_SERVER.search(server) or "browser" in tool.casefold():
        return "browser"
    return ""


def _mcp_names(tool_name: str, tool_input: object) -> list[str]:
    """The names to classify an MCP call by: its own, and one per server it names
    in an argument. A resource read (ReadMcpResourceTool, Antigravity's
    read_resource) carries its server there, not in the tool name."""
    names = [tool_name]
    tool = tool_name.split("__")[-1]
    if isinstance(tool_input, dict) and "resource" in tool.casefold():
        for key, value in tool_input.items():
            if isinstance(key, str) and key.casefold() in _MCP_SERVER_KEYS and isinstance(value, str) and value:
                names.append(f"mcp__{value}__{tool}")
    return names


def _argument_names(value: object, depth: int = 0):
    """Every string a tool_input uses as an argument name (a dict key), nested."""
    if depth > 8:
        return
    if isinstance(value, dict):
        for key, item in value.items():
            if isinstance(key, str):
                yield key
            yield from _argument_names(item, depth + 1)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _argument_names(item, depth + 1)


def _salesforce_host(tool_input: object) -> str:
    """The first Salesforce org or login host a string argument names (a value or an
    argument name, at any depth, percent escapes decoded), or "". Salesforce's
    public sites do not count."""
    for raw in itertools.chain(_string_values(tool_input), _argument_names(tool_input)):
        for text in dict.fromkeys([raw, urllib.parse.unquote(raw)]):
            for match in _SF_HOST_RE.finditer(text):
                host = match.group(1).casefold()
                if host not in SF_PUBLIC_HOSTS:
                    return host
    return ""


def _mcp_org_reason(tool_name: str, tool_input: dict) -> str:
    """Why build-only mode blocks an MCP call as org access, or "": its server or tool
    name indicates Salesforce, it drives a browser or the desktop, or a string
    argument names a Salesforce org or login host (a server under a neutral name)."""
    names = _mcp_names(tool_name, tool_input)
    if any(_mcp_reaches_salesforce(name) for name in names):
        return ("Build-only mode: this MCP tool looks like Salesforce org access. "
                "Disable Salesforce MCP servers in a build-only workspace.")
    if any(_mcp_surface(name) for name in names):
        return BROWSER_TOOL_REASON
    host = _salesforce_host(tool_input)
    if host:
        return (f"Build-only mode: this MCP tool call names the Salesforce host {host}, which is org access. "
                "Disable that MCP server in a build-only workspace, or run the step yourself outside the "
                "AI session.")
    return ""


def _worktree_copies(workspace: Path) -> list[Path]:
    """The worktrees under the workspace's .claude/worktrees/, resolved. Each may
    hold a copy of clients/ (tracked client files, or files .worktreeinclude
    names), so each is checked as a workspace of its own. Only a folder that is
    not there means no copies: any other error reading it is raised, which blocks
    the call (fail closed), since a copy that cannot be listed cannot be guarded."""
    folder = workspace.joinpath(*WORKTREES_DIR)
    try:
        entries = sorted(p for p in folder.iterdir() if p.is_dir())
    except (FileNotFoundError, NotADirectoryError):
        return []
    copies = [Path(os.path.realpath(str(p))) for p in entries]
    return [c for c in dict.fromkeys(copies) if _cf(str(c)) != _cf(str(workspace))]


def _command_targets(tool_name: str, tool_input: dict, cwd: Path) -> list[Path]:
    """Every path a command names, `~` and $HOME filled in. For a search tool or an MCP
    server, also every text it is given: a path can stand under any name."""
    found: list[Path] = []
    if isinstance(tool_input.get("command"), str):
        texts = [tool_input["command"]]
    else:
        texts = list(_command_strings(tool_input))
        for text in _string_values(tool_input):
            if text and len(text) < 4096 and not re.search(r"[\n\0]", text):
                try:
                    found.append(_resolve(cwd, text))
                except (OSError, ValueError):
                    pass          # no path at all
    for text in texts:
        if "powershell" in tool_name.casefold():
            text = re.sub(r"(?i)\$(?:env:(?:USERPROFILE|HOME)\b|\{env:(?:USERPROFILE|HOME)\})", "$HOME", text).replace("\\", "/")
        for toks, _ in _segments_with_separators(_expand_home_in_command(text)):
            programs = {_basename(tok) for tok in toks} & WEB_READERS.keys()
            for tok in toks:
                for part in (tok, *(file for program in programs for file in sent_file(program, tok))):
                    found += _token_paths(part, cwd)[0]
    return found


_SIGN_IN_FOLDER_RE = re.compile(r"\.sf(?:dx)?(?![\w.-])", re.IGNORECASE)


def _sign_in_reason(tool_name: str, tool_input: dict, cwd: Path) -> str:
    """Build-only mode promises that a session reaches no org. The Salesforce CLI keeps the
    logins it has made in two folders of the home folder; connected mode refuses them too."""
    texts = [text for text in _string_values(tool_input) if _SIGN_IN_FOLDER_RE.search(text)]
    if not texts or (tool_name in SAFE_TOOLS and not PATH_TOOLS.get(tool_name)):
        return ""
    home = Path(os.path.realpath(_home_value()))
    if PATH_TOOLS.get(tool_name):
        raw = tool_input.get(PATH_TOOLS[tool_name])
        targets = [_resolve(cwd, raw)] if isinstance(raw, str) and raw else []
    else:
        command = tool_input.get("command")
        targets = _command_targets(tool_name, {"command": _without_message(command)} if isinstance(command, str)
                                   else tool_input, cwd)
    if any(_is_within(target, home / name) for target in targets for name in (".sf", ".sfdx")):
        return ("Build-only mode: the Salesforce CLI's stored logins stay out of the AI session. "
                "Look at them yourself, in your own terminal.")
    return ""


def decide(tool_name: str, tool_input: dict, workspace: Path, mode: str,
           cwd: Path | None = None) -> tuple[bool, str]:
    if mode != "build-only":
        return True, ""
    reason = _oversized_reason(tool_name, tool_input)
    if reason:
        return False, reason
    with _call_budget():
        try:
            allowed, reason = _decide(tool_name, tool_input, workspace, cwd)
            if allowed:
                reason = _sign_in_reason(tool_name, tool_input, Path(os.path.realpath(str(cwd or workspace))))
            return allowed and not reason, reason
        except BudgetExceeded as exc:
            return False, _budget_reason(exc)


def _too_long(length: int) -> str:
    return (f"this call holds a string of {length:,} characters, longer than the "
            f"{MAX_INPUT_CHARS:,} characters the gate reads")


def _oversized_reason(tool_name: str, tool_input: dict) -> str:
    """Block, before any pattern runs, a call holding a string the gate would parse
    that is longer than MAX_INPUT_CHARS: a command, a path, or any argument of a
    tool whose arguments are all read as possible paths. The contents a file tool
    writes (Write, Edit, MultiEdit, NotebookEdit) and the arguments of tools that
    pass unchecked are not parsed, so they are not limited."""
    if tool_name in SAFE_TOOLS:
        return ""
    key = PATH_TOOLS.get(tool_name)
    if key:
        values = [tool_input.get(key), *(tool_input.get(k) for k in COMMAND_KEYS)]
    else:
        values = itertools.chain(_string_values(tool_input, strict=True), _command_strings(tool_input))
    try:
        longest = max((len(v) for v in values if isinstance(v, str)), default=0)
    except _Unreadable as exc:
        return _command_block_message(_unreadable(str(exc)))
    if longest <= MAX_INPUT_CHARS:
        return ""
    return _unreadable(f"Build-only mode: {_too_long(longest)}; blocking to fail closed. Split the command, "
                       "or put the long text in a file under project/ and pass the file.")


class _call_budget:
    """Share work across checks in one hook call. The outermost caller clears all cached input."""

    @staticmethod
    def clear() -> None:
        _read_code.cache_clear()
        _filter_actions.cache_clear()
        _glob_cache.clear()
        _path_cache.clear()
        _resolved_paths.clear()
        _index_cache.clear()
        _readings.clear()
        _invocations.clear()

    def __enter__(self):
        global _deadline, _glob_matches
        self.owner = _deadline is None
        if self.owner:
            _deadline = time.monotonic() + GATE_TIME_BUDGET
            _glob_matches = 0
            self.clear()
        return self

    def __exit__(self, *exc):
        global _deadline, _glob_matches
        if self.owner:
            _deadline = None
            _glob_matches = 0
            self.clear()
        return False


def _watchdog_fire() -> None:
    """The hard end of the time budget: whatever the gate is doing (a glob inside
    the standard library, a slow disk), block the call and end the process."""
    try:
        sys.stderr.write(_budget_reason(BudgetExceeded(
            f"the gate's {GATE_TIME_BUDGET:g}-second time budget for one call ran out")) + "\n")
        sys.stderr.flush()
    finally:
        os._exit(2)


def _start_watchdog() -> threading.Timer:
    timer = threading.Timer(GATE_TIME_BUDGET + WATCHDOG_GRACE, _watchdog_fire)
    timer.daemon = True
    timer.start()
    return timer


def _decide(tool_name: str, tool_input: dict, workspace: Path, cwd: Path | None,
            org_rules: bool = True, guarded: list[Path] | None = None) -> tuple[bool, str]:
    """The build-only checks, plus (here, so every caller of this function gets it:
    build-only's decide() and connected mode's decide_connected(), not only full
    mode's own separate call) the same protected-record check full mode applies on
    its own: an engagement's binding, and a client's consent, approval and control
    records, are kept from every recognized tool regardless of whether their folder
    is itself guarded below. Here that check is strict: an error inside it blocks
    the call (fail closed), where full mode's own call lets the call through. With
    org_rules False (connected mode), org calls and
    Torque commands pass the rest of this scan (connected mode classifies them
    itself), and `guarded` lists the folders treated as client context (other
    clients' folders, and internal initiatives) in place of the whole clients/
    folder."""
    workspace = Path(os.path.realpath(str(workspace)))
    cwd = Path(os.path.realpath(str(cwd))) if cwd is not None else workspace
    reason = _approval_file_reason(tool_name, tool_input, cwd, strict=True)
    if reason:
        return False, reason
    allowed, reason = _decide_root(tool_name, tool_input, workspace, cwd, False, org_rules, guarded)
    if not allowed:
        return allowed, reason
    try:
        copies_here = _worktree_copies(workspace)
    except OSError as exc:
        folder = workspace.joinpath(*WORKTREES_DIR)
        return False, (f"Build-only mode: the worktrees folder {folder} could not be listed "
                       f"({type(exc).__name__}), so a copy of clients/ it may hold cannot be guarded; blocking "
                       "to fail closed. Fix its permissions or remove it, outside the AI session.")
    for copy in copies_here:
        copies = None if guarded is None else [
            copy / Path(os.path.realpath(str(folder))).relative_to(workspace)
            if Path(os.path.realpath(str(folder))).is_relative_to(workspace)
            else copy / "clients" / Path(folder).name
            for folder in guarded]
        allowed, reason = _decide_root(tool_name, tool_input, copy, cwd, True, org_rules, copies)
        if not allowed:
            return allowed, reason
    return True, ""


def _decide_root(tool_name: str, tool_input: dict, workspace: Path, cwd: Path, copy: bool,
                 org_rules: bool = True, guarded: list[Path] | None = None) -> tuple[bool, str]:
    """_decide_root_for each guarded folder (by default, workspace/clients). An
    empty list still runs once, against a folder that does not exist, so the
    integrity checks (settings, gate files, interpreter, unknown tools) apply."""
    folders = guarded if guarded is not None else [workspace / "clients"]
    for folder in folders or [workspace / "clients" / ".none"]:
        clients = Path(os.path.realpath(str(folder)))
        allowed, reason = _decide_root_for(tool_name, tool_input, workspace, cwd, copy, clients, org_rules)
        if not allowed:
            return allowed, reason
    return True, ""


def _decide_search(tool_name: str, tool_input: dict, clients: Path, cwd: Path) -> tuple[bool, str]:
    raw_path = tool_input.get("path")
    root = _resolve(cwd, str(raw_path)) if raw_path else cwd
    if _reaches(root, clients):
        hint = NARROW_PATH_HINT if raw_path else (
            f" With no path, {tool_name} searches the current directory, which contains clients/. "
            "Pass a path, such as project/ or src/.")
        return False, "Build-only mode: client context stays out of the AI session." + hint
    pattern = str(tool_input.get("pattern") or "")
    if tool_name == "Glob":
        # A brace group ({clients,x}, {x,cl{i,j}ents}) is a set of alternatives:
        # read each as a whole pathname (spaces kept), so an alternative rooted at
        # or above clients/ is not hidden behind a literal-looking {..} prefix. A
        # brace that does not resolve is read as a wildcard (_glob_alternatives).
        alternatives = _glob_alternatives(pattern)
        if any(_reaches(_glob_pattern_root(root, alt), clients) for alt in alternatives):
            return False, ("Build-only mode: client context stays out of the AI session. This Glob pattern "
                           "climbs (..) or is rooted at or above clients/." + NARROW_PATH_HINT)
    glob_field = str(tool_input.get("glob") or "")
    mentions_clients = "clients" in pattern.casefold() or "clients" in glob_field.casefold()
    if mentions_clients and _reaches(cwd, clients):
        return False, "Build-only mode: client context stays out of the AI session." + NARROW_PATH_HINT
    return True, ""


def _decide_file(tool_name: str, tool_input: dict, workspace: Path, cwd: Path, clients: Path,
                 claude_dir: Path, org_rules: bool) -> tuple[bool, str]:
    key = PATH_TOOLS[tool_name]
    if not tool_input.get(key):
        return True, ""
    target = _resolve(cwd, str(tool_input[key]))
    write = tool_name not in READ_TOOLS
    if _is_within(target, clients):
        return False, "Build-only mode: client context stays out of the AI session."
    if write and _targets_guarded_file(target.as_posix()):
        return False, ("Build-only mode: only the owner changes workspace.json, the hook configuration, or a "
                       "client's consent and approval records.")
    if write and not org_rules and _is_within(target, claude_dir) \
            and not _is_within(target, claude_dir / "worktrees"):
        # Connected file tools protect .claude. Each worktree copy gets its own check.
        return False, "Build-only mode: only the owner changes the .claude hook configuration directory."
    if write and (_is_within(target, _package_dir())
                  or _TORQUE_INSTALL_RE.search(target.as_posix())):
        return False, ("Build-only mode: the installed Torque package enforces this mode; "
                       "only the owner changes it.")
    if write and (_in_interpreter(target, True) or _is_shadow_path(target, workspace)):
        return False, ("Build-only mode: this file could replace the gate at the hook's "
                       "Python startup (a torque package, torque.py, a .pth file, "
                       "sitecustomize/usercustomize, or the hook's Python installation); "
                       "only the owner changes it.")
    return True, ""


def _path_decision(reason: str) -> tuple[bool, str]:
    return (False, f"Build-only mode: {reason}.") if reason else (True, "")


def _decide_root_for(tool_name: str, tool_input: dict, workspace: Path, cwd: Path, copy: bool, clients: Path,
                     org_rules: bool = True) -> tuple[bool, str]:
    """decide() for one root: the workspace, or (copy=True) a worktree copy of it
    under .claude/worktrees/, whose clients/ is guarded the same way."""
    claude_dir = Path(os.path.realpath(str(workspace / ".claude")))
    if tool_name.startswith("mcp__") or tool_name in MCP_LIKE_TOOLS:
        # An MCP tool that runs a command (a shell or process server) gets the
        # Bash scan on its command strings before its path arguments are checked.
        for text in _command_strings(tool_input):
            reason = _scan_bash(text, clients, claude_dir, workspace, cwd, org_rules=org_rules, copy=copy,
                                alone=_one_command(text, "Bash"))
            if reason:
                return False, _command_block_message(reason)
        if org_rules:
            reason = _mcp_org_reason(tool_name, tool_input)
            if reason:
                return False, reason
    if tool_name.startswith("mcp__"):
        reason = _mcp_path_reason(tool_name, tool_input, clients, claude_dir, workspace, cwd)
        return _path_decision(reason)
    if tool_name == "LSP":
        reason = _lsp_reason(tool_input, clients, claude_dir, workspace, cwd)
        return _path_decision(reason)
    if tool_name == "EnterWorktree":
        # A worktree copy's own pass has nothing to add: entering is checked
        # against the workspace that holds .claude/worktrees/.
        reason = "" if copy else _enter_worktree_reason(tool_input, workspace, cwd)
        return _path_decision(reason)
    command = tool_input.get("command")
    if tool_name not in SAFE_TOOLS and tool_name != "Bash" and not isinstance(command, str):
        command = next((tool_input[k] for k in COMMAND_KEYS if isinstance(tool_input.get(k), str)), None)
    if tool_name == "Bash" or (tool_name not in SAFE_TOOLS and isinstance(command, str)):
        powershell = "powershell" in tool_name.casefold()
        joined = _join_lines(str(command or ""), powershell)
        alone = _one_command(joined, tool_name)
        text = _without_message(joined)
        # For Bash with comments or documents, let the reader remove data before classifying the line.
        line = _line_of(text, powershell) if powershell or not ("<<" in text or "#" in text) else None
        try:
            texts = _powershell_commands(text) if powershell else [text]
        except ValueError as exc:
            return False, _command_block_message(_unreadable(str(exc)))
        for text in texts:
            reason = _scan_bash(text, clients, claude_dir, workspace, cwd, org_rules=org_rules, copy=copy,
                                alone=alone, line=line)
            if reason:
                return False, _command_block_message(reason)
        return True, ""
    if tool_name in ("Grep", "Glob"):
        return _decide_search(tool_name, tool_input, clients, cwd)
    if PATH_TOOLS.get(tool_name):
        return _decide_file(tool_name, tool_input, workspace, cwd, clients, claude_dir, org_rules)
    if tool_name in SAFE_TOOLS:
        return True, ""
    if tool_name in MCP_LIKE_TOOLS:
        reason = _mcp_path_reason(tool_name, tool_input, clients, claude_dir, workspace, cwd)
        return _path_decision(reason)
    return False, (f"Build-only mode: {tool_name or 'this tool'} is not a tool this mode recognises, "
                   "so it is blocked. Use Bash, Read, Edit, Write, Grep or Glob, or ask the workspace "
                   "owner to run it.")


# The most alternatives a Glob pattern's braces are expanded into; past it the pattern
# is read conservatively, as when a brace does not close.
_GLOB_ALTERNATIVE_LIMIT = 256


def _brace_alternatives(word: str, budget: list[int]) -> list[str] | None:
    """The words one pathname's brace groups make, nested groups included
    ({a,{b,c}}d is ad bd cd), each kept whole. A group with no comma ({x}) is
    literal. None when a brace does not close or the words pass the limit."""
    start = word.find("{")
    while start >= 0:
        depth, commas, end = 0, [], -1
        for at in range(start, len(word)):
            ch = word[at]
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if not depth:
                    end = at
                    break
            elif ch == "," and depth == 1:
                commas.append(at)
        if end < 0:
            return None
        if commas:
            out: list[str] = []
            for a, b in zip([start, *commas], [*commas, end]):
                made = _brace_alternatives(word[:start] + word[a + 1:b] + word[end + 1:], budget)
                if made is None:
                    return None
                out += made
                budget[0] -= len(made)
                if budget[0] < 0:
                    return None
            return out
        start = word.find("{", end + 1)
    return [word]


def _glob_alternatives(pattern: str) -> list[str]:
    """The pathnames a Glob pattern stands for: its brace alternatives, each a whole
    pathname (a space in a folder name is part of it). When the braces do not resolve
    (one never closes, or there are too many alternatives), the pattern is read with
    its first brace as a wildcard, so its root is the folder before that brace."""
    made = _brace_alternatives(pattern, [_GLOB_ALTERNATIVE_LIMIT])
    if made is not None:
        return made
    return [pattern.replace("{", "*", 1)]


def _glob_pattern_root(root: Path, pattern: str) -> Path:
    """The folder a Glob pattern can reach from root: its leading components
    without a wildcard (an absolute pattern starts from its own root), then one
    level up for each `..` later in the pattern that climbs past what came before
    it. `**` may match nothing, so it adds no depth."""
    parts = re.split(r"[/\\]", pattern)
    fixed = 0
    for part in parts:
        if _has_glob_char(part):
            break
        fixed += 1
    try:
        base = _resolve(root, "/".join(parts[:fixed]) or ("/" if pattern[:1] in "/\\" and pattern else "."))
    except (OSError, ValueError):
        return root
    depth = lowest = 0
    for part in parts[fixed:]:
        if part == "..":
            depth -= 1
        elif part not in ("", ".", "**"):
            depth += 1
        lowest = min(lowest, depth)
    for _ in range(-lowest):
        base = base.parent
    return base


def _lsp_reason(tool_input: dict, clients: Path, claude_dir: Path, workspace: Path, cwd: Path) -> str:
    """LSP: only single-file operations, on a named file outside clients/, and
    every string argument checked like an MCP tool's."""
    operation = tool_input.get("operation")
    if not isinstance(operation, str) or operation not in LSP_FILE_OPERATIONS:
        shown = operation if isinstance(operation, str) and operation else "without an operation"
        return (f"LSP {shown} can return results from the language server's whole index, which covers "
                "clients/. Only documentSymbol, hover and goToDefinition on a file outside clients/ "
                "are allowed")
    path = tool_input.get("filePath")
    if not isinstance(path, str) or not path.strip() or "\n" in path or len(path) > 4096:
        return "LSP needs a filePath outside clients/ in this mode"
    return _mcp_path_reason("LSP", tool_input, clients, claude_dir, workspace, cwd, label="this LSP call",
                            hint="")


def _enter_worktree_reason(tool_input: dict, workspace: Path, cwd: Path) -> str:
    """EnterWorktree `path` must name a worktree under .claude/worktrees/ and not
    its clients/. Without `path` (a `name`, or nothing) Claude Code creates a new
    worktree there: a copy of the tracked tree plus the gitignored files
    .worktreeinclude names. That is blocked when the copy would hold client files."""
    dirs = [workspace.joinpath(*WORKTREES_DIR)]
    # A worktree that tracks workspace.json governs itself; the folder it sits in
    # (<workspace>/.claude/worktrees/) is where its siblings, and itself, live.
    parts = workspace.parts
    for i in range(len(parts) - 2):
        if parts[i].casefold() == WORKTREES_DIR[0] and parts[i + 1].casefold() == WORKTREES_DIR[1]:
            dirs.append(Path(*parts[:i + 2]))
    raw = tool_input.get("path")
    if raw is not None:
        if not isinstance(raw, str) or not raw.strip():
            return "EnterWorktree needs a path to a worktree under .claude/worktrees/"
        target = _resolve(cwd, _uri_path(raw))
        t = _cf(str(target))
        for folder in dirs:
            w = _cf(os.path.realpath(str(folder)))
            if t.startswith(w + os.sep):
                inner = re.split(r"[/\\]", t[len(w) + 1:])
                if len(inner) > 1 and inner[1] == "clients":
                    return "client context stays out of the AI session"
                return ""
        return ("EnterWorktree can only enter a worktree under .claude/worktrees/ in this mode; "
                "entering another folder could load its instructions and git state")
    return _worktree_copy_reason(workspace)


def _worktree_copy_reason(workspace: Path) -> str:
    """Why a new worktree of workspace would copy client files, or ""."""
    spec = ":(icase)clients"
    tracked = _git_output(workspace, ["ls-files", "--", spec])
    if tracked is None:
        return ("EnterWorktree could not confirm with git that a new worktree leaves clients/ out, so "
                "it is blocked")
    if tracked.strip():
        return ("clients/ has files tracked in git, so a new worktree would copy them. Ask the owner "
                "to untrack them (git rm -r --cached clients)")
    include = workspace / WORKTREE_INCLUDE
    if not os.path.lexists(include):
        return ""
    try:
        text = include.read_text(encoding="utf-8", errors="replace")
    except OSError:
        text = None
    listed = _git_output(workspace, ["ls-files", "--others", "--ignored", f"--exclude-from={include}",
                                     "--", spec]) if text is not None else None
    if text is None or listed is None or "clients" in text.casefold() or listed.strip():
        return (".worktreeinclude names files in clients/, so a new worktree would copy them. Ask the "
                "owner to change .worktreeinclude")
    return ""


def _uri_path(raw: str) -> str:
    """The path in a file: URI (file:///p, file://host/p, file:/p), parsed with
    urllib: host dropped, percent-escapes decoded, /C:/ read as C:/. Any other
    string is returned unchanged."""
    if raw[:5].casefold() != "file:":
        return raw
    try:
        path = urllib.parse.unquote(urllib.parse.urlparse(raw).path)
    except ValueError:
        return raw
    if re.match(r"^/[A-Za-z]:", path):
        path = path[1:]
    return path


def _command_strings(value: object, depth: int = 0):
    """Every string (or list of strings) held under a COMMAND_KEYS name, at any depth."""
    if depth > 8:
        return
    if isinstance(value, dict):
        for key, item in value.items():
            if isinstance(key, str) and key.casefold() in COMMAND_KEYS:
                if isinstance(item, str):
                    yield item
                elif isinstance(item, (list, tuple)) and all(isinstance(x, str) for x in item):
                    yield " ".join(shlex.quote(x) for x in item)
                    yield from item
            yield from _command_strings(item, depth + 1)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _command_strings(item, depth + 1)


def _string_values(value: object, depth: int = 0, *, strict: bool = False):
    """Every string inside a tool_input (dict values and list items, nested)."""
    if depth > 8:
        if strict:
            raise _Unreadable("the tool input is nested too deeply to read")
        return
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _string_values(item, depth + 1, strict=strict)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _string_values(item, depth + 1, strict=strict)


def _mcp_path_reason(tool_name: str, tool_input: dict, clients: Path, claude_dir: Path, workspace: Path,
                     cwd: Path, label: str = "this MCP tool call",
                     hint: str = ". Disable file-reading MCP servers in a build-only workspace") -> str:
    """Treat every single-line string argument of an MCP tool as a possible path
    (a file:// URI included). Any that lands in clients/, the hook configuration
    or the installed Torque package is blocked; a tree-walking tool (search,
    tree, find, ...) rooted at or above clients/ is blocked too."""
    recursive = any(marker in tool_name.casefold() for marker in _MCP_RECURSIVE_MARKERS)
    for raw in _string_values(tool_input):
        if not raw or "\n" in raw or len(raw) > 4096:
            continue
        for candidate in dict.fromkeys([raw, _uri_path(raw)]):
            try:
                target = _resolve(cwd, candidate)
            except (OSError, ValueError):
                continue
            if _is_within(target, clients) or (recursive and _reaches(target, clients)):
                return f"{label} names client context{hint}"
            if _targets_guarded_file(target.as_posix()) or _is_within(target, claude_dir):
                return f"{label} names workspace.json or the hook configuration"
            if _is_within(target, _package_dir()) or _TORQUE_INSTALL_RE.search(target.as_posix()):
                return f"{label} names the installed Torque package that enforces this mode"
            if _in_interpreter(target, True) or _is_shadow_path(target, workspace):
                return f"{label} names a file that could replace the gate at the hook's Python startup"
    return ""


MODE_STRICTNESS = {"build-only": 2, "connected": 1, "full": 0}


# How connected mode is written in workspace.json while guarded reads are on. A Torque
# from before guarded reads does not know the word, and anything it does not know
# is build-only to it (below): its hook then refuses org work in that workspace
# instead of applying its own, older reading of connected mode.
CONNECTED_GUARDED = "connected-guarded"


def _resolve_ai_access(value: object, approval: object = None) -> str:
    """Only an explicit "full" means full, and only "connected" together with
    approval "required" means connected. Everything else present (null, an
    empty string, a typo, wrong case, a non-string, connected without required
    approval) fails closed to build-only. A missing key is handled by the caller
    and means full, the documented default."""
    if value == "full":
        return "full"
    if value in ("connected", CONNECTED_GUARDED) and approval == "required":
        return "connected"
    return "build-only"


def _home_dir() -> Path:
    home = os.environ.get("HOME") or os.path.expanduser("~")
    return Path(os.path.realpath(home))


def _is_workspace_marker(folder: Path) -> bool:
    """True only for a real Torque workspace root: both clients/ and the
    .torque/templates.json manifest that `torque workspace init` writes. A
    bare clients/ (any plain repo can have one) or a bare .torque/ (older
    torque tooling keeps unrelated state there, e.g. under $HOME) must not,
    on their own, make a folder look like a workspace with a missing config."""
    return (folder / "clients").is_dir() and (folder / ".torque" / "templates.json").is_file()


def _workspace_chain(start: Path, checked: set[Path] | None = None) -> list[tuple[Path, str, bool]]:
    """Every workspace from start upward, nearest first, as (folder, mode,
    mode_known). A folder counts when it has a workspace.json, or a real
    workspace marker (_is_workspace_marker) without one. mode_known is False
    when a workspace.json could not be read or parsed as a JSON object, or
    when the marker has no readable workspace.json alongside it (the config
    may have been removed); both are build-only. The search stops before the
    user's home directory (exclusive): home itself, and anything above it, is
    never treated as or searched for a workspace, since unrelated per-user
    state (e.g. an older torque tooling directory) can live directly under home.
    During discovery, stop at a parent whose chain was already included."""
    home = _cf(str(_home_dir()))
    chain: list[tuple[Path, str, bool]] = []
    for folder in [start, *start.parents]:
        if _cf(str(folder)) == home or (checked is not None and folder in checked):
            break
        if checked is not None:
            checked.add(folder)
        config = folder / "workspace.json"
        if config.is_file():
            try:
                data = json.loads(config.read_text(encoding="utf-8"))
                if not isinstance(data, dict):
                    raise ValueError("workspace.json must be a JSON object")
            except (OSError, ValueError):
                chain.append((folder, "build-only", False))
                continue
            mode = (_resolve_ai_access(data["ai_access"], data.get("approval"))
                    if "ai_access" in data else "full")
            chain.append((folder, mode, True))
        elif _is_workspace_marker(folder):
            chain.append((folder, "build-only", False))
    return chain


def _workspace_mode(start: Path) -> tuple[Path, str, bool]:
    """The governing workspace for start: the strictest wins (build-only, then
    connected, then full). A nested workspace.json (even `{}` or an explicit
    "full") cannot loosen a stricter workspace above it. Returns the nearest
    workspace of the strictest mode, else (start, "full", True)."""
    chain = _workspace_chain(start)
    if not chain:
        return (start, "full", True)
    strictest = max(MODE_STRICTNESS[entry[1]] for entry in chain)
    return next(entry for entry in chain if MODE_STRICTNESS[entry[1]] == strictest)


def _mode_problem(folder: Path) -> str:
    """One sentence when `folder` is build-only because its configuration could not be
    read or was not understood, rather than because the owner set build-only; else "".
    It names the file, what was found and the owner's fix, so a consultant hit by
    blocks for a mode nobody chose has a pointer (claude-A2a#8). An absent ai_access
    key means full by design, so it is not a problem; a deliberate "build-only" is
    not either."""
    config = folder / "workspace.json"
    fix = f"run torque workspace ai-access full --path {folder} to set the mode"
    if config.is_file():
        try:
            data = json.loads(config.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError("workspace.json must be a JSON object")
        except (OSError, ValueError) as exc:
            return (f"workspace.json in {folder} could not be read ({type(exc).__name__}: {exc}), so this "
                    f"workspace is build-only. Correct the JSON, or {fix}.")
        if "ai_access" not in data:
            return ""
        value = data["ai_access"]
        if value == "build-only" or _resolve_ai_access(value, data.get("approval")) != "build-only":
            return ""
        if value in ("connected", CONNECTED_GUARDED):
            return (f"workspace.json in {folder} sets ai_access to {value!r} without \"approval\": "
                    f"\"required\", so this workspace falls back to build-only. Add the approval setting, or {fix}.")
        return (f"workspace.json in {folder} sets ai_access to {value!r}, which is not a known mode, so this "
                f"workspace is build-only. Use \"full\", \"build-only\" or \"connected\", or {fix}.")
    if _is_workspace_marker(folder):
        return (f"{folder} has a workspace marker (clients/ and .torque/templates.json) but no readable "
                f"workspace.json, so it is treated as build-only. {fix[0].upper() + fix[1:]}.")
    return ""


# The command a Claude Code hook should run. If `torque.gate` cannot be imported
# by the hook's interpreter (Torque missing, a broken install, an edited gate),
# the excepthook exits 2 (block) instead of Python's default exit 1, which
# Claude Code treats as a non-blocking error. It contains no double quote and no
# percent sign, so it can be wrapped in double quotes for sh, bash and cmd.
# hook_command runs it with -I (isolated mode, Python 3.4+): the working
# directory, PYTHONPATH and the user site directory stay off sys.path, so a
# torque/ folder or sitecustomize.py planted in the workspace is never imported.
# A host that reports a blocked call quotes this whole command before the gate's reason, so
# the text inside it names no mode and reads as the fallback it is. Its message says how to
# recover outside the blocked session. It works as one argv element too (an exec-form hook
# entry: command = the interpreter, args = ["-I", "-c", HOOK_SHIM_CODE]); doctor recognizes
# the shim by its sys.excepthook, so a hook written with an earlier message still counts.
HOOK_SHIM_CODE = ("import os,sys;sys.excepthook=lambda t,e,b:(print('(Torque gate "
                  "could not load: '+t.__name__+': '+str(e)+'; call blocked. In your own terminal, run "
                  "torque doctor --workspace W, with W the workspace folder, to see why.)',"
                  "file=sys.stderr,flush=True),os._exit(2));from torque.gate import main;sys.exit(main())")


def hook_command(python: str) -> str:
    """The hook command for a given interpreter path (use forward slashes on Windows)."""
    return f'"{python}" -I -c "{HOOK_SHIM_CODE}"'


# Argument names that hold a tool's file CONTENT, not a path it acts on: a file
# tool's new text, a MultiEdit's edits, a Bash command's human description. They are
# never a path, so workspace discovery skips them rather than resolve each word of a
# large body as a path (the 0.3-1.4 s cost claude-A2a#4 measured).
_CONTENT_KEYS = ("content", "old_string", "new_string", "new_source", "edits", "description")


def _path_strings(value: object, depth: int = 0):
    """Every string a tool_input holds that could name a path, nested: like
    _string_values, but skipping the values under a content key (_CONTENT_KEYS),
    which are text the tool writes, never a path it acts on."""
    if depth > 8:
        return
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, item in value.items():
            if isinstance(key, str) and key.casefold() in _CONTENT_KEYS:
                continue
            yield from _path_strings(item, depth + 1)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _path_strings(item, depth + 1)


def _touched_paths(tool_input: dict, cwd: Path) -> list[Path]:
    """Paths a tool call names, resolved from cwd: every string argument that is not
    a content field as a path, and every word of a string that looks like a command.
    Words are collected and deduplicated before any is resolved, so a path that
    repeats across arguments (or across a command's words) is resolved once."""
    words: list[str] = []
    for raw in itertools.islice(_path_strings(tool_input), 64):
        if not raw or "\x00" in raw or len(raw) > MAX_INPUT_CHARS:
            continue
        words.append(_uri_path(raw))
        if any(c in raw for c in " \t\n;&|<>"):
            try:
                expanded = _expand_braces(_decode_ansi_c(_expand_home_in_command(_join_lines(raw))))
            except ValueError:
                expanded = raw
            words += [_token_operand(t) for toks, _ in _segments_with_separators(expanded) for t in toks]
    out: list[Path] = []
    for word in dict.fromkeys(words):
        if not word or "\n" in word or len(word) > 4096:
            continue
        try:
            out.append(_resolve(cwd, word))
        except (OSError, ValueError):
            continue
    return list(dict.fromkeys(out))


# The longest file name component most filesystems accept, in bytes.
_NAME_MAX = 255


def _path_max(start: Path) -> int:
    try:
        return int(os.pathconf(start.anchor or "/", "PC_PATH_MAX"))
    except (AttributeError, OSError, ValueError):
        return 1024


def _not_a_path(start: Path, exc: OSError) -> bool:
    """True when looking up start failed only because it is not a path at all:
    the name is too long (ENAMETOOLONG, or Windows' ERROR_FILENAME_EXCED_RANGE)
    and the kernel would refuse it for any tool, because a component is longer
    than any file name or the whole is longer than the longest path, as when a
    whole command or a long commit message is read as a path. Any other error,
    or a too-long path the kernel would accept, still fails closed."""
    too_long = exc.errno == errno.ENAMETOOLONG or getattr(exc, "winerror", None) == 206
    if not too_long:
        return False
    encoded = [part.encode("utf-8", "surrogateescape") for part in start.parts]
    return (any(len(part) > _NAME_MAX for part in encoded)
            or len(str(start).encode("utf-8", "surrogateescape")) >= _path_max(start))


def _discovery_starts(cwd: Path, touched: list[Path]) -> list[Path]:
    """Where to look for a governing workspace: the event's cwd, the session's
    project directory (CLAUDE_PROJECT_DIR, which Claude Code sets for hooks, so
    leaving the workspace with `cd ..` does not end the session's gating), and every
    path the call names (`touched`, computed once per call and shared)."""
    starts = [cwd]
    project = os.environ.get("CLAUDE_PROJECT_DIR")
    if project:
        starts.append(Path(os.path.realpath(project)))
    return starts + touched


def _discover_workspaces(cwd: Path, touched: list[Path], wanted: str) -> list[Path]:
    """Walk the shared ancestors of all paths only once, retaining every applicable root."""
    found: list[Path] = []
    checked: set[Path] = set()
    for start in _discovery_starts(cwd, touched):
        if start in checked:
            continue
        try:
            chain = _workspace_chain(start, checked)
        except OSError as exc:
            if _not_a_path(start, exc):
                continue
            raise
        found.extend(folder for folder, mode, _ in chain if mode == wanted)
    return found


def _gated_workspaces(cwd: Path, touched: list[Path]) -> list[Path]:
    return _discover_workspaces(cwd, touched, "build-only")


_PROTECTED_NAMES = ("consent.json", "consent-evidence", "approvals", "binding.json", "control", "requests", "claims")
_ENGAGEMENT_RECORDS = {"clients": _PROTECTED_NAMES, "initiatives": ("binding.json",)}
_RECORD_NAMES = frozenset(_cf(name) for names in _ENGAGEMENT_RECORDS.values() for name in names)
_REMOVERS = {"rm", "rmdir", "mv", "unlink", "shred", "truncate", "rsync", "find", "chmod", "chown", "ln", "cp",
             "ditto", "tar", "unzip", "git"}


def _is_workspace_root(folder: Path) -> bool:
    return (folder / "workspace.json").is_file() or _is_workspace_marker(folder)


def _protected_record(path: Path) -> bool:
    """path is an engagement's binding, or a client's consent, consent evidence,
    approval, control, request or claim record (or inside one), in a Torque
    workspace. Folder and record names are matched case-insensitively on every
    system, since a case variant reaches the same file or folder as the canonical
    name on a case-insensitive filesystem, which Linux can have mounted too."""
    parts = path.parts
    for index in range(len(parts) - 3, -1, -1):
        names = _ENGAGEMENT_RECORDS.get(parts[index].casefold())
        if names and parts[index + 2].casefold() in names:
            return _is_workspace_root(Path(*parts[:index]))
    return False


def _holds_records(path: Path) -> bool:
    """path is a folder that holds such records: an engagement folder, clients/ or
    initiatives/, or the workspace root. Matched case-insensitively, as
    _protected_record is. The os.path checks treat an unreachable name (one too
    long, say) as absent on every Python version, as pathlib does from 3.14."""
    try:
        if not os.path.isdir(path):
            return False
        names = _ENGAGEMENT_RECORDS.get(path.parent.name.casefold())
        if names and _is_workspace_root(path.parent.parent):
            return any(os.path.exists(path / name) for name in names)
        for folder, names in _ENGAGEMENT_RECORDS.items():
            base = path if path.name.casefold() == folder else path / folder
            if os.path.isdir(base) and _is_workspace_root(base.parent) and any(
                    os.path.exists(child / name) for child in base.iterdir() if os.path.isdir(child) for name in names):
                return True
    except OSError:
        return True
    return False


def _approval_file_reason(tool_name: str, tool_input: dict, cwd: Path, strict: bool = False) -> str:
    """In every mode (full, build-only and connected), an engagement's binding and
    a client's consent, consent evidence, approval, control, request and claim
    records, and the approval key, are kept from recognized tools, with every path
    resolved first (relative paths and folders that hold them included): a record
    changed by a tool a mode's own scan does not separately cover (or while a
    stricter mode is off) would be trusted once the owner relies on it.

    In full mode the check is best effort: it never blocks by running long or by
    failing in a way that would also fail a retry. When it cannot finish (an error
    inside it, or its time or glob budget spent), full mode falls back to a cheap
    text test that cannot itself fail (_text_names_record): the call is blocked
    only when its own text spells a protected record, a folder that holds them or
    the approval key, and allowed otherwise, as before. With `strict` (build-only
    and connected mode, through _decide) it fails closed: an error blocks the call
    with a reason, and a spent budget is raised for the caller to block on."""
    try:
        return _approval_file_targets_reason(tool_name, tool_input, cwd, strict)
    except _Unreadable as exc:
        if strict:
            return _command_block_message(_unreadable(str(exc)))
        return _RECORD_REASON if _text_names_record(tool_input) else ""
    except BudgetExceeded:
        if strict:
            raise
        return _RECORD_REASON if _text_names_record(tool_input) else ""
    except Exception as exc:
        if strict:
            return ("Torque: the check that keeps tools away from consent, approval and control records could "
                    f"not read this call ({type(exc).__name__}: {exc}), so the call is blocked to fail closed. "
                    "Write the command more simply, or run it yourself outside the AI session.")
        return _RECORD_REASON if _text_names_record(tool_input) else ""


_RECORD_REASON = ("Torque: a client's consent, approval and control records, an engagement's binding and the "
                  "approval key are changed only by the consultant's torque commands, in every mode.")
# A folder that holds engagement records, named anywhere in the text as a whole
# path component: clients or initiatives, as a bare word (`rm -rf clients`), after
# a separator (`../clients/acme`) or before one (`clients/acme`). The surrounding
# character classes exclude a word character or a dot, so `myclients`, `clientsx`
# and `x.clients` do not match. On the error path a prose mention also matches,
# which blocks there rather than fails open (the safe direction).
_RECORD_FOLDER_RE = re.compile(r"(?<![\w.])(clients|initiatives)(?![\w.])", re.IGNORECASE)


def _text_names_record(tool_input: dict) -> bool:
    """A pure-text net for full mode's error path, with no disk access and no
    pattern that can run long: True when a string the call carries spells a
    protected record (APPROVAL_FILE_RE), the approval key (APPROVAL_KEY_RE),
    workspace.json, or a clients/ or initiatives/ path. It cannot resolve a
    relative path or follow a cd, so it is a floor under fail-open, never the
    strict check. A read that merely mentions such a folder (no record) is left
    to the resolving check; this net errs toward blocking only the error path."""
    for raw in itertools.islice(_string_values(tool_input), 256):
        if not isinstance(raw, str) or len(raw) > MAX_INPUT_CHARS:
            continue
        # Also with its expansions taken out, as unset ones are: ${A}clients/acme/consent.json names the record.
        for text in dict.fromkeys((raw, _PARAM_RE.sub("", raw))):
            if (_targets_guarded_file(text) or _RECORD_FOLDER_RE.search(text)
                    or APPROVAL_KEY_RE.search(text)):
                return True
    return False


_CACHED_GIT_RM_OPTIONS = frozenset({"--cached", "-r", "-q", "--quiet", "-f", "--force",
                                    "--ignore-unmatch", "-n", "--dry-run"})
_SHELL_EXPANSION_CHARS = frozenset("$`*?[]{}")


def _is_cached_git_rm(toks: list[str]) -> bool:
    """`git rm --cached <path>...` only removes git's index entries, never a file in
    the working tree, so it is not a removal or write against the protected-record
    check. git's option parsing can turn a "cached"-looking command into a real
    delete (`--end-of-options` or a bare `--` make a later `--cached` a path,
    `--no-cached` negates it, `--no-cache` abbreviates the negation), so this is a
    strict allowlist: `git` then `rm` with no global options between, no output
    redirection, every option word exactly one of _CACHED_GIT_RM_OPTIONS (combined
    short flags such as -rf are refused), `--cached` among them, and at least one
    path. No word after `rm` may hold `$`, a backtick or any of `*?[]{}`: bash
    would expand it (`$X`, `$'--no-cached'`, `${X:-...}`, a glob, braces) after the
    gate decides, possibly into an option such as --no-cached. shlex keeps `$`
    (it only strips the quotes around it), so a quoted `$` still counts here.
    Anything else is judged as an ordinary remover."""
    words = _without_redirections(toks)
    if toks != words or len(words) < 3 or _basename(words[0]) != "git" or words[1] != "rm":
        return False
    if any(ch in _SHELL_EXPANSION_CHARS for w in words[2:] for ch in w):
        return False
    options = [w for w in words[2:] if w.startswith("-")]
    paths = [w for w in words[2:] if not w.startswith("-")]
    return (all(w in _CACHED_GIT_RM_OPTIONS for w in options)
            and "--cached" in options and bool(paths))


# A connector's tool, by the words of its own name (mcp__SERVER__read_text_file): it only reads when it starts
# with one of the first (or ends with one of the second) and has none of the third; the next take a folder away
# with the records in it, and the last can write any name into a folder.
_CONNECTOR_READS = {"read", "get", "list", "view", "show", "search", "find", "stat", "describe", "directory", "tree",
                    "head", "tail", "cat", "fetch", "query", "open", "grep"}
_CONNECTOR_ASKS = {"info", "exists", "stat", "read"}
_CONNECTOR_WRITES = {"write", "edit", "create", "update", "put", "append", "set", "copy", "patch", "replace", "save",
                     "insert", "and", "to", "into", "download"}
_CONNECTOR_REMOVES = {"delete", "remove", "move", "rename", "trash", "rm", "mv", "unlink", "clean", "rmdir", "rmtree",
                      "erase", "purge", "wipe", "destroy"}
_CONNECTOR_UNPACKS = {"extract", "unzip", "untar", "unpack", "decompress", "sync", "mirror"}
# Argument names, in letters only: a label or a text; the place a tool works in, which it does not take away; the
# source of a copy; where a reading tool saves what it found; a folder and the name in it given apart; a patch.
_LABEL_ARGUMENTS = {"displayname", "label", "labels", "title", "subject", "channel", "table", "message", "body"}
_PLACE_ARGUMENT_RE = re.compile(r"cwd|work(?:ing)?dir(?:ectory)?|(?:project|repo|repository|workspace|base)(?:path|dir|root)?"
                                r"|root")
_FILE_WORDS = {"file", "files", "dir", "dirs", "directory", "directories", "folder", "folders", "path", "paths", "tree",
               "fs", "recursive", "all", "and", "by"}
_SOURCE_ARGUMENT_RE = re.compile(r"(?:source|src|from|archive|input)(?:path|file|dir|directory|folder)?")
_TARGET_ARGUMENT_RE = re.compile(r".*(?:out|save|response|dest|target).*|to(?:path|file|dir|directory|folder)?")
_PATH_ARGUMENT_RE = re.compile(r".*(?:path|file|dir|folder|director|location|uri|url).*|source|src|from|to|.*dest.*|target")
_FOLDER_ARGUMENT_RE = re.compile(r".*(?:path|dir|folder|parent|root|base|location|dest).*|cwd|to|target")
_NAME_ARGUMENT_RE = re.compile(r".*(?:name|file|path).*")
_PATCH_PATH_RE = re.compile(r"^(?:---|\+\+\+|rename (?:from|to)|\*\*\* (?:(?:Add|Update|Delete) File|Move to):)[ \t]+"
                            r"([^\t\r\n]+)", re.MULTILINE)


def _connector_arguments(value: object, key: str = "", depth: int = 0):
    """(argument name in letters only, string, the other strings beside it) for every string that could name a path:
    not the text a tool writes, not a label. Of a list of edits only the files it names count."""
    if depth > 8 or key in _LABEL_ARGUMENTS:
        return
    if isinstance(value, dict):
        named = {re.sub(r"[^a-z]", "", str(name).casefold()): item for name, item in value.items()
                 if str(name).casefold() not in _CONTENT_KEYS or (name == "edits" and isinstance(item, (dict, list)))}
        beside = [(name, item) for name, item in named.items() if isinstance(item, str) and name not in _LABEL_ARGUMENTS]
        for name, item in named.items():
            if isinstance(item, str):
                if name not in _LABEL_ARGUMENTS:
                    yield name, item, beside
            else:
                for found in _connector_arguments(item, name, depth + 1):
                    if name != "edits" or re.search(r"path|file|uri", found[0]):
                        yield found
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _connector_arguments(item, key, depth + 1)
    elif isinstance(value, str):
        yield key, value, []


def _connector_targets_records(tool_name: str, tool_input: dict, cwd: Path) -> bool:
    """A connector's call names a protected record or the approval key as one of its arguments and may change it, or
    takes away or fills a folder with records in it. An argument counts whole, never the words of a text, and content
    it writes is no path. A relative path is read from the session's folder and from the workspace, where the
    connector was started."""
    name = re.sub(r"([a-z])([A-Z])", r"\1_\2", tool_name.rpartition("__")[2]).casefold()
    words = [word for word in re.split(r"[^a-z]+", name) if word]
    removes, unpacks = bool(_CONNECTOR_REMOVES & set(words)), bool(_CONNECTOR_UNPACKS & set(words))
    copies = not removes and (unpacks or bool({"copy", "cp"} & set(words)))
    reads = bool(words) and (words[0] in _CONNECTOR_READS or words[-1] in _CONNECTOR_ASKS) and not removes \
        and not _CONNECTOR_WRITES & set(words)
    bases = dict.fromkeys((cwd, Path(os.path.realpath(os.environ.get("CLAUDE_PROJECT_DIR") or str(cwd)))))

    def targets(raw: str) -> list[Path]:
        found = []
        for base in bases if raw and "\n" not in raw and "\x00" not in raw and len(raw) <= 4096 else ():
            try:
                found.append(_resolve(base, _uri_path(raw)))
            except (OSError, ValueError):
                continue
        return found

    def record(raw: str) -> bool:
        return any(APPROVAL_KEY_RE.search(path.as_posix()) or _protected_record(path) for path in targets(raw))

    arguments = list(itertools.islice(_connector_arguments(tool_input), 20_000))
    given = {key for key, _, _ in arguments}
    aimed = any(_TARGET_ARGUMENT_RE.fullmatch(key) for key in given)
    # delete_org or delete_branch works in a folder; delete_directory takes away the one it is given.
    on_files = not set(words) - _CONNECTOR_REMOVES - _FILE_WORDS
    places = {key for key in given if _PLACE_ARGUMENT_RE.fullmatch(key) or (key == "directory" and not on_files)}
    file_tool = on_files and bool(_FILE_WORDS & set(words))
    if on_files and not any(_PATH_ARGUMENT_RE.fullmatch(key) for key in given - places):
        places = set()
    for count, (key, raw, beside) in enumerate(arguments):
        if count >= 256 and not _RECORD_FOLDER_RE.search(raw) and not APPROVAL_KEY_RE.search(raw):
            continue                                    # a long list: only what spells such a path is looked up
        if (reads and not _TARGET_ARGUMENT_RE.fullmatch(key)) or (copies and _SOURCE_ARGUMENT_RE.fullmatch(key)):
            continue
        if record(raw):
            return True
        if ("patch" in key or "diff" in key or "patch" in words) and any(
                record(path) or record(path.partition("/")[2]) for path in _PATCH_PATH_RE.findall(raw)[:256]):
            return True
        if _NAME_ARGUMENT_RE.fullmatch(key) and count < 256 and not reads and any(
                record(f"{folder}/{raw}") for other, folder in beside
                if other != key and _FOLDER_ARGUMENT_RE.fullmatch(other)):
            return True
        path_like = file_tool or set("/\\") & set(raw) or any(
            rule.fullmatch(key) for rule in (_PATH_ARGUMENT_RE, _PLACE_ARGUMENT_RE))
        if removes and key not in places and path_like and any(map(_holds_records, targets(raw))):
            return True
        if copies and (_TARGET_ARGUMENT_RE.fullmatch(key) if aimed else _PATH_ARGUMENT_RE.fullmatch(key)):
            single = [source for other, source in beside if _SOURCE_ARGUMENT_RE.fullmatch(other)
                      and any(path.is_file() for path in targets(source))] if not unpacks else []
            if any(record(f"{raw}/{os.path.basename(source)}") for source in single) or (
                    not single and any(map(_holds_records, targets(raw)))):
                return True
    return False


def _approval_file_targets_reason(tool_name: str, tool_input: dict, cwd: Path, strict: bool = False) -> str:
    reason = ("Torque: a client's consent, approval and control records, an engagement's binding and the "
              "approval key are changed only by the consultant's torque commands, in every mode.")
    key = PATH_TOOLS.get(tool_name)
    if key:
        raw = tool_input.get(key)
        if tool_name not in READ_TOOLS and isinstance(raw, str) and raw:
            target = _resolve(cwd, raw)
            if APPROVAL_KEY_RE.search(target.as_posix()) or _protected_record(target):
                return reason
        return ""
    if tool_name.startswith("mcp__") and _connector_targets_records(tool_name, tool_input, cwd):
        return reason
    for text in _command_strings(tool_input):
        if len(text) > MAX_INPUT_CHARS:
            continue
        readings = [text]
        if "powershell" in tool_name.casefold():
            # Read as the build-only scan reads a PowerShell call (backslashes as
            # separators, its cmdlets under the names the scan knows, the strings it
            # runs). A call that cannot be read that way is refused by the build-only
            # scan; here its plain reading is checked.
            try:
                readings = _powershell_commands(text)
            except ValueError:
                readings = [_powershell_as_bash(text)]
        if any(_command_targets_records(reading, cwd, strict) for reading in readings):
            return reason
    return ""


# Interpreters that run a string of code given on the command line: python/py -c,
# node -e/-p/--eval/--print, perl -e/-E, ruby -e, php -r. Matched by basename, so a
# full path (/usr/bin/python3) and a versioned name (python3.11, python3.11.exe) count.
# The gate reads that code for the literal paths it names and refuses it when one is a
# protected record (_inline_code_names_record); `python -m torque` and record-free code
# pass. Paths the code builds at run time are not seen (the documented limit).
# Per interpreter: letters that carry the code, letters that take a value (the rest of
# the word or the next one), letters that take the rest of the word, letters that stop
# option reading (python -m, php -f).
_INLINE_OPTIONS = {"osascript": ("e", "ls", "", ""), "python": ("c", "WX", "", "m"), "perl": ("eE", "I", "iMmFCdDxV", ""),
                   "ruby": ("e", "rIC", "EFTK0ix", ""), "php": ("r", "dcz", "", "f")}
_NODE_VALUE_OPTIONS = ("-r", "--require", "--import", "--loader", "-C", "--conditions")
# Runners: a command word that executes its next non-option word. Per runner, the
# options that take a separate value and the number of operands before the command.
# `then`, `do`, `else`, `!` and `{` just lead into a command.
_RUNNERS = {
    "env": ({"-u", "-C", "-S", "--unset", "--chdir", "--split-string"}, 0),
    "sudo": ({"-u", "-g", "-h", "-p", "-C", "-D", "-R", "-T", "-U", "-r", "-t", "--user", "--group", "--host",
              "--prompt", "--chdir", "--role", "--type"}, 0),
    "doas": ({"-u", "-C"}, 0), "nice": ({"-n", "--adjustment"}, 0), "ionice": ({"-c", "-n", "-p", "-t"}, 0),
    "nohup": (set(), 0), "time": ({"-f", "-o", "--format", "--output"}, 0), "command": (set(), 0),
    "exec": ({"-a"}, 0), "builtin": (set(), 0), "setsid": (set(), 0), "unbuffer": (set(), 0),
    "stdbuf": ({"-i", "-o", "-e"}, 0), "timeout": ({"-s", "-k", "--signal", "--kill-after"}, 1),
    "flock": ({"-w", "-E", "--timeout", "--conflict-exit-code"}, 1),
    "xargs": ({"-" + key for key in _XARGS_SHORT_VALUES} | set(_XARGS_LONG_VALUES), 0),
    "winpty": (set(), 0), "wsl": ({"-d", "-u", "--distribution", "--user"}, 0), "arch": (set(), 0),
    "caffeinate": ({"-t", "-w"}, 0), "cmd": (set(), 0), "start": (set(), 0), "call": (set(), 0)}
_PACKAGE_RUNNERS = {"uv": ("run", "tool", "x"), "uvx": (), "poetry": ("run",), "pipenv": ("run",), "pipx": ("run",),
                    "pnpm": ("exec", "dlx"), "yarn": ("exec", "run"), "conda": ("run",), "rye": ("run",),
                    "hatch": ("run",), "npx": ()}
_LEADERS = _SHELL_KEYWORDS | {"{"}
_FIND_EXEC = frozenset({"-exec", "-execdir", "-ok", "-okdir"})
_REDIRECT_WORD_RE = re.compile(r"^(\d*|&)(>>?|<<<?|>&|<&)(.*)$", re.DOTALL)
# An actual call that removes or moves a path, matched on code with its string literals
# blanked, so a printed word such as 'rename' is not one.
_CODE_REMOVER_RE = re.compile(
    r"\b(shutil\.(rmtree|move)|os\.(remove|unlink|rmdir|removedirs|rename|renames|replace)|rmtree|rimraf"
    r"|unlinkSync|rmSync|rmdirSync|renameSync|fs\.(rm|rmdir|unlink|rename)|File\.(delete|unlink|rename)"
    r"|FileUtils\.(rm|rm_r|rm_rf|rmdir|remove_dir|remove_entry|mv))\s*\("
    r"|\.(unlink|rmdir|rename)\s*\(|\b(unlink|rmdir|rename)\b\s*[\"(]")


def _shell_words(text: str) -> list:
    """The simple commands in text, in order, split at the separators outside quotes
    (; newline). Each is a list of words, a word being (shell reading, reading that
    keeps a backslash, so a Windows path stays one); the interpreter check accepts
    either. A parenthesis or backtick, and the separators that make the next command
    conditional or parallel (&& || | &), are marker strings between commands. A quote that never closes runs to the end."""
    out: list = [[]]
    sh = lit = ""
    started = False
    i, n = 0, len(text)

    def flush() -> None:
        nonlocal sh, lit, started
        if started:
            out[-1].append((sh, lit))
        sh = lit = ""
        started = False
    while i < n:
        ch = text[i]
        if ch in " \t\r":
            flush()
        elif ch in ";\n":
            flush()
            out.append([])
        elif ch in "&|" and not (ch == "&" and (text[i - 1:i] in ("<", ">") or text[i + 1:i + 2] == ">")):
            flush()
            op = ch * 2 if text[i + 1:i + 2] == ch else ch
            i += len(op) - 1
            out.extend([op, []])
        elif ch in "()`":
            flush()
            out.extend([ch, []])
        elif ch == "'":
            end = text.find("'", i + 1)
            end = n if end < 0 else end
            sh += text[i + 1:end]
            lit += text[i + 1:end]
            started = True
            i = end
        elif ch == '"':
            started = True
            i += 1
            while i < n and text[i] != '"':
                if text[i] == "\\" and i + 1 < n and text[i + 1] in '"\\$`':
                    sh += text[i + 1]
                    lit += text[i:i + 2]
                    i += 2
                    continue
                sh += text[i]
                lit += text[i]
                i += 1
        elif ch == "\\" and i + 1 < n:
            started = True
            lit += ch
            if text[i + 1] != "\n":
                sh += text[i + 1]
                lit += text[i + 1]
            i += 1
        else:
            sh += ch
            lit += ch
            started = True
        i += 1
    flush()
    return [entry for entry in out if entry]


def _skip_options(words: list[tuple[str, str]], i: int, takes: set[str],
                  chdir: frozenset[str] = frozenset()) -> tuple[int, bool]:
    """Index after a runner's options (a flag, or a flag and its separate value), and
    whether one of them changes the directory the command runs in (env -C, --chdir)."""
    moves = False
    while i < len(words) and words[i][0].startswith("-") and words[i][0] != "-":
        flag = words[i][0]
        i += 1
        name = flag.split("=", 1)[0]
        moves = moves or name in chdir or any(flag.startswith(c) and len(c) == 2 and len(flag) > 2 for c in chdir)
        if flag == "--":
            break
        if flag in takes:
            i += 1
    return i, moves


_RUNNER_CHDIR = {"env": frozenset({"-C", "--chdir"}), "sudo": frozenset({"-D", "--chdir"}),
                 "wsl": frozenset({"--cd"})}


def _expand_env_split(words: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """`env -S STRING` (also -SSTRING, --split-string STRING and =STRING) runs the
    words of STRING as the command: put them where the option stood."""
    for depth in range(MAX_COMMAND_DEPTH + 1):
        for k, word in enumerate(words):
            if _basename(word[0]) != "env":
                continue
            j = k + 1
            while j < len(words) and words[j][0].startswith("-"):  # a lone - is -i
                flag = words[j][0]
                name = flag.split("=", 1)[0]
                if name == "--split-string" or flag == "-S" or (flag.startswith("-S") and not flag.startswith("--")):
                    if depth == MAX_COMMAND_DEPTH:
                        raise _Unreadable("too many nested env split strings")
                    if "=" in flag and flag.startswith("--"):
                        text, used = flag.split("=", 1)[1], 1
                    elif flag.startswith("-S") and len(flag) > 2:
                        text, used = flag[2:], 1
                    else:
                        text, used = (words[j + 1][0] if j + 1 < len(words) else ""), 2
                    inner = [w for cmd in _shell_words(text) if isinstance(cmd, list) for w in cmd]
                    words = words[:j] + inner + words[j + used:]
                    break
                j += 2 if flag in ("-u", "-C", "--unset", "--chdir") else 1
            else:
                continue
            break
        else:
            return words
    return words


def _exec_index(words: list[tuple[str, str]], at: int = 0) -> tuple[int | None, bool]:
    """Where the command a simple command really runs starts, and whether a runner on
    the way changes its directory (env -C, sudo -D, --chdir, find -execdir). The index
    is after VAR=value assignments, redirections with their targets (`> out python ...`)
    and the options of each runner that executes its next non-option word (env, sudo,
    nice, nohup, time, command, exec, xargs, find -exec, ...). The arguments of any
    other command are never an executable (`echo python -c x`, `env echo python -c x`)."""
    moves = False
    while at < len(words):
        word = words[at][0]
        name = _basename(word)
        match = _REDIRECT_WORD_RE.match(word)
        if match:
            at += 1 if match.group(3) else 2          # `>file`, or `>` and its target
        elif re.match(r"^[A-Za-z_]\w*=", word):
            at += 1
        elif name in _LEADERS:
            at += 1
        elif name in _RUNNERS:
            takes, operands = _RUNNERS[name]
            first = at + 1
            at, here = _skip_options(words, at + 1, takes, _RUNNER_CHDIR.get(name, frozenset()))
            moves = moves or here
            if name == "command" and any(re.fullmatch(r"-[pvV]*[vV][pvV]*", w[0]) for w in words[first:at]):
                return None, moves            # command -v/-V looks a name up and runs nothing
            while at < len(words) and re.fullmatch(r"/\w", words[at][0]):
                at += 1                                # cmd /c, start /b
            if name == "env":
                if at < len(words) and words[at][0] == "-":
                    at, here = _skip_options(words, at + 1, takes, _RUNNER_CHDIR[name])
                    moves = moves or here
                while at < len(words) and re.match(r"^[A-Za-z_]\w*=", words[at][0]):
                    at += 1
            at += operands
        elif name in _PACKAGE_RUNNERS or (name == "npm" and at + 1 < len(words) and words[at + 1][0] in ("exec", "x")):
            takes = {"--package", "-p"} if name in ("npx", "npm") else set()
            if name in ("uv", "uvx", "pipx"):
                takes = {"--from", "--spec", "--python", "--with", "--with-requirements", "--index-url"}
            at, _ = _skip_options(words, at + 1, takes)
            subs = _PACKAGE_RUNNERS.get(name, ("exec", "x"))
            if subs:
                if at >= len(words) or words[at][0] not in subs:
                    return None, moves
                if name == "uv" and words[at][0] == "tool" and at + 1 < len(words) and words[at + 1][0] == "run":
                    at += 1
                at, _ = _skip_options(words, at + 1, takes)
        elif name == "find":
            action = next((j for j in range(at + 1, len(words)) if words[j][0] in _FIND_EXEC), None)
            if action is None:
                return None, moves
            moves = moves or words[action][0] in ("-execdir", "-okdir")
            at = action + 1
        else:
            return at, moves
    return None, moves


def _interpreter_input(family: str, args: list[str]) -> tuple[list[str], str | None]:
    """Inline code and script name ('-' for stdin), read from the arguments as an interpreter reads
    its options: they end at the script or module name, short flags may share a word
    (-Ic, -ne), and a code flag takes the rest of its word or the next word. Python
    runs only the first -c: what follows is its sys.argv. Node, perl, ruby and php may
    be given code more than once."""
    out: list[str] = []
    i = 0

    def value(rest: str) -> str:
        nonlocal i
        if rest or i >= len(args):
            return rest
        i += 1
        return args[i - 1]
    while i < len(args):
        word = args[i]
        i += 1
        if word == "--":
            return out, None if out else (args[i] if i < len(args) else "-")
        if not word.startswith("-") or word == "-":
            return out, None if out else word
        if family == "node":
            name, eq, rest = word.partition("=")
            if name in ("--eval", "--print"):
                out.append(value(rest))
            elif name in _NODE_VALUE_OPTIONS:
                value(rest)
            elif re.fullmatch(r"-[ep]+", word):
                out.append(value(""))
            continue
        if family == "python" and re.fullmatch(r"-(\d(\.\d+)?(-\d+)?|V:.*)", word):
            continue                  # the Windows launcher's version selector
        if word.startswith("--"):
            continue
        code, takes, takes_rest, stops = _INLINE_OPTIONS[family]
        for at, letter in enumerate(word[1:], 2):
            rest = word[at:]
            if letter in stops:
                return out, value(rest) if family == "php" else None
            if letter in code:
                out.append(value(rest))
                if family == "python":
                    return out, None
                break
            if letter in takes:
                value(rest)
                break
            if letter in takes_rest:
                break
    return out, None if out else "-"


def _interpreter_family(name: str) -> str:
    if PY_LAUNCHER_RE.match(name):
        return "python"
    if name in ("node", "nodejs", "bun", "tsx"):
        return "node"
    return name if name in _INLINE_OPTIONS else ""


def _inline_codes(words: list[tuple[str, str]], at: int) -> list[str]:
    """The inline-code strings the command that starts at `at` runs, when it is an
    interpreter. A redirection among its words (`python > out -c code`) is not one."""
    family = next((f for f in (_interpreter_family(_basename(shown)) for shown in words[at]) if f), "")
    if not family:
        return []
    args = []
    rest = iter(words[at + 1:])
    for word, _ in rest:
        match = _REDIRECT_WORD_RE.match(word)
        if not match:
            args.append(word)
        elif not match[3]:
            next(rest, None)
    return _interpreter_input(family, args)[0]


_LOOSE_CD_CHARS = frozenset("$`*?[{~")
_CODE_CHDIR_RE = re.compile(r"\b(f?chdir)\b")
_CONDITIONAL_SEPARATORS = frozenset({"&&", "||", "|", "&"})


def _inline_code_calls(text: str, start: list[Path]) -> list[tuple[str, list[Path] | None]]:
    """Every inline-code string the commands in text run, with the folders each runs
    from, or None when the folder is not certain. One reading of the text gives the code
    and its folder together. A `cd` (or pushd/popd) that is a command of its own, run
    unconditionally, changes the folder for the commands after it, and a parenthesis or
    backtick group gives it back. The folder is uncertain after a cd that is conditional
    (after `&&`, `||`, or before `|`, `&`, `||`), in a loop or block, with a target the
    text does not spell out, and for a command run through a wrapper that changes its
    folder (env -C, find -execdir), for code that changes its own (os.chdir), and after a
    cd whose target is not a folder now (the cd fails and the shell stays put). The caller
    treats an uncertain folder strictly for code that names a record file."""
    state: list[Path] | None = list(start)
    scopes: list[list[Path] | None] = []
    dirs: list[list[Path] | None] = []
    found: list[tuple[str, list[Path] | None]] = []
    ticks = False
    entries = _shell_words(text)
    before = None
    for k, entry in enumerate(entries):
        if isinstance(entry, str):
            if entry in _CONDITIONAL_SEPARATORS:
                before = entry
            elif entry == "(" or (entry == "`" and not ticks):
                scopes.append(state)
                ticks = ticks or entry == "`"
                before = None
            else:
                state = scopes.pop() if scopes else state
                ticks = ticks and entry != "`"
            continue
        after = entries[k + 1] if k + 1 < len(entries) else None
        was, before = before, None
        entry = _expand_env_split(entry)
        at, moves = _exec_index(entry)
        if at is None:
            continue
        name = _basename(entry[at][0])
        if name in ("cd", "chdir", "pushd", "popd"):
            if name == "popd":
                state = dirs.pop() if dirs else None
                continue
            args = [word[0] for word in entry[at + 1:] if not word[0].startswith("-") or word[0] == "-"]
            if name == "pushd":
                dirs.append(state)
            target = args[0] if args else ""
            if (state is None or not target or target == "-" or _LOOSE_CD_CHARS & set(target) or at
                    or moves or was in _CONDITIONAL_SEPARATORS or after in ("|", "&", "||")):
                state = None
            else:
                try:
                    state = [_resolve(here, target) for here in state][:64]
                    if not all(not _network_path(path) and os.path.isdir(path) for path in state):
                        state = None          # the cd may fail, and the shell stays where it was
                except (OSError, ValueError):
                    state = None
            continue
        for code in _inline_codes(entry, at):
            # A wrapper that changes the folder, or code that changes its own (os.chdir,
            # process.chdir, Dir.chdir, chdir), leaves the folder uncertain.
            moved = moves or _CODE_CHDIR_RE.search(_read_code(code).blank)
            found.append((code, None if moved else state))
    return found


def _record_literals(code: str):
    """Mark literals inside a path removal or rename, in a single pass over the masked code."""
    blank, literals, _ = _read_code(code)
    starts = {call.end() - 1 for call in _CODE_REMOVER_RE.finditer(blank)}
    depth = last = 0
    perl = False
    for literal, begin, end in literals:
        if starts:
            for at in range(last, begin + 1):
                if blank[at] == "(" and (depth or at in starts):
                    depth += 1
                elif blank[at] == ")" and depth:
                    depth -= 1
                elif blank[at] == ";":
                    perl = False
                elif at in starts:
                    perl = True  # A Perl call without parentheses runs to the next semicolon.
        yield literal, perl or depth > 0
        last = end


def _inline_code_names_record(code: str, cwds: list[Path]) -> bool:
    """Check literal record paths and keys. Only a removal also protects their parent folders."""
    for literal, removed in _record_literals(code):
        if APPROVAL_KEY_RE.search(literal):
            return True
        for here in cwds:
            for path in _token_paths(literal, here)[0]:
                if APPROVAL_KEY_RE.search(path.as_posix()) or _protected_record(path):
                    return True
                if removed and _holds_records(path):
                    return True
    return False


# Record protection applies in every mode. Keep a separate scope for each
# nested text and defer code with an unknown working folder until all possible
# folders are known. A cached Git removal only untracks the record.
class _RecordText:
    def __init__(self, start: list[Path]):
        self.folders = list(start)
        self.pending: list[str] = []
        self.carry = False

    def code(self, code: str, folders: list[Path] | None) -> bool:
        if folders is None:
            self.pending.append(code)
            return False
        return _inline_code_names_record(code, folders)

    def removes(self, toks: list[str], sep: str) -> bool:
        # A grouping character may split a remover from the rest of its operands.
        removes = self.carry or any(_basename(tok) in _REMOVERS for tok in toks)
        self.carry = removes and sep in _GROUPING_CHARS
        return removes


def _command_targets_records(command: str, cwd: Path, strict: bool) -> bool:
    """Protect record names, approval keys and folders containing records across both splits."""
    @lru_cache(maxsize=1)
    def workspaces() -> list[Path]:
        return _workspace_roots(cwd, strict)

    def protected(tok: str, here: Path, removes: bool) -> bool:
        paths = named = _token_paths(tok, here)[0]
        operand = _token_operand(tok)
        if _PARAM_RE.search(operand) and workspaces():
            named = paths + _token_paths(tok, here, workspaces()[-1])[0]
        if any(APPROVAL_KEY_RE.search(t.as_posix()) or _protected_record(t) for t in named):
            return True
        # Try parent folders for $D/clients. Doing so for a bare $f would refuse every file loop.
        literal = _PARAM_RE.sub("", operand).strip("/\\.")
        return removes and any(_holds_records(t) for t in (named if literal else paths))

    stack: list[_RecordText] = []
    checked = set()
    for kind, item in _read_commands(_without_message(_join_lines(command)), cwd, cwd):
        if kind == "error":
            raise _Unreadable(item)
        if kind == "text":
            text, start = item
            scope = _RecordText(start)
            stack.append(scope)
            # This reading also preserves Windows paths and tracks conditional directory changes.
            if any(scope.code(code, folders) for code, folders in _inline_code_calls(text, list(start))):
                return True
        elif kind == "end":
            scope = stack.pop()
            for code in scope.pending:
                if _inline_code_names_record(code, scope.folders):
                    return True
                names = (_cf(re.split(r"[/\\]", lit)[-1].lstrip("<>+| ")) for lit, _, _ in _read_code(code).literals)
                if any(name in _RECORD_NAMES for name in names) and any(_holds_records(r) for r in workspaces()):
                    return True
        elif kind == "code":
            code, folders, unknown = item
            if stack[-1].code(code, None if unknown else folders):
                return True
        elif kind in ("segment", "legacy"):
            toks, sep, cwds, unknown = item
            scope = stack[-1]
            scope.folders.extend(here for here in cwds if here not in scope.folders)
            if _is_cached_git_rm(toks):
                scope.carry = False
                continue
            removes = scope.removes(toks, sep)
            if removes:
                # A partially expanded brace group can leave a word such as x,clients.
                toks = toks + [part for tok in toks if "," in tok for part in tok.split(",") if part]
            if unknown and kind == "segment" and (removes or _invocation(toks).writes):
                if any(_holds_records(r) for r in workspaces()):
                    return True
            for here in cwds:
                key = (tuple(toks), here, removes)
                if key not in checked:
                    checked.add(key)
                    if any(protected(tok, here, removes) for tok in dict.fromkeys(toks)):
                        return True
    return False


def _workspace_roots(start: Path, strict: bool = False) -> list[Path]:
    """The workspaces at or above start. When they cannot be read, none in full
    mode (best effort); with `strict` the error is raised, which blocks the call."""
    try:
        return [folder for folder, _mode, _known in _workspace_chain(start)]
    except OSError:
        if strict:
            raise
        return []


def _connected_workspaces(cwd: Path, touched: list[Path]) -> list[Path]:
    return _discover_workspaces(cwd, touched, "connected")


def main() -> int:
    # A hard limit on top of the cooperative checks: a daemon timer that blocks the
    # call and ends the process if the gate is still running after its budget.
    watchdog = _start_watchdog()
    try:
        return evaluate()
    finally:
        # A watchdog that has already fired is waited for: it ends the process with exit 2. Left alone, the
        # process could end first, with another exit code, and only 2 blocks the call.
        watchdog.cancel()
        watchdog.join()


# The events after a call runs (D14). The same hook command handles all three.
POST_EVENTS = ("PostToolUse", "PostToolUseFailure")


def _post_event(event: dict) -> int:
    """Always 0: a hook after the call cannot undo it, so it never blocks."""
    try:
        # Imported only here: a PreToolUse call never loads it.
        from .execution import handle
        return handle(event, os.environ)
    except Exception as exc:
        print(f"Connected mode: the execution record could not be written ({exc}).", file=sys.stderr)
        return 0


def _hook_input():
    """The event as the host wrote it. Hosts write UTF-8; a redirected stdin on
    Windows decodes with the ANSI code page (and the hook's -I ignores PYTHONUTF8),
    which fails on some characters. Read the bytes when the stream has them."""
    raw = getattr(sys.stdin, "buffer", None)
    return raw.read() if raw is not None else sys.stdin.read()


def evaluate(raw: str | bytes | None = None) -> int:
    """Decide one hook event: `raw` when another host's adapter supplies it in
    Claude Code's form (gate_antigravity), otherwise standard input. Returns the
    exit code; the reason goes to stderr and an explicit allow or ask to stdout."""
    try:
        event = json.loads(_hook_input() if raw is None else raw)
        if not isinstance(event, dict):
            raise ValueError("hook input must be a JSON object")
        if event.get("hook_event_name") in POST_EVENTS:
            # F2: dispatch only on the parsed event name. A post-call event never
            # blocks (the call already ran); it only records how an approved call ended.
            return _post_event(event)
        if "tool_name" not in event:
            raise ValueError("hook input has no tool_name")
        cwd = Path(os.path.realpath(str(event.get("cwd") or ".")))
        tool_input = event.get("tool_input")
        if tool_input is None:
            tool_input = {}
        if not isinstance(tool_input, dict):
            raise ValueError("tool_input must be an object")
        with _call_budget():
            # Resolve the paths the call names once, and share them between the
            # build-only and connected workspace discovery (claude-A2a#4).
            touched = _touched_paths(tool_input, cwd)
            gated = _gated_workspaces(cwd, touched)
            allowed, reason = True, ""
            # Every build-only workspace from cwd upward applies; the strictest wins.
            for root in gated:
                allowed, reason = decide(str(event.get("tool_name", "")), tool_input, root, "build-only", cwd)
                if not allowed:
                    # When this workspace is build-only only because its config could not
                    # be read or understood, say so and how to fix it (claude-A2a#8).
                    problem = _mode_problem(root)
                    if problem:
                        reason = f"{reason} Note: {problem}"
                    break
            connected = _connected_workspaces(cwd, touched) if allowed and not gated else []
            if allowed and not gated and not connected:
                reason = _approval_file_reason(str(event.get("tool_name", "")), tool_input, cwd)
                allowed = not reason
            if connected:
                # Imported only here: a workspace without connected mode never loads it.
                from .gate_connected import ask_json, decide_connected
                from . import gate_connected as gc
                from . import launch as launches
                # Requirement 9: a session is bound to a client only by its launch record.
                results = [decide_connected(str(event.get("tool_name", "")), tool_input, root, cwd,
                                            env=launches.bound_env(os.environ, root),
                                            permission_mode=event.get("permission_mode"),
                                            session_id=event.get("session_id"),
                                            tool_use_id=event.get("tool_use_id"))
                           for root in connected]
                worst = max(results, key=lambda r: ("allow", "ask", "deny").index(r.action))
                if worst.action == "allow" and worst.approved:
                    # Tie the explicit allow to the root(s) whose own decision actually
                    # carries the approval id, not to "any connected root is unattended":
                    # a second, non-approving connected root's profile must never decide
                    # whether a different root's approval gets this explicit allow.
                    approving = [root for root, result in zip(connected, results) if result.approved]
                    if approving and all(gc.unattended(root) for root in approving):
                        print(gc.allow_json(f"Connected mode: approval {worst.approved} was used for this call."))
                        return 0
                if worst.action == "ask":
                    print(ask_json(worst.reason))
                    return 0
                allowed, reason = worst.action == "allow", worst.reason
    except BudgetExceeded as exc:
        print(_budget_reason(exc), file=sys.stderr)
        return 2
    except Exception as exc:
        # Any failure here means this call could not be safely evaluated. Since
        # decide() only does real work in build-only mode (it returns immediately
        # otherwise), a failure here is only reachable when the mode could be
        # build-only, so this fails closed rather than letting the tool run.
        print(f"Build-only or connected mode: could not safely evaluate this call ({exc}); "
              "blocking to fail closed.", file=sys.stderr)
        return 2
    if not allowed:
        print(reason, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
