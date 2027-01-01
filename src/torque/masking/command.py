"""`torque mask`: a copy of a text with its personal details replaced, and the way back.

The screen shows counts and paths only. An assistant reads the screen too, so neither a
value nor the name of a document (which often is a person's name) is ever printed."""
from __future__ import annotations

from collections import Counter
from datetime import datetime
import json
from pathlib import Path
import re
import stat
from uuid import uuid4

from .. import workspace as ws
from . import MEASURED

SETUP = "torque mask setup"
_RUN = re.compile(r"\d{8}-\d{6}-[0-9a-f]{6}")
_LARGEST = 5 * 1024 * 1024
_KNOWN = ((b"%PDF", "a PDF"), (b"PK\x03\x04", "a Word, Excel or zip file"), (b"{\\rtf", "an RTF file"),
          (b"\xd0\xcf\x11\xe0", "an old Word, Excel or Outlook file"))


def register(subparsers) -> None:
    mask = subparsers.add_parser(
        "mask", help="optional: a copy of a text with names and numbers replaced, and the way back",
        description="Replace personal details in a text on this computer before an AI reads it. Needs an extra "
                    f"install and two language models ({SETUP}). {MEASURED}")
    actions = mask.add_subparsers(dest="action", required=True)
    p = actions.add_parser("status", help="say whether the packages and models are here")
    p.add_argument("--json", action="store_true")
    p = actions.add_parser("setup", help="load the two language models (3 GB, once)")
    p.add_argument("--yes", action="store_true", help="load them now; without it the command only says what it would do")

    def scoped(name, text):
        parser = actions.add_parser(name, help=text)
        parser.add_argument("--workspace", required=True)
        parser.add_argument("--client", required=True)
        parser.add_argument("--json", action="store_true")
        return parser
    p = scoped("copy", "write a copy of each text with placeholders for names and numbers")
    p.add_argument("files", nargs="+", metavar="FILE", help="text files; documents of one run share their placeholders")
    p.add_argument("--out", metavar="FOLDER", help="where the copies go (default: the client's folder)")
    p = scoped("restore", "put the values back into an answer, in a private file")
    p.add_argument("file", metavar="FILE")
    p.add_argument("--run", required=True, help="the run that made the copies")


def _problem(text: str) -> ws.WorkspaceError:
    return ws.WorkspaceError(text)


def _input(client: Path, name: str, label: str) -> Path:
    try:
        path = Path(name).expanduser().resolve()
    except (OSError, RuntimeError, ValueError):
        raise _problem(f"{label} could not be located") from None
    if ws.foreign_engagement(client, path):
        raise _problem(f"{label} belongs to a different client or initiative")
    return path


