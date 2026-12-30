"""`torque check metadata` scope: a deploy result, a baseline, --only, files, or everything (said out loud)."""
import json
import os
import threading

import pytest

from check_fixtures import Tree, create_task, element, e10_project, start, USER_ID, DEFAULT
from torque.checks import metadata, report


def hits(r, rule, name=None):
    return [f for f in r["findings"] if f["rule"] == rule and (name is None or f["component"]["name"] == name)]


def result_file(path, files, envelope=True, check_only=True):
    body = {"checkOnly": check_only, "done": True, "id": "0Af000000000001AAA", "status": "Succeeded",
            "success": True, "numberComponentsTotal": len(files), "files": files}
    path.write_text(json.dumps({"status": 0, "result": body} if envelope else body), encoding="utf-8")
    return path


def test_changed_from_checks_only_created_and_changed(tmp_path):
    t = Tree(tmp_path / "p")
    t.field("Shift__c", "Hours__c", type="Number")                # Created, no grant: error
    t.field("Shift__c", "Old__c", desc=None)                       # Unchanged, no description: not reported
    t.field("Shift__c", "Edited__c", desc=None)                    # Changed: description finding, grant not asked
    t.permset("Shift_User", fields=["Shift__c.Old__c"])            # Unchanged but part of the deploy
    t.field("Shift__c", "Outside__c", desc=None)                   # not in the result at all
    res = result_file(tmp_path / "dry-run.json", [
        {"fullName": "Shift__c.Hours__c", "type": "CustomField", "state": "Created",
         "filePath": "C:\\work\\p\\force-app\\main\\default\\objects\\Shift__c\\fields\\Hours__c.field-meta.xml"},
        {"fullName": "Shift__c.Old__c", "type": "CustomField", "state": "Unchanged", "filePath": ""},
        {"fullName": "Shift__c.Edited__c", "type": "CustomField", "state": "Changed", "filePath": ""},
        {"fullName": "Shift_User", "type": "PermissionSet", "state": "Unchanged", "filePath": ""},
        {"fullName": "Shift__c.Gone__c", "type": "CustomField", "state": "Created", "filePath": ""},
        {"fullName": "Shift_Tab", "type": "CustomTab", "state": "Created", "filePath": ""},
        {"fullName": "Retired_Flow", "type": "Flow", "state": "Deleted", "filePath": ""},
    ])
    r = t.check(changed_from=str(res))
    names = {f["component"]["name"] for f in r["findings"]}
    assert "Shift__c.Old__c" not in names and "Shift__c.Outside__c" not in names
    grant = hits(r, "access.field-without-grant")
    assert [f["component"]["name"] for f in grant] == ["Shift__c.Hours__c"]
    assert "Permission sets in this change: Shift_User" in grant[0]["action"]
    assert hits(r, "doc.description-missing", "Shift__c.Edited__c")
    assert not hits(r, "access.field-without-grant", "Shift__c.Edited__c")
    s = r["scope"]
    assert s["mode"] == "changed-from" and s["in_scope"] == 2 and s["unchanged_not_checked"] == 2
    assert s["outside_the_change"] == 1                            # Outside__c only, not what the deploy left unchanged
    assert s["not_found"] == [{"type": "CustomField", "name": "Shift__c.Gone__c", "state": "Created"}]
    assert s["types_without_rules"] == {"CustomTab": 1} and s["deleted"] == [{"type": "Flow", "name": "Retired_Flow"}]
    assert hits(r, "doc.description-missing", "Shift__c.Edited__c")[0]["inherited"] is None
    first = report.metadata_text(r).splitlines()[0]
    assert "2 component(s) the check-only result" in first and "2 unchanged not checked" in first


