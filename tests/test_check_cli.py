"""`torque check metadata` through the CLI: JSON schema, exit codes, ignores, config, lessons hook, help."""
import contextlib
import io
import json
import os
import re
from pathlib import Path
import sys
import types

import pytest

from check_fixtures import e10_project, Tree
import jsc_memory
from jsc_loganalyzer import code_analyzer as adapter
from torque import cli
from torque.checks import rules

SCHEMA = json.loads((Path(__file__).resolve().parents[1] / "docs" / "check-metadata.schema.json")
                    .read_text(encoding="utf-8"))


def run(*args):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(list(args))
    return code, out.getvalue(), err.getvalue()


def validate(value, schema, where="$"):
    """The subset of JSON Schema the documented schema uses: type, enum, required, properties, items."""
    kinds = schema.get("type")
    if kinds:
        kinds = kinds if isinstance(kinds, list) else [kinds]
        py = {"object": dict, "array": list, "string": str, "integer": int, "boolean": bool, "null": type(None)}
        ok = any(isinstance(value, py[k]) and not (k == "integer" and isinstance(value, bool)) for k in kinds)
        assert ok, f"{where}: {value!r} is not {kinds}"
    if "enum" in schema:
        assert value in schema["enum"], f"{where}: {value!r} not in {schema['enum']}"
    if isinstance(value, dict):
        for key in schema.get("required", []):
            assert key in value, f"{where}: missing {key}"
        for key, sub in schema.get("properties", {}).items():
            if key in value:
                validate(value[key], sub, f"{where}.{key}")
    if isinstance(value, list) and "items" in schema:
        for i, item in enumerate(value):
            validate(item, schema["items"], f"{where}[{i}]")


@pytest.fixture
def no_analyzer(monkeypatch):
    def missing(*a, **k):
        raise adapter.NotInstalled("sf CLI not found on PATH; " + adapter.INSTALL_HINT)
    monkeypatch.setattr(adapter, "run_code_analyzer", missing)


def test_json_round_trip_matches_the_documented_schema(tmp_path, no_analyzer):
    t = e10_project(tmp_path)
    code, out, err = run("check", "metadata", str(t.root), "--json")
    assert code == 0, err
    report = json.loads(out)
    validate(report, SCHEMA)
    assert report["findings"] and all(f["rule"] and f["severity"] and f["action"] for f in report["findings"])
    assert json.loads(json.dumps(report)) == report


def test_text_report_first_and_last_lines(tmp_path, no_analyzer):
    t = e10_project(tmp_path)
    code, out, _ = run("check", "metadata", str(t.root))
    lines = out.strip().splitlines()
    assert code == 0 and lines[0].startswith("Scope: everything under")
    # no change scope: a field without a grant may not be new, so it is a warning, not an error (Gemini F-12)
    assert lines[-2].startswith("Totals: 0 error(s)") and "Not checked:" in lines[-2]
    assert re.fullmatch(r"Coverage: \d+ components in scope, all checked\.", lines[-1]), lines[-1]
    assert "Code Analyzer: not installed, so its rules did not run" in out
    assert "sf plugins install code-analyzer" in out
    assert out.index("access.field-without-grant") < out.index("flow.no-fault-path")   # most severe first


def test_the_last_line_names_what_the_change_holds_and_the_check_did_not_look_at(tmp_path, no_analyzer):
    t = e10_project(tmp_path)
    extra = t.root / "force-app/main/default/reports/Sales"
    extra.mkdir(parents=True)
    (extra / "Monthly.report-meta.xml").write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n<Report xmlns="http://soap.sforce.com/2006/04/metadata">\n'
        "    <name>Monthly</name>\n</Report>\n", encoding="utf-8")
    last = lambda *options: run("check", "metadata", str(t.root), *options)[1].strip().splitlines()[-1]
    # A folder: the file of a type without rules is named as it is written.
    assert last().endswith("Not checked: Report:Sales/Monthly (no rules for this type)."), last()
    # A deploy result: also what has no file here and what the deploy deleted.
    result = t.root / "dry-run.json"
    files = [("CustomField", "Shift__c.Hours__c", "Created"), ("Report", "Sales/Monthly", "Changed"),
             ("CustomField", "Shift__c.Gone__c", "Created"), ("CustomField", "Shift__c.Old__c", "Deleted"),
             ("CustomField", "Shift__c.Stage__c", "Unchanged")]
    result.write_text(json.dumps({"status": 0, "result": {"checkOnly": True, "done": True, "status": "Succeeded",
        "files": [{"type": kind, "fullName": name, "state": state} for kind, name, state in files]}}), encoding="utf-8")
    assert last("--changed-from", str(result)) == (
        "Coverage: 4 components in this change, 1 checked. Not checked: CustomField:Shift__c.Gone__c (no file under "
        "the checked folder); Report:Sales/Monthly (no rules for this type); CustomField:Shift__c.Old__c (deleted).")
    report = json.loads(run("check", "metadata", str(t.root), "--changed-from", str(result), "--json")[1])
    validate(report, SCHEMA)
    assert report["coverage"]["in_change"] == 4 and report["coverage"]["checked"] == 1
    assert [item["name"] for item in report["coverage"]["not_checked"]] == [
        "CustomField:Shift__c.Gone__c", "Report:Sales/Monthly", "CustomField:Shift__c.Old__c"]


