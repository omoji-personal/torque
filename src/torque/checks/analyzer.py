"""Run Salesforce Code Analyzer on the in-scope flow, Apex and component files and merge its findings.

Through the existing adapter (`jsc_loganalyzer.code_analyzer`). The run uses the rule selectors
`Recommended` and `flow`: the flow engine's MissingFaultHandler, MissingDescription,
UnreachableElement and UnusedResource rules are outside the default run. Coverage is claimed only
for a run that wrote its report, and only for the engines that ran.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import os
import re
import shutil
import tempfile

from .components import Component
from .gaps import gap
from .model import RANK, Finding

SELECTORS = ("Recommended", "flow")
ANALYZED = ("Flow", "ApexClass", "ApexTrigger", "LightningComponentBundle", "AuraDefinitionBundle")
# The analyzer rule -> Torque's own rule ids for the same problem. When both report it on the same file and
# element, it is reported once, as Torque's finding, with the analyzer named in confirmed_by.
SAME_AS = {
    ("flow", "MissingFaultHandler"): ("flow.no-fault-path",),
    ("flow", "HardcodedId"): ("flow.hard-coded-id",),
    ("flow", "DbInLoop"): ("flow.work-in-loop",),
    ("flow", "TriggerEntryCriteria"): ("flow.no-entry-conditions",),
    ("flow", "DefaultCopy"): ("flow.default-names",),
    ("flow", "SameRecordUpdate"): ("flow.after-save-same-record",),
    ("flow", "MissingDescription"): ("doc.description-missing", "doc.flow-elements-undescribed"),
    ("regex", "AvoidOldSalesforceApiVersions"): ("flow.api-version-behind",),
    ("pmd", "ApexSharingViolations"): ("code.no-sharing-declaration",),
    ("pmd", "ApexUnitTestClassShouldHaveAsserts"): ("code.test-without-assert",),
    ("pmd", "ApexUnitTestShouldNotUseSeeAllDataTrue"): ("code.see-all-data",),
}
FILE_LEVEL = ("code.",)   # Apex rules: one per class, so the same file is enough
# For an engine that does not start (pmd, cpd and sfge without Java, flow without Python) or that breaks off, the
# analyzer ends with 0 and adds one entry of these rules, without a file, to the findings of the other engines.
ENGINE_ERRORS = ("UninstantiableEngineError", "UnexpectedEngineError")


@dataclass
class AnalyzerRun:
    mode: str
    status: str = "off"            # ran, partial, not-installed, failed, off, not-applicable
    detail: str = ""
    targets: int = 0
    violations: int = 0
    merged: int = 0
    versions: dict = field(default_factory=dict)
    not_run: dict = field(default_factory=dict)      # engine: why it did not run
    unplaced: int = 0                                # findings that name no usable file

    def engines(self) -> str:
        """The engines that did not run, those with the same reason together."""
        reasons: dict[str, list[str]] = {}
        for engine, why in sorted(self.not_run.items()):
            reasons.setdefault(why, []).append(engine)
        return "; ".join(f"{', '.join(engines)} ({why})" for why, engines in reasons.items())

    def ran(self) -> list[str]:
        """The engines whose rules were run on the files. The report's versions name these, and as "unknown" those that
        did not start; an engine switched off in code-analyzer.yml, or with no rule for these files, is not in it."""
        return sorted(engine for engine, version in self.versions.items()
                      if engine not in ("code-analyzer", *self.not_run) and version != "unknown")

    def gaps(self) -> list[dict]:
        """A run that did not happen or not in full. The analyzer is optional: when it is not installed that counts
        only with --analyzer required, and the report says that only Torque's own rules ran."""
        if self.status == "not-installed" and self.mode == "required":
            return [gap("Code Analyzer", f"not installed ({self.detail})", "Install it, then check again.")]
        if self.status == "failed":
            return [gap("Code Analyzer", f"it did not run ({self.detail})", "Correct that and check again, or leave it "
                        "out on purpose with --analyzer off.")]
        if self.status != "partial":
            return []
        out = []
        if self.not_run:
            out.append(gap("Code Analyzer", f"engines that did not run: {self.engines()}",
                           "Install what its engines need, switch them off in the project's code-analyzer.yml, or leave "
                           "the analyzer out on purpose with --analyzer off."))
        if self.unplaced:
            out.append(gap("Code Analyzer", f"{self.unplaced} finding(s) could not be placed in a file",
                           "Run `sf code-analyzer run` on the files to see every finding."))
        return out

    def line(self) -> str:
        if self.status in ("ran", "partial"):
            how = "ran" if self.status == "ran" else "ran only in part,"
            line = (f"Code Analyzer: {how} with rule selectors {' + '.join(SELECTORS)} on {self.targets} file(s): "
                    f"{self.violations} finding(s), {self.merged} of them also found by Torque and reported once.")
            if self.ran():
                line += f" Engines that ran: {', '.join(self.ran())}."
            if self.not_run:
                line += (f" Engines that did not run: {self.engines()}. Their rules are not covered. Install what they "
                         "need, or switch an engine off in the project's code-analyzer.yml (under engines, its name, "
                         "disable_engine: true).")
            if self.unplaced:
                line += (f" {self.unplaced} finding(s) in its report could not be placed in a file and are not shown; "
                         "run `sf code-analyzer run` on the files to see them.")
            return line
        if self.status == "not-installed":
            return f"Code Analyzer: not installed, so its rules did not run ({self.detail})."
        if self.status == "failed":
            return f"Code Analyzer: did not run ({self.detail}); its rules are not covered."
        if self.status == "not-applicable":
            return "Code Analyzer: nothing in scope for it (no flow, Apex or Lightning component files)."
        return "Code Analyzer: off (--analyzer off); its rules did not run."