def test_changed_from_component_details_without_files_list(tmp_path):
    t = Tree(tmp_path / "p")
    t.field("Shift__c", "Hours__c", type="Number")
    t.field("Shift__c", "Same__c", desc=None)
    body = {"status": 0, "result": {"checkOnly": True, "id": "0Af000000000002AAA", "status": "Succeeded",
            "details": {"componentSuccesses": [
                {"componentType": "CustomField", "fullName": "Shift__c.Hours__c", "created": "true", "changed": "false",
                 "deleted": "false", "fileName": "objects/Shift__c.object"},
                {"componentType": "CustomField", "fullName": "Shift__c.Same__c", "created": "false",
                 "changed": "false", "deleted": "false"},
                {"componentType": "", "fullName": "package.xml", "created": "false", "changed": "true"}]}}}
    res = tmp_path / "r.json"
    res.write_text(json.dumps(body), encoding="utf-8")
    r = t.check(changed_from=str(res))
    assert {f["component"]["name"] for f in r["findings"]} == {"Shift__c.Hours__c"}


def test_changed_from_matches_a_windows_file_path_when_names_differ(tmp_path):
    t = Tree(tmp_path / "p")
    t.add(f"{DEFAULT}/layouts/Shift__c-Shift %28Volunteer%29 Layout.layout-meta.xml",
          '<?xml version="1.0"?><Layout xmlns="http://soap.sforce.com/2006/04/metadata"><layoutSections>'
          "<label>Details</label></layoutSections></Layout>")
    res = result_file(tmp_path / "r.json", [
        {"fullName": "Shift__c-Shift (Volunteer) Layout", "type": "Layout", "state": "Changed",
         "filePath": "C:\\work\\p\\force-app\\main\\default\\layouts\\Shift__c-Shift %28Volunteer%29 Layout.layout-meta.xml"}])
    r = t.check(changed_from=str(res))
    assert r["scope"]["in_scope"] == 1 and not r["scope"]["not_found"]


def test_baseline_labels_inherited_and_counts_new_elements(tmp_path):
    before, after = Tree(tmp_path / "before"), Tree(tmp_path / "after")
    old = start(target="Old_Step") + element("assignments", "Old_Step", desc=None, connector="Do_It") \
        + create_task(desc="Creates the task.")
    new = start(target="Old_Step") + element("assignments", "Old_Step", desc=None, connector="Do_It") \
        + create_task(desc="Creates the task.", connector="Added_Step") + element("assignments", "Added_Step", desc=None) \
        + element("assignments", "Added_Described")
    before.flow("Thank_You", old, desc=None, api="64.0")
    after.flow("Thank_You", new, desc=None, api="63.0")
    before.field("Shift__c", "Same__c", desc=None)
    after.field("Shift__c", "Same__c", desc=None)
    after.field("Shift__c", "Brand_New__c")
    after.permset("Shift_User", fields=["Shift__c.Brand_New__c", "Shift__c.Same__c"])
    r = after.check(baseline=str(before.root))
    s = r["scope"]
    assert s["mode"] == "baseline" and s["by_status"] == {"changed": 1, "new": 2} and s["unchanged_not_checked"] == 1
    fault = hits(r, "flow.no-fault-path", "Thank_You")[0]
    assert fault["inherited"] is True                                # Do_It had no fault path before either
    desc = hits(r, "doc.description-missing", "Thank_You")[0]
    assert desc["inherited"] is True
    elements = hits(r, "doc.flow-elements-undescribed", "Thank_You")[0]
    assert "1 of 2 flow elements new in this change" in elements["message"] and "Added_Step" in elements["message"]
    assert elements["inherited"] is False and "Old_Step" not in elements["message"]
    lowered = hits(r, "flow.api-version-behind", "Thank_You")[0]
    assert lowered["severity"] == "error" and lowered["inherited"] is False
    assert all(f["inherited"] is False for f in r["findings"] if f["component"]["status"] == "new")
    text = report.metadata_text(r)
    assert "[inherited]" in text and "[new in this change]" in text


def test_only_and_unknown_names(tmp_path):
    t = Tree(tmp_path)
    t.field("Shift__c", "Hours__c", desc=None)
    t.field("Shift__c", "Other__c", desc=None)
    t.permset("Shift_User", fields=["Shift__c.Hours__c", "Shift__c.Other__c"])
    r = t.check(only=["CustomField:shift__c.hours__c", "PermissionSet:Shift_User", "Flow:Missing_Flow"])
    assert {f["component"]["name"] for f in r["findings"]} == {"Shift__c.Hours__c"}
    assert r["scope"]["not_found"] == [{"type": "Flow", "name": "Missing_Flow", "state": ""}]
    assert not hits(r, "access.field-without-grant")


