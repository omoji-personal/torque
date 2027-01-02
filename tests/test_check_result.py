"""`torque check result`: one screen from a saved deploy result, whatever shape the file arrived in."""
import contextlib
import io
import json

import pytest

from torque import cli
from torque.checks import deploy_result

VALIDATE_OK = {"status": 0, "result": {
    "checkOnly": True, "done": True, "id": "0Af000000000003AAA", "status": "Succeeded", "success": True,
    "numberComponentsTotal": 3, "numberComponentErrors": 0,
    "files": [{"fullName": "Shift__c.Hours__c", "type": "CustomField", "state": "Created", "filePath": "x"},
              {"fullName": "Shift_User", "type": "PermissionSet", "state": "Changed", "filePath": "y"},
              {"fullName": "Shift__c", "type": "CustomObject", "state": "Unchanged", "filePath": "z"}],
    "details": {"componentSuccesses": [], "runTestResult": {"numTestsRun": "0"}}}, "warnings": []}

DEPLOY_FAILED = {"status": 1, "name": "FailedDeployError", "message": "Deploy failed.", "result": {
    "checkOnly": False, "done": True, "id": "0Af000000000004AAA", "status": "Failed", "success": False,
    "numberComponentsTotal": 2, "numberComponentErrors": 1,
    "details": {
        "componentSuccesses": {"componentType": "ApexClass", "fullName": "ShiftService", "created": "false",
                               "changed": "true", "deleted": "false"},
        "componentFailures": [{"componentType": "Flow", "fullName": "Gift_Thank_You_Task", "created": "false",
                               "changed": "false", "fileName": "flows/Gift_Thank_You_Task.flow", "lineNumber": "27",
                               "columnNumber": "5", "problemType": "Error",
                               "problem": "The element Create_Task is duplicated at this location in type Flow."}],
        "runTestResult": {"numTestsRun": "4", "numFailures": "1",
                          "failures": {"name": "ShiftServiceTest", "methodName": "addsHours", "message":
                                       "System.AssertException: Assertion Failed: Expected: 2, Actual: 1",
                                       "stackTrace": "Class.ShiftServiceTest.addsHours: line 9"},
                          "codeCoverageWarnings": [{"name": "ShiftTrigger", "message":
                                                    "Test coverage of selected Apex Trigger is 0%, at least 1% "
                                                    "test coverage is required"}]}}}}


def run(*args):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(list(args))
    return code, out.getvalue(), err.getvalue()


def test_succeeded_validate(tmp_path):
    path = tmp_path / "validate.json"
    path.write_text(json.dumps(VALIDATE_OK), encoding="utf-8")
    code, out, _ = run("check", "result", str(path))
    assert code == 0
    assert "Deploy 0Af000000000003AAA: Succeeded, check-only (validate or dry-run)." in out
    assert "Components: 1 created, 1 changed, 1 unchanged, 0 deleted, 0 failed." in out
    assert "Target org: not stated in the file." in out
    assert f"torque check metadata --changed-from {path}" in out.splitlines()[-1]


@pytest.mark.parametrize("details", [{"runTestResult": None}])
@pytest.mark.parametrize("counts,expected", [
    ({"numberTestsTotal": 0, "numberTestsCompleted": 0}, "reported_success"),
    ({"numberTestsTotal": "0", "numberTestsCompleted": "0"}, "reported_success"),
    ({"numberTestsTotal": 2, "numberTestsCompleted": 2}, "incomplete"),
    ({"numberTestsTotal": 0}, "incomplete"),
    ({"numberTestsCompleted": 0}, "incomplete"),
    ({}, "incomplete"),
])
def test_null_test_results_need_counts_that_say_none_ran(tmp_path, details, counts, expected):
    path = tmp_path / "result.json"
    body = {**VALIDATE_OK["result"], "details": details, **counts}
    path.write_text(json.dumps(body), encoding="utf-8")
    report = json.loads(run("check", "result", str(path), "--json")[1])
    assert report["assessment"] == expected
    assert ("deploy report --job-id" in report["next_step"]) is (expected == "incomplete")


def test_missing_test_results_do_not_hide_conflicting_totals(tmp_path):
    path = tmp_path / "result.json"
    body = {**VALIDATE_OK["result"], "details": {}, "numberTestsTotal": 2, "numberTestsCompleted": 0}
    path.write_text(json.dumps(body), encoding="utf-8")
    assert deploy_result.read(str(path)).assessment() == "conflicting_counts"


