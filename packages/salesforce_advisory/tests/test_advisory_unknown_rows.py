"""An incomplete row must not settle an otherwise complete advisory receipt."""
import json
from types import SimpleNamespace

import pytest

from jsc_advisory import cli, sf
from jsc_advisory.impact import ImpactRequest, build_impact, render_impact


class Org:
    def __init__(self, **overrides):
        self.rows = {
            "FieldDefinition": [{"QualifiedApiName": "Region__c"}],
            "FieldPermissions": [{"PermissionsRead": True}],
            "PermissionSetAssignment": [{"c": 1}],
            **overrides,
        }
        self.count = {"totalSize": 1, "done": True}
        self.descriptions = {"Account": {"fields": [], "childRelationships": []}}

    def query(self, target, query, **kwargs):
        if query.startswith("SELECT COUNT()"):
            return self.count if query.startswith("SELECT COUNT() FROM Account") else {"totalSize": 1}
        table = query.split(" FROM ")[1].split()[0]
        rows = self.rows.get(table, [])
        if table == "PermissionSetAssignment" and " IN (" in query:
            rows = self.rows.get("GroupAssignment", rows)
        return {"records": rows, "done": True, "totalSize": len(rows)}

    def describe(self, target, name):
        return self.descriptions[name]


def check_receipt(monkeypatch, capsys, org, operation="update"):
    monkeypatch.setattr(cli, "SfClient", lambda: org)
    args = ["receipt", "--target-org", "acme", "--sobject", "Account",
            "--operation", operation, "--field", "Account.Region__c", "--permset", "Acme",
            "--browser-evidence", "Rendered", "--automation-evidence", "Ran",
            "--uat-evidence", "Verified"]
    assert cli.main([*args, "--strict", "--json"]) == 3
    report = json.loads(capsys.readouterr().out)
    assert not report["complete"]
    assert cli.main(args) == 0
    return {item["element"]: item["data"] for item in report["receipt"]}, capsys.readouterr().out


@pytest.mark.parametrize("source,rows,layer", [
    ("FieldPermissions", [{"PermissionsRead": "false"}], "fls"),
    ("FieldPermissions", [{"PermissionsRead": 1}], "fls"),
    ("FieldPermissions", [{}], "fls"),
    ("FieldPermissions", [{"PermissionsRead": True}, {"PermissionsRead": None}], "fls"),
    ("FieldDefinition", [{}], "field_exists"),
    ("FieldDefinition", [{"QualifiedApiName": "Other__c"}], "field_exists"),
    ("FieldDefinition", [{"QualifiedApiName": []}], "field_exists"),
    ("PermissionSetAssignment", [{}], "assignment"),
    ("PermissionSetAssignment", [{"c": -1}], "assignment"),
    ("PermissionSetAssignment", [{"c": 1}, {"c": 0}], "assignment"),
    ("GroupAssignment", [], "assignment"),
    ("GroupAssignment", [{"c": True}], "assignment"),
    ("GroupAssignment", [{"expr0": "0"}], "assignment"),
])
def test_uncertain_layer_in_strict_receipt(monkeypatch, capsys, source, rows, layer):
    result, text = check_receipt(monkeypatch, capsys, Org(**{source: rows}))
    entry = next(row for row in result["postconditions"]["ledger"] if row["layer"] == layer)
    assert entry["outcome"] == "UNKNOWN"
    assert layer in text and "UNKNOWN" in text


