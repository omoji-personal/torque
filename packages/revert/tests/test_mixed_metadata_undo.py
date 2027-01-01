"""Restore existing versions only, checking the complete deployment before writing."""
import json
import subprocess
import sys

import pytest

from jsc_revert import manifest, revert_executor, revert_planner
from packages.revert.tests.test_metadata_capture import NEW, OLD, field, sf, successes


FLOW = "Flow:Review"
PRIOR = {OLD: field("First__c", "Original"), FLOW: ("flows/Review.flow-meta.xml", "<Flow/>")}
ERROR = "Cannot restore First__c because Tier__c depends on it."


@pytest.fixture
def mixed(sf, monkeypatch, capsys):
    # A retrieve can include the parent and another field as context.
    sf.before = {**PRIOR, NEW: None, "CustomField:Acme__c.Other__c": field("Other__c", "Other"),
                 "CustomObject:Acme__c": ("objects/Acme__c/Acme__c.object-meta.xml", "<CustomObject/>")}
    sf.after = {OLD: field("First__c", "Deployed"),
                FLOW: (PRIOR[FLOW][0], "<Flow><reference>Acme__c.Tier__c</reference></Flow>"),
                NEW: (field("Tier__c", "")[0], "<CustomField><formula>First__c</formula></CustomField>")}
    assert sf.deploy(OLD, FLOW, NEW) == 0
    capsys.readouterr()
    expect_restore(sf, monkeypatch, PRIOR)
    return sf


def expect_restore(sf, monkeypatch, prior):
    sf.commands = []
    sf.refusal = ""
    run = subprocess.run

    def child(command, **kwargs):
        args = command[len(revert_planner._jsc_command()):]
        sf.commands.append(args)
        assert args[0] == "deploy"
        assert not {"--metadata", "--manifest", "--pre-destructive-changes", "--post-destructive-changes"} & set(args)
        files = [args[i+1] for i, arg in enumerate(args) if arg == "--source-dir"]
        before = sf.folder / "metadata-before"
        assert sorted(files) == sorted(str(before / path) for path, _ in prior.values())
        # Run the real child wrapper, including staging and error handling. Only sf is a stand-in.
        script = """
import json, sys
from pathlib import Path
from jsc_revert import cli, manifest, org_detect
from jsc_revert.wrappers import _common
org_detect.resolve_org = lambda *a, **kw: org_detect.OrgInfo(**json.loads(sys.argv[1]))
manifest.get_sf_cli_version = lambda: "offline"
def submit(command, *, cwd, **kwargs):
    assert command[1:4] == ["project", "deploy", "start"]
    assert command[command.index("--source-dir") + 1] == "force-app"
    root = Path(cwd) / "force-app"
    files = {p.relative_to(root).as_posix(): p.read_text(encoding="utf-8") for p in root.rglob("*") if p.is_file()}
    assert files == json.loads(sys.argv[2])
    print("Submitted only the prior versions")
    result = {"id": "0Af000000000002AAA", "done": True, "success": True, "status": "Succeeded"}
    if sys.argv[3]:
        result.update(status="Failed", success=False, details={"componentFailures": [{"problem": sys.argv[3]}]})
    return int(bool(sys.argv[3])), json.dumps({"result": result}), ""
_common.run_sf_subprocess = submit
sys.exit(cli.main(sys.argv[4:]))
"""
        argv = [sys.executable, "-B", "-c", script, json.dumps(sf.org._asdict()),
                json.dumps(dict(prior.values())), sf.refusal, *args]
        return run(revert_executor._direct_interpreter(argv, kwargs["env"]), **kwargs)

    monkeypatch.setattr(subprocess, "run", child)


def check_notice(text):
    assert NEW in text and "stay" in text.lower() and "by hand" in text.lower()