def test_completed_tests_with_results_still_confirm_the_totals(tmp_path):
    path = tmp_path / "result.json"
    tests = {"numTestsRun": 2, "numFailures": 0, "failures": []}
    body = {**VALIDATE_OK["result"], "details": {"runTestResult": tests},
            "numberTestsTotal": 2, "numberTestsCompleted": 2}
    path.write_text(json.dumps(body), encoding="utf-8")
    assert deploy_result.read(str(path)).assessment() == "reported_success"


@pytest.mark.parametrize("result", [
    {"checkOnly": True, "numberComponentsTotal": 1},
    {"checkOnly": True, "numberComponentErrors": 1},
    {**VALIDATE_OK["result"], "status": "FinalizingDeploy"},
    {**VALIDATE_OK["result"], "success": False},
    {**VALIDATE_OK["result"], "done": False},
    {**VALIDATE_OK["result"], "checkOnly": "unknown"},
    {**VALIDATE_OK["result"], "numberComponentsTotal": 9},
    {key: value for key, value in VALIDATE_OK["result"].items() if key != "id"},
    {**VALIDATE_OK["result"], "numberComponentErrors": 1},
    {**VALIDATE_OK["result"], "numberComponentErrors": False},
    {**VALIDATE_OK["result"], "numberComponentsDeployed": "2"},
    {**VALIDATE_OK["result"], "numberTestErrors": "unknown"},
    {**VALIDATE_OK["result"], "numberTestErrors": 0.25},
    {**VALIDATE_OK["result"], "numberTestsCompleted": 0, "numberTestsTotal": 2},
    {**VALIDATE_OK["result"], "details": {"componentFailures": ["partial"]}},
    {**VALIDATE_OK["result"], "details": {"componentSuccesses": {"success": False}}},
    {**VALIDATE_OK["result"], "files": VALIDATE_OK["result"]["files"] + [{"state": "unexpected"}]},
    {**VALIDATE_OK["result"], "numberTestErrors": 1},
    {**VALIDATE_OK["result"], "details": {"runTestResult": {"numFailures": "1"}}},
    {**VALIDATE_OK["result"], "files": []},
    {key: value for key, value in VALIDATE_OK["result"].items() if key != "checkOnly"},
])
def test_inconclusive_or_conflicting_result_requests_the_job_report(tmp_path, result):
    path = tmp_path / "validation.json"
    path.write_text(json.dumps(result), encoding="utf-8")
    code, output, _ = run("check", "result", str(path), "--json")
    assert code == 0  # The command successfully read the file.
    step = json.loads(output)["next_step"]
    assert f"deploy report --job-id {result.get('id', 'ID')} --target-org ALIAS" in step
    assert "then deploy" not in step and "check deployed" not in step
    assert run("check", "result", str(path))[1].splitlines()[-1] == "Next: " + step


@pytest.mark.parametrize("fixture,expected", [
    (VALIDATE_OK, "reported_success"),
    (DEPLOY_FAILED, "failed"),
    ({"result": {**VALIDATE_OK["result"], "numberTestsCompleted": 8}}, "conflicting_counts"),
    ({"result": {**VALIDATE_OK["result"], "numberTestErrors": 1}}, "failure_without_detail"),
    ({"result": {**VALIDATE_OK["result"], "done": False}}, "pending"),
    ({"result": {**VALIDATE_OK["result"], "status": "hidden-status"}}, "incomplete"),
])
def test_summary_contains_only_fixed_labels_flags_and_counts(tmp_path, fixture, expected):
    path = tmp_path / "hidden-file.json"
    data = {**fixture, "message": "hidden-error", "result": {**fixture["result"], "targetOrg": "hidden-org"}}
    path.write_text(json.dumps(data), encoding="utf-8")
    code, out, err = run("check", "result", str(path), "--counts-only", "--json")
    assert code == 0 and not err
    summary = json.loads(out)
    assert summary["assessment"] == expected
    assert summary["scope_verified"] is summary["target_verified"] is False
    assert summary["check_only"] == data["result"]["checkOnly"]
    for value in ("hidden", data["result"]["id"], "ApexClass", "Shift", "assertion", str(tmp_path)):
        assert value.lower() not in out.lower()
    assert json.loads(run("check", "result", str(path), "--json")[1])["assessment"] == expected