def test_explicit_files_are_the_scope_and_the_project_is_context(tmp_path):
    t = Tree(tmp_path)
    picked = t.field("Shift__c", "Hours__c", desc=None)
    t.field("Shift__c", "Other__c", desc=None)
    t.permset("Shift_User", fields=["Shift__c.Hours__c"])
    r = metadata.check([str(picked)], analyzer_mode="off", lessons=False)
    assert r["scope"]["mode"] == "files" and r["scope"]["in_scope"] == 1
    assert {f["component"]["name"] for f in r["findings"]} == {"Shift__c.Hours__c"}
    grant = hits(r, "access.field-without-grant")[0]
    assert "Shift_User under the checked folder grants it but is not in this change" in grant["action"]


def test_a_permission_set_given_with_the_field_counts_as_its_grant(tmp_path):
    t = Tree(tmp_path)
    field = t.field("Shift__c", "Hours__c")
    grants = t.permset("Shift_User", fields=["Shift__c.Hours__c"])
    other = t.permset("Shift_Guest")
    given = lambda *files: hits(metadata.check([str(f) for f in files], analyzer_mode="off", lessons=False),
                                "access.field-without-grant")
    assert given(field, grants) == []
    [missing] = given(field, other)                                # and one without the grant is named as the place for it
    assert "Permission sets in this change: Shift_Guest" in missing["action"]


def test_a_file_and_a_folder_are_both_in_scope(tmp_path):
    """Review R2-C04: a field file and a flows folder given together; the folder was silently context only."""
    t = Tree(tmp_path)
    picked = t.field("Shift__c", "Hours__c")
    flow = t.flow("Bare", "", desc=None)
    t.field("Shift__c", "Other__c", desc=None)                    # around them: context, not scope
    r = metadata.check([str(picked), str(flow.parent), str(picked)], analyzer_mode="off", lessons=False)
    assert r["scope"]["mode"] == "files" and r["scope"]["in_scope"] == 2
    assert {f["component"]["name"] for f in r["findings"]} == {"Shift__c.Hours__c", "Bare"}
    assert hits(r, "doc.description-missing", "Bare")
    assert r["scope"]["outside_the_change"] == 1
    assert "in the files and folders given" in report.scope_line(r)


def test_everything_says_so_first_and_names_the_options(tmp_path):
    t = Tree(tmp_path)
    t.field("Shift__c", "Hours__c")
    t.permset("Shift_User", fields=["Shift__c.Hours__c"])
    r = t.check()
    first = report.metadata_text(r).splitlines()[0]
    assert first.startswith("Scope: everything under") and "2 component(s) in 2 file(s)" in first
    for option in ("--changed-from", "--baseline", "--only"):
        assert option in first


def test_bad_scope_input_is_an_input_error(tmp_path):
    t = Tree(tmp_path)
    import pytest
    with pytest.raises(metadata.InputError, match="Type:Name"):
        t.check(only=["Hours__c"])
    with pytest.raises(metadata.InputError, match="not a folder"):
        t.check(baseline=str(tmp_path / "nope"))
    with pytest.raises(metadata.InputError, match="no such file"):
        t.check(changed_from=str(tmp_path / "nope.json"))
    with pytest.raises(metadata.InputError, match="no such file or folder"):
        metadata.check([str(tmp_path / "missing")], analyzer_mode="off", lessons=False)


def test_e10_planted_defects(tmp_path):
    """The walkthrough's 11 planted defects: 9 are visible in files; D7 (a threshold the recorded decision says must
    be configurable) and D11 (acceptance criteria with no component) are not."""
    t = e10_project(tmp_path)
    r = t.check()
    got = {(f["rule"], f["component"]["name"]) for f in r["findings"]}
    expected = {
        ("doc.description-missing", "Shift__c.Hours__c"),           # D1
        ("doc.help-text-missing", "Shift__c.Hours__c"),             # D1
        ("access.field-without-grant", "Shift__c.Hours__c"),        # D2
        ("flow.no-fault-path", "Gift_Thank_You_Task"),              # D3
        ("flow.hard-coded-id", "Gift_Thank_You_Task"),              # D4
        ("doc.description-missing", "Gift_Thank_You_Task"),         # D5
        ("doc.flow-elements-undescribed", "Gift_Thank_You_Task"),   # D5
        ("flow.api-version-behind", "Gift_Thank_You_Task"),         # D6
        ("flow.reruns-on-every-update", "Gift_Thank_You_Task"),     # D8
        ("flow.active-in-source", "Gift_Thank_You_Task"),           # D9
        ("doc.description-missing", "Shift__c.Hours_In_Range"),     # D10
        ("doc.description-missing", "Shift_Coordinator"),           # D10
    }
    assert expected <= got
    assert got - expected == set()        # nothing else: the well-built parts raise no finding
    grant = hits(r, "access.field-without-grant")[0]
    assert "Shift_Coordinator" in grant["action"]
    assert USER_ID not in json.dumps(r)