def test_exit_codes(tmp_path, no_analyzer):
    t = e10_project(tmp_path)
    assert run("check", "metadata", str(t.root), "--fail-on", "error")[0] == 0
    assert run("check", "metadata", str(t.root), "--fail-on", "warning")[0] == 1
    assert run("check", "metadata", str(t.root), "--fail-on", "warning", "--ignore", "access.field-without-grant")[0] == 1
    result = t.root / "dry-run.json"
    result.write_text(json.dumps({"status": 0, "result": {"checkOnly": True, "done": True, "status": "Succeeded",
                                                         "files": [{"type": "CustomField", "fullName": "Shift__c.Hours__c",
                                                                    "state": "Created"}]}}), encoding="utf-8")
    assert run("check", "metadata", str(t.root), "--changed-from", str(result), "--fail-on", "error")[0] == 1
    code, _, err = run("check", "metadata", str(t.root), "--analyzer", "required")
    assert code == 3 and "--analyzer required" in err
    code, _, err = run("check", "metadata", str(t.root), "--ignore", "no.such-rule")
    assert code == 2 and "unknown rule" in err
    code, _, err = run("check", "metadata", str(tmp_path / "missing"))
    assert code == 2 and "no such file or folder" in err


def test_fail_on_skips_inherited_findings(tmp_path, no_analyzer):
    before, after = Tree(tmp_path / "b"), Tree(tmp_path / "a")
    before.field("Shift__c", "Hours__c", desc=None, help="h")
    after.field("Shift__c", "Hours__c", desc=None, help="changed help")
    code, out, _ = run("check", "metadata", str(after.root), "--baseline", str(before.root), "--fail-on", "warning",
                       "--json")
    report = json.loads(out)
    assert [f["inherited"] for f in report["findings"]] == [True] and code == 0


def test_config_file_ignores_with_reasons(tmp_path, no_analyzer):
    t = e10_project(tmp_path)
    (t.root / "torque-check.yml").write_text(
        "ignore:\n  - rule: doc.help-text-missing\n    reason: help text lives on the page layout\n"
        "  - path: force-app/main/default/flows/*\n    reason: the flow is reviewed separately\n", encoding="utf-8")
    code, out, _ = run("check", "metadata", str(t.root), "--json")
    report = json.loads(out)
    assert code == 0 and report["ignored"]["components"] == 1
    assert report["ignored"]["findings_dropped"] == {"doc.help-text-missing": 1}
    assert not [f for f in report["findings"] if f["component"]["type"] == "Flow"]
    (t.root / "torque-check.yml").write_text("ignore:\n  - rule: doc.help-text-missing\n", encoding="utf-8")
    code, _, err = run("check", "metadata", str(t.root))
    assert code == 2 and "has no reason" in err


def test_lessons_hook_prints_what_recall_returns(tmp_path, no_analyzer, monkeypatch):
    t = e10_project(tmp_path)
    seen = {}

    def for_command(text, **kw):
        seen.update(kw, text=text)
        return "L-1234 Grant new fields in the same deploy."

    fake = types.ModuleType("jsc_memory.recall")
    fake.for_command = for_command
    monkeypatch.setitem(sys.modules, "jsc_memory.recall", fake)
    monkeypatch.setattr(sys.modules["jsc_memory"], "recall", fake, raising=False)
    code, out, _ = run("check", "metadata", str(t.root))
    assert code == 0 and "From earlier work (lessons):" in out and "L-1234" in out
    assert "CustomField" in seen["types"] and "Flow" in seen["types"]

    def broken(*a, **k):
        raise RuntimeError("lessons store unreadable")
    fake.for_command = broken
    code, out, _ = run("check", "metadata", str(t.root), "--json")
    assert code == 0 and json.loads(out)["lessons"] is None


def test_help_lists_every_rule(capsys):
    with pytest.raises(SystemExit):
        cli.main(["check", "metadata", "--help"])
    text = capsys.readouterr().out
    for rule in rules.RULES:
        assert rule in text
    assert "--changed-from" in text and "Exit:" in text


def test_docs_name_every_rule():
    docs = (Path(__file__).resolve().parents[1] / "docs" / "checks.md").read_text(encoding="utf-8")
    missing = [rule for rule in rules.RULES if f"`{rule}`" not in docs]
    assert not missing


def coverage(*args):
    code, out, err = run("check", "metadata", *map(str, args), "--json")
    assert code == 0, err
    found = json.loads(out)
    validate(found, SCHEMA)
    return found["coverage"], found