def test_summary_never_echoes_file_or_cli_error_and_flags_ambiguous_files(tmp_path):
    path = tmp_path / "hidden.json"
    for text in (None, '{"status": 1, "message": "hidden"}', '{'):
        if text:
            path.write_text(text, encoding="utf-8")
        code, out, err = run("check", "result", str(path), "--counts-only")
        assert code == 2 and not err and "hidden" not in out
        assert json.loads(out)["assessment"] == "unreadable"
    successful = json.dumps(VALIDATE_OK)
    for text in (successful + "\n" + json.dumps(DEPLOY_FAILED),
                 successful.replace('"success": true', '"success": false, "success": true'),
                 successful[:-1], successful.replace('"status": 0', '"status": false')):
        path.write_text(text, encoding="utf-8")
        assert json.loads(run("check", "result", str(path), "--counts-only")[1])["assessment"] == "ambiguous_json"
        assert "then deploy" not in run("check", "result", str(path))[1]


def test_malformed_id_is_not_inserted_into_a_command(tmp_path):
    path = tmp_path / "result.json"
    path.write_text(json.dumps({**VALIDATE_OK["result"], "id": "malformed value"}))
    step = json.loads(run("check", "result", str(path), "--json")[1])["next_step"]
    assert "malformed" not in step and "--job-id ID" in step


@pytest.mark.parametrize("unexpected", [
    {"success": False}, {"error": "hidden issue"}, {"problemType": "Error"},
    {"fullName": ["hidden"]}, {"type": {"hidden": "unexpected"}},
])
def test_successful_envelope_cannot_hide_an_invalid_file(tmp_path, unexpected):
    result = VALIDATE_OK["result"]
    first, *rest = result["files"]
    path = tmp_path / "hidden.json"
    path.write_text(json.dumps({**result, "files": [{**first, **unexpected}, *rest]}), encoding="utf-8")
    code, out, err = run("check", "result", str(path), "--counts-only")
    assert code == 0 and not err and "hidden" not in out
    assert json.loads(out)["assessment"] == "incomplete"
    assert "then deploy" not in run("check", "result", str(path))[1]


@pytest.mark.parametrize("other", [
    '"data": ' + json.dumps(DEPLOY_FAILED["result"]), '"warnings": [NaN]', '"warnings": [1e999]',
])
def test_more_than_one_result_or_invalid_json_constants_need_review(tmp_path, other):
    path = tmp_path / "result.json"
    path.write_text(json.dumps(VALIDATE_OK)[:-1].replace(', "warnings": []', '') + ', ' + other + '}')
    code, out, err = run("check", "result", str(path), "--counts-only")
    assert code == 0 and not err and json.loads(out)["assessment"] == "ambiguous_json"


def test_cli_error_without_message_overrides_success_and_real_success_still_gets_readback(tmp_path):
    path = tmp_path / "deploy.json"
    result = {**VALIDATE_OK["result"], "checkOnly": False}
    path.write_text(json.dumps({"status": 1, "result": result}), encoding="utf-8")
    data = json.loads(run("check", "result", str(path), "--json")[1])
    assert data["cli_error"] and "deploy report" in data["next_step"]
    path.write_text(json.dumps({"status": 0, "result": result}), encoding="utf-8")
    assert "torque check deployed" in run("check", "result", str(path))[1]


def test_failed_deploy_with_component_and_test_failures(tmp_path):
    path = tmp_path / "deploy.json"
    path.write_text(json.dumps(DEPLOY_FAILED), encoding="utf-8")
    code, out, _ = run("check", "result", str(path))
    assert code == 0
    assert "Failed, real deploy" in out
    assert ("Flow Gift_Thank_You_Task (Gift_Thank_You_Task.flow) line 27:5: The element Create_Task is duplicated"
            in out)
    assert "ShiftServiceTest.addsHours: System.AssertException: Assertion Failed" in out
    assert "Test failures (1 of 4 run)" in out
    assert "ShiftTrigger: Test coverage of selected Apex Trigger is 0%" in out
    assert "CLI said: FailedDeployError: Deploy failed." in out
    assert "fix the failures above" in out.splitlines()[-1]
    code, out, _ = run("check", "result", str(path), "--json")
    data = json.loads(out)
    assert data["counts"]["failed"] == 1 and data["counts"]["changed"] == 1
    assert data["component_failures"][0]["line"] == 27 and data["test_failures"][0]["method"] == "addsHours"