TAB = '<?xml version="1.0" encoding="UTF-8"?>\n<CustomTab xmlns="http://soap.sforce.com/2006/04/metadata">{}</CustomTab>\n'


def with_other_types(folder, tab="<label>Shift</label>"):
    t = Tree(folder)
    t.field("Shift__c", "Hours__c")
    t.apex("Greeting", "public with sharing class Greeting {}")          # its .cls-meta.xml belongs to the class
    t.add(f"{DEFAULT}/tabs/Shift__c.tab-meta.xml", TAB.format(tab))
    t.add(f"{DEFAULT}/lwc/hello/hello.js-meta.xml",
          '<LightningComponentBundle xmlns="http://soap.sforce.com/2006/04/metadata"/>')
    t.add("manifest/package.xml", '<Package xmlns="http://soap.sforce.com/2006/04/metadata"/>')
    t.add("notes.xml", "<notes/>")
    return t


def named(r):
    return [line for line in r["not_checked"] if "no rules here" in line]


def test_a_folder_names_the_types_it_has_no_rules_for(tmp_path):
    t = with_other_types(tmp_path / "p")
    r = t.check()
    assert r["scope"]["types_without_rules"] == {"CustomTab": 1}
    assert named(r) == ["component types with no rules here: CustomTab (1)"]
    assert "CustomTab (1)" in report.metadata_text(r)


def test_a_metadata_api_folder_names_them_too(tmp_path):
    t = Tree(tmp_path / "p")
    t.field("Shift__c", "Hours__c")
    t.add("mdapi/tabs/Shift__c.tab", TAB.format("<label>Shift</label>"))
    assert t.check()["scope"]["types_without_rules"] == {"CustomTab": 1}


def test_a_file_given_by_name_is_named_when_it_has_no_rules(tmp_path):
    t = with_other_types(tmp_path / "p")
    r = metadata.check([str(t.root / DEFAULT / "tabs/Shift__c.tab-meta.xml")], analyzer_mode="off", lessons=False)
    assert r["scope"]["types_without_rules"] == {"CustomTab": 1}


def test_a_baseline_names_only_the_ones_that_changed(tmp_path):
    before, same = with_other_types(tmp_path / "before"), with_other_types(tmp_path / "same")
    after = with_other_types(tmp_path / "after", "<label>Shifts</label>")
    after.add(f"{DEFAULT}/tabs/New.tab-meta.xml", TAB.format(""))
    assert same.check(baseline=str(before.root))["scope"]["types_without_rules"] == {}
    assert after.check(baseline=str(before.root))["scope"]["types_without_rules"] == {"CustomTab": 2}


def test_what_only_the_baseline_has_is_named_with_and_without_rules(tmp_path):
    before, after = Tree(tmp_path / "before"), Tree(tmp_path / "after")
    for t in (before, after):
        t.field("Shift__c", "Hours__c")
    before.field("Shift__c", "Gone__c")
    before.add(f"{DEFAULT}/tabs/Shift__c.tab-meta.xml", TAB.format(""))
    [line] = [x for x in after.check(baseline=str(before.root))["not_checked"] if "only the baseline has" in x]
    assert line.startswith("2 component(s)")
    assert "CustomField:Shift__c.Gone__c" in line and "CustomTab:Shift__c" in line


