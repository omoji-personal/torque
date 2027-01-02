"""Code Analyzer inside `torque check metadata`: present (stubbed), absent, failing; one report per problem."""
import os
import subprocess
import sys
from types import SimpleNamespace

import pytest

from check_fixtures import e10_project, Tree, start, create_task
import jsc_loganalyzer
from jsc_loganalyzer import code_analyzer as adapter
from torque.checks import metadata


def flow_report(t, extra=()):
    rel = os.path.join("force-app", "main", "default", "flows", "Gift_Thank_You_Task.flow-meta.xml")
    def v(engine, rule, line, sev=2):
        return {"engine": engine, "rule": rule, "severity": sev, "message": f"{rule} message.", "resources": [],
                "primaryLocationIndex": 0, "locations": [{"file": rel, "startLine": line}]}
    return {"runDir": str(t.root) + os.sep, "versions": {"code-analyzer": "0.52.0"},
            "violations": [v("regex", "AvoidOldSalesforceApiVersions", 3), v("flow", "MissingDescription", 2, 4),
                           v("flow", "MissingDescription", 11, 4), v("flow", "HardcodedId", 30, 3),
                           v("flow", "MissingFaultHandler", 11, 2), v("flow", "UnusedResource", 99, 4),
                           {**v("flow", "HardcodedId", 1), "locations": [{"file": "elsewhere/Other.flow-meta.xml",
                                                                         "startLine": 1}]}, *extra]}


def hits(r, rule):
    return [f for f in r["findings"] if f["rule"] == rule]


def lines_of(t):
    """Line numbers of the planted flow's description position, element and owner value."""
    text = (t.root / "force-app/main/default/flows/Gift_Thank_You_Task.flow-meta.xml").read_text().splitlines()
    element = next(i for i, x in enumerate(text, 1) if "<recordCreates>" in x)
    owner = next(i for i, x in enumerate(text, 1) if "OwnerId" in x)
    return element, owner


def test_analyzer_findings_appear_once(tmp_path):
    t = e10_project(tmp_path)
    element, owner = lines_of(t)
    calls = []

    def runner(workspace, output, **kw):
        calls.append((workspace, kw))
        report = flow_report(t)
        for violation in report["violations"]:
            loc = violation["locations"][0]
            if violation["rule"] in ("MissingFaultHandler",) or (violation["rule"] == "MissingDescription"
                                                                 and loc["startLine"] == 11):
                loc["startLine"] = element
            if violation["rule"] == "HardcodedId" and loc["file"].startswith("force-app"):
                loc["startLine"] = owner
        return report

    r = t.check(analyzer_mode="auto", runner=runner)
    workspace, kw = calls[0]
    assert workspace == str(t.root) and kw["rule_selectors"] == ("Recommended", "flow") and kw["cwd"] == str(t.root)
    assert [p.endswith("Gift_Thank_You_Task.flow-meta.xml") for p in kw["targets"]] == [True]
    assert kw["env"]["SF_DISABLE_TELEMETRY"]
    a = r["analyzer"]
    assert a["status"] == "ran" and a["findings"] == 6 and a["reported_once_with_torque"] == 5
    by_rule = {}
    for f in r["findings"]:
        by_rule.setdefault(f["rule"], []).append(f)
    # the analyzer rated these two 2 (error), above Torque's warning and note: the one finding shown keeps error
    assert by_rule["flow.no-fault-path"][0]["confirmed_by"] == ["code-analyzer flow:MissingFaultHandler (severity 2, "
                                                                "so error)"]
    assert by_rule["flow.no-fault-path"][0]["severity"] == "error"
    assert by_rule["flow.hard-coded-id"][0]["confirmed_by"] == ["code-analyzer flow:HardcodedId"]
    assert by_rule["flow.hard-coded-id"][0]["severity"] == "warning"
    assert by_rule["flow.api-version-behind"][0]["confirmed_by"] == ["code-analyzer regex:AvoidOldSalesforceApiVersions "
                                                                     "(severity 2, so error)"]
    assert not any(r_.startswith("code-analyzer:flow:Missing") or r_.endswith("HardcodedId") for r_ in by_rule)
    unused = by_rule["code-analyzer:flow:UnusedResource"]
    assert len(unused) == 1 and unused[0]["source"] == "code-analyzer" and unused[0]["severity"] == "note"
    assert "ran with rule selectors Recommended + flow on 1 file(s)" in a["summary"]