@pytest.mark.parametrize("shape", ["bom", "utf16", "utf16-nobom", "warning-first", "no-envelope", "trailing"])
def test_tolerated_shapes(tmp_path, shape):
    text = json.dumps(VALIDATE_OK, indent=2)
    path = tmp_path / "r.json"
    if shape == "bom":
        path.write_bytes(b"\xef\xbb\xbf" + text.encode("utf-8"))
    elif shape == "utf16":
        path.write_bytes(text.encode("utf-16"))           # what Windows PowerShell 5.1 writes for `> file`
    elif shape == "utf16-nobom":
        path.write_bytes(text.encode("utf-16-le"))
    elif shape == "warning-first":
        path.write_text(" ›   Warning: @salesforce/cli update available from 2.150.6 to 2.158.7.\n" + text,
                        encoding="utf-8")
    elif shape == "no-envelope":
        path.write_text(json.dumps(VALIDATE_OK["result"]), encoding="utf-8")
    else:
        path.write_text(text + "\n ›   Warning: something after the JSON\n", encoding="utf-8")
    r = deploy_result.read(str(path))
    assert r.id == "0Af000000000003AAA" and r.counts()["created"] == 1
    if shape in ("bom", "utf16", "warning-first"):
        assert r.read_notes
    code, out, _ = run("check", "result", str(path))
    assert code == 0
    assert ("Read despite" in out) == bool(r.read_notes)


@pytest.mark.parametrize("content,cause", [
    (json.dumps({"status": 0, "result": {"records": [], "totalSize": 0}}), "not a deploy result"),
    (json.dumps({"status": 1, "name": "NoOrgFound", "message": "No authorization information found for x."}),
     "holds a CLI error"),
    ("Deploying v65.0 metadata to x using the v65.0 SOAP API.\nStatus: Failed\n", "human-readable output"),
    ("", "is empty"),
])
def test_unreadable_files_say_why(tmp_path, content, cause):
    path = tmp_path / "bad.json"
    path.write_text(content, encoding="utf-8")
    code, out, err = run("check", "result", str(path))
    assert code == 2 and cause in err and out == ""


def test_missing_file_mentions_the_other_shell(tmp_path):
    code, _, err = run("check", "result", str(tmp_path / "nowhere.json"))
    assert code == 2 and "working folder" in err


def test_unfinished_deploy_points_at_report(tmp_path):
    path = tmp_path / "queued.json"
    path.write_text(json.dumps({"status": 0, "result": {"id": "0Af000000000005AAA", "status": "Queued",
                                                         "done": False}}), encoding="utf-8")
    code, out, _ = run("check", "result", str(path))
    assert code == 0 and "sf project deploy report --job-id 0Af000000000005AAA" in out


COUNTS_ONLY = {"status": 0, "result": {"id": "0Af000000000009AAA", "status": "Failed", "done": True, "success": False,
                                       "checkOnly": True, "numberComponentsTotal": 3, "numberComponentsDeployed": 2,
                                       "numberComponentErrors": 1}}


def test_a_result_with_totals_and_no_component_list_prints_the_totals(tmp_path):
    """Review R2-C07: no per-component list; the totals it states are printed, nothing unknown reads zero."""
    path = tmp_path / "counts.json"
    path.write_text(json.dumps(COUNTS_ONLY), encoding="utf-8")
    code, out, _ = run("check", "result", str(path))
    assert code == 0
    assert ("Components: the file has no per-component list; it states 3 in total, 2 deployed, 1 failed. For the "
            "list, save `sf project deploy report --job-id 0Af000000000009AAA --target-org ALIAS --json`") in out
    assert "0 failed" not in out and "0 created" not in out
    assert out.splitlines()[-1].startswith("Next: the file does not list what failed; save `sf project deploy report")
    data = json.loads(run("check", "result", str(path), "--json")[1])
    assert data["counts"] == {"created": None, "changed": None, "unchanged": None, "deleted": None, "failed": 1}
    assert data["declared"] == {"total": 3, "deployed": 2, "failed": 1} and data["component_detail"] is False


