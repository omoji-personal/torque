"""`torque check metadata` and `torque check deployed` never end as complete when something they were asked for was not
looked at: exit 3, `complete` false, and `gaps` names it with the reason and what to do."""
import json

import pytest

from check_fixtures import DEFAULT, Tree
from test_check_cli import run, SCHEMA, validate
from test_check_deployed import COMPONENTS, deploy_result, query_answer, with_the_rule, world  # noqa: F401 - a fixture
from torque.checks import deployed

BROKEN = "<PermissionSet><unclosed>"


def meta(*args):
    """(exit, JSON report, text report, error line) of the same command, without Code Analyzer."""
    line = ("check", "metadata", *map(str, args), "--analyzer", "off")
    code, out, err = run(*line, "--json")
    text_code, text, text_err = run(*line)
    assert (code, err) == (text_code, text_err)
    if code == 2:
        return code, None, text, err
    report = json.loads(out)
    validate(report, SCHEMA)
    assert report["complete"] is (not report["gaps"]) and (code == 3) is bool(report["gaps"]), err
    return code, report, text, err


def named(report):
    return [g["name"] for g in report["gaps"]]


def changed(tmp_path):
    """A permission set that lost a grant, and the folder retrieved before."""
    before, after = Tree(tmp_path / "before"), Tree(tmp_path / "after")
    for t, fields in ((before, ["Shift__c.Hours__c", "Shift__c.Stage__c"]), (after, ["Shift__c.Hours__c"])):
        t.permset("Shift_Coordinator", fields=fields)
    return before, after


# --- the baseline

def test_an_original_that_cannot_be_read_is_named_and_the_check_is_not_complete(tmp_path):
    before, after = changed(tmp_path)
    code, report, _, _ = meta(after.root, "--baseline", before.root)
    assert code == 0 and report["totals"]["error"] + report["totals"]["warning"] > 0        # the lost grant is seen
    before.add(f"{DEFAULT}/permissionsets/Shift_Coordinator.permissionset-meta.xml", BROKEN)
    code, report, text, err = meta(after.root, "--baseline", before.root)
    assert code == 3 and named(report) == ["PermissionSet:Shift_Coordinator"]
    assert "its original in the baseline could not be read" in text.splitlines()[-1]
    assert report["scope"]["originals_unreadable"] == ["PermissionSet:Shift_Coordinator"]
    assert report["coverage"]["checked"] == 0 and "its original in the baseline could not be read" in report["coverage"]["line"]
    assert "No findings" not in text and "Nothing was checked" not in text              # its other rules ran
    assert "exit 3" in err and "PermissionSet:Shift_Coordinator" in err and "Retrieve" in err


def test_an_original_of_something_outside_the_change_does_not_matter(tmp_path):
    before, after = changed(tmp_path)
    before.add(f"{DEFAULT}/permissionsets/Gone.permissionset-meta.xml", BROKEN)
    assert meta(after.root, "--baseline", before.root)[0] == 0


def test_a_baseline_without_any_metadata_is_unusable_input(tmp_path):
    _, after = changed(tmp_path)
    empty = tmp_path / "empty"
    empty.mkdir()
    (empty / "README.md").write_text("Notes.\n", encoding="utf-8")
    code, _, out, err = meta(after.root, "--baseline", empty)
    assert code == 2 and not out and "no Salesforce metadata" in err and "--baseline" in err


def test_a_baseline_with_only_types_without_rules_is_a_baseline(tmp_path):
    _, after = changed(tmp_path)
    other = Tree(tmp_path / "other")
    other.add(f"{DEFAULT}/roles/Lead.role-meta.xml",
              '<Role xmlns="http://soap.sforce.com/2006/04/metadata"><name>Lead</name></Role>')
    assert meta(after.root, "--baseline", other.root)[0] == 0


def test_a_baseline_where_nothing_changed_is_complete_and_says_that_nothing_was_checked(tmp_path):
    before, _ = changed(tmp_path)
    code, report, text, _ = meta(before.root, "--baseline", before.root)
    assert code == 0 and report["scope"]["unchanged_not_checked"] == 1
    assert "Nothing was checked" in text and "No findings" not in text


# --- nothing there

@pytest.mark.parametrize("mode", ["all", "files", "baseline"])
def test_a_folder_without_metadata_never_reads_as_a_pass(tmp_path, mode):
    before, _ = changed(tmp_path)
    empty = tmp_path / "work"
    empty.mkdir()
    (empty / "notes.txt").write_text("Made-up notes.\n", encoding="utf-8")
    args = {"all": [empty], "files": [empty / "notes.txt"], "baseline": [empty, "--baseline", before.root]}[mode]
    code, report, text, err = meta(*args)
    assert code == 3 and report["scope"]["mode"] == mode and len(report["gaps"]) == 1
    assert "no Salesforce metadata file" in text.splitlines()[-1] and "No findings" not in text
    assert "Nothing was checked" in text and "force-app" in err