def metadata_file(path, kind, body="    <label>x</label>\n"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f'<?xml version="1.0" encoding="UTF-8"?>\n<{kind} xmlns="http://soap.sforce.com/2006/04/metadata">\n'
                    f"{body}</{kind}>\n", encoding="utf-8")
    return path


def test_a_component_no_rule_looked_into_is_not_counted_as_checked(tmp_path, no_analyzer):
    app = tmp_path / "force-app/main/default"
    (tmp_path / "sfdx-project.json").write_text('{"packageDirectories": [{"path": "force-app"}]}', encoding="utf-8")
    (app / "lwc/tile").mkdir(parents=True)
    (app / "lwc/tile/tile.js").write_text("export default class {{ broken", encoding="utf-8")
    metadata_file(app / "layouts/Shift__c-Shift Layout.layout-meta.xml", "Layout")
    seen, _ = coverage(tmp_path)
    assert (seen["in_change"], seen["checked"]) == (2, 0)
    assert {item["name"]: item["why"] for item in seen["not_checked"]} == {
        "LightningComponentBundle:tile": "only Code Analyzer reads this type, and it did not run",
        "Layout:Shift__c-Shift Layout": "read only against a --baseline"}
    before = tmp_path.parent / (tmp_path.name + "-before")
    metadata_file(before / "layouts/Shift__c-Shift Layout.layout-meta.xml", "Layout", "    <label>y</label>\n")
    seen, _ = coverage(tmp_path, "--baseline", before)
    assert [item["name"] for item in seen["not_checked"]] == ["LightningComponentBundle:tile"]


@pytest.mark.skipif(sys.platform == "win32", reason="needs file permissions")
def test_an_unreadable_file_of_a_type_without_rules_is_named(tmp_path):
    path = metadata_file(tmp_path / "reports/Sales/Monthly.report-meta.xml", "Report")
    path.chmod(0)
    try:
        if os.access(path, os.R_OK):
            pytest.skip("this user reads every file")
        seen, _ = coverage(tmp_path, "--analyzer", "off")
    finally:
        path.chmod(0o600)
    assert seen["not_checked"] == [{"name": "Monthly.report-meta.xml", "why": "the file could not be read"}]


def test_what_only_the_baseline_has_is_mentioned_and_not_counted(tmp_path):
    after, before = tmp_path / "after", tmp_path / "before"
    for folder, names in ((after, ("Kept",)), (before, ("Kept", "Gone"))):
        for name in names:
            metadata_file(folder / f"customPermissions/{name}.customPermission-meta.xml", "CustomPermission",
                          f"    <label>{folder.name}</label>\n")
    seen, found = coverage(after, "--baseline", before, "--analyzer", "off")
    assert seen["line"] == "Coverage: 1 component in this change, checked."
    assert any("CustomPermission:Gone" in text and "deleted, or not part of the change" in text
               for text in found["not_checked"]), found["not_checked"]


def test_each_item_is_counted_once_under_its_full_name(tmp_path):
    report = metadata_file(tmp_path / "reports/Sales/Monthly.report-meta.xml", "Report")
    for name in ("Account", "Contact"):
        metadata_file(tmp_path / f"objects/{name}/listViews/All.listView-meta.xml", "ListView")
    names = lambda *args: [item["name"] for item in coverage(*args, "--analyzer", "off")[0]["not_checked"]]
    assert sorted(names(tmp_path)) == ["ListView:Account.All", "ListView:Contact.All", "Report:Sales/Monthly"]
    assert sorted(names(tmp_path, report.parent)) == sorted(names(tmp_path))                    # one path inside another
    twice = coverage(tmp_path, "--only", "CustomField:A.B__c", "--only", "customfield:a.b__c", "--analyzer", "off")[0]
    assert twice["in_change"] == 1
    for asked in ("Report:Monthly", "Report:Sales/Monthly"):
        assert coverage(tmp_path, "--only", asked, "--analyzer", "off")[0]["not_checked"] == [
            {"name": "Report:Sales/Monthly", "why": "no rules for this type"}]


def test_an_unchanged_component_without_a_file_is_not_part_of_the_change(tmp_path):
    metadata_file(tmp_path / "customPermissions/Kept.customPermission-meta.xml", "CustomPermission")
    result = tmp_path / "deploy.json"
    result.write_text(json.dumps({"status": 0, "result": {"checkOnly": True, "done": True, "status": "Succeeded", "files": [
        {"type": "CustomPermission", "fullName": "Kept", "state": "Changed"},
        {"type": "CustomPermission", "fullName": "Elsewhere", "state": "Unchanged"}]}}), encoding="utf-8")
    seen = coverage(tmp_path, "--changed-from", result, "--analyzer", "off")[0]
    assert seen["line"] == "Coverage: 1 component in this change, checked."