SEE_ALL = "@isTest(SeeAllData=true) private class ReadEverythingTest { @isTest static void run() { System.assert(true); } }"


def see_all_data(t, severity):
    path = t.apex("ReadEverythingTest", SEE_ALL)

    def runner(workspace, output, **kw):
        return {"runDir": str(t.root), "violations": [{"engine": "pmd", "rule": "ApexUnitTestShouldNotUseSeeAllDataTrue",
                                                       "severity": severity, "message": "Avoid SeeAllData=true",
                                                       "locations": [{"file": str(path), "startLine": 1}]}]}
    return runner


@pytest.mark.parametrize("severity,expected", [(1, "error"), (2, "error"), (3, "warning"), (4, "warning"),
                                               (5, "warning")])
def test_a_merged_finding_keeps_the_higher_severity(tmp_path, severity, expected):
    """Review R2-C06: Torque's warning and the analyzer's finding for the same problem are shown once, at the
    higher of the two severities. The analyzer's number is what its report says, after any severity override in
    code-analyzer.yml; Torque reads 1-2 as error, 3 warning, 4-5 note."""
    t = Tree(tmp_path)
    r = t.check(analyzer_mode="auto", runner=see_all_data(t, severity))
    [f] = [f for f in r["findings"] if f["rule"] == "code.see-all-data"]
    assert f["severity"] == expected and r["analyzer"]["reported_once_with_torque"] == 1
    raised = f"code-analyzer pmd:ApexUnitTestShouldNotUseSeeAllDataTrue (severity {severity}, so error)"
    assert f["confirmed_by"] == ([raised] if expected == "error" else
                                 ["code-analyzer pmd:ApexUnitTestShouldNotUseSeeAllDataTrue"])


def test_fail_on_error_survives_the_merge(tmp_path, monkeypatch):
    t = Tree(tmp_path)
    monkeypatch.setattr(adapter, "run_code_analyzer", see_all_data(t, 2))
    from torque import cli
    code = cli.main(["check", "metadata", str(t.root), "--analyzer", "required", "--fail-on", "error", "--json"])
    assert code == 1


def test_analyzer_absent_is_one_line_and_no_claim(tmp_path):
    t = e10_project(tmp_path)

    def runner(*a, **k):
        raise adapter.NotInstalled("the code-analyzer plugin is not installed; " + adapter.INSTALL_HINT)

    r = t.check(analyzer_mode="auto", runner=runner)
    assert r["analyzer"]["status"] == "not-installed" and r["analyzer"]["rule_selectors"] == []
    assert "sf plugins install code-analyzer" in r["analyzer"]["summary"]
    assert "Code Analyzer's rules" in r["not_checked"]
    assert all(f["source"] == "torque" and not f["confirmed_by"] for f in r["findings"])


def test_analyzer_failure_is_reported_not_hidden(tmp_path):
    t = e10_project(tmp_path)

    def runner(*a, **k):
        raise RuntimeError("sf code-analyzer run did not write a report (exit 1). stderr: boom")

    r = t.check(analyzer_mode="auto", runner=runner)
    assert r["analyzer"]["status"] == "failed" and "boom" in r["analyzer"]["detail"]
    assert "its rules are not covered" in r["analyzer"]["summary"]


