"""Missing advisory evidence must stay visible without guessing from text."""
import json

import pytest

from jsc_advisory import cli
from jsc_advisory.evidence import build_evidence
from jsc_advisory.impact import ImpactRequest, build_impact


class Answers:
    def __init__(self, description=None, **answers):
        self.description = description if description is not None else {"fields": [], "childRelationships": []}
        self.answers = answers

    def describe(self, target, name):
        return self.description

    def query(self, target, query, **kwargs):
        if query.startswith("SELECT COUNT()"):
            return {"totalSize": 1, "records": []}
        for phrase, result in self.answers.items():
            if phrase in query:
                return result
        return {"records": [], "totalSize": 0}


def test_missing_relationship_data_is_not_zero_related_records():
    report = build_impact(Answers(description={"fields": []}), ImpactRequest("acme", "Account", "delete"))
    assert not report["complete_within_covered_surfaces"]
    assert report["delete_relationships"] is None


@pytest.mark.parametrize("page", [
    {"totalSize": 2, "done": False, "records": [{"Name": "First", "Status": "Active", "UsageBeforeUpdate": True}]},
    {"totalSize": 1, "records": []},
    {"totalSize": 1, "records": [None]},
])
def test_incomplete_trigger_page_is_unknown(page):
    report = build_impact(Answers(ApexTrigger=page), ImpactRequest("acme", "Account"))
    assert not report["complete_within_covered_surfaces"]
    assert report["triggers"] is None


def evidence(user_id=None, text="Verified"):
    client = Answers(FieldDefinition={"records": [{"QualifiedApiName": "Region__c"}]},
                     FieldPermissions={"records": [{"PermissionsRead": True}]},
                     PermissionSetAssignment={"records": [{"c": 1}]})
    return build_evidence(client, target_org="acme", field_name="Account.Region__c",
                          permset="SalesAccess", user_id=user_id, browser_evidence=text,
                          automation_evidence=text, uat_evidence=text)


def test_blank_user_is_not_an_org_wide_assignment_check():
    assert evidence()["complete"]
    with pytest.raises(ValueError, match="user-id"):
        evidence(user_id="")


@pytest.mark.parametrize("metadata", [[], [{"Metadata": {}}], [{"Metadata": None}]])
def test_workflow_rule_missing_active_state_stays_visible(metadata):
    client = Answers(**{"SELECT Metadata FROM WorkflowRule": {"records": metadata},
                        "FROM WorkflowRule": {"records": [{"Id": "1", "Name": "Example"}]}})
    report = build_impact(client, ImpactRequest("acme", "Account"))
    assert not report["complete_within_covered_surfaces"]
    assert "Example" in report["workflow_rules"][0]


def test_blank_assertions_leave_layers_unsettled():
    result = evidence(text=" \t ")
    assert not result["complete"]
    assert result["coverage"]["asserted"] == 0


def test_a_flow_is_named_in_any_letter_case():
    from jsc_advisory.flow import verify_flow

    client = Answers(FlowDefinitionView={"records": [{"ApiName": "Case_Reminder", "IsActive": True}]},
                     FlowDefinition={"records": [{"DeveloperName": "Case_Reminder", "ActiveVersionId": "3011",
                                                  "LatestVersionId": "3011"}]})
    report = verify_flow(client, "acme", "case_reminder")
    assert report["status"] == "ACTIVE" and report["undetermined"] == []


def test_flow_label_does_not_decide_coverage():
    client = Answers(FlowDefinitionView={"records": [
        {"Label": "Handle UNDETERMINED Cases", "RecordTriggerType": "Update", "TriggerType": "RecordAfterSave",
         "IsActive": True},
    ]})
    report = build_impact(client, ImpactRequest("acme", "Account"))
    assert report["complete_within_covered_surfaces"]


def receipt_args(monkeypatch, readable=True):
    client = Answers(FieldDefinition={"records": [{"QualifiedApiName": "Region__c"}]},
                     FieldPermissions={"records": [{"PermissionsRead": readable}]},
                     PermissionSetAssignment={"records": [{"c": 1}]})
    monkeypatch.setattr(cli, "SfClient", lambda: client)
    return ["receipt", "--strict", "--target-org", "acme", "--sobject", "Account",
            "--field", "Account.Region__c", "--permset", "Acme",
            "--browser-evidence", "Rendered", "--automation-evidence", "Ran"]


@pytest.mark.parametrize("complete, state", [(True, "ASSERTED_BY_OPERATOR"), (False, "PARTIAL")])
def test_a_receipt_settles_on_statements_and_names_them(monkeypatch, capsys, complete, state):
    args = [*receipt_args(monkeypatch, readable=complete), "--uat-evidence", "Verified"]
    assert cli.main([*args, "--json"]) == (0 if complete else 3)
    report = json.loads(capsys.readouterr().out)
    post = next(item for item in report["receipt"] if item["element"] == "postconditions")
    assert post["state"] == state and "3 by the operator's statement" in post["detail"]
    assert report["complete"] is complete
    assert cli.main(args) == (0 if complete else 3)
    text = capsys.readouterr().out
    for layer in ("profile_render", "automation", "human_uat"):
        assert layer in text
    assert "or inapplicable" not in text


def test_na_is_a_note_and_cannot_replace_a_statement(monkeypatch, capsys):
    args = receipt_args(monkeypatch)
    assert cli.main(args) == 3
    text = capsys.readouterr().out
    assert "human_uat" not in text
    assert cli.main([*args, "--na", "human_uat:beta"]) == 3
    text = capsys.readouterr().out
    assert "2 by the operator's statement" in text
    assert "--na" in text and "note" in text and "settles nothing" in text