def test_a_baseline_in_another_folder_layout_changes_nothing(tmp_path):
    """Torque's own retrieve command gives the Metadata API layout: unpackaged/tabs/Shift__c.tab."""
    after = with_other_types(tmp_path / "after")
    after.add(f"{DEFAULT}/reports/F1/R.report-meta.xml", TAB.format("").replace("CustomTab", "Report"))
    for name, meta in (("unzipped", ""), ("retrieved/main/default", "-meta.xml")):
        before = Tree(tmp_path / "before" / name)
        before.field("Shift__c", "Hours__c")
        before.add(f"tabs/Shift__c.tab{meta}", TAB.format("<label>Shift</label>"))
        before.add(f"reports/F1/R.report{meta}", TAB.format("").replace("CustomTab", "Report"))
        assert after.check(baseline=str(before.root))["scope"]["types_without_rules"] == {}, name


def test_the_same_file_name_in_two_packages_counts_twice(tmp_path):
    labels = '<CustomLabels xmlns="http://soap.sforce.com/2006/04/metadata"><labels>{}</labels></CustomLabels>'
    trees = [Tree(tmp_path / name) for name in ("before", "after")]
    for t, first in zip(trees, ("old", "new")):
        t.field("Shift__c", "Hours__c")
        t.add("one/main/default/labels/CustomLabels.labels-meta.xml", labels.format(first))
        t.add("two/main/default/labels/CustomLabels.labels-meta.xml", labels.format("same"))
    assert trees[1].check()["scope"]["types_without_rules"] == {"CustomLabels": 2}
    assert trees[1].check(baseline=str(trees[0].root))["scope"]["types_without_rules"] == {"CustomLabels": 1}


@pytest.mark.parametrize("existing,added", [("Monthly", "monthly"), ("monthly", "Monthly")])
def test_reports_differing_only_in_case_keep_their_own_names(tmp_path, existing, added):
    # Separate packages let a case-insensitive checkout hold both Linux spellings.
    before, after = Tree(tmp_path / "before"), Tree(tmp_path / "after")
    report_xml = TAB.format("").replace("CustomTab", "Report")
    for tree, package, name in ((before, "one", existing), (after, "one", "Monthly"), (after, "two", "monthly")):
        tree.add(f"{package}/reports/Sales/{name}.report-meta.xml", report_xml)
    names = [item["name"] for item in after.check()["coverage"]["not_checked"]]
    assert names == ["Report:Sales/Monthly", "Report:Sales/monthly"]
    changed = after.check(baseline=str(before.root))["coverage"]["not_checked"]
    assert [item["name"] for item in changed] == [f"Report:Sales/{added}"]


def test_baseline_only_reports_name_each_spelling_once(tmp_path):
    before, after = Tree(tmp_path / "before"), Tree(tmp_path / "after")
    for package, name in (("one", "Monthly"), ("two", "monthly"), ("three", "Monthly")):
        body = TAB.format(f"<label>{package}</label>").replace("CustomTab", "Report")
        before.add(f"{package}/reports/Sales/{name}.report-meta.xml", body)
    report = after.check(baseline=str(before.root))
    [line] = [text for text in report["not_checked"] if "only the baseline has" in text]
    assert line.count("Report:Sales/Monthly") == 1 and line.count("Report:Sales/monthly") == 1


def test_a_text_that_quotes_metadata_is_not_metadata(tmp_path):
    t = with_other_types(tmp_path / "p")
    quoted = TAB.format("")
    for name in ("README.md", "notes.txt", "scripts/make.sh", "docs/page.xml", ".env"):
        t.add(name, f"See this example:\n{quoted}\n")
    t.add("config/tab.json", quoted)
    t.add(f"{DEFAULT}/tabs/Commented.tab-meta.xml", quoted.replace("<CustomTab", "<!-- a <b> -->\n<CustomTab", 1))
    assert t.check()["scope"]["types_without_rules"] == {"CustomTab": 2}


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs a named pipe")
def test_a_named_pipe_in_the_folder_does_not_stop_the_check(tmp_path):
    t = with_other_types(tmp_path / "p")
    for name in (".env", "local", "x.tab-meta.xml"):
        os.mkfifo(t.root / name)
    done = []
    run = threading.Thread(target=lambda: done.append(t.check()), daemon=True)
    run.start()
    run.join(20)
    assert done and done[0]["scope"]["types_without_rules"] == {"CustomTab": 1}