def test_an_adapter_that_cannot_be_imported_is_a_failed_run_not_a_crash(tmp_path, monkeypatch):
    t = e10_project(tmp_path)
    monkeypatch.delattr(jsc_loganalyzer, "code_analyzer")
    monkeypatch.setitem(sys.modules, "jsc_loganalyzer.code_analyzer", None)      # the import system's "not there"
    r = t.check(analyzer_mode="auto")
    assert r["analyzer"]["status"] == "failed" and "could not be imported" in r["analyzer"]["detail"]
    assert "its rules are not covered" in r["analyzer"]["summary"]
    assert hits(r, "flow.no-fault-path")                                          # Torque's own rules still ran


def test_nothing_for_the_analyzer(tmp_path):
    t = Tree(tmp_path)
    t.field("Shift__c", "Hours__c")
    r = t.check(analyzer_mode="auto", runner=lambda *a, **k: pytest.fail("must not run"))
    assert r["analyzer"]["status"] == "not-applicable"
    # The reader is told which of the two it was: nothing to analyze, or switched off.
    assert "nothing in scope" in r["analyzer"]["summary"] and "--analyzer off" not in r["analyzer"]["summary"]
    off = t.check(analyzer_mode="off")["analyzer"]["summary"]
    assert "--analyzer off" in off and "nothing in scope" not in off


def test_without_a_project_the_analyzer_runs_in_the_folder_the_files_share(tmp_path):
    seen = []

    def runner(workspace, output, **kw):
        seen.append((workspace, kw["cwd"]))
        return {"violations": []}

    flow = Tree(tmp_path / "made").flow("Thank_You", start())
    for name in ("one", "two"):
        copy = tmp_path / "loose" / name / f"{name}.flow-meta.xml"
        copy.parent.mkdir(parents=True)
        copy.write_bytes(flow.read_bytes())
    for given, shared in ((tmp_path / "loose" / "one", tmp_path / "loose" / "one"), (tmp_path / "loose",) * 2):
        metadata.check([str(given)], analyzer_mode="auto", lessons=False, runner=runner)
        assert seen.pop() == (str(shared), str(shared))


def test_a_finding_carries_the_analyzers_message_or_else_its_rule(tmp_path):
    t = e10_project(tmp_path)
    where = {"locations": [{"file": str(t.root / "force-app/main/default/flows/Gift_Thank_You_Task.flow-meta.xml"),
                            "startLine": 1}]}

    def runner(workspace, output, **kw):
        return {"runDir": str(t.root), "violations": [
            {"engine": "flow", "rule": "UnusedResource", "message": "The variable\n  Total is never used.", **where},
            {"engine": "flow", "rule": "UnreachableElement", **where}]}

    r = t.check(analyzer_mode="auto", runner=runner)
    assert {f["rule"]: f["message"] for f in r["findings"] if f["source"] == "code-analyzer"} == {
        "code-analyzer:flow:UnusedResource": "The variable Total is never used.",
        "code-analyzer:flow:UnreachableElement": "UnreachableElement"}


def test_ignored_rule_also_drops_its_analyzer_twin(tmp_path):
    t = e10_project(tmp_path)
    element, _ = lines_of(t)

    def runner(workspace, output, **kw):
        return {"runDir": str(t.root), "violations": [{"engine": "flow", "rule": "MissingFaultHandler", "severity": 2,
                "message": "m", "locations": [{"file": str(t.root / "force-app/main/default/flows/"
                                                           "Gift_Thank_You_Task.flow-meta.xml"),
                                               "startLine": element}]}]}

    r = t.check(analyzer_mode="auto", runner=runner, ignore=["flow.no-fault-path"])
    assert not [f for f in r["findings"] if "fault" in f["rule"].lower()]


# The adapter itself (packages/debug_log_analyzer/jsc_loganalyzer/code_analyzer.py), as changed for this command.

