"""Deployment details that should survive comparison and reporting."""
import json
from types import SimpleNamespace

import pytest

from check_fixtures import xml
from jsc_advisory import flow, sf
from test_check_deployed import comp
from torque.checks import compare, deploy_result, deployed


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
