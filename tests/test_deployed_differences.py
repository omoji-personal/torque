"""Deployment details that should survive comparison and reporting."""
import json
from types import SimpleNamespace

import pytest

from check_fixtures import xml
from jsc_advisory import flow, sf
from test_check_deployed import comp
from torque.checks import compare, deploy_result, deployed


def _flow_read(rows, *, active_id="acme", latest_id="acme", view=True, omit_id=False, name="Reminder"):
    def query(org, soql, *, tooling):
        assert org == "acme" and f"= '{name}'" in soql
        if not tooling:
            return {"records": [{"ApiName": name, "IsActive": view}]}
        if "ActiveVersion.VersionNumber" in soql:
            return {"records": rows}
        row = {"DeveloperName": name, "LatestVersionId": latest_id}
        if not omit_id:
            row["ActiveVersionId"] = active_id
        return {"records": [row]}

    return deployed.flow_state(SimpleNamespace(query=query), "acme", SimpleNamespace(name=name, node=None))


def test_a_flow_is_found_in_any_letter_case():
    row = {**_versions(2, 2), "DeveloperName": "REMINDER"}
    assert _flow_read([row])["latest_is_active"] is True


@pytest.mark.parametrize("fields", [{}, {"DeveloperName": None}])
def test_a_missing_flow_name_is_not_a_flow_named_none(fields):
    versions = {"ActiveVersion": {"VersionNumber": 2}, "LatestVersion": {"VersionNumber": 2}}
    state = _flow_read([{**versions, **fields}], name="None")
    assert state["latest_is_active"] is None
    assert state["undetermined"] == ["version numbers: expected one matching Flow definition"]
    assert _flow_read([{**versions, "DeveloperName": "NONE"}], name="None")["latest_is_active"] is True


def _versions(active, latest):
    return {"DeveloperName": "Reminder", "ActiveVersion": {"VersionNumber": active},
            "LatestVersion": {"VersionNumber": latest}}


@pytest.mark.parametrize("rows, kwargs", [
    ([_versions(1, 2)], {}),
    ([_versions(2, 2)], {"latest_id": "beta"}),
    ([_versions(2, 2)], {"active_id": None, "view": False}),
    ([_versions(2, 2)], {"view": False}),
    ([_versions(2, 2)], {"view": "false"}),
    ([_versions(2, 2)], {"active_id": True, "latest_id": True}),
    ([_versions(2, 2)], {"omit_id": True}),
    ([_versions(2, 2)], {"latest_id": " "}),
    ([_versions(2, 2), _versions(1, 2)], {}),
    ([{**_versions(2, 2), "DeveloperName": "Beta"}], {}),
    ([_versions(3, 2)], {"latest_id": "beta"}),
    ([{"DeveloperName": "Reminder", "LatestVersion": {"VersionNumber": 2}}], {}),
    ([{**_versions(2, 2), "ActiveVersion": "unknown"}], {}),
    ([{**_versions(2, 2), "LatestVersion": [2]}], {}),
    ([], {}),
])
def test_flow_comparison_with_inconsistent_or_partial_readings(rows, kwargs):
    state = _flow_read(rows, **kwargs)
    label, reason = deployed.compared_version(state)
    assert state["latest_is_active"] is None
    assert state["undetermined"] and reason
    assert "the active one" not in label and "(active)" not in label
    assert "no version is active" not in state["message"]


@pytest.mark.parametrize("bad", [None, False, True, "2", 2.0, 0, -1, {}, []])
def test_flow_version_numbers_must_be_positive_integers(bad):
    state = _flow_read([_versions(bad, bad)])
    assert state["latest_is_active"] is None
    assert state["active_version"] is None and state["latest_version"] is None


def test_flow_explicitly_without_an_active_version():
    row = {**_versions(1, 2), "ActiveVersion": None}
    state = _flow_read([row], active_id=None, view=False)
    assert state["latest_is_active"] is False
    label, reason = deployed.compared_version(state)
    assert not reason and "no version is active" in label


@pytest.mark.parametrize("flag, active, latest", [
    ("false", 2, 2), (True, 1, 2), (True, None, 2), (True, True, 1), (False, 2, 2),
])
def test_comparison_label_cannot_override_the_version_numbers(flag, active, latest):
    label, reason = deployed.compared_version({"status": "ACTIVE", "active_version": active,
                                              "latest_version": latest, "latest_is_active": flag})
    assert reason and "(active)" not in label and "the active one" not in label