@pytest.mark.parametrize("refused", [False, True])
def test_mixed_undo_sends_only_the_two_prior_versions_and_reports_what_stays(mixed, capsys, refused):
    if refused:
        mixed.refusal = ERROR
    code = mixed.recover("run")
    output = capsys.readouterr()
    assert code == (20 if refused else 21), output.err
    assert len(mixed.commands) == 1 and "Submitted only the prior versions" in output.out
    assert set(mixed.reads[-1]) == {OLD, FLOW, NEW}
    before, after = output.err.split("Executing revert:", 1)
    check_notice(before)
    check_notice(after)
    if refused:
        assert ERROR in after and "Undo written" not in after
    else:
        assert NEW in after.split("Undo written, except for ")[1]


def test_preview_and_listing_explain_partial_recovery(mixed, capsys):
    assert mixed.snap["revert_capabilities"]["automatic_revertible"] == "best-effort"
    assert mixed.recover("show") == 0
    listing = capsys.readouterr().out
    check_notice(listing)
    assert "auto-revert=?" in listing and "metadata-before" in listing
    assert mixed.recover("preview") == 0
    preview = capsys.readouterr().out
    check_notice(preview)
    assert "best-effort" in preview and "present_same: 3" in preview and "Not undone: " + NEW in preview
    command = next(line for line in preview.splitlines() if "It runs:" in line)
    assert command.count("--source-dir") == 2 and "Tier__c" not in command and "Other__c" not in command
    assert not mixed.commands


@pytest.mark.parametrize("which", [OLD, FLOW, NEW])
def test_a_later_change_stops_the_restore(mixed, which):
    path, text = mixed.after[which]
    mixed.after[which] = path, text + "<!--later-->"
    assert mixed.recover("run") == 50
    assert set(mixed.reads[-1]) == {OLD, FLOW, NEW}
    assert not mixed.commands


@pytest.mark.parametrize("which", [OLD, NEW])
@pytest.mark.parametrize("damage", ["legacy", "missing", "unknown", "checksum", "duplicate", "unreadable", "omitted"])
def test_incomplete_mixed_evidence_never_runs_even_with_force(mixed, which, damage):
    payload = mixed.snap["payload"]
    rows = payload["after_state"]
    row = next(r for r in rows if r["fullName"] == which.split(":")[1])
    if damage == "legacy":
        del payload["after_state"]
    elif damage == "missing":
        rows.remove(row)
    elif damage == "unknown":
        row["state"] = "unknown"
    elif damage == "checksum":
        row["checksum"] = None
    elif damage == "duplicate":
        rows.append(dict(row, type="customfield"))
    elif damage == "unreadable":
        mixed.after[which] = ("unknown.xml", "<Unknown/>")
    else:
        del mixed.after[which]
    manifest.save(mixed.folder, mixed.snap)
    assert mixed.recover("run", "--force") in (50, 51)
    assert not mixed.commands


def test_saved_retrieve_must_agree_that_the_new_component_was_absent(mixed):
    path = mixed.folder / "metadata-before" / ".retrieve-result.json"
    raw = json.loads(path.read_bytes())
    raw["result"]["files"] = [r for r in raw["result"]["files"] if r["state"] != "Failed"]
    path.write_text(json.dumps(raw), encoding="utf-8")
    assert mixed.recover("run", "--force") == 51
    assert not mixed.commands


@pytest.mark.parametrize("which", [OLD, NEW])
@pytest.mark.parametrize("when", ["after", "now"])
def test_a_missing_component_cannot_be_forced_into_a_mixed_restore(mixed, capsys, which, when):
    if when == "after":
        row = next(row for row in mixed.snap["payload"]["after_state"] if row["fullName"] == which.split(":")[1])
        row.update(state="absent", checksum=None)
        manifest.save(mixed.folder, mixed.snap)
    else:
        mixed.after[which] = None
        assert mixed.recover("preview") == 0
        assert "even with --force" in capsys.readouterr().out
    assert mixed.recover("run", "--force") in (50, 51)
    assert not mixed.commands


@pytest.mark.parametrize("readiness", ["unknown", "in_flight", "damaged"])
def test_mixed_undo_cannot_override_uncertain_capture(mixed, readiness):
    mixed.snap["payload"]["recovery_readiness"] = readiness
    manifest.save(mixed.folder, mixed.snap)
    assert mixed.recover("run", "--force") in (50, 51)
    assert not mixed.commands