def test_changed_from_refuses_a_result_without_a_component_list(tmp_path):
    """The change cannot be told from totals alone; an empty scope would look like nothing to check."""
    from check_fixtures import Tree
    t = Tree(tmp_path / "p")
    t.field("Shift__c", "Hours__c")
    path = tmp_path / "counts.json"
    path.write_text(json.dumps(COUNTS_ONLY), encoding="utf-8")
    code, _, err = run("check", "metadata", str(t.root), "--changed-from", str(path), "--analyzer", "off")
    assert code == 2 and "no per-component list" in err and "sf project deploy report" in err


@pytest.mark.parametrize("detail", [{"files": []}, {"details": {"componentSuccesses": []}},
                                    {"files": [{"state": "Changed"}]}])
def test_empty_or_unusable_lists_cannot_turn_a_reported_change_into_an_empty_scope(tmp_path, detail):
    body = {**COUNTS_ONLY["result"], "id": "malformed value", **detail}
    path = tmp_path / "totals.json"
    path.write_text(json.dumps(body), encoding="utf-8")
    counts = json.loads(run("check", "result", str(path), "--counts-only")[1])["counts"]
    assert counts["created"] is None and counts["failed"] == 1
    code, _, err = run("check", "metadata", str(tmp_path), "--changed-from", str(path), "--analyzer", "off")
    assert code == 2 and "no per-component list" in err and "malformed" not in err and "--job-id ID" in err


@pytest.mark.parametrize("case", ["two jobs", "duplicate keys", "deleted and created", "conflicting detail"])
def test_conflicting_evidence_cannot_select_the_first_scope(tmp_path, case):
    body = VALIDATE_OK["result"]
    first = body["files"][0]
    if case == "two jobs":
        content = json.dumps(body) + "\n" + json.dumps(DEPLOY_FAILED)
    elif case == "duplicate keys":
        content = '{"files":[],' + json.dumps(body)[1:]
    elif case == "deleted and created":
        content = json.dumps({**body, "files": [*body["files"], {**first, "state": "Deleted"}]})
    else:
        deleted = {"componentType": first["type"], "fullName": first["fullName"], "deleted": True}
        content = json.dumps({**body, "details": {"componentSuccesses": [deleted]}})
    path = tmp_path / "conflict.json"
    path.write_text(content, encoding="utf-8")
    summary = json.loads(run("check", "result", str(path), "--counts-only")[1])
    step = json.loads(run("check", "result", str(path), "--json")[1])["next_step"]
    assert "then deploy" not in step
    if case in ("two jobs", "duplicate keys"):
        assert summary["assessment"] == "ambiguous_json" and "--job-id" not in step
        assert "counts" not in summary and "check_only" not in summary
    else:
        assert summary["assessment"] == "conflicting_components" and summary["counts"]["created"] is None
    code, _, err = run("check", "metadata", str(tmp_path), "--changed-from", str(path), "--analyzer", "off")
    assert code == 2 and "one unambiguous" in err


def test_failed_job_with_clear_details_still_supports_offline_troubleshooting(tmp_path):
    from check_fixtures import create_task, start, Tree
    path = tmp_path / "failed.json"
    path.write_text(json.dumps(DEPLOY_FAILED), encoding="utf-8")
    t = Tree(tmp_path)
    t.apex("ShiftService", "public with sharing class ShiftService { }")
    t.flow("Gift_Thank_You_Task", start() + create_task())
    code, out, err = run("check", "metadata", str(tmp_path), "--changed-from", str(path), "--analyzer", "off")
    assert code == 0 and not err and "Flow Gift_Thank_You_Task (failed)" in out


def test_zero_components_is_distinct_from_missing_evidence(tmp_path):
    path = tmp_path / "empty.json"
    data = {**VALIDATE_OK["result"], "numberComponentsTotal": 0, "files": []}
    path.write_text(json.dumps(data), encoding="utf-8")
    assert set(json.loads(run("check", "result", str(path), "--counts-only")[1])["counts"].values()) == {0}
    assert run("check", "metadata", str(tmp_path), "--changed-from", str(path), "--analyzer", "off")[0] == 0
    path.write_text(json.dumps({**data, "numberComponentErrors": 1}), encoding="utf-8")
    assert run("check", "metadata", str(tmp_path), "--changed-from", str(path), "--analyzer", "off")[0] == 2