@pytest.mark.parametrize("source, row, surface", [
    ("ApexTrigger", {"Name": "Acme"}, "triggers"),
    ("ApexTrigger", {"Status": "Active", "UsageBeforeUpdate": True}, "triggers"),
    ("ApexTrigger", {"Name": "Acme", "Status": "Active", "UsageAfterUpdate": "false"}, "triggers"),
    ("ApexTrigger", {"Name": "Acme", "Status": "Active", "UsageBeforeUpdate": False}, "triggers"),
    ("ApexTrigger", {"Name": "Acme", "Status": "Active", "UsageBeforeUpdate": True}, "triggers"),
    ("FlowDefinitionView", {"Label": "Acme"}, "flows"),
    ("FlowDefinitionView", {"ApiName": "Acme", "IsActive": True, "RecordTriggerType": "Update"}, "flows"),
    ("FlowDefinitionView", {"Label": "Acme", "IsActive": "false", "RecordTriggerType": "Update",
                            "TriggerType": "RecordAfterSave"}, "flows"),
    ("FlowDefinitionView", {"Label": "Acme", "IsActive": True, "TriggerType": []}, "flows"),
    ("ValidationRule", {"ValidationName": "Acme"}, "validation_rules"),
    ("ValidationRule", {"ValidationName": "Acme", "Active": 1}, "validation_rules"),
    ("ValidationRule", {"Active": True}, "validation_rules"),
    ("WorkflowRule", {"Name": "Acme"}, "workflow_rules"),
    ("WorkflowRule", {"Id": "1"}, "workflow_rules"),
])
def test_incomplete_impact_row(monkeypatch, capsys, source, row, surface):
    result, text = check_receipt(monkeypatch, capsys, Org(**{source: [row]}))
    impact = result["predicted_impact"]
    assert any(item.startswith(surface) for item in impact["undetermined"])
    assert surface in text and "unknown" in text.lower()
    assert "Acme" not in (impact[surface] or [])


@pytest.mark.parametrize("description", [
    {}, {"fields": [None]}, {"fields": [1]}, {"fields": "fields"}, {"fields": [{}]},
    {"fields": [{"type": "reference", "relationshipName": "Acme", "referenceTo": "Contact"}]},
    {"fields": [{"type": "reference", "relationshipName": "Acme", "referenceTo": [None]}]},
    {"fields": [{"type": "reference", "relationshipName": "Acme", "referenceTo": ["Contact"]}]},
])
def test_missing_or_unreadable_fields(monkeypatch, capsys, description):
    org = Org()
    org.descriptions = {"Account": description, "Contact": {}}
    result, _ = check_receipt(monkeypatch, capsys, org)
    assert any("rollups" in item for item in result["unknowns"]["undetermined"])


def test_unnamed_parent_summary_leaves_impact_open():
    org = Org()
    org.descriptions["Account"]["fields"] = [
        {"type": "reference", "relationshipName": "Region__r", "referenceTo": ["Region__c"]}
    ]
    org.descriptions["Region__c"] = {"fields": [{"type": "summary"}]}
    impact = build_impact(org, ImpactRequest("acme", "Account"))
    assert not impact["complete_within_covered_surfaces"]
    assert "rollups: unnamed summary on Region__c" in impact["undetermined"]


@pytest.mark.parametrize("count", [
    {"totalSize": 0, "done": False}, {"totalSize": 0, "done": "true"},
    {"totalSize": 0, "nextRecordsUrl": "more"}, {"totalSize": -1},
])
def test_unfinished_delete_still_checks_relationships(monkeypatch, capsys, count):
    org = Org()
    org.count = count
    org.descriptions["Account"]["childRelationships"] = [
        {"childSObject": "Contact", "field": "AccountId", "cascadeDelete": True, "restrictedDelete": False}
    ]
    result, _ = check_receipt(monkeypatch, capsys, org, "delete")
    impact = result["predicted_impact"]
    assert impact["scope"] is None
    assert impact["delete_relationships"]["cascades"][0]["count"] == 1


@pytest.mark.parametrize("bad", [{"Active": True}, None])
def test_incomplete_rows_do_not_hide_other_results(bad):
    org = Org(ValidationRule=[bad, {"Active": True, "ValidationName": "Acme"}])
    impact = build_impact(org, ImpactRequest("acme", "Account"))
    assert impact["validation_rules"] == ["Acme"]
    assert "validation_rules" in impact["undetermined"][0]
    assert "Acme" in render_impact(impact)


def test_only_a_complete_trigger_row_settles_usage():
    org = Org(ApexTrigger=[
        {"Name": "Acme", "Status": "Active", "UsageBeforeUpdate": True},
        {"Name": "Beta", "Status": "Active", "UsageBeforeUpdate": True, "UsageAfterUpdate": False},
    ])
    impact = build_impact(org, ImpactRequest("acme", "Account"))
    assert impact["triggers"] == ["Beta"]
    assert "Acme" in impact["undetermined"][0]