def test_mixed_undo_checks_saved_bytes_again_after_the_org_read(mixed, monkeypatch):
    from jsc_revert import snapshot_pre

    retrieve = snapshot_pre.run_pre_snapshot_retrieve

    def read(*args, **kwargs):
        result = retrieve(*args, **kwargs)
        path = mixed.folder / "metadata-before" / PRIOR[FLOW][0]
        path.write_text("<Flow><label>Other</label></Flow>", encoding="utf-8")
        return result

    monkeypatch.setattr(snapshot_pre, "run_pre_snapshot_retrieve", read)
    assert mixed.recover("run", "--force") == 50
    assert not mixed.commands


@pytest.mark.parametrize("code,verb", [(21, "written"), (30, "sent")])
def test_mixed_undo_preserves_a_partial_child_result(mixed, monkeypatch, capsys, code, verb):
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: subprocess.CompletedProcess([], code, "", ""))
    assert mixed.recover("run") == code
    message = capsys.readouterr().err.split(f"Undo {verb}, except for ")[1]
    check_notice(message)
    assert OLD not in message and FLOW not in message


def test_legacy_mixed_snapshot_points_to_the_backup_without_promising_a_forced_restore(mixed, capsys):
    del mixed.snap["payload"]["after_state"]
    manifest.save(mixed.folder, mixed.snap)
    assert mixed.recover("run") == 51
    message = capsys.readouterr().err
    assert all(value in message for value in (OLD, FLOW, NEW, "metadata-before", "by hand"))
    assert "re-run with --force" not in message
    assert not mixed.commands


OBJECT = "CustomObject:Parcel__c"
FIELD = "CustomField:Parcel__c.Size__c"
VIEW = "ListView:Parcel__c.All"
SENT = {
    OBJECT: ("objects/Parcel__c/Parcel__c.object-meta.xml", "<CustomObject/>"),
    FIELD: ("objects/Parcel__c/fields/Size__c.field-meta.xml", "<CustomField/>"),
}
EXTRA = {
    VIEW: ("objects/Parcel__c/listViews/All.listView-meta.xml", "<ListView/>"),
    "CompactLayout:Parcel__c.Short": ("objects/Parcel__c/compactLayouts/Short.compactLayout-meta.xml", "<CompactLayout/>"),
    "WebLink:Parcel__c.Map": ("objects/Parcel__c/webLinks/Map.webLink-meta.xml", "<WebLink/>"),
    "CustomField:Parcel__c.Note__c": ("objects/Parcel__c/fields/Note__c.field-meta.xml", "<CustomField/>"),
}
SKIPPED = "Not part of this deploy, left as it is: ListView Parcel__c.All and 3 more"


def edited(files):
    return {key: (path, text + "<!--edit-->") for key, (path, text) in files.items()}


def preview_and_run(sf, capsys, message, code, *, ready=False):
    capsys.readouterr()
    assert sf.recover("show") == 0
    listing = capsys.readouterr().out
    assert ("auto-revert=✓" if ready else "auto-revert=?") in listing
    assert sf.recover("preview") == 0
    preview = capsys.readouterr().out
    assert sf.recover("run") == code
    undo = capsys.readouterr().err
    for output in (listing, preview, undo):
        assert message in output
        if message.startswith("Not part"):
            assert output.count(message) == 1
    return preview, undo


@pytest.mark.parametrize("when", ["unchanged", "during", "after", "missing"])
def test_object_undo_ignores_org_only_children_even_if_edited(sf, monkeypatch, capsys, when):
    sf.before = {**SENT, **EXTRA}
    sf.after = {**edited(SENT), **(edited(EXTRA) if when == "during" else EXTRA)}
    sf.details = successes("customobject:%50arcel__c", "CUSTOMFIELD:parcel__C%2ESIZE__c",
                           ":package.xml", ":ignored", "Package:package.xml")
    assert sf.deploy(OBJECT) == 0
    if when == "after":
        sf.after.update(edited(EXTRA))
    if when == "missing":
        sf.after = edited(SENT)
    expect_restore(sf, monkeypatch, SENT)
    preview, undo = preview_and_run(sf, capsys, SKIPPED, 0, ready=True)
    assert len(sf.commands) == 1 and "Not undone" not in undo
    assert "present_same: 2" in preview and "Short.compactLayout" not in preview
    assert sf.reads == [[OBJECT], *[sorted(SENT)] * 3]
    assert len(sf.snap["payload"]["files"]) == 6