def test_changed_from_reads_the_same_tolerant_way(tmp_path):
    from check_fixtures import Tree
    t = Tree(tmp_path / "p")
    t.field("Shift__c", "Hours__c")
    path = tmp_path / "r.json"
    path.write_bytes(json.dumps(VALIDATE_OK).encode("utf-16"))
    r = t.check(changed_from=str(path))
    assert r["scope"]["in_scope"] == 1 and r["scope"]["deploy_result"]["id"] == "0Af000000000003AAA"


def _succeeded(details, files=None, total=1):
    return {"checkOnly": False, "done": True, "id": "0Af000000000005AAA", "status": "Succeeded", "success": True,
            "numberComponentsTotal": total, "numberComponentsDeployed": total, "numberComponentErrors": 0,
            "files": files or [], "details": {"componentSuccesses": details, "runTestResult": {"numTestsRun": "0"}}}


MANIFEST = {"componentType": "", "fullName": "package.xml", "created": "false", "changed": "true", "deleted": "false"}


@pytest.mark.parametrize("manifest", ["destructiveChanges.xml", "destructiveChangesPre.xml",
                                      "destructiveChangesPost.xml"])
def test_destructive_manifest_entries_do_not_block_a_succeeded_deploy(tmp_path, manifest):
    deleted = {"componentType": "ApexClass", "fullName": "OldService", "created": "false", "changed": "false",
               "deleted": "true"}
    body = _succeeded([MANIFEST, {**MANIFEST, "fullName": manifest}, deleted])
    path = tmp_path / "destructive.json"
    path.write_text(json.dumps({"status": 0, "result": body}), encoding="utf-8")
    summary = json.loads(run("check", "result", str(path), "--counts-only")[1])
    assert summary["assessment"] == "reported_success"
    assert summary["counts"]["deleted"] == 1 and summary["counts"]["created"] == 0


def test_an_unnamed_entry_that_is_not_a_manifest_still_needs_review(tmp_path):
    field = {"componentType": "CustomField", "fullName": "Shift__c.Hours__c", "created": "true"}
    body = _succeeded([MANIFEST, field, {**MANIFEST, "fullName": "Shift__c.Notes__c"}])
    path = tmp_path / "unnamed.json"
    path.write_text(json.dumps(body), encoding="utf-8")
    assert deploy_result.read(str(path)).assessment() == "incomplete"


def test_a_settings_component_named_two_ways_counts_once(tmp_path):
    # Seen in a real saved result: the local file list says Settings, the server says SecuritySettings.
    files = [{"fullName": "Security", "type": "Settings", "state": "Changed", "filePath": "x"}]
    server = {"componentType": "SecuritySettings", "fullName": "Security", "created": "false", "changed": "true",
              "deleted": "false"}
    path = tmp_path / "settings.json"
    path.write_text(json.dumps(_succeeded([MANIFEST, server], files)), encoding="utf-8")
    summary = json.loads(run("check", "result", str(path), "--counts-only")[1])
    assert summary["assessment"] == "reported_success"
    assert summary["counts"]["changed"] == 1


def test_the_server_count_is_compared_with_the_server_list(tmp_path):
    # A field deploy whose local file list also names the parent object it did not change.
    files = [{"fullName": "Shift__c.Hours__c", "type": "CustomField", "state": "Created", "filePath": "x"},
             {"fullName": "Shift__c", "type": "CustomObject", "state": "Unchanged", "filePath": "y"}]
    field = {"componentType": "CustomField", "fullName": "Shift__c.Hours__c", "created": "true", "changed": "false",
             "deleted": "false"}
    path = tmp_path / "field.json"
    path.write_text(json.dumps(_succeeded([MANIFEST, field], files)), encoding="utf-8")
    assert deploy_result.read(str(path)).assessment() == "reported_success"
    path.write_text(json.dumps(_succeeded([MANIFEST, field], files, total=2)), encoding="utf-8")
    assert deploy_result.read(str(path)).assessment() == "conflicting_counts"


COVERAGE = {"numTestsRun": "3", "numFailures": "0", "codeCoverageWarnings": {
    "name": "ShiftService", "message": "Test coverage of selected Apex Class is 62%, at least 75% test coverage is "
                                       "required"}}


def _stopped(tmp_path, status, tests=None):
    result = {**VALIDATE_OK["result"], "status": status, "success": False,
              "details": {"componentSuccesses": [], "runTestResult": tests or {"numTestsRun": "0"}}}
    path = tmp_path / "result.json"
    path.write_text(json.dumps({"status": 1, "result": result, "warnings": []}), encoding="utf-8")
    return str(path)