def test_adapter_passes_selectors_targets_and_working_folder(tmp_path, monkeypatch):
    seen = {}

    def fake_run(cmd, **kw):
        seen["cmd"], seen["kw"] = cmd, kw
        out = cmd[cmd.index("--output-file") + 1]
        with open(out, "w", encoding="utf-8") as fh:
            fh.write('{"violations": []}')
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(adapter, "run_tool", fake_run)
    report = adapter.run_code_analyzer(str(tmp_path), str(tmp_path / "o.json"), targets=["a.flow-meta.xml"],
                                       rule_selectors=("Recommended", "flow"), cwd=str(tmp_path), env={"X": "1"})
    assert report == {"violations": []}
    cmd = seen["cmd"]
    assert cmd[:3] == ["sf", "code-analyzer", "run"] and "--target-org" not in cmd
    assert cmd.count("--rule-selector") == 2 and cmd[cmd.index("--target") + 1] == "a.flow-meta.xml"
    assert seen["kw"]["cwd"] == str(tmp_path) and seen["kw"]["env"] == {"X": "1"}


@pytest.mark.parametrize("problem", ["no-sf", "no-plugin"])
def test_adapter_says_not_installed(tmp_path, monkeypatch, problem):
    def fake_run(cmd, **kw):
        if problem == "no-sf":
            raise FileNotFoundError("sf")
        return SimpleNamespace(returncode=127, stdout="",
                               stderr=" ›   Warning: code-analyzer is not a sf command.")

    monkeypatch.setattr(adapter, "run_tool", fake_run)
    with pytest.raises(adapter.NotInstalled, match="sf plugins install code-analyzer"):
        adapter.run_code_analyzer(str(tmp_path), str(tmp_path / "o.json"))


def test_adapter_other_failure_stays_runtime_error(tmp_path, monkeypatch):
    monkeypatch.setattr(adapter, "run_tool", lambda cmd, **kw: SimpleNamespace(returncode=1, stdout="",
                                                                                stderr="engine crashed"))
    with pytest.raises(RuntimeError) as info:
        adapter.run_code_analyzer(str(tmp_path), str(tmp_path / "o.json"))
    assert not isinstance(info.value, adapter.NotInstalled)


def test_adapter_timeout(tmp_path, monkeypatch):
    def fake_run(cmd, **kw):
        raise subprocess.TimeoutExpired(cmd, 1)
    monkeypatch.setattr(adapter, "run_tool", fake_run)
    with pytest.raises(RuntimeError, match="timeout"):
        adapter.run_code_analyzer(str(tmp_path), str(tmp_path / "o.json"))


def test_an_ignored_flow_rule_keeps_the_analyzers_apex_finding_and_twins_are_named_once(tmp_path):
    """Gemini F-19: --ignore flow.api-version-behind dropped the analyzer's old-API finding on a class too; and
    one Torque finding confirmed by several analyzer hits listed the same rule each time."""
    t = Tree(tmp_path)
    cls = t.apex("Old", "/** Old. */\npublic with sharing class Old {}")
    rel = os.path.join("force-app", "main", "default", "flows", "Gift_Thank_You_Task.flow-meta.xml")
    e10 = e10_project(tmp_path / "e10")

    def runner(workspace, output, **kw):
        return {"runDir": str(t.root), "violations": [
            {"engine": "regex", "rule": "AvoidOldSalesforceApiVersions", "severity": 3, "message": "Old API.",
             "locations": [{"file": str(cls), "startLine": 1}]}]}
    r = t.check(analyzer_mode="auto", runner=runner, ignore=["flow.api-version-behind"])
    assert [f["rule"] for f in r["findings"] if f["source"] == "code-analyzer"] == [
        "code-analyzer:regex:AvoidOldSalesforceApiVersions"]
    element, _owner = lines_of(e10)

    def twice(workspace, output, **kw):
        v = {"engine": "flow", "rule": "MissingDescription", "severity": 4, "message": "m",
             "locations": [{"file": rel, "startLine": element}]}
        return {"runDir": str(e10.root), "violations": [v, dict(v)]}
    r = e10.check(analyzer_mode="auto", runner=twice)
    [f] = [f for f in r["findings"] if f["rule"] == "doc.flow-elements-undescribed"]
    assert f["confirmed_by"] == ["code-analyzer flow:MissingDescription"]