def test_an_exact_selector_does_not_override_a_report_that_omits_it(sf, monkeypatch, capsys):
    sf.before = SENT
    sf.after = edited({FIELD: SENT[FIELD]})
    sf.details = {"componentSuccesses": {"componentType": "CustomField", "fullName": "Parcel__c.Size__c"}}
    assert sf.deploy(OBJECT, FIELD) == 0
    expect_restore(sf, monkeypatch, {FIELD: SENT[FIELD]})
    # The command asked for the object by name. "Not part of this deploy" would be a guess, and exit 0 a false success.
    preview, undo = preview_and_run(sf, capsys, "Not undone: CustomObject:Parcel__c", 21)
    assert "did not say whether" in preview and "Not part of this deploy" not in preview + undo
    assert len(sf.commands) == 1 and sf.reads[1:] == [[FIELD]] * 3


@pytest.mark.parametrize("selectors, message, code", [
    ([OBJECT], "Not part of this deploy, left as it is: ListView Parcel__c.All", 0),
    ([OBJECT, "ListView"], "Not undone: ListView:Parcel__c.All. The deploy report did not say", 21),
    ([OBJECT, VIEW], "Not undone: ListView:Parcel__c.All. The deploy report did not say", 21),
])
def test_a_kind_that_was_asked_for_and_never_reported_is_uncertain(sf, monkeypatch, capsys, selectors, message, code):
    sf.before = {**SENT, VIEW: EXTRA[VIEW]}
    sf.after = {**edited(SENT), VIEW: EXTRA[VIEW]}
    sf.details = successes(*SENT)
    assert sf.deploy(*selectors) == 0
    expect_restore(sf, monkeypatch, SENT)
    preview_and_run(sf, capsys, message, code, ready=code == 0)
    assert len(sf.commands) == 1


@pytest.mark.parametrize("selector", ["ListView", "ListView:Parcel__c.*", VIEW])
def test_only_members_listed_in_the_report_are_restored(sf, monkeypatch, capsys, selector):
    other = "ListView:Parcel__c.Open"
    sf.before = {VIEW: EXTRA[VIEW], other: ("objects/Parcel__c/listViews/Open.listView-meta.xml", "<ListView/>")}
    sf.after = edited(sf.before)
    sf.details = successes("listview:Parcel__c%2EAll")
    assert sf.deploy(selector) == 0
    expect_restore(sf, monkeypatch, {VIEW: EXTRA[VIEW]})
    message = "Not part of this deploy, left as it is: ListView Parcel__c.Open"
    preview_and_run(sf, capsys, message, 0, ready=True)
    assert len(sf.commands) == 1 and sf.reads == [[selector], [VIEW], [VIEW], [VIEW]]


@pytest.mark.parametrize("later", [None, FIELD, "CustomField:Parcel__c.New__c"])
def test_new_child_named_only_in_deploy_report_stays_and_is_checked(sf, monkeypatch, capsys, later):
    new = "CustomField:Parcel__c.New__c"
    sf.before = {**SENT, **EXTRA}
    sf.after = {**edited(SENT), new: ("objects/Parcel__c/fields/New__c.field-meta.xml", "<CustomField/>")}
    sf.details = successes(*SENT, new)
    assert sf.deploy(OBJECT) == 0
    if later:
        sf.after.update(edited({later: sf.after[later]}))
    expect_restore(sf, monkeypatch, SENT)
    message = f"{new}. These new components stay in Salesforce. Review them by hand."
    preview, undo = preview_and_run(sf, capsys, message, 50 if later else 21)
    assert SKIPPED in preview and SKIPPED in undo
    assert all(set(read) == {*SENT, new} for read in sf.reads[1:])
    if later:
        assert "present_changed: 1" in preview and "verified drift" in undo and not sf.commands
    else:
        assert len(sf.commands) == 1 and "Undo written, except for " + message in undo


