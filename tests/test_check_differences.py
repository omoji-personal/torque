"""New findings and explicit selections in metadata checks."""
import ntpath
from types import SimpleNamespace

from check_fixtures import DEFAULT, Tree, e10_project, element, start, xml
from test_check_analyzer import flow_report, lines_of
from test_check_rules import hits
from torque.checks import analyzer


def test_added_powerful_permission_is_new(tmp_path):
    before, now = Tree(tmp_path / "before"), Tree(tmp_path / "now")
    for tree, names in [(before, ["ViewAllData"]), (now, ["ViewAllData", "ModifyAllData"])]:
        grants = "".join(f"<userPermissions><name>{n}</name><enabled>true</enabled></userPermissions>" for n in names)
        tree.add(f"{DEFAULT}/profiles/Ops.profile-meta.xml", xml("Profile", grants))
    findings = hits(now.check(baseline=str(before.root)), "access.powerful-permission")
    assert any("Modify All Data" in f["message"] and not f["inherited"] for f in findings)


def test_formula_grant_uses_the_field_at_the_time(tmp_path):
    before, now = Tree(tmp_path / "before"), Tree(tmp_path / "now")
    for tree, formula in [(before, None), (now, "Hours__c * 2")]:
        tree.field("Shift__c", "Total__c", type="Number", formula=formula)
        tree.field("Shift__c", "Hours__c", type="Number")
        fields = ["Shift__c.Total__c"] + (["Shift__c.Hours__c"] if formula else [])
        tree.permset("Editors", fields=fields, editable=True)
    [grant] = hits(now.check(baseline=str(before.root)), "access.formula-field-editable")
    assert grant["inherited"] is False


def test_selected_lightning_javascript_reaches_analyzer(tmp_path):
    tree = Tree(tmp_path)
    js = tree.add(f"{DEFAULT}/lwc/hello/hello.js", "export default class Hello {}")
    targets = []

    def run(*a, **kw):
        targets.extend(kw["targets"])
        return {"violations": []}

    report = tree.check(js, analyzer_mode="required", runner=run)
    assert report["analyzer"]["status"] == "ran"
    assert targets == [str(js.parent)]


def fault_report(tree):
    report = flow_report(tree)
    report["violations"] = [v for v in report["violations"] if v["rule"] == "MissingFaultHandler"]
    report["violations"][0]["locations"][0]["startLine"] = lines_of(tree)[0]
    return report


def test_ignored_analyzer_does_not_raise_torque_severity(tmp_path):
    tree = e10_project(tmp_path)
    report = tree.check(analyzer_mode="auto", runner=lambda *a, **kw: fault_report(tree),
                        ignore=["code-analyzer:flow:MissingFaultHandler"])
    [fault] = hits(report, "flow.no-fault-path")
    assert fault["severity"] == "warning" and not fault["confirmed_by"]


def test_file_specific_ignore_also_covers_analyzer_twin(tmp_path):
    tree = e10_project(tmp_path)
    tree.add("torque-check.yml", 'ignore:\n  - rule: flow.no-fault-path\n    path: "*/Gift_Thank_You_Task.flow-meta.xml"\n'
             '    reason: handled separately\n')
    report = tree.check(analyzer_mode="auto", runner=lambda *a, **kw: fault_report(tree))
    assert not hits(report, "flow.no-fault-path")
    assert not hits(report, "code-analyzer:flow:MissingFaultHandler")


def test_analyzer_on_two_windows_drives_reports_failure(monkeypatch):
    comps = [SimpleNamespace(type="ApexClass", path=path, error=None) for path in (r"C:\work\A.cls", r"D:\work\B.cls")]
    monkeypatch.setattr(analyzer, "os", SimpleNamespace(path=ntpath))
    result, _ = analyzer.run("required", comps, None, [], set(), runner=lambda *a, **kw: {})
    assert result.status == "failed" and result.detail


def test_decision_after_task_is_not_a_change_guard(tmp_path):
    tree = Tree(tmp_path)
    task = element("recordCreates", "Do_It", "<object>Task</object>", connector="Check")
    decision = element("decisions", "Check",
                       "<rules><name>Changed</name><conditions><leftValueReference>$Record.Amount</leftValueReference>"
                       "<operator>NotEqualTo</operator><rightValue><elementReference>$Record__Prior.Amount</elementReference>"
                       "</rightValue></conditions><connector><targetReference>Log</targetReference></connector></rules>")
    tree.flow("Reminder", start(when="Update") + task + decision + element("assignments", "Log"))
    assert hits(tree.check(), "flow.reruns-on-every-update")


def test_only_id_equality_restricts_updates_to_trigger_record(tmp_path):
    tree = Tree(tmp_path)
    for name, operator, logic in [("Other", "NotEqualTo", "and"), ("Either", "EqualTo", "or"), ("Same", "EqualTo", "and")]:
        body = (f"<object>Account</object><filterLogic>{logic}</filterLogic><filters><field>Id</field>"
                f"<operator>{operator}</operator><value><elementReference>$Record.Id</elementReference></value></filters>"
                "<filters><field>Name</field><operator>EqualTo</operator><value><stringValue>Acme</stringValue></value></filters>")
        tree.flow(name, start(obj="Account", filters=False) + element("recordUpdates", "Do_It", body))
    assert [f["component"]["name"] for f in hits(tree.check(), "flow.after-save-same-record")] == ["Same"]


def test_baseline_does_not_use_the_active_note(tmp_path):
    before, now = Tree(tmp_path / "before"), Tree(tmp_path / "now")
    for name, old, new in [("A", "Active", "Draft"), ("B", "Draft", "Active")]:
        before.flow(name, start(), status=old)
        now.flow(name, start(), status=new)
    [note] = hits(now.check(baseline=str(before.root)), "flow.active-in-source")
    assert note["component"]["name"] == "B"


def test_only_the_guarded_branch_is_excluded(tmp_path):
    tree = Tree(tmp_path)
    decision = element("decisions", "Check",
                       "<rules><name>Changed</name><conditions><leftValueReference>$Record.Amount</leftValueReference>"
                       "<operator>IsChanged</operator><rightValue><booleanValue>true</booleanValue>"
                       "</rightValue></conditions><connector><targetReference>Guarded</targetReference></connector></rules>"
                       "<defaultConnector><targetReference>Other</targetReference></defaultConnector>")
    tree.flow("Reminder", start(when="Update", target="Check") + decision +
              element("recordCreates", "Guarded", "<object>Task</object>") +
              element("recordCreates", "Other", "<object>Task</object>", connector="Check"))
    [warning] = hits(tree.check(), "flow.reruns-on-every-update")
    assert "Other" in warning["message"] and "Guarded" not in warning["message"]
