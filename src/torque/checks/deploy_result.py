"""Read a saved result of `sf project deploy start|validate|report --json`.

Tolerates what saved results look like in practice: a UTF-8 byte-order mark, UTF-16 written by
Windows PowerShell redirection, CLI warning lines before the JSON object (stderr merged into the
file), trailing text after it, and the result with or without the CLI's
`{"status": ..., "result": ...}` envelope. Nothing here calls an org.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import json
import math
import os
import re
from urllib.parse import unquote

STATES = ("Created", "Changed", "Unchanged", "Deleted", "Failed")
DEPLOY_KEYS = ("checkOnly", "numberComponentsTotal", "numberComponentsDeployed", "numberComponentErrors")
DETAIL_KEYS = ("componentSuccesses", "componentFailures", "runTestResult")
# Manifest files the server lists with an empty component type; none of them is a component.
MANIFESTS = frozenset({"package.xml", "destructivechanges.xml", "destructivechangespre.xml",
                       "destructivechangespost.xml"})


class ResultError(ValueError):
    """The file could not be read as a deploy result; the message names the likely cause."""


@dataclass
class Entry:
    type: str
    name: str
    state: str                 # one of STATES
    file_path: str = ""        # as the CLI wrote it (local path for `files`, package path for details)
    problem: str = ""
    problem_type: str = ""
    line: int | None = None
    column: int | None = None


@dataclass
class DeployResult:
    raw: dict
    path: str
    id: str = ""
    status: str = ""
    success: bool | None = None
    done: bool | None = None
    check_only: bool | None = None
    target_org: str = ""
    components: list[Entry] = field(default_factory=list)
    failures: list[Entry] = field(default_factory=list)
    test_failures: list[dict] = field(default_factory=list)
    coverage_warnings: list[dict] = field(default_factory=list)
    tests_run: int | None = None
    test_errors: int | None = None
    cli_error: str = ""        # the envelope's error name and message, when it carries one
    read_notes: list[str] = field(default_factory=list)
    declared: dict = field(default_factory=dict)   # total, deployed, failed as the result states them (None: not)
    detail: bool = False       # at least one identifiable component, beyond the manifests
    ambiguous_json: bool = False
    conflicting_components: bool = False
    server_count: int = 0      # distinct components in the server's own lists (componentSuccesses, componentFailures)

    def report_id(self) -> str:
        """Only use a job-shaped value in a suggested command."""
        if self.ambiguous_json or not isinstance(self.raw.get("id"), str):
            return "ID"
        return self.id if re.fullmatch(r"0Af[A-Za-z0-9]{12}(?:[A-Za-z0-9]{3})?", self.id) else "ID"

    def explicit_empty(self) -> bool:
        """An empty list alone says nothing about the size of a job."""
        return (not self.components and self.declared.get("total") == 0 and not self.invalid_component_rows()
                and all(k not in self.raw or _count(self.raw[k]) == 0
                        for k in ("numberComponentsDeployed", "numberComponentErrors"))
                and not self.declared.get("deployed") and not self.declared.get("failed") and not self.failures)

    def invalid_component_rows(self) -> bool:
        """Keep rows with unknown names or states from silently falling out of scope."""
        details = self.raw.get("details", {})
        if not isinstance(details, dict):
            return True
        for entries, type_key, failure in ((self.raw.get("files"), "type", False),
                                           (details.get("componentSuccesses"), "componentType", False),
                                           (details.get("componentFailures"), "componentType", True)):
            for item in _as_list(entries):
                if not isinstance(item, dict) or (type_key == "type" and item.get("state") not in STATES):
                    return True
                if not failure and not (type_key == "type" and item["state"] == "Failed") and (
                        ("success" in item and _flag(item["success"]) is not True)
                        or item.get("state") == "Failed" or item.get("error") or item.get("problemType") == "Error"):
                    return True
                if not _is_manifest(item, type_key) and any(
                        not isinstance(item.get(k), str) or not item[k].strip() for k in (type_key, "fullName")):
                    return True
        return False

    def totals_disagree(self) -> bool:
        """A result that claims success and whose totals do not fit its list, whatever else it leaves out (an id, the
        deployment type). A failed or running job lists only part of its components, which is no contradiction."""
        if (self.failures or self.done is False or not self.components
                or not (self.success is True or self.status == "Succeeded")):
            return False
        # The declared totals are the server's count: compare them with the server's own list when it gives one.
        # The local `files` list can name more (a parent object it did not deploy) or the same thing twice.
        listed = self.server_count or len(self.components)
        return any(self.declared.get(k) not in (None, listed) for k in ("total", "deployed"))

    def assessment(self) -> str:
        """What this file supports. No comparison to the intended org or manifest."""
        if self.ambiguous_json:
            return "ambiguous_json"
        if self.conflicting_components:
            return "conflicting_components"
        if self.done is False or self.status in ("Queued", "Pending", "InProgress", "Canceling"):
            return "pending"
        if self.failures or self.test_failures:
            return "failed"
        if (self.success is False or self.status in ("Failed", "SucceededPartial", "Canceled")
                or self.declared.get("failed") or self.test_errors):
            return "failure_without_detail"
        if self.totals_disagree():
            return "conflicting_counts"
        details = self.raw.get("details", {})
        if not isinstance(details, dict):
            return "incomplete"
        no_tests = all(_count(self.raw.get(key)) == 0 for key in ("numberTestsCompleted", "numberTestsTotal"))
        tests = details.get("runTestResult", {})
        if tests is None and no_tests:
            tests = {}
        if not isinstance(tests, dict):
            return "incomplete"
        for values, keys in (
                (self.raw, ("numberComponentsTotal", "numberComponentsDeployed", "numberComponentErrors",
                            "numberTestsCompleted", "numberTestErrors", "numberTestsTotal")),
                (tests, ("numFailures", "numTestsRun"))):
            if any(k in values and _count(values[k]) is None for k in keys):
                return "conflicting_counts"
        totals = (self.raw.get("numberTestsTotal"), self.raw.get("numberTestsCompleted"), tests.get("numTestsRun"))
        if len({_count(n) for n in totals if n is not None}) > 1:
            return "conflicting_counts"
        if (self.report_id() == "ID" or self.status != "Succeeded" or self.success is not True
                or self.done is not True or self.cli_error or self.check_only is None):
            return "incomplete"
        if not self.detail or not self.components:
            return "missing_components"
        if self.invalid_component_rows() or any(not isinstance(t, dict) for t in _as_list(tests.get("failures"))):
            return "incomplete"
        return "reported_success"

    def counts(self) -> dict:
        """Components by state. Without a per-component list the states are unknown (None), never zero; failed
        is then the count the result states, when it states one."""
        if self.conflicting_components or self.invalid_component_rows() or (not self.detail and not self.explicit_empty()):
            return {**{s.lower(): None for s in STATES}, "failed": self.declared.get("failed")}
        out = {s.lower(): 0 for s in STATES}
        for e in self.components:
            out[e.state.lower()] = out.get(e.state.lower(), 0) + 1
        out["failed"] = max(out["failed"], self.declared.get("failed") or 0)
        return out


def _as_list(value) -> list:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def _is_manifest(item: dict, type_key: str) -> bool:
    return not item.get(type_key) and str(item.get("fullName") or "").lower() in MANIFESTS


def plain_name(name: str) -> str:
    """The name to compare by. Salesforce writes some names escaped in one place and plain in another (a Layout with
    a slash: A%2FB and A/B), so both spellings are one component."""
    return unquote(name).lower()


def _component_type(type_: str, name: str) -> str:
    """One name for a settings component: the local file list says Settings, the server SecuritySettings."""
    if type_ != "Settings" and type_.endswith("Settings") and type_[:-len("Settings")] == name:
        return "Settings"
    return type_


def _flag(value) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.lower() in ("true", "false"):
        return value.lower() == "true"
    return None


def _int(value) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return None


def _count(value) -> int | None:
    if type(value) is int and value >= 0:
        return value
    if isinstance(value, str) and value.isascii() and value.isdecimal():
        return _int(value)
    return None


def decode(data: bytes) -> tuple[str, list[str]]:
    """Text of the file and notes on what had to be tolerated."""
    notes = []
    if data.startswith(b"\xef\xbb\xbf"):
        notes.append("byte-order mark (UTF-8)")
        return data[3:].decode("utf-8"), notes
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        notes.append("UTF-16 (as Windows PowerShell writes a redirect)")
        return data.decode("utf-16"), notes
    if len(data) >= 4 and data[1:2] == b"\x00" and data[3:4] == b"\x00":
        notes.append("UTF-16 without a byte-order mark")
        return data.decode("utf-16-le"), notes
    return data.decode("utf-8"), notes


def _first_object(text: str, *, issues: list[str] | None = None) -> tuple[dict | None, bool]:
    """The first JSON object in the text; True when non-JSON text came before it."""
    def unique(pairs):
        data = dict(pairs)
        if issues is not None and len(data) != len(pairs) and not issues:
            issues.append("duplicate JSON keys")
        return data

    def number(token):
        value = float(token)
        if issues is not None and not math.isfinite(value) and not issues:
            issues.append("non-finite JSON value")
        return value

    decoder = json.JSONDecoder(object_pairs_hook=unique if issues is not None else None,
                               parse_constant=number, parse_float=number)
    start = 0
    while True:
        i = text.find("{", start)
        if i < 0:
            return None, False
        try:
            value, _end = decoder.raw_decode(text, i)
        except RecursionError:
            raise ResultError("the result contains too many nested objects") from None
        except ValueError:
            start = i + 1
            continue
        if isinstance(value, dict):
            if issues is not None and ("{" in text[:i] or "{" in text[_end:]
                                       or text[:i].rstrip().endswith("[") or text[_end:].lstrip().startswith("]")):
                issues.append("another or incomplete JSON object")
            return value, bool(text[:i].strip())
        start = i + 1


def _is_deploy(obj: dict) -> bool:
    if any(k in obj for k in DEPLOY_KEYS):
        return True
    details = obj.get("details")
    if isinstance(details, dict) and any(k in details for k in DETAIL_KEYS):
        return True
    return str(obj.get("id") or "").startswith("0Af") and "status" in obj


def read(path: str) -> DeployResult:
    """Read and normalise a saved deploy result. Raises ResultError naming the likely cause."""
    if not os.path.isfile(path):
        raise ResultError(f"no such file: {path}. If another shell wrote it, that shell's working folder may "
                          "differ; give the full path.")
    try:
        with open(path, "rb") as fh:
            data = fh.read()
    except OSError as exc:
        raise ResultError(f"could not read {path}: {exc.strerror or exc}") from None
    if not data.strip(b"\x00\r\n\t \xef\xbb\xbf\xff\xfe"):
        raise ResultError(f"{path} is empty: the command may have failed before it wrote anything, or its "
                          "output went through a pipe. Run it again with --json and redirect it to the file.")
    try:
        text, notes = decode(data)
    except UnicodeDecodeError:
        raise ResultError(f"{path} is not valid UTF-8 or UTF-16 text. Save the report again.") from None
    issues = []
    obj, leading = _first_object(text, issues=issues)
    if obj is None:
        raise ResultError(f"{path} holds no JSON object: it looks like the CLI's human-readable output. Run the "
                          "command again with --json and write its output to the file.")
    if leading:
        notes.append("text before the JSON (a CLI warning merged into the file)")
    cli_error = ""
    expected = []
    if isinstance(obj.get("stdout"), str) and isinstance(obj.get("command"), list) and not _is_deploy(obj):
        # deploy-report.json, as `torque deploy` saves it: the CLI's answer is the text in `stdout`.
        if "exit_code" in obj and _count(obj["exit_code"]) != 0:
            cli_error = "The saved CLI command did not report a successful exit."
        command = obj["command"]
        for i, word in enumerate(command):
            if word in ("--job-id", "-i"):
                expected.append(command[i + 1] if i + 1 < len(command) else None)
            elif isinstance(word, str) and word.startswith(("--job-id=", "-i=")):
                expected.append(word.partition("=")[2])
        obj, leading = _first_object(obj["stdout"], issues=issues)
        if obj is None:
            raise ResultError(f"{path} holds no answer from the CLI: the command that asked for the report may "
                              "have stopped. Ask again with `sf project deploy report --json`.")
    result = obj
    if isinstance(obj.get("result"), dict):
        result = obj["result"]
        if isinstance(obj.get("data"), dict) and _is_deploy(obj["data"]):
            issues.append("multiple deploy results")
    elif isinstance(obj.get("data"), dict) and _is_deploy(obj["data"]):
        result = obj["data"]
    if not _is_deploy(result):
        if "status" in obj and ("message" in obj or "name" in obj) and not isinstance(obj.get("result"), dict):
            raise ResultError(f"{path} holds a CLI error, not a deploy result: "
                              f"{obj.get('name', 'Error')}: {' '.join(str(obj.get('message', '')).split())[:240]}")
        raise ResultError(f"{path} is JSON but not a deploy result (no deploy id, component details or "
                          "counts). It may be a retrieve or query result; give the file written by "
                          "`sf project deploy start|validate|report --json`.")
    if obj is not result and _is_deploy(obj):
        issues.append("multiple deploy results")
    if "jobId" in result:
        expected.append(result["jobId"])
    if "id" in result and any(not isinstance(job, str) or len(job) not in (15, 18) or not isinstance(result["id"], str)
                              or job[:15] != result["id"][:15] for job in expected):
        issues.append("conflicting job IDs")
    if obj is not result and obj.get("status") not in (0, "0", None):
        cli_error = (f"{obj.get('name', 'Error')}: {' '.join(str(obj['message']).split())[:240]}"
                     if obj.get("message") else "The CLI reported a nonzero status.")
    if obj is not result and "status" in obj and type(obj["status"]) not in (int, str):
        issues.append("invalid CLI status")
    out = _normalise(result, path, notes + issues, cli_error)
    out.ambiguous_json = bool(issues)
    return out


def _normalise(r: dict, path: str, notes: list[str], cli_error: str) -> DeployResult:
    out = DeployResult(raw=r, path=path, id=str(r.get("id") or ""), status=str(r.get("status") or ""),
                       success=_flag(r.get("success")), done=_flag(r.get("done")),
                       check_only=_flag(r.get("checkOnly")),
                       cli_error=cli_error, read_notes=notes)
    for key in ("targetOrg", "username", "targetUsername"):
        if isinstance(r.get(key), str) and r[key]:
            out.target_org = r[key]
            break
    details = r.get("details") if isinstance(r.get("details"), dict) else {}
    out.declared = {"total": _count(r.get("numberComponentsTotal")), "deployed": _count(r.get("numberComponentsDeployed")),
                    "failed": _count(r.get("numberComponentErrors"))}
    seen: dict[tuple[str, str], Entry] = {}
    server: set[tuple[str, str]] = set()
    local_changes: set[tuple[str, str]] = set()
    unspecified: set[tuple[str, str]] = set()

    def add(entry: Entry, from_server: bool = False, *, state_known: bool = True):
        if not entry.type or not entry.name:
            return
        entry.type = _component_type(entry.type, entry.name)
        key = (entry.type, plain_name(entry.name))
        if from_server:
            server.add(key)
        elif entry.state in ("Created", "Changed", "Deleted"):
            local_changes.add(key)
        old = seen.get(key)
        if state_known and key in unspecified:
            old.state = entry.state
            unspecified.remove(key)
        elif old is None and not state_known:
            unspecified.add(key)
        if old is None:
            seen[key] = entry
            out.components.append(entry)
        elif entry.state == "Failed" and old.state != "Failed":
            old.state = "Failed"
        elif state_known and old.state != "Failed" and entry.state != old.state:
            # Do not let list order decide whether an explicit change was made.
            out.conflicting_components = True

    for f in _as_list(r.get("files")):
        if isinstance(f, dict) and f.get("state") in STATES:
            add(Entry(str(f.get("type") or ""), str(f.get("fullName") or ""), f["state"],
                      file_path=str(f.get("filePath") or ""), problem=str(f.get("error") or ""),
                      problem_type=str(f.get("problemType") or ""), line=_int(f.get("lineNumber")),
                      column=_int(f.get("columnNumber"))))
    successes = _as_list(details.get("componentSuccesses"))
    # The server can list one Flow once per version: an unchanged version beside the new one is not a contradiction.
    # A deleted flow beside an unchanged one is.
    flows = {plain_name(str(s.get("fullName") or "")) for s in successes if isinstance(s, dict)
             and s.get("componentType") == "Flow" and not _flag(s.get("deleted"))
             and (_flag(s.get("created")) or _flag(s.get("changed")))}
    for s in successes:
        if not isinstance(s, dict):
            continue
        if (s.get("componentType") == "Flow" and plain_name(str(s.get("fullName") or "")) in flows
                and all(_flag(s.get(k)) is False for k in ("created", "changed", "deleted"))):
            continue
        if not _is_manifest(s, "componentType") and any(
                k in s and _flag(s[k]) is None for k in ("created", "changed", "deleted")):
            out.conflicting_components = True
        if _flag(s.get("deleted")) and _flag(s.get("created")):
            out.conflicting_components = True
        state = ("Deleted" if _flag(s.get("deleted")) else "Created" if _flag(s.get("created"))
                 else "Changed" if _flag(s.get("changed")) else "Unchanged")
        add(Entry(str(s.get("componentType") or ""), str(s.get("fullName") or ""), state,
                  file_path=str(s.get("fileName") or "")), from_server=True,
            state_known=state != "Unchanged" or _flag(s.get("changed")) is False)
    for s in _as_list(details.get("componentFailures")):
        if not isinstance(s, dict):
            continue
        entry = Entry(str(s.get("componentType") or ""), str(s.get("fullName") or ""), "Failed",
                      file_path=str(s.get("fileName") or ""), problem=" ".join(str(s.get("problem") or "").split()),
                      problem_type=str(s.get("problemType") or ""), line=_int(s.get("lineNumber")),
                      column=_int(s.get("columnNumber")))
        out.failures.append(entry)
        add(Entry(entry.type, entry.name, "Failed", file_path=entry.file_path), from_server=True)
    # Keep every server diagnostic, supplementing it with components named only in files.
    reported = {(_component_type(e.type, e.name), plain_name(e.name)) for e in out.failures if e.type and e.name}
    for e in _as_list(r.get("files")):
        if not isinstance(e, dict) or e.get("state") != "Failed":
            continue
        kind, name = str(e.get("type") or ""), str(e.get("fullName") or "")
        if (_component_type(kind, name), plain_name(name)) in reported:
            continue
        out.failures.append(Entry(kind, name, "Failed", file_path=str(e.get("filePath") or ""),
                                  problem=" ".join(str(e.get("error") or "").split()),
                                  problem_type=str(e.get("problemType") or ""),
                                  line=_int(e.get("lineNumber")), column=_int(e.get("columnNumber"))))
    out.detail = bool(out.components)
    out.server_count = len(server)
    # An unchanged parent can be extra. An unconfirmed local change cannot.
    if unspecified or (server and out.success is True and not local_changes.issubset(server)):
        out.conflicting_components = True
    tests = details.get("runTestResult") if isinstance(details.get("runTestResult"), dict) else {}
    out.tests_run = _count(tests.get("numTestsRun"))
    if out.tests_run is None:
        out.tests_run = _count(r.get("numberTestsCompleted"))
    # Some reports give totals without individual failures, or disagree during a partial save.
    errors = (_count(r.get("numberTestErrors")), _count(tests.get("numFailures")))
    out.test_errors = max((n for n in errors if n is not None), default=None)
    for t in _as_list(tests.get("failures")):
        if isinstance(t, dict):
            out.test_failures.append({
                "class": str(t.get("name") or ""), "method": str(t.get("methodName") or ""),
                "message": " ".join(str(t.get("message") or "").split()),
                "stack": " ".join(str(t.get("stackTrace") or "").split())})
    for w in _as_list(tests.get("codeCoverageWarnings")):
        if isinstance(w, dict):
            out.coverage_warnings.append({"name": str(w.get("name") or "") if not isinstance(w.get("name"), dict)
                                          else "", "message": " ".join(str(w.get("message") or "").split())})
    return out