def _read(client: Path, number: int, name: str) -> str:
    """One document as text. A refusal names its number, not its name."""
    from .finder import unreadable_parts
    label = f"document {number}"
    path = _input(client, name, label)
    try:
        if not path.is_file():
            raise _problem(f"{label} is not a file")
        if path.stat().st_size > _LARGEST:
            raise _problem(f"{label} is larger than {_LARGEST // 1024 // 1024} MB; split it")
        data = path.read_bytes()
    except OSError as exc:
        raise _problem(f"{label} could not be read ({type(exc).__name__})") from None
    for start, kind in _KNOWN:
        if data.startswith(start):
            raise _problem(f"{label} is {kind}, not a text file; save it as plain text first")
    encoding = "utf-16" if data[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig"
    try:
        text = data.decode(encoding)
    except UnicodeDecodeError:
        text = "\0"
    if "\0" in text:
        raise _problem(f"{label} is not a text file in UTF-8; save it as plain text (UTF-8) first")
    if not text.strip():
        raise _problem(f"{label} is empty")
    if parts := unreadable_parts(text):
        where = "; ".join(f"line {line}: {kind}" for line, kind in parts)
        raise _problem(f"{label} holds encoded text that the models can't read, but an AI can ({where}); "
                       "decode or remove it first")
    return text


def _folder(client: Path, *parts: str) -> Path:
    path = client
    for part in ("masked", *parts):
        path = ws._inside(client, path / part)
        path.mkdir(mode=0o700, exist_ok=True)
    return path


def _words(client: Path) -> list[str]:
    path = ws._inside(client, client / "masked" / "words.txt")
    try:
        try:
            mode = path.stat().st_mode
        except FileNotFoundError:
            return []
        if not stat.S_ISREG(mode):
            raise _problem("the client's word list masked/words.txt is not a file")
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    except (OSError, UnicodeDecodeError) as exc:
        raise _problem(f"the client's word list masked/words.txt could not be read ({type(exc).__name__})") from None
    return [line.strip() for line in lines if line.strip() and not line.startswith("#")]


def _copy(args) -> int:
    from . import models, tokens
    from .finder import FinderProblem, find_many
    client, _, _ = ws.load_client(args.workspace, args.client)
    ws.require_engagement_writable(client)
    out = None
    if args.out:
        out = ws.client_output_path(args.workspace, args.client, args.out)
        if not out.is_dir():
            raise _problem("the folder for the copies does not exist")
    texts = [_read(client, number, name) for number, name in enumerate(args.files, 1)]
    words = _words(client)
    try:
        ready = models.detectors()
        found = find_many(texts, ready, words)
    except FinderProblem as exc:
        raise _problem(f"nothing was written: {exc}. See what is missing with: torque mask status; "
                       f"load it with: {SETUP}") from None
    masked, replacements, counts = tokens.mask(texts, found)
    run = f"{datetime.now():%Y%m%d-%H%M%S}-{uuid4().hex[:6]}"
    private = _folder(client, run, "private")
    # The list first: a copy without its list could never be put back.
    ws.atomic_write_new(private / "replacements.json", json.dumps(
        {"schema": "torque.mask/1", "run": run, "documents": [str(Path(n).expanduser().absolute()) for n in args.files],
         "whole_numbers": True, "replacements": replacements}, ensure_ascii=False, indent=2) + "\n", private=True)
    documents = []
    for number, (text, count) in enumerate(zip(masked, counts), 1):
        name = f"document-{number}.txt"
        path = out / f"{run}-{name}" if out else private.parent / name
        ws.atomic_write_new(path, text, private=True)
        documents.append({"document": number, "copy": str(path), "replaced": count})
    if args.json:
        print(json.dumps({"schema": "torque.mask/1", "run": run, "documents": documents, "own_words": len(words),
                          "read_before_use": MEASURED}, ensure_ascii=False, indent=2))
        return 0
    for item in documents:
        kinds = ", ".join(f"{n} {kind}" for kind, n in Counter(item["replaced"]).most_common())
        print(f"Document {item['document']}: {sum(item['replaced'].values())} details replaced"
              f"{f' ({kinds})' if kinds else ''}\n  {item['copy']}")
    print(f"Run: {run}")
    print(MEASURED)
    return 0


def _restore(args) -> int:
    from . import tokens
    client, _, _ = ws.load_client(args.workspace, args.client)
    ws.require_engagement_writable(client)
    if not _RUN.fullmatch(args.run):
        raise _problem("this is not the name of a run; `torque mask copy` prints it")
    private = ws._inside(client, client / "masked" / args.run / "private")
    path = ws._inside(client, private / "replacements.json")
    answer = _input(client, args.file, "the answer")
    try:
        if not stat.S_ISREG(path.stat().st_mode) or not stat.S_ISREG(answer.stat().st_mode):
            raise ValueError
        record = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=ws._unique_json_object)
        replacements = record["replacements"]
        if (record["schema"] != "torque.mask/1" or record["run"] != args.run
                or record.get("whole_numbers", True) is not True or not isinstance(replacements, dict)
                or any(not isinstance(v, str) or not v for v in replacements.values())):
            raise ValueError
        text = answer.read_bytes().decode("utf-8-sig")
        restored, unknown = tokens.restore(text, replacements, legacy_numbers="whole_numbers" not in record)
    except FileNotFoundError:
        raise _problem("the run or the file does not exist for this client") from None
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError) as exc:
        raise _problem(f"the file or the run's list could not be read ({type(exc).__name__})") from None
    path = private / f"restored-{datetime.now():%H%M%S}-{uuid4().hex[:6]}.txt"
    ws.atomic_write_new(path, restored, private=True)
    if args.json:
        print(json.dumps({"schema": "torque.mask-restore/1", "run": args.run, "restored": str(path),
                          "unknown_placeholders": unknown}, indent=2))
        return 0
    print(f"The text with its real values is here, for you and not for the assistant:\n  {path}")
    if unknown:
        print(f"{unknown} placeholder(s) are not in this run's list and were left as they are.")
    return 0


def _status(args) -> int:
    from . import models
    absent = models.missing_packages()
    files = {model.name: models.missing_files(model) for model in models.MODELS}
    ready = not absent and not any(files.values())
    if args.json:
        print(json.dumps({"schema": "torque.mask-status/1", "ready": ready, "missing_packages": absent,
                          "packages": models.installed_packages(), "models": {n: not m for n, m in files.items()},
                          "folder": str(models.folder())}, indent=2))
    else:
        print("Ready." if ready else "Not ready.")
        if absent:
            print(f"Missing packages: {'; '.join(absent)} (see docs/masking.md)")
        for name, missing in files.items():
            print(f"{name}: {'here' if not missing else f'not here; load it with {SETUP}'}")
        print(MEASURED)
    return 0 if ready else 1


def _setup(args) -> int:
    from . import models
    from .finder import FinderProblem, find
    if absent := models.missing_packages():
        raise _problem(f"install the masking part first (missing: {'; '.join(absent)}); docs/masking.md says how")
    if not args.yes:
        for model in models.MODELS:
            print(f"{model.name}: {model.size / 1e9:.1f} GB from {models.SITE}/{model.repo}, licence {model.licence}")
        print(f"They go to {models.folder()}. Nothing about you or your files is sent.\n"
              f"Nothing was loaded. To load them: {SETUP} --yes")
        return 2
    try:
        models.download(print)
        print("Trying both models on a made-up line.")
        find("Ari Sample called.", models.detectors())
    except FinderProblem as exc:
        raise _problem(str(exc)) from None
    print("Ready.")
    return 0


def run(args) -> int:
    return {"copy": _copy, "restore": _restore, "status": _status, "setup": _setup}[args.action](args)