@pytest.mark.parametrize("damage", [{"locations": []}, {"locations": [{}]}, {"resources": 1}])
def test_a_finding_without_a_usable_file_is_counted_and_the_others_stay(tmp_path, damage):
    t = e10_project(tmp_path)
    report = flow_report(t)
    report["violations"][-2].update(damage)               # the unused resource, which only the analyzer reports
    r = t.check(analyzer_mode="auto", runner=saved_by(report))
    a = r["analyzer"]
    assert a["status"] == "partial" and a["findings"] == 5 and a["findings_without_a_file"] == 1
    assert "1 finding(s) in its report could not be placed in a file" in a["summary"]
    assert r["complete"] is False and not hits(r, "code-analyzer:flow:UnusedResource")
    assert any(f["confirmed_by"] for f in r["findings"])


@pytest.mark.parametrize("damage", [
    {"locations": [None]}, {"locations": 1}, {"primaryLocationIndex": 2}, {"severity": 0}, {"severity": 6},
    {"runDir": ["acme"]},
])
def test_unusable_analyzer_locations_are_not_a_successful_run(tmp_path, damage):
    import json
    from pathlib import Path

    t = e10_project(tmp_path)

    def runner(workspace, output, **kw):
        report = flow_report(t)
        if "runDir" in damage:
            report.update(damage)
        else:
            report["violations"][-2].update(damage)
        Path(output).write_text(json.dumps(report), encoding="utf-8")
        return adapter.load_report(output)

    r = t.check(analyzer_mode="required", runner=runner)
    assert r["analyzer"]["status"] == "failed"
    assert "Code Analyzer's rules" in r["not_checked"]
    assert hits(r, "flow.no-fault-path")
    assert all(not f["confirmed_by"] and f["source"] == "torque" for f in r["findings"])


def test_no_temporary_analyzer_folder_still_reports_local_rules(tmp_path, monkeypatch):
    from torque.checks import analyzer

    t = e10_project(tmp_path)

    def full(*a, **kw):
        raise OSError("acme disk full")

    monkeypatch.setattr(analyzer.tempfile, "mkdtemp", full)
    r = t.check(analyzer_mode="auto", runner=lambda *a, **kw: pytest.fail("must not run"))
    assert r["analyzer"]["status"] == "failed"
    assert hits(r, "flow.no-fault-path")


NO_JAVA = ("The engine with name '{0}' could not be instantiated. Error: Could not locate Java v11.0.0+.\n  | Attempt 1:\n"
           "  |     When attempting to find the version of command 'java', an error was thrown.\n"
           "If you choose not to install Java, set 'engines.{0}.disable_engine' to true.")


def engine_error(engine, rule="UninstantiableEngineError", message=NO_JAVA):
    """What Code Analyzer 0.53 writes for an engine that does not start or breaks off: one entry without a file."""
    return {"rule": rule, "engine": engine, "severity": 1, "tags": [], "primaryLocationIndex": 0,
            "locations": [{"comment": "Undefined Code Location"}], "message": message.format(engine), "resources": []}


def saved_by(report):
    """The adapter's own reader in between, as in a real run."""
    import json
    from pathlib import Path

    def runner(workspace, output, **kw):
        Path(output).write_text(json.dumps(report), encoding="utf-8")
        return adapter.load_report(output)
    return runner


def no_java(t, *extra):
    report = flow_report(t, [engine_error(e) for e in ("pmd", "cpd", "sfge")] + list(extra))
    report["versions"].update(regex="0.40.0", flow="0.41.0", pmd="unknown", cpd="unknown", sfge="unknown")
    return report