@pytest.mark.parametrize("status", [False, 0.0, None])
def test_non_integer_cli_status_does_not_prove_a_query_succeeded(monkeypatch, status):
    reply = {"status": status, "result": {"totalSize": 0, "done": True}}
    answer = SimpleNamespace(returncode=0, stdout=json.dumps(reply), stderr="")
    monkeypatch.setattr(sf, "run_tool", lambda *args, **kwargs: answer)
    with pytest.raises(sf.Unknown):
        sf.SfClient().query("acme", "SELECT COUNT() FROM Account")


@pytest.mark.parametrize("flag", ["false", 0, None])
def test_unknown_relationship_flags_do_not_classify_a_child(flag):
    org = Org()
    org.descriptions["Account"]["childRelationships"] = [
        {"childSObject": "Contact", "field": "AccountId", "cascadeDelete": flag, "restrictedDelete": False},
        {"childSObject": "Acme__c", "field": "Account__c", "cascadeDelete": False, "restrictedDelete": True},
    ]
    impact = build_impact(org, ImpactRequest("acme", "Account", "delete"))
    assert not impact["complete_within_covered_surfaces"]
    assert "Contact" in str(impact["undetermined"])
    rel = impact["delete_relationships"]
    assert not rel["cascades"] and not rel["lookup_orphans"]
    assert rel["delete_blockers"][0]["sobject"] == "Acme__c"


def test_flow_status_and_trigger_must_come_from_the_row():
    org = Org(FlowDefinitionView=[
        {"Label": "Acme", "TriggerType": "RecordAfterSave", "RecordTriggerType": "Update"},
        {"Label": "Beta", "TriggerType": "other", "RecordTriggerType": "Update", "IsActive": True},
        {"Label": "Acme Flow", "TriggerType": "RecordBeforeSave", "RecordTriggerType": "Update", "IsActive": True},
    ])
    impact = build_impact(org, ImpactRequest("acme", "Account"))
    assert impact["flows"] == ["Acme Flow [RecordBeforeSave]"]
    assert len(impact["undetermined"]) == 2


def test_a_scheduled_flow_and_a_reference_without_a_name_leave_nothing_open():
    org = Org(FlowDefinitionView=[
        {"Label": "Nightly", "TriggerType": "Scheduled", "RecordTriggerType": None, "IsActive": True}])
    org.descriptions["Account"]["fields"] = [
        {"type": "reference", "relationshipName": None, "referenceTo": ["Contact"]},
        {"type": "reference", "relationshipName": "Acme", "referenceTo": []}]
    impact = build_impact(org, ImpactRequest("acme", "Account"))
    assert impact["flows"] == [] and impact["complete_within_covered_surfaces"], impact["undetermined"]


def test_real_false_and_zero_are_observations(monkeypatch, capsys):
    org = Org(FieldPermissions=[{"PermissionsRead": False}],
              PermissionSetAssignment=[{"expr0": 0}],
              ApexTrigger=[{"Name": "Acme", "Status": "Active",
                            "UsageBeforeUpdate": False, "UsageAfterUpdate": False}],
              ValidationRule=[{"ValidationName": "Acme", "Active": False}])
    result, _ = check_receipt(monkeypatch, capsys, org)
    assert result["predicted_impact"]["complete_within_covered_surfaces"]
    assert [row["outcome"] for row in result["postconditions"]["ledger"][:3]] == [
        "OBSERVED", "NOT_OBSERVED", "NOT_OBSERVED",
    ]

@pytest.mark.parametrize("case", ["id", "trigger", "pattern", "empty", "missing"])
def test_damaged_catalogue_cannot_report_a_clean_miss(monkeypatch, capsys, tmp_path, case):
    from jsc_advisory import catalogue

    note = dict(catalogue.entries()[0])
    if case == "id":
        note["id"] = []
    elif case in ("trigger", "pattern"):
        note["triggers"] = [1] if case == "trigger" else ["("]
    if case != "missing":
        (tmp_path / "data").mkdir()
        (tmp_path / "data" / "salesforce-platform.json").write_text(
            json.dumps({"entries": [] if case == "empty" else [note]}), encoding="utf-8")
    monkeypatch.setattr(catalogue, "files", lambda name: tmp_path)
    catalogue.entries.cache_clear()
    try:
        assert cli.main(["needs", "--command", "acme"]) == 2
        output = capsys.readouterr()
        assert "catalogue" in output.err.lower() and not output.out
    finally:
        catalogue.entries.cache_clear()