def test_an_explicitly_empty_deploy_result_is_complete(tmp_path):
    t = Tree(tmp_path / "p")
    t.permset("Shift_Coordinator")
    result = tmp_path / "empty.json"
    result.write_text(json.dumps({"status": 0, "result": {
        "id": "0Af000000000009AAA", "status": "Succeeded", "success": True, "done": True, "checkOnly": True,
        "numberComponentsTotal": 0, "numberComponentsDeployed": 0, "numberComponentErrors": 0,
        "details": {"componentSuccesses": [], "componentFailures": []}}}), encoding="utf-8")
    code, report, text, _ = meta(t.root, "--changed-from", result)
    assert code == 0 and "Nothing was checked" in text and "No findings" not in text


def test_types_without_rules_and_ignored_paths_are_complete_but_not_a_pass(tmp_path):
    t = Tree(tmp_path / "p")
    t.add(f"{DEFAULT}/roles/Lead.role-meta.xml",
          '<Role xmlns="http://soap.sforce.com/2006/04/metadata"><name>Lead</name></Role>')
    for more in ([], ["--only", "Role:Lead"]):
        code, _, text, _ = meta(t.root, *more)
        assert code == 0 and "Nothing was checked" in text and "No findings" not in text
    t.permset("Shift_Coordinator", desc=None)
    t.add("torque-check.yml", "ignore:\n  - path: '**/permissionsets/**'\n    reason: made up\n")
    code, report, text, _ = meta(t.root)
    assert code == 0 and report["scope"]["ignored_by_config"] == 1 and "Nothing was checked" in text


@pytest.mark.parametrize("mode", ["all", "files", "only", "changed-from", "baseline"])
def test_a_file_in_scope_that_cannot_be_read_keeps_its_finding_and_gives_3(tmp_path, mode):
    before, t = changed(tmp_path)
    path = t.add(f"{DEFAULT}/permissionsets/Shift_Coordinator.permissionset-meta.xml", BROKEN)
    result = deploy_result(tmp_path / "r.json", [("PermissionSet", "Shift_Coordinator")])
    args = {"all": [t.root], "files": [path], "only": [t.root, "--only", "PermissionSet:Shift_Coordinator"],
            "changed-from": [t.root, "--changed-from", result], "baseline": [t.root, "--baseline", before.root]}[mode]
    code, report, text, err = meta(*args)
    assert code == 3 and named(report) == ["PermissionSet:Shift_Coordinator"]
    assert [f["rule"] for f in report["findings"]] == ["file.unreadable"]
    assert "could not be read" in text.splitlines()[-1] and "PermissionSet:Shift_Coordinator" in err


def test_fail_on_comes_before_an_incomplete_check(tmp_path):
    t = Tree(tmp_path / "p")
    t.add(f"{DEFAULT}/permissionsets/Shift_Coordinator.permissionset-meta.xml", BROKEN)
    line = ["check", "metadata", str(t.root), "--analyzer", "off", "--fail-on", "error"]
    assert run(*line)[0] == 1 and run(*line[:-2])[0] == 3


# --- named but missing, not finished

def test_a_named_component_without_a_file_gives_3_and_the_others_are_checked(tmp_path):
    t = Tree(tmp_path / "p")
    t.permset("Shift_Coordinator", desc=None)
    names = ["PermissionSet:Shift_Coordinator", "Flow:Gift_Thank_You", "CustomField:Shift__c.Hours__c"]
    code, report, text, err = meta(t.root, *(x for n in names for x in ("--only", n)))
    assert code == 3 and named(report) == names[1:] and report["findings"]
    assert "Flow:Gift_Thank_You, CustomField:Shift__c.Hours__c" in text.splitlines()[-1]
    assert "no file under the checked folder" in text.splitlines()[-1] and "Flow:Gift_Thank_You" in err


def test_a_deployed_component_without_a_file_gives_3_unless_the_deploy_left_it_unchanged(tmp_path):
    t = Tree(tmp_path / "p")
    t.permset("Shift_Coordinator")
    result = deploy_result(tmp_path / "r.json", [("PermissionSet", "Shift_Coordinator"), ("Flow", "Gift_Thank_You")])
    code, report, text, _ = meta(t.root, "--changed-from", result)
    assert code == 3 and named(report) == ["Flow:Gift_Thank_You"] and "No findings" not in text
    data = json.loads(result.read_text(encoding="utf-8"))
    for state in ("Unchanged", "Deleted"):
        data["result"]["files"][1]["state"] = state
        result.write_text(json.dumps(data), encoding="utf-8")
        assert meta(t.root, "--changed-from", result)[0] == 0


@pytest.mark.parametrize("state", [{"status": "InProgress"}, {"status": "Pending"}, {"status": "Canceling"}, {"done": False}])
def test_a_deploy_that_is_not_finished_is_unusable_for_both_checks(world, state):  # noqa: F811
    t, fake, result = world
    data = json.loads(result.read_text(encoding="utf-8"))
    data["result"].update(state)
    result.write_text(json.dumps(data), encoding="utf-8")
    code, _, out, err = meta(t.root, "--changed-from", result)
    assert code == 2 and not out and "not finished" in err and "sf project deploy report --job-id 0Af000000000009AAA" in err
    code, out, err = run("check", "deployed", "--target-org", "sandbox", "--changed-from", str(result),
                         "--source-dir", str(t.root))
    assert code == 2 and not out and "not finished" in err and not fake.calls