def test_a_deploy_that_failed_only_on_coverage_says_to_raise_it(tmp_path):
    """The warning is the reason: saving the same report again would only repeat it."""
    out = run("check", "result", _stopped(tmp_path, "Failed", COVERAGE))[1]
    assert "ShiftService: Test coverage of selected Apex Class is 62%" in out
    assert "test coverage" in out.splitlines()[-1] and "deploy report" not in out.splitlines()[-1]


def test_a_canceled_deploy_says_to_start_again(tmp_path):
    out = run("check", "result", _stopped(tmp_path, "Canceled"))[1]
    assert "canceled" in out.splitlines()[-1] and "deploy report" not in out.splitlines()[-1]


def test_a_failed_deploy_with_nothing_listed_still_asks_for_the_report(tmp_path):
    out = run("check", "result", _stopped(tmp_path, "Failed"))[1]
    assert "does not list what failed" in out.splitlines()[-1] and "deploy report" in out.splitlines()[-1]


@pytest.mark.parametrize("code", [1, False, "failed", None])
def test_a_saved_cli_failure_cannot_recommend_deployment(tmp_path, code):
    path = tmp_path / "deploy-report.json"
    path.write_text(json.dumps({"command": ["sf", "project", "deploy", "report"], "exit_code": code,
                                "stdout": json.dumps(VALIDATE_OK)}), encoding="utf-8")
    data = json.loads(run("check", "result", str(path), "--json")[1])
    assert data["assessment"] != "reported_success"
    assert "then deploy" not in data["next_step"]


@pytest.mark.parametrize("where", ["command", "result", "outer"])
def test_conflicting_jobs_do_not_supply_a_result_or_scope(tmp_path, where):
    other = "0Af000000000009AAA"
    if where == "command":
        value = {"command": ["sf", "project", "deploy", "report", "--job-id", other], "exit_code": 0,
                 "stdout": json.dumps(VALIDATE_OK)}
    elif where == "result":
        value = {**VALIDATE_OK["result"], "jobId": other}
    else:
        value = {**DEPLOY_FAILED["result"], "result": VALIDATE_OK["result"]}
    path = tmp_path / "acme.json"
    path.write_text(json.dumps(value), encoding="utf-8")
    summary = json.loads(run("check", "result", str(path), "--counts-only")[1])
    assert summary["assessment"] == "ambiguous_json" and "counts" not in summary
    assert run("check", "metadata", str(tmp_path), "--changed-from", str(path), "--analyzer", "off")[0] == 2


def test_a_saved_deploy_report_accepts_the_short_form_of_the_same_job(tmp_path):
    path = tmp_path / "deploy-report.json"
    path.write_text(json.dumps({"command": ["sf", "project", "deploy", "report", "--job-id",
                                            VALIDATE_OK["result"]["id"][:15]],
                                "exit_code": 0, "stdout": json.dumps(VALIDATE_OK)}), encoding="utf-8")
    assert deploy_result.read(str(path)).assessment() == "reported_success"


def test_a_record_id_is_not_a_deploy_job_id(tmp_path):
    path = tmp_path / "acme.json"
    path.write_text(json.dumps({**VALIDATE_OK["result"], "id": "001000000000003AAA"}), encoding="utf-8")
    data = json.loads(run("check", "result", str(path), "--json")[1])
    assert data["assessment"] == "incomplete" and "--job-id ID" in data["next_step"]


def test_a_damaged_component_name_cannot_be_successfully_decoded(tmp_path):
    path = tmp_path / "acme.json"
    path.write_bytes(json.dumps(VALIDATE_OK).encode("utf-8").replace(b"Hours", b"H\xffurs"))
    code, out, err = run("check", "result", str(path), "--counts-only")
    assert code == 2 and not err and json.loads(out)["assessment"] == "unreadable"


def test_a_deeply_nested_answer_in_a_saved_report_is_unreadable(tmp_path):
    path = tmp_path / "acme.json"
    path.write_text(json.dumps({"command": ["acme"], "exit_code": 0,
                                "stdout": '{"result":' + "[" * 15000 + "]" * 15000 + "}"}), encoding="utf-8")
    code, out, err = run("check", "result", str(path), "--counts-only")
    assert code == 2 and not err and json.loads(out)["assessment"] == "unreadable"