def test_engines_that_did_not_start_keep_the_findings_of_the_others(tmp_path):
    t = e10_project(tmp_path)
    whole = t.check(analyzer_mode="auto", runner=saved_by(flow_report(t)))
    r = t.check(analyzer_mode="auto", runner=saved_by(no_java(t)))
    assert r["findings"] == whole["findings"] and hits(r, "code-analyzer:flow:UnusedResource")
    a = r["analyzer"]
    assert a["status"] == "partial" and a["findings"] == whole["analyzer"]["findings"] == 6
    assert a["engines_not_run"] == {e: "Could not locate Java v11.0.0+" for e in ("cpd", "pmd", "sfge")}
    assert a["rule_selectors"] == ["Recommended", "flow"]
    assert "ran only in part" in a["summary"] and "cpd, pmd, sfge (Could not locate Java v11.0.0+)" in a["summary"]
    assert "disable_engine: true" in a["summary"] and "\n" not in a["summary"]
    assert "the rules of Code Analyzer's engines cpd, pmd, sfge" in r["not_checked"]
    assert r["complete"] is False and whole["complete"] is True


@pytest.mark.parametrize("versions,failed,ran", [
    ({"regex": "0.40.0"}, (), "regex"),                                     # pmd, cpd and sfge switched off in the yml
    ({"regex": "0.40.0", "flow": "0.41.0"}, (), "flow, regex"),
    ({"regex": "0.40.0", "pmd": "unknown", "cpd": "unknown", "sfge": "unknown"}, ("pmd", "cpd", "sfge"), "regex"),
    ({"regex": "0.40.0", "flow": "0.41.0"}, ("flow",), "regex"),            # broke off, with its version
    ({"regex": "0.40.0", "pmd": "unknown"}, (), "regex"), ({}, (), None)])
def test_the_line_names_the_engines_that_ran(tmp_path, versions, failed, ran):
    """A run with engines switched off is complete, and must not read as a check with all of their rules."""
    t = Tree(tmp_path)
    t.apex("SampleHelper", "/** Sample. */ public with sharing class SampleHelper { }")
    report = {"runDir": str(t.root), "versions": {"code-analyzer": "0.53.0", **versions},
              "violations": [engine_error(e) for e in failed]}
    r = t.check(analyzer_mode="auto", runner=saved_by(report))
    line = r["analyzer"]["summary"]
    assert r["complete"] is (not failed) and "code-analyzer," not in line
    assert (f" Engines that ran: {ran}." in line) if ran else ("Engines that ran" not in line)
    assert all(e in line.split("Engines that did not run: ")[1] for e in failed)


def test_an_engine_that_broke_off_is_named_with_its_reason(tmp_path):
    t = e10_project(tmp_path)
    broken = engine_error("flow", "UnexpectedEngineError",
                          "The engine with name '{0}' threw an unexpected error: TypeError: acme is\tnot a function\n    at x.js:1")
    a = t.check(analyzer_mode="auto", runner=saved_by(flow_report(t, [broken, engine_error("pmd", message="")])))["analyzer"]
    assert a["engines_not_run"] == {"flow": "TypeError: acme is not a function", "pmd": "it gave no reason"}


def test_no_engine_at_all_is_a_run_that_did_not_happen(tmp_path):
    t = e10_project(tmp_path)
    report = {"runDir": str(t.root), "versions": {"code-analyzer": "0.53.0", "pmd": "unknown"},
              "violations": [engine_error("pmd")]}
    r = t.check(analyzer_mode="auto", runner=saved_by(report))
    assert r["analyzer"]["status"] == "failed" and "pmd (Could not locate Java v11.0.0+)" in r["analyzer"]["summary"]
    assert "Code Analyzer's rules" in r["not_checked"]