def test_advisory_skips_hidden_lessons(monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(cli, "_scoped_lessons", lambda *args: calls.append(args))
    assert cli.main(["notes", "--command", "acme", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == [] and not calls
    assert cli.main(["notes", "--command", "acme", "--with-lessons", "--json"]) == 0
    assert len(calls) == 1


def test_receipt_for_another_object_preserves_evidence_but_cannot_pass(monkeypatch, capsys):
    monkeypatch.setattr(cli, "SfClient", Org)
    args = ["receipt", "--strict", "--target-org", "acme", "--sobject", "Account",
            "--permset", "Acme", "--browser-evidence", "Rendered", "--automation-evidence", "Ran",
            "--uat-evidence", "Verified", "--field"]
    assert cli.main([*args, "Contact.Region__c", "--json"]) == 3
    result = json.loads(capsys.readouterr().out)
    post = next(item for item in result["receipt"] if item["element"] == "postconditions")
    assert post["data"]["field"] == "Contact.Region__c"
    assert post["state"] == "PARTIAL" and "different object" in post["detail"]
    assert cli.main([*args, "account.Region__c"]) == 0


@pytest.mark.parametrize("failure", ["timeout", "json", "text", "encoding", "refused"])
def test_advisory_failures_keep_query_and_output_private(monkeypatch, failure):
    def fake(argv, **kwargs):
        if failure == "timeout":
            raise sf.subprocess.TimeoutExpired(argv, 5)
        if failure == "encoding":
            raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid byte")
        body = json.dumps({"status": 1, "name": "private", "message": "private"})
        return SimpleNamespace(returncode=1, stdout=body if failure == "json" else "private", stderr="")

    monkeypatch.setattr(sf, "run_tool", fake)
    with pytest.raises((sf.Unknown, sf.AdvisorySafetyError)) as err:
        sf.SfClient().query("" if failure == "refused" else "acme",
                            "SELECT Id FROM Account WHERE Name='acme private'")
    assert "private" not in str(err.value)


def test_external_child_count_failure_is_not_a_view():
    class External(Org):
        def query(self, target, query, **kwargs):
            if query.startswith("SELECT COUNT() FROM Acme__x"):
                raise sf.Unknown("EXTERNAL_OBJECT_UNSUPPORTED_EXCEPTION: does not support query")
            if query.startswith("SELECT COUNT() FROM AccountChangeEvent"):
                raise sf.Unknown("INVALID_TYPE_FOR_OPERATION: does not support query")
            return super().query(target, query, **kwargs)
    org = External()
    org.descriptions["Account"]["childRelationships"] = [
        {"childSObject": name, "field": "AccountId", "cascadeDelete": False, "restrictedDelete": False}
        for name in ("Acme__x", "AccountChangeEvent")
    ]
    report = build_impact(org, ImpactRequest("acme", "Account", "delete"))
    assert not report["complete_within_covered_surfaces"]
    rel = report["delete_relationships"]
    assert rel["non_queryable_views"] == ["AccountChangeEvent"]
    assert rel["lookup_orphans"] == [{"sobject": "Acme__x", "field": "AccountId", "count": None}]


@pytest.mark.parametrize("name", ["Contact", None, 1])
def test_mismatched_description_cannot_establish_impact(monkeypatch, name):
    result = {"name": name, "fields": [], "childRelationships": []}
    monkeypatch.setattr(sf.SfClient, "run", lambda *args, **kw: result)
    with pytest.raises(sf.Unknown):
        sf.SfClient().describe("acme", "Account")
    result["name"] = "account"
    assert sf.SfClient().describe("acme", "Account") == result


@pytest.mark.parametrize("body", [None, "null", "{}", '{"source_sha256":"acme"}'])
def test_damaged_catalogue_source_is_not_a_provenance_record(monkeypatch, tmp_path, capsys, body):
    from jsc_advisory import catalogue

    catalogue.entries()
    if body is not None:
        (tmp_path / "data").mkdir()
        (tmp_path / "data" / "provenance.json").write_text(body, encoding="utf-8")
    monkeypatch.setattr(catalogue, "files", lambda name: tmp_path)
    assert cli.main(["catalogue", "--json"]) == 2
    output = capsys.readouterr()
    assert "provenance" in output.err and not output.out


def test_failed_count_keeps_the_fixed_reason_and_nothing_else(monkeypatch):
    """A change event is told apart by this phrase; the rest of the message stays out."""
    body = json.dumps({"status": 1, "name": "INVALID_TYPE",
                       "message": "entity type AccountChangeEvent does not support query near 'acme private'"})
    monkeypatch.setattr(sf, "run_tool", lambda argv, **kw: SimpleNamespace(returncode=1, stdout=body, stderr=""))
    with pytest.raises(sf.Unknown, match="does not support query") as err:
        sf.SfClient().query("acme", "SELECT COUNT() FROM AccountChangeEvent WHERE Name='acme private'")
    assert "private" not in str(err.value) and "AccountChangeEvent" not in str(err.value)


@pytest.mark.parametrize("name,message,view", [
    ("INVALID_TYPE", "entity type AccountChangeEvent does not support query", True),
    ("INVALID_TYPE", "entity type 'AccountChangeEvent' does not support query.", True),
    ("INVALID_TYPE_FOR_OPERATION", "entity type AccountChangeEvent does not support query", True),
    ("INVALID_TYPE_FOR_OPERATION", "Operation not supported.", True),
    ("INVALID_TYPE_FOR_OPERATION", "entity type ContactChangeEvent does not support query", False),
    ("INVALID_TYPE", "entity type ContactChangeEvent does not support query", False),
    ("INVALID_TYPE", "Unexpected value 'entity type AccountChangeEvent does not support query'", False),
    ("MALFORMED_QUERY", "Bad filter: Name = 'does not support query'", False),
    ("REQUEST_LIMIT_EXCEEDED", "entity type AccountChangeEvent does not support query", False),
    ("INVALID_TYPE", {"detail": "entity type AccountChangeEvent does not support query"}, False),
])
def test_only_the_orgs_answer_about_this_event_can_skip_a_count(monkeypatch, name, message, view):
    from jsc_advisory.impact import _delete_relationships

    def run(argv, **kwargs):
        if argv[1:3] == ("sobject", "describe"):
            assert argv == ("sf", "sobject", "describe", "--target-org", "acme", "--sobject", "Account", "--json")
            child = {"childSObject": "AccountChangeEvent", "field": "AccountId",
                     "cascadeDelete": False, "restrictedDelete": False}
            body = {"status": 0, "result": {"name": "Account", "childRelationships": [child]}}
        else:
            assert argv == ("sf", "data", "query", "--target-org", "acme", "--json", "--query",
                            "SELECT COUNT() FROM AccountChangeEvent WHERE AccountId IN (SELECT Id FROM Account)")
            body = {"status": 1, "name": name, "message": message}
        return SimpleNamespace(returncode=body["status"], stdout=json.dumps(body), stderr="")

    monkeypatch.setattr(sf, "run_tool", run)
    rel = _delete_relationships(sf.SfClient(), ImpactRequest("acme", "Account", "delete"))
    assert rel["non_queryable_views"] == (["AccountChangeEvent"] if view else [])
    assert rel["lookup_orphans"] == ([] if view else [
        {"sobject": "AccountChangeEvent", "field": "AccountId", "count": None}])
    assert bool(rel["undetermined"]) is not view
    assert "Bad filter" not in str(rel) and "ContactChangeEvent" not in str(rel)


def test_a_count_error_quoting_an_unsupported_query_is_not_an_answer():
    from jsc_advisory.impact import _delete_relationships

    class FailedQuery(Org):
        def query(self, target, query, **kwargs):
            assert target == "acme"
            assert query == "SELECT COUNT() FROM AccountChangeEvent WHERE AccountId IN (SELECT Id FROM Account)"
            raise sf.Unknown("MALFORMED_QUERY: found 'INVALID_TYPE_FOR_OPERATION: does not support query'")

    org = FailedQuery()
    org.descriptions["Account"]["childRelationships"] = [
        {"childSObject": "AccountChangeEvent", "field": "AccountId", "cascadeDelete": False, "restrictedDelete": False}
    ]
    rel = _delete_relationships(org, ImpactRequest("acme", "Account", "delete"))
    assert not rel["non_queryable_views"] and rel["undetermined"]
    assert rel["lookup_orphans"] == [{"sobject": "AccountChangeEvent", "field": "AccountId", "count": None}]