def test_only_short_name_still_requires_the_right_type(tmp_path):
    tree = Tree(tmp_path)
    tree.add(f"{DEFAULT}/reports/Acme/Monthly.report-meta.xml", TAB.format("").replace("CustomTab", "Report"))
    r = tree.check(only=["Dashboard:Monthly"])
    assert r["scope"]["not_found"] == [{"type": "Dashboard", "name": "Monthly", "state": ""}]
    assert r["scope"]["types_without_rules"] == {}


def test_only_uses_the_report_name_with_a_mixed_case_metadata_suffix(tmp_path):
    tree = Tree(tmp_path)
    tree.add(f"{DEFAULT}/reports/Sales/Monthly.report-META.XML", TAB.format("").replace("CustomTab", "Report"))
    result = tree.check(only=["Report:Sales/Monthly"])
    assert result["scope"]["not_found"] == []
    assert result["coverage"]["not_checked"] == [{"name": "Report:Sales/Monthly", "why": "no rules for this type"}]


@pytest.mark.parametrize("old,new", [("‘", "’"), ("A", "B")])
def test_baseline_keeps_distinct_windows_bytes_and_the_current_tab_spelling(tmp_path, old, new):
    before, after = Tree(tmp_path / "before"), Tree(tmp_path / "after")
    for tree, tab, label in ((before, "Sales", old), (after, "SALES", new)):
        path = tree.add(f"{DEFAULT}/tabs/{tab}.tab-meta.xml", "")
        path.write_bytes(TAB.format(f"<label>{label}</label>").encode("cp1252"))
    result = after.check(baseline=str(before.root))
    assert result["scope"]["types_without_rules"] == {"CustomTab": 1}
    assert [item["name"] for item in result["coverage"]["not_checked"]] == ["CustomTab:SALES"]


def test_relative_finding_path_keeps_double_dot_directory_names(tmp_path):
    base = tmp_path / "project"
    inside = base / "..copy" / "Beta.cls"
    outside = tmp_path / "Beta.cls"
    assert metadata._rel(str(inside), str(base)) == "..copy/Beta.cls"
    assert metadata._rel(str(outside), str(base)) == outside.as_posix()


def test_conflicting_copies_in_a_baseline_are_not_picked_by_folder_order(tmp_path):
    before, after = Tree(tmp_path / "before"), Tree(tmp_path / "after")
    for folder in ("acme", "beta"):
        Tree(before.root / folder).permset("Shared", desc=folder)
    after.permset("Shared", desc="acme")
    with pytest.raises(metadata.InputError, match="baseline.*PermissionSet:Shared"):
        after.check(baseline=str(before.root))


def test_unreadable_components_cannot_prove_a_baseline_match(tmp_path):
    before, after = Tree(tmp_path / "before"), Tree(tmp_path / "after")
    for tree in (before, after):
        tree.add(f"{DEFAULT}/permissionsets/Acme.permissionset-meta.xml", "<PermissionSet>")
    r = after.check(baseline=str(before.root))
    assert r["scope"]["unchanged_not_checked"] == 0
    [error] = hits(r, "file.unreadable")
    assert error["inherited"] is not True
    assert r["coverage"]["checked"] == 0


def test_text_findings_name_each_file_for_a_repeated_component(tmp_path):
    for folder in ("acme", "beta"):
        Tree(tmp_path / folder).permset("Shared", desc=None)
    result = metadata.check([str(tmp_path)], analyzer_mode="off", lessons=False)
    assert len(hits(result, "doc.description-missing")) == 2
    shown = report.metadata_text(result)
    assert all(f["file"] in shown for f in result["findings"])


def test_an_unreadable_subtree_is_not_a_complete_scope(tmp_path, monkeypatch):
    tree = Tree(tmp_path)
    blocked = tree.flow("Acme", start()).parent
    tree.permset("Beta")
    scan = os.scandir

    def denied(folder):
        if folder == str(blocked):
            raise PermissionError(13, "blocked", folder)
        return scan(folder)

    monkeypatch.setattr(os, "scandir", denied)
    with pytest.raises(metadata.InputError, match="flows"):
        tree.check()