@pytest.mark.parametrize("failed,looked_into", [(("pmd", "cpd", "sfge"), True), (("eslint",), False)])
def test_a_lightning_component_counts_as_read_when_its_engine_ran(tmp_path, failed, looked_into):
    t = Tree(tmp_path)
    folder = t.root / "force-app/main/default/lwc/sampleCard"
    folder.mkdir(parents=True)
    (folder / "sampleCard.js").write_text("export default class SampleCard {}\n", encoding="utf-8")
    (folder / "sampleCard.js-meta.xml").write_text(
        '<LightningComponentBundle xmlns="http://soap.sforce.com/2006/04/metadata"><apiVersion>65.0</apiVersion>'
        "</LightningComponentBundle>", encoding="utf-8")
    report = {"runDir": str(t.root), "versions": {"code-analyzer": "0.53.0", "eslint": "0.1", "regex": "0.1"},
              "violations": [engine_error(e) for e in failed]}
    r = t.check(analyzer_mode="auto", runner=saved_by(report))
    names = [x["name"] for x in r["coverage"]["not_checked"]]
    assert r["analyzer"]["status"] == "partial" and ("LightningComponentBundle:sampleCard" not in names) is looked_into


@pytest.mark.parametrize("mode,state", [("auto", "partial"), ("auto", "failed"), ("required", "partial"),
                                        ("required", "failed"), ("required", "not-installed")])
def test_a_check_without_all_its_analyzer_rules_never_ends_as_clean(tmp_path, monkeypatch, capsys, mode, state):
    """Found in 2.0.0a30 on a Mac without Java: `No findings in scope` and exit 0, with the analyzer's findings thrown away."""
    from torque import cli
    t = Tree(tmp_path)
    t.apex("SampleHelper", "/** Sample. */ public with sharing class SampleHelper { }")
    elsewhere = {"runDir": str(t.root), "versions": {"code-analyzer": "0.53.0", "regex": "0.1", "pmd": "unknown"},
                 "violations": [engine_error("pmd")]}

    def missing(*a, **kw):
        raise (RuntimeError("boom") if state == "failed" else adapter.NotInstalled("sf CLI not found on PATH."))
    monkeypatch.setattr(adapter, "run_code_analyzer", saved_by(elsewhere) if state == "partial" else missing)
    line = ["check", "metadata", str(t.root), "--analyzer", mode]
    assert cli.main(line) == 3
    seen = capsys.readouterr()
    assert "No findings" not in seen.out and "not complete" in seen.out
    wanted = ("exit 3", "--analyzer off") if mode == "auto" else ("--analyzer required: Code Analyzer",)
    assert all(words in seen.err for words in wanted)
    assert cli.main([*line[:-1], "off"]) == 0
    assert "No findings in scope." in capsys.readouterr().out


def test_an_analyzer_that_is_not_installed_is_optional_and_the_last_line_says_so(tmp_path, monkeypatch, capsys):
    """docs/checks.md promises since 2.0.0a22 that the check goes on without it. It must not read as a full pass."""
    from torque import cli
    t = Tree(tmp_path)
    t.apex("SampleHelper", "/** Sample. */ public with sharing class SampleHelper { }")

    def missing(*a, **kw):
        raise adapter.NotInstalled("sf CLI not found on PATH.")
    monkeypatch.setattr(adapter, "run_code_analyzer", missing)
    assert cli.main(["check", "metadata", str(t.root)]) == 0
    seen = capsys.readouterr()
    assert seen.out.splitlines()[-1] == "Torque's own rules only, Code Analyzer is not installed." and not seen.err
    assert "No findings in scope" not in seen.out and "No findings from Torque's own rules." in seen.out
    r = t.check(analyzer_mode="auto")
    assert r["complete"] is True and r["gaps"] == [] and "Code Analyzer's rules" in r["not_checked"]


def test_fail_on_still_wins_over_an_incomplete_automatic_run(tmp_path, monkeypatch):
    from torque import cli
    t = Tree(tmp_path)
    found = see_all_data(t, 2)

    def runner(workspace, output, **kw):
        report = found(workspace, output)
        report["violations"].append(engine_error("sfge"))
        return report
    monkeypatch.setattr(adapter, "run_code_analyzer", runner)
    line = ["check", "metadata", str(t.root), "--fail-on", "error"]
    assert cli.main(line) == 1 and cli.main([*line, "--analyzer", "required"]) == 3