def test_a_missing_backup_row_does_not_turn_an_existing_child_into_a_new_one(sf, monkeypatch):
    sf.before = SENT
    sf.after = edited(SENT)
    sf.details = successes(*SENT)
    assert sf.deploy(OBJECT) == 0
    sf.snap["payload"]["files"].pop()
    manifest.save(sf.folder, sf.snap)
    expect_restore(sf, monkeypatch, {})
    assert sf.recover("run", "--force") == 51 and not sf.commands


def test_new_activity_field_is_checked_once_under_its_retrieve_name(sf, monkeypatch, capsys):
    parent, child = "CustomObject:Activity", "CustomField:Activity.Note__c"
    sf.before = {parent: ("objects/Activity/Activity.object-meta.xml", "<CustomObject/>")}
    sf.after = {**edited(sf.before), child: ("objects/Activity/fields/Note__c.field-meta.xml", "<CustomField/>")}
    sf.details = successes(parent, "customfield:Task%2ENote__c", "CustomField:Event.Note__c")
    assert sf.deploy(parent) == 0
    expect_restore(sf, monkeypatch, sf.before)
    preview_and_run(sf, capsys, "Not undone: " + child, 21)
    assert len(sf.commands) == 1 and sf.reads[1:] == [[child, parent]] * 3


def test_an_entirely_new_object_names_its_new_children_but_has_no_versions_to_restore(sf, capsys):
    sf.before, sf.after, sf.details = {OBJECT: None}, SENT, successes(*SENT)
    assert sf.deploy(OBJECT) == 0
    for action, code in (("show", 0), ("preview", 0), ("run", 51)):
        assert sf.recover(action) == code
        output = capsys.readouterr()
        assert "Nothing to restore for " + OBJECT + ", " + FIELD in output.out + output.err


@pytest.mark.parametrize("details", [None, {}, successes(), successes(":package.xml", ":ignored"),
                                     {"componentSuccesses": [None, {"componentType": "ListView"}]}])
def test_no_component_list_restores_only_exact_names(sf, monkeypatch, capsys, details):
    sf.before = {**SENT, **EXTRA}
    sf.after = edited(sf.before)
    sf.details = details
    assert sf.deploy(OBJECT, "customfield:Parcel__c%2ESize__c") == 0
    expect_restore(sf, monkeypatch, SENT)
    preview, undo = preview_and_run(sf, capsys, ", ".join(EXTRA), 21)
    assert "deploy report" in preview and "Undo written, except for " in undo
    assert len(sf.commands) == 1 and sf.reads[1:] == [sorted(SENT)] * 3


@pytest.mark.parametrize("selector", ["ListView", "ListView:Parcel__c.*"])
def test_no_component_list_and_no_exact_names_writes_nothing(sf, monkeypatch, capsys, selector):
    sf.before = sf.after = {VIEW: EXTRA[VIEW]}
    assert sf.deploy(selector) == 0
    expect_restore(sf, monkeypatch, {})
    preview, undo = preview_and_run(sf, capsys, "Not undone: " + VIEW, 21)
    assert "It runs:" not in preview and "deploy report" in undo
    assert not sf.commands and sf.reads == [[selector]]
    assert sf.recover("run", "--force") == 21 and not sf.commands


def test_old_snapshot_keeps_its_original_object_scope(sf, monkeypatch, capsys):
    sf.before = {**SENT, **EXTRA}
    sf.after = edited(sf.before)
    sf.details = successes(*sf.before)
    assert sf.deploy(OBJECT) == 0
    sf.snap["payload"].pop("deployed_components", None)
    manifest.save(sf.folder, sf.snap)
    expect_restore(sf, monkeypatch, sf.before)
    assert sf.recover("preview") == 0
    assert "present_same: 6" in capsys.readouterr().out
    assert sf.recover("run") == 0 and len(sf.commands) == 1
    assert "left as it is" not in capsys.readouterr().err


