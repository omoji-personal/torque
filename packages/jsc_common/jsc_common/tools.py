"""Start a command-line tool that Windows installs as a batch file (sf, sfdx, gemini).

npm and the Salesforce installer put `sf.cmd` on PATH, not `sf.exe`. Windows starts
a program named `sf` only when it is an .exe, so `subprocess.run(["sf", ...])` fails
there with "file not found" although the tool is installed. A batch file also runs
through cmd.exe, which reads `&`, `%`, `^` or `"` inside an argument as its own
syntax. `run` finds the tool and keeps every argument literal:

- a shim npm wrote is started as its own `node.exe SCRIPT`, without cmd.exe, so a
  timeout ends the tool itself;
- any other batch file runs through cmd.exe with each argument quoted for it; an
  argument with a line break cannot be quoted and is refused.

The tool is looked up on PATH only, never in the current folder. On other systems
and for native programs the argument list stays intact. These tools write UTF-8.
Read their text as UTF-8 even when the terminal or locale uses another encoding,
unless the caller selected an encoding.
"""
from __future__ import annotations

import codecs
import errno
import locale
import os
import re
import shutil
import string
import subprocess
from pathlib import PureWindowsPath

_BATCH = (".cmd", ".bat")
# npm's cmd-shim ends with: "%_prog%" [node options] "%dp0%\path\to\script" %*
_NPM_SHIM = re.compile(r'"%_prog%"\s+(?P<options>[^"\r\n]*?)"%dp0%\\(?P<script>[^"\r\n]+)"\s+%\*')
# Characters cmd.exe leaves alone outside quotes; an argument with any other
# ASCII character is quoted.
_PLAIN = frozenset(string.ascii_letters + string.digits + "#$*+-./:?@\\_")


def _folders(env) -> list[str]:
    source = os.environ if env is None else env
    path = next((v for k, v in source.items() if k.upper() == "PATH"), "") or ""
    folders = []
    for folder in path.split(os.pathsep):
        if folder.startswith('"') and folder.endswith('"'):
            folder = folder[1:-1]
        # Before Python 3.13 ntpath.isabs also accepts a root without a drive.
        absolute = PureWindowsPath(folder).is_absolute() if os.pathsep == ";" else os.path.isabs(folder)
        if absolute:
            folders.append(folder)
    return folders


def _native_file(name: str, folders: list[str]) -> str | None:
    if os.path.dirname(name):
        return None
    extension = os.path.splitext(name)[1].lower()
    if extension and extension not in (".exe", ".com"):
        return None
    suffixes = ("",) if extension else (".exe", ".com")
    for folder in folders:
        for suffix in suffixes:
            candidate = os.path.join(folder, name + suffix)
            if os.path.isfile(candidate):
                return candidate
    return None


def _batch_file(argv, env, windows: bool) -> str | None:
    """The batch file Windows would need for this command, or None when the
    command starts as it is (not Windows, an .exe on PATH, or nothing found)."""
    if not windows or not argv:
        return None
    name = os.fspath(argv[0])
    if os.path.dirname(name):
        return name if name.lower().endswith(_BATCH) and os.path.isfile(name) else None
    folders = _folders(env)
    if os.path.splitext(name)[1]:
        return next((candidate for candidate in (os.path.join(folder, name) for folder in folders)
                     if name.lower().endswith(_BATCH) and os.path.isfile(candidate)), None)
    if _native_file(name, folders):
        return None
    for folder in folders:
        for suffix in _BATCH:
            candidate = os.path.join(folder, name + suffix)
            if os.path.isfile(candidate):
                return candidate
    return None


def which(name: str) -> str | None:
    """Use the launcher's Windows search order, independent of PATHEXT."""
    if os.name == "nt":
        return _native_file(name, _folders(None)) or _batch_file([name], None, windows=True)
    return shutil.which(name)


def _npm_shim(batch: str, env) -> list[str] | None:
    """[node.exe, options..., script] for a shim npm wrote; None for any other batch file."""
    try:
        with open(batch, encoding="utf-8", errors="replace") as stream:
            match = _NPM_SHIM.search(stream.read(16384))
    except OSError:
        return None
    if not match:
        return None
    folder = os.path.dirname(os.path.abspath(batch))
    script = os.path.normpath(os.path.join(folder, match["script"].replace("\\", os.sep)))
    # The shim's own rule: node.exe beside it, else the one on PATH.
    node = next((candidate for candidate in (os.path.join(place, "node.exe") for place in (folder, *_folders(env)))
                 if os.path.isfile(candidate)), None)
    if node is None or not os.path.isfile(script):
        return None
    return [node, *match["options"].split(), script]


def _quoted(argument: str, *, force: bool = False) -> str:
    """One argument as cmd.exe and then the program's own parser both read it back."""
    if any(character in argument for character in "\r\n\0"):
        raise OSError(errno.EINVAL, "an argument with a line break cannot be passed to a Windows batch file")
    quote = force or not argument or argument.endswith("\\") or any(
        (character < "\x80" and character not in _PLAIN) or "\x7f" <= character <= "\x9f" for character in argument)
    out: list[str] = []
    backslashes = 0
    for character in argument:
        if character == "\\":
            backslashes += 1
        else:
            if character == '"':
                # Double the backslashes before a quote, then double the quote itself.
                out.append("\\" * backslashes + '"')
            elif character == "%":
                # An empty substring of %cd% stops cmd.exe expanding %NAME%.
                out.append("%%cd:~,")
            backslashes = 0
        out.append(character)
    if quote:
        out.append("\\" * backslashes)
    text = "".join(out)
    return f'"{text}"' if quote else text


def _cmd_exe() -> str:
    return os.path.join(os.environ.get("SystemRoot") or r"C:\Windows", "System32", "cmd.exe")


def _cmd_line(batch: str, arguments) -> str:
    """The cmd.exe command line that runs a batch file with literal arguments."""
    if '"' in batch or batch.endswith("\\"):
        raise OSError(errno.EINVAL, f"not a usable batch file path: {batch}")
    words = [_quoted(batch, force=True), *(_quoted(os.fspath(argument)) for argument in arguments)]
    return 'cmd.exe /e:ON /v:OFF /d /c "' + " ".join(words) + '"'


def command(argv, env=None, *, windows: bool = os.name == "nt"):
    """(command, extra subprocess options) for argv; argv itself when nothing changes."""
    batch = _batch_file(argv, env, windows)
    if batch is None:
        return argv, {}
    direct = _npm_shim(batch, env)
    if direct is not None:
        return [*direct, *(os.fspath(argument) for argument in argv[1:])], {}
    return _cmd_line(batch, argv[1:]), {"executable": _cmd_exe()}


def run(argv, **options):
    """`subprocess.run` for a command whose first word may be a Windows batch file."""
    env = options.get("env")
    # Windows does not use the child's PATH to resolve an unqualified program.
    if os.name == "nt" and argv and not options.get("executable"):
        native = _native_file(os.fspath(argv[0]), _folders(env))
    else:
        native = None
    if native:
        line, extra = argv, {}
        options["executable"] = native
    else:
        line, extra = command(argv, env)
    text_mode = options.get("text") or options.get("universal_newlines") or options.get("errors")
    if (text_mode and options.get("encoding") is None
            and (os.name == "nt" or codecs.lookup(locale.getpreferredencoding(False)).name != "utf-8")):
        options = {**options, "encoding": "utf-8"}
    return subprocess.run(line, **extra, **options)