def test_distinct_flow_ids_are_decisive_without_numbers(monkeypatch):
    report = {"status": "ACTIVE", "undetermined": [], "sources": {"tooling_flow_definition": {
        "active_version_id": "301000000000001AAA", "latest_version_id": "301000000000002AAA"}}}
    monkeypatch.setattr(flow, "verify_flow", lambda *args: report)

    def unavailable(*args, **kw):
        raise sf.Unknown("version lookup interrupted")

    state = deployed.flow_state(SimpleNamespace(query=unavailable), "acme", SimpleNamespace(name="Reminder", node=None))
    label, reason = deployed.compared_version(state)
    assert reason and "active" in reason
    assert "None" not in label and "no version is active" not in label


def test_missing_profile_layout_is_not_a_revocation(tmp_path):
    assignment = "<layoutAssignments><layout>Account-Sales</layout></layoutAssignments>"
    source = comp(tmp_path, "src", xml("Profile", assignment), ".profile-meta.xml")
    org = comp(tmp_path, "org", xml("Profile", ""), ".profile-meta.xml")
    assert compare.compare(source, org, {("Layout", "account-sales")}).status == "different"
    assert compare.compare(source, org, set()).status == "partly-compared"


@pytest.mark.parametrize("a,b", [("1.0", "1.00"), ("false", "0")])
def test_flow_string_literals_are_text(tmp_path, a, b):
    def flow_with(path, literal):
        def condition(value):
            return ("<conditions><leftValueReference>Code</leftValueReference><operator>EqualTo</operator>"
                    f"<rightValue><stringValue>{value}</stringValue></rightValue></conditions>")

        decision = ("<decisions><name>Check</name><rules><name>Go</name>" + condition(literal)
                    + condition("Other") + "</rules></decisions>")
        return comp(tmp_path, path, xml("Flow", decision), ".flow-meta.xml")

    assert compare.compare(flow_with("src", a), flow_with("org", b), set()).status == "different"


def test_activity_access_keeps_both_grants_in_either_order():
    rows = [{"Field": f"{obj}.Call__c", "Parent": {"Name": "Caller"}, "PermissionsRead": True,
             "PermissionsEdit": obj == "Event"} for obj in ("Task", "Event")]

    def access(records):
        client = SimpleNamespace(query=lambda *args: {"records": records, "done": True})
        [field] = deployed.field_access(client, "acme", [SimpleNamespace(name="Activity.Call__c")], ["Caller"])
        return field["as_permission_sets"]["Caller"]

    answer = access(rows)
    assert answer == access(rows[::-1])
    assert "Task" in answer and "Event" in answer and "edit" in answer


def test_extra_default_action_override_in_a_specified_collection(tmp_path):
    def action(name):
        return f"<actionOverrides><actionName>{name}</actionName><type>Default</type></actionOverrides>"

    source = comp(tmp_path, "src", xml("CustomObject", action("View")), ".object-meta.xml")
    org = comp(tmp_path, "org", xml("CustomObject", action("View") + action("Edit")), ".object-meta.xml")
    assert compare.compare(source, org, set()).status == "different"


def test_partial_component_list_keeps_declared_errors(tmp_path):
    path = tmp_path / "deploy.json"
    path.write_text(json.dumps({"status": "Failed", "numberComponentErrors": 1, "details": {
        "componentSuccesses": [{"componentType": "ApexClass", "fullName": "Good", "changed": True}]}}), encoding="utf-8")
    result = deploy_result.read(str(path))
    assert result.assessment() == "failure_without_detail"
    assert result.counts()["failed"] == 1


def test_failure_list_includes_distinct_local_failures(tmp_path):
    path = tmp_path / "deploy.json"
    files = [{"type": "ApexClass", "fullName": name, "state": "Failed", "error": "invalid"} for name in ("A", "B")]
    path.write_text(json.dumps({"status": "Failed", "files": files, "details": {
        "componentFailures": [{"componentType": "ApexClass", "fullName": "A", "problem": "invalid"}]}}), encoding="utf-8")
    assert [e.name for e in deploy_result.read(str(path)).failures] == ["A", "B"]