@pytest.mark.parametrize("missing", ["id", "checkOnly"])
def test_missing_job_details_do_not_hide_inconsistent_counts(tmp_path, missing):
    path = tmp_path / "acme.json"
    body = {k: v for k, v in VALIDATE_OK["result"].items() if k != missing}
    path.write_text(json.dumps({**body, "numberTestsTotal": 2}), encoding="utf-8")
    assert deploy_result.read(str(path)).assessment() == "conflicting_counts"
    assert run("check", "metadata", str(tmp_path), "--changed-from", str(path), "--analyzer", "off")[0] == 2


@pytest.mark.parametrize("bad", [None, {}, {"type": "Flow", "fullName": "Acme", "state": "unknown"},
                                 {"state": "Changed"}, {"state": "Created", "type": "Flow", "fullName": " "},
                                 {"state": "Changed", "type": "Flow", "fullName": "Beta", "success": False}])
def test_an_unusable_component_cannot_silently_shrink_the_scope(tmp_path, bad):
    path = tmp_path / "acme.json"
    body = {**VALIDATE_OK["result"], "files": [*VALIDATE_OK["result"]["files"], bad]}
    body.pop("numberComponentsTotal")
    path.write_text(json.dumps(body), encoding="utf-8")
    assert run("check", "metadata", str(tmp_path), "--changed-from", str(path), "--analyzer", "off")[0] == 2
    assert deploy_result.read(str(path)).counts()["created"] is None


@pytest.mark.parametrize("damage", [{"numberComponentErrors": "?"}, {"numberComponentsDeployed": False},
                                     {"files": [{"state": "Created"}]}])
def test_a_zero_total_does_not_make_damaged_rows_or_counts_a_known_empty_job(tmp_path, damage):
    path = tmp_path / "acme.json"
    body = {**VALIDATE_OK["result"], "numberComponentsTotal": 0, "files": [], **damage}
    path.write_text(json.dumps(body), encoding="utf-8")
    assert not deploy_result.read(str(path)).explicit_empty()
    assert run("check", "metadata", str(tmp_path), "--changed-from", str(path), "--analyzer", "off")[0] == 2


@pytest.mark.parametrize("shape", ["list", "unfinished list", "null status", "joined option", "no option value"])
def test_a_malformed_wrapper_cannot_establish_reported_success(tmp_path, shape):
    body = json.dumps(VALIDATE_OK)
    path = tmp_path / "acme.json"
    if shape.startswith("list") or shape == "unfinished list":
        body = "[" + body + ("]" if shape == "list" else "")
    elif shape == "null status":
        body = json.dumps({**VALIDATE_OK, "status": None})
    else:
        flag = "--job-id=0Af000000000004AAA" if shape == "joined option" else "--job-id"
        body = json.dumps({"command": ["sf", "project", "deploy", "report", flag], "stdout": body})
    path.write_text(body, encoding="utf-8")
    code, out, err = run("check", "result", str(path), "--counts-only")
    assert code == 0 and not err and json.loads(out)["assessment"] == "ambiguous_json"


def test_a_typed_component_that_shares_a_manifest_name_is_not_lost(tmp_path):
    path = tmp_path / "acme.json"
    item = {"componentType": "CustomMetadata", "fullName": "Package.Xml", "changed": True}
    path.write_text(json.dumps(_succeeded([MANIFEST, item])), encoding="utf-8")
    result = deploy_result.read(str(path))
    assert result.counts()["changed"] == 1 and result.assessment() == "reported_success"


def test_a_failed_row_in_successes_does_not_turn_into_a_change(tmp_path):
    path = tmp_path / "acme.json"
    item = {"componentType": "Flow", "fullName": "Acme", "state": "Failed", "changed": True, "success": False}
    path.write_text(json.dumps(_succeeded([item])), encoding="utf-8")
    assert deploy_result.read(str(path)).assessment() == "incomplete"
    assert run("check", "metadata", str(tmp_path), "--changed-from", str(path), "--analyzer", "off")[0] == 2


def test_a_malformed_component_list_is_not_reported_as_absent(tmp_path):
    path = tmp_path / "acme.json"
    body = {**VALIDATE_OK["result"], "files": [*VALIDATE_OK["result"]["files"], {}]}
    path.write_text(json.dumps(body), encoding="utf-8")
    code, out, err = run("check", "result", str(path))
    assert code == 0 and not err and "no per-component list" not in out
    assert "inconsistent or missing" in out