def _norm(path: str) -> str:
    return os.path.normcase(os.path.abspath(path))


def _workspace(project_root: str | None, targets: list[str]) -> str:
    if project_root:
        prefix = os.path.join(_norm(project_root), "")
        if all(_norm(t).startswith(prefix) for t in targets):
            return project_root
    common = os.path.commonpath([os.path.abspath(t) for t in targets])
    return common if os.path.isdir(common) else os.path.dirname(common)


def _usable(v: dict) -> bool:
    """Check before merging anything. An unlocated finding may belong to a target."""
    if not isinstance(v, dict):
        return False
    locations = v.get("locations")
    idx = v.get("primaryLocationIndex", 0)
    if not isinstance(locations, list) or type(idx) is not int or not 0 <= idx < len(locations):
        return False
    loc = locations[idx]
    file = loc.get("file") if isinstance(loc, dict) else None
    severity = v.get("severity", 5)
    return (isinstance(file, str) and bool(file.strip()) and "\x00" not in file
            and type(severity) is int and 1 <= severity <= 5
            and isinstance(v.get("resources", []), list))


def _why(message) -> str:
    """The first line of an engine error, without the analyzer's own opening words."""
    text = re.sub(r"^\s*The engine with name '[^']*' (could not be instantiated\.|threw an unexpected error:)", "",
                  message if isinstance(message, str) else "")
    text = re.sub(r"^\s*Error:", "", text).strip()
    return " ".join(text.split("\n", 1)[0].split()).rstrip(".")[:200] or "it gave no reason"