LABELS = {"CustomLabels:CustomLabels": ("labels/CustomLabels.labels-meta.xml", "<CustomLabels/>")}


def report(*rows):
    return {"componentSuccesses": [{**row, **({} if created is None else {"created": created})}
                                   for key, created in rows for row in successes(key)["componentSuccesses"]]}


@pytest.mark.parametrize("old, new, named", [
    (False, None, None), (False, True, "CustomLabel:New"), (None, None, "CustomLabel:Old"),
])
def test_undo_restores_the_label_file_and_names_only_labels_it_cannot_vouch_for(
        sf, monkeypatch, capsys, old, new, named):
    # Salesforce reports the file and every label in it, also the unchanged ones.
    sf.before, sf.after = LABELS, edited(LABELS)
    rows = [("CustomLabels:CustomLabels", False), ("CustomLabel:Old", old)]
    sf.details = report(*rows, *([("CustomLabel:New", new)] if new else []))
    assert sf.deploy("CustomLabels:CustomLabels") == 0
    expect_restore(sf, monkeypatch, LABELS)
    message = f"Not undone: {named}. The deploy sent" if named else ""
    preview, undo = preview_and_run(sf, capsys, message, 21 if named else 0, ready=not named)
    assert len(sf.commands) == 1 and ("Undo written, except for" in undo) == bool(named)
    if named != "CustomLabel:Old":
        assert "CustomLabel:Old" not in preview + undo


@pytest.mark.parametrize("extra", ["CustomObjectTranslation:Parcel__c-de", "SomeNewKind:Parcel__c.One"])
def test_undo_names_what_the_deploy_sent_beyond_the_backup(sf, monkeypatch, capsys, extra):
    sf.before, sf.after = SENT, edited(SENT)
    sf.details = successes(*SENT, extra)
    assert sf.deploy(OBJECT) == 0
    expect_restore(sf, monkeypatch, SENT)
    message = f"Not undone: {extra}. The deploy sent these too, but undo does not cover them."
    preview, undo = preview_and_run(sf, capsys, message, 21)
    assert "did not say" not in preview + undo and "Undo written, except for " + extra in undo
    assert len(sf.commands) == 1 and sf.reads[1:] == [sorted(SENT)] * 3


def test_undo_names_a_sent_parent_that_was_only_saved_as_context(sf, monkeypatch, capsys):
    sf.before, sf.after, sf.details = SENT, edited(SENT), successes(*SENT)
    assert sf.deploy(FIELD) == 0
    expect_restore(sf, monkeypatch, {FIELD: SENT[FIELD]})
    preview_and_run(sf, capsys, f"Not undone: {OBJECT}. The deploy sent these too", 21)
    assert len(sf.commands) == 1


@pytest.mark.parametrize("selector", ["GlobalValueSet:Sizes", "GlobalValueSet"])
def test_a_value_set_is_restored_although_the_report_adds_a_suffix(sf, monkeypatch, capsys, selector):
    sf.before = {"GlobalValueSet:Sizes": ("globalValueSets/Sizes.globalValueSet-meta.xml", "<GlobalValueSet/>")}
    sf.after = edited(sf.before)
    sf.details = successes("GlobalValueSet:Sizes__gvs")
    assert sf.deploy(selector) == 0
    expect_restore(sf, monkeypatch, sf.before)
    preview_and_run(sf, capsys, "", 0, ready=True)
    assert len(sf.commands) == 1


def test_a_new_value_set_is_named_once(sf, capsys):
    sf.before = {"GlobalValueSet:Sizes": None}
    sf.after = {"GlobalValueSet:Sizes": ("globalValueSets/Sizes.globalValueSet-meta.xml", "<GlobalValueSet/>")}
    sf.details = successes("GlobalValueSet:Sizes__gvs")
    assert sf.deploy("GlobalValueSet:Sizes") == 0
    capsys.readouterr()
    assert sf.recover("run") == 51
    text = capsys.readouterr().err
    assert "Nothing to restore for GlobalValueSet:Sizes." in text and "__gvs" not in text