def test_windows_editor_signature_is_not_a_metadata_change(tmp_path):
    from torque.checks import components

    before, after = Tree(tmp_path / "before"), Tree(tmp_path / "after")
    for tree, encoding, newline in ((before, "utf-8", "\n"), (after, "utf-8-sig", "\r\n")):
        for name, text in (("lwc/acme/acme.js", "export default class Acme {}"),
                           ("reports/Acme.report-meta.xml",
                            '<Report xmlns="http://soap.sforce.com/2006/04/metadata"><name>Acmé</name></Report>')):
            tree.add(f"{DEFAULT}/{name}", "").write_bytes((text + newline).encode(encoding))
    assert components.bundle_files(str(before.root / DEFAULT / "lwc/acme")) == components.bundle_files(
        str(after.root / DEFAULT / "lwc/acme"))
    old = components.without_rules([str(before.root)], set())
    assert old and components.without_rules([str(after.root)], set()) == old


@pytest.mark.parametrize("damaged", [False, True])
def test_a_bundle_change_is_not_lost_to_read_errors(tmp_path, monkeypatch, damaged):
    from torque.checks import components

    old, now = Tree(tmp_path / "old"), Tree(tmp_path / "now")
    for tree, data in ((old, b"\xff"), (now, b"\xfe")):
        tree.add(f"{DEFAULT}/lwc/acme/acme.js", "").write_bytes(data)
    if damaged:
        def denied(path):
            raise PermissionError(13, "blocked", path)
        monkeypatch.setattr(components, "_read_bytes", denied)
        with pytest.raises(metadata.InputError, match="acme.js"):
            now.check(baseline=str(old.root))
    else:
        report = now.check(baseline=str(old.root))
        assert report["scope"]["by_status"] == {"changed": 1}


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs a named pipe")
@pytest.mark.parametrize("bundle", [False, True])
def test_a_companion_or_bundle_pipe_never_waits_for_a_writer(tmp_path, bundle):
    import signal

    tree = Tree(tmp_path / "now")
    before = Tree(tmp_path / "old")
    if bundle:
        for t in (tree, before):
            js = t.add(f"{DEFAULT}/lwc/acme/acme.js", "export default class Acme {}")
        pipe = tree.root / js.relative_to(before.root).parent / "acme.css"
    else:
        cls = tree.add(f"{DEFAULT}/classes/Acme.cls", "public class Acme {}")
        pipe = cls.with_name(cls.name + "-meta.xml")
    os.mkfifo(pipe)
    previous = signal.signal(signal.SIGALRM, lambda *_: pytest.fail("waited for a pipe writer"))
    try:
        signal.alarm(2)
        if bundle:
            with pytest.raises(metadata.InputError, match="acme.css"):
                tree.check(baseline=str(before.root))
        else:
            assert hits(tree.check(), "file.unreadable")
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous)


def test_failed_permission_set_does_not_confirm_a_field_grant(tmp_path):
    tree = Tree(tmp_path / "p")
    tree.field("Account", "Acme__c")
    tree.permset("Acme", fields=["Account.Acme__c"])
    path = result_file(tmp_path / "dry-run.json", [
        {"fullName": "Account.Acme__c", "type": "CustomField", "state": "Created"},
        {"fullName": "Acme", "type": "PermissionSet", "state": "Failed"},
    ])
    result = tree.check(changed_from=str(path))
    assert hits(result, "access.field-without-grant", "Account.Acme__c")


def test_whitespace_in_a_typed_custom_setting_is_part_of_the_change(tmp_path):
    from check_fixtures import xml

    before, now = Tree(tmp_path / "before"), Tree(tmp_path / "now")
    for tree, value in ((before, "acme"), (now, " acme")):
        body = ('<values xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" '
                'xmlns:xsd="http://www.w3.org/2001/XMLSchema"><field>Acme__c</field>'
                f'<value xsi:type="xsd:string">{value}</value></values>')
        tree.add(f"{DEFAULT}/customMetadata/Acme.Beta.md-meta.xml", xml("CustomMetadata", body))
    assert now.check(baseline=str(before.root))["scope"]["by_status"] == {"changed": 1}