def run(mode: str, in_scope: list[Component], project_root: str | None, findings: list[Finding],
        ignored_rules: set[str], runner=None, *, rule_ignored=None, dropped=None) -> tuple[AnalyzerRun, list[Finding]]:
    """(the run's summary, analyzer findings not already reported). `runner` replaces the adapter in tests."""
    result = AnalyzerRun(mode)
    if mode == "off":
        return result, []
    comps = [c for c in in_scope if c.type in ANALYZED and not c.error]
    if not comps:
        result.status = "not-applicable"
        return result, []
    targets = sorted({c.path for c in comps})
    result.targets = len(targets)
    try:
        workspace = _workspace(project_root, targets)
    except (ValueError, OSError) as exc:
        result.status, result.detail = "failed", f"No common folder for analyzer targets. {exc}"
        return result, []
    try:
        from jsc_loganalyzer import code_analyzer as adapter
    except ImportError as exc:
        result.status, result.detail = "failed", f"the bundled adapter could not be imported: {exc.name}"
        return result, []
    runner = runner or adapter.run_code_analyzer
    folder = None
    env = dict(os.environ)
    env.setdefault("SF_DISABLE_TELEMETRY", "true")
    try:
        folder = tempfile.mkdtemp(prefix="torque-check-")
        report = runner(workspace, os.path.join(folder, "code-analyzer.json"), targets=targets,
                        rule_selectors=SELECTORS, cwd=workspace, env=env)
    except adapter.NotInstalled as exc:
        result.status, result.detail = "not-installed", str(exc).rstrip(".")
        return result, []
    except (RuntimeError, OSError, ValueError) as exc:
        result.status, result.detail = "failed", " ".join(str(exc).split())[:300]
        return result, []
    finally:
        if folder:
            shutil.rmtree(folder, ignore_errors=True)
    if (not isinstance(report, dict) or not isinstance(report.get("violations"), list)
            or not isinstance(report.get("runDir", workspace), str)):
        result.status, result.detail = "failed", "invalid analyzer report"
        return result, []
    usable = []
    for v in report["violations"]:
        if _usable(v):
            usable.append(v)
        elif isinstance(v, dict) and v.get("rule") in ENGINE_ERRORS:
            result.not_run[" ".join(str(v.get("engine") or "?").split())] = _why(v.get("message"))
        else:
            result.unplaced += 1
    result.versions = report.get("versions") if isinstance(report.get("versions"), dict) else {}
    if result.not_run and not usable and not result.unplaced and set(result.versions) - {"code-analyzer"} <= set(result.not_run):
        result.status, result.detail = "failed", f"none of its engines ran: {result.engines()}"
        return result, []
    result.status = "partial" if result.not_run or result.unplaced else "ran"
    result.detail = result.engines()
    run_dir = report.get("runDir") or workspace
    by_path = {_norm(c.path): c for c in comps}
    bundle_dirs = [(_norm(c.path), c) for c in comps if c.type.endswith("Bundle")]
    out: list[Finding] = []
    for v in usable:
        loc = v["locations"][v.get("primaryLocationIndex", 0)]
        file = loc["file"]
        location = os.path.abspath(file if os.path.isabs(file) else os.path.join(run_dir, file))
        key = os.path.normcase(location)
        comp = by_path.get(key) or next((c for d, c in bundle_dirs if key.startswith(d + os.sep)), None)
        if comp is None:
            continue   # outside the change
        # Windows folds case for matching. Report the component's spelling, or the file inside its bundle.
        path = comp.path if key in by_path else location
        result.violations += 1
        engine, rule = str(v.get("engine") or "?"), str(v.get("rule") or "?")
        line = loc.get("startLine") if isinstance(loc.get("startLine"), int) else None
        own = SAME_AS.get((engine, rule), ())
        if comp.type != "Flow":      # Torque's flow rules say nothing about Apex: an ignored one must not drop it
            own = tuple(r for r in own if not r.startswith("flow."))
        reported = f"code-analyzer:{engine}:{rule}"
        if any(r in ignored_rules or (rule_ignored and rule_ignored(r, key)) for r in (reported, *own)):
            if dropped is not None:
                dropped[reported] += 1
            continue
        severity = v.get("severity") if isinstance(v.get("severity"), int) else 5
        level = "error" if severity <= 2 else "warning" if severity == 3 else "note"
        twin = next((f for f in findings if f.rule in own and _norm(f.path) == key
                     and (f.rule.startswith(FILE_LEVEL) or line in (f.match_lines or {f.line}))), None)
        if twin is not None:
            # One finding shown, at the higher of the two severities, so --fail-on still sees the analyzer's.
            if RANK[level] < RANK[twin.severity]:
                twin.severity = level
                twin.confirmed_by.append(f"code-analyzer {engine}:{rule} (severity {severity}, so {level})")
            elif not any(c.startswith(f"code-analyzer {engine}:{rule}") for c in twin.confirmed_by):
                twin.confirmed_by.append(f"code-analyzer {engine}:{rule}")   # once, however many elements
            result.merged += 1
            continue
        resources = [r for r in v.get("resources") or [] if isinstance(r, str)]
        out.append(Finding(reported, level, comp,
                           " ".join(str(v.get("message") or rule).split()),
                           "Fix it as the analyzer's rule describes" + (f" ({resources[0]})." if resources else "."),
                           line=line, file=path, source="code-analyzer", docs=resources[0] if resources else ""))
    return result, out