# --- the deployed state

def after_deploy(t, *args):
    line = ("check", "deployed", "--target-org", "sandbox", "--source-dir", str(t.root), *map(str, args))
    code, out, err = run(*line, "--json")
    text_code, text, text_err = run(*line)
    assert (code, err) == (text_code, text_err)
    return code, json.loads(out), text, err


def test_a_deployed_check_that_read_everything_is_complete_whatever_it_found(world, monkeypatch):  # noqa: F811
    t, fake, result = world
    fake.stage_label = "Renamed in the org"
    code, report, _, _ = after_deploy(t, "--changed-from", result)
    assert code == 0 and report["complete"] is True and report["gaps"] == []
    assert report["totals"]["different"] and report["totals"]["not-in-org"]                      # differences are an answer
    assert report["flows"][0]["latest_is_active"] is False                                       # and so is an older version


@pytest.mark.parametrize("words,only", [
    ("FROM FieldPermissions", "CustomField:Shift__c.Stage__c"), ("FROM ValidationRule", "ValidationRule:Shift__c.Hours_In_Range"),
    ("ActiveVersion.VersionNumber", "Flow:Gift_Thank_You_Task"), ("FROM FlowDefinitionView", "Flow:Gift_Thank_You_Task")])
def test_a_state_the_org_did_not_give_is_named_and_gives_3(world, monkeypatch, words, only):  # noqa: F811
    t, fake, _ = world
    fake.flow_active_is_latest = True
    monkeypatch.setattr(fake, "retrieve", with_the_rule(fake))
    if "ValidationRule" in words:
        rule = {"ValidationName": "Hours_In_Range", "EntityDefinition": {"QualifiedApiName": "Shift__c"}, "Active": True}
        monkeypatch.setattr(fake, "query", lambda soql: query_answer([rule]))
    assert after_deploy(t, "--only", only)[0] == 0
    answer = fake.query

    def refused(soql):
        from types import SimpleNamespace
        return answer(soql) if words not in soql else SimpleNamespace(returncode=1, stderr="", stdout=json.dumps(
            {"status": 1, "name": "INSUFFICIENT_ACCESS", "message": "insufficient access"}))
    monkeypatch.setattr(fake, "query", refused)
    code, report, text, err = after_deploy(t, "--only", only)
    assert code == 3 and report["org_reached"] is True and report["complete"] is False
    assert named(report) == [only] and only in text.splitlines()[-1] and only in err and "exit 3" in err


def test_a_component_the_retrieve_did_not_return_gives_3(world, monkeypatch):  # noqa: F811
    t, fake, result = world
    retrieve = fake.retrieve

    def without_the_set(argv):
        from pathlib import Path
        done = retrieve(argv)
        (Path(argv[argv.index("--target-metadata-dir") + 1]) / "unpackaged/permissionsets/Shift_Coordinator.permissionset").unlink()
        return done
    monkeypatch.setattr(fake, "retrieve", without_the_set)
    code, report, text, err = after_deploy(t, "--changed-from", result)
    assert code == 3 and named(report) == ["PermissionSet:Shift_Coordinator"]
    assert "the retrieve returned no file for it" in text.splitlines()[-1] and "PermissionSet:Shift_Coordinator" in err


def test_a_deployed_component_without_a_local_file_gives_3(world):  # noqa: F811
    t, _, result = world
    (t.root / f"{DEFAULT}/permissionsets/Shift_Coordinator.permissionset-meta.xml").unlink()
    code, report, text, err = after_deploy(t, "--changed-from", result)
    assert code == 3 and named(report) == ["PermissionSet:Shift_Coordinator"] and "--source-dir" in err


def test_types_this_command_does_not_compare_stay_complete(world, tmp_path):  # noqa: F811
    t, _, _ = world
    result = deploy_result(tmp_path / "more.json", [*COMPONENTS, ("Role", "Lead")])
    code, report, _, _ = after_deploy(t, "--changed-from", result)
    assert code == 0 and report["complete"] is True and "Role:Lead" in report["coverage"]["line"]


def test_help_and_guide_name_exit_3_for_what_was_not_looked_at(capsys):
    from pathlib import Path
    guide = (Path(__file__).resolve().parents[1] / "docs" / "checks.md").read_text(encoding="utf-8")
    assert "`gaps`" in guide and "exit 3" in guide.lower()
    assert "3 when" in deployed_help() and "could not be read" in deployed_help()


def deployed_help():
    import argparse
    parser = argparse.ArgumentParser()
    deployed.register(parser.add_subparsers())
    return " ".join(next(iter(parser._subparsers._group_actions[0].choices.values())).format_help().split())
