"""Run the public deploy and recovery commands with local Salesforce CLI replies."""
import json
from pathlib import Path
from subprocess import CompletedProcess
from types import SimpleNamespace

import pytest

from torque import cli, workspace
from jsc_revert import (manifest, metadata_scope, org_detect, post_deploy_polling, revert_planner,
                        snapshot_pre, stale_detector)
from jsc_revert.wrappers import _common


@pytest.fixture
def sf(tmp_path, monkeypatch):
    root = workspace.init_workspace(tmp_path / "firm", "Example")
    client = workspace.add_client(root, "Acme")
    org = org_detect.OrgInfo("sample", "00D000000000001EAA", "00D000000000001", False,
                             "https://example.org", "https://example.org", "production")
    state = SimpleNamespace(before={}, after={}, writes=[], reads=[], org=org, details=None)

    def retrieve(command, *, cwd, **kwargs):
        assert command[1:4] == ["project", "retrieve", "start"]
        state.reads.append([command[i+1] for i, word in enumerate(command) if word == "--metadata"])
        files = []
        for selector, content in (state.after if state.writes else state.before).items():
            kind, name = selector.split(":", 1)
            row = {"type": kind, "fullName": name}
            if content is None:
                row.update(state="Failed", error=f"Entity of type '{kind}' named '{name}' cannot be found")
            else:
                relative, text = content
                path = Path(cwd) / "retrieved" / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8")
                row.update(state="Created", filePath=str(path))
            files.append(row)
        result = {"status": "Succeeded", "files": files}
        return CompletedProcess(command, 0, json.dumps({"result": result}), "")

    def submit(command, **kwargs):
        assert command[1:4] == ["project", "deploy", "start"]
        state.writes.append(command)
        result = {"status": "Succeeded", "id": JOB, "done": True, "success": True, "details": state.details}
        return 0, json.dumps({"result": result}), ""

    def deploy(*selectors, flags=()):
        args = [arg for selector in selectors for arg in ("--metadata", selector)]
        code = cli.main(["deploy", "-o", org.alias, *args, *flags, *scope])
        state.folder = next((client / "state" / "revert").rglob("manifest.json")).parent
        state.snap = manifest.load(state.folder)
        return code

    def recover(action, *args):
        ids = [] if action == "show" else [state.snap["snapshot_id"]]
        return cli.main(["recover", action, *ids, "--org", org.alias, *args, *scope])

    scope = ["--workspace", str(root), "--client", "acme"]
    monkeypatch.setattr(org_detect, "resolve_org", lambda *a, **kw: state.org)
    monkeypatch.setattr(manifest, "get_sf_cli_version", lambda: "offline")
    monkeypatch.setattr(snapshot_pre.tool_launch, "run", retrieve)
    monkeypatch.setattr(_common, "run_sf_subprocess", submit)
    state.deploy, state.recover = deploy, recover
    state.command = lambda *args: cli.main(["revert", *args, *scope])
    return state


JOB = "0Af000000000001AAA"
OLD = "CustomField:Acme__c.First__c"
NEW = "CustomField:Acme__c.Tier__c"


def successes(*selectors):
    return {"componentSuccesses": [dict(zip(("componentType", "fullName"), key.split(":", 1)))
                                   for key in selectors]}


def field(name, label):
    return (f"objects/Acme__c/fields/{name}.field-meta.xml", f"<CustomField><label>{label}</label></CustomField>")


@pytest.mark.parametrize("mode", ["new", "mixed", "old"])
def test_deploy_records_all_selected_components_and_explains_recovery(sf, capsys, mode):
    if mode != "new":
        sf.before[OLD] = field("First__c", "before")
        sf.after[OLD] = field("First__c", "after")
    if mode != "old":
        sf.before[NEW] = None
        sf.after[NEW] = field("Tier__c", "new")
    assert sf.deploy(*sf.before) == 0
    assert "capture failed" not in capsys.readouterr().err
    assert len(sf.writes) == 1 and set(sf.reads[1]) == set(sf.before)
    assert sf.snap["snapshot_status"] == "complete"
    payload = sf.snap["payload"]
    assert payload["recovery_readiness"] == "captured"
    assert {f"{r['type']}:{r['fullName']}" for r in payload["after_state"]
            if r["state"] == "present" and len(r["checksum"]) == 64} == set(sf.before)
    caps = sf.snap["revert_capabilities"]
    if mode == "old":
        assert caps["automatic_revertible"] is True
        assert revert_planner.build_revert_command(sf.snap, sf.folder)
        return

    assert caps["automatic_revertible"] is not True
    with pytest.raises(metadata_scope.MetadataScopeError):
        metadata_scope.selected_records(payload)
    assert sf.recover("preview") == 0
    preview = capsys.readouterr().out
    assert sf.recover("show") == 0
    listing = capsys.readouterr().out
    assert "auto-revert=?" in listing
    for message in (caps["manual_recovery_path"], preview, listing):
        assert NEW in message and "nothing to restore" in message.lower()
        if mode == "mixed":
            assert OLD in message and "metadata-before" in message
    if mode == "new":
        assert caps["automatic_revertible"] is False
        assert revert_planner.build_revert_command(sf.snap, sf.folder) is None
        with pytest.raises(metadata_scope.MetadataScopeError):
            stale_detector.validated_baseline(sf.snap)
        for flags in ([], ["--force"]):
            assert sf.recover("run", *flags) == 51
            assert NEW in capsys.readouterr().err


def test_new_component_still_needs_a_real_after_read(sf):
    sf.before[NEW] = None
    sf.after[OLD] = field("First__c", "unrelated")
    assert sf.deploy(NEW) == 30
    assert sf.snap["snapshot_status"] == "partial"
    assert "after_state" not in sf.snap["payload"]
    assert not sf.snap["revert_capabilities"]["automatic_revertible"]


@pytest.mark.parametrize("other", ["customfield:Acme__c.First__c", "CustomField:Acme__c%2EFirst__c"])
def test_conflicting_rows_stop_before_the_deploy(sf, other):
    sf.before = {OLD: field("First__c", "original"), other: None}
    assert sf.deploy(OLD) == _common.EXIT_PRESNAP_FAILED_PROD
    assert not sf.writes and sf.snap["phases"]["pre_snapshot"]["status"] == "failed"


@pytest.mark.parametrize("selector", ["CustomField:Acme__c.%2A", "CustomField:Acme__c.%3First__c",
                                      "CustomField:Acme__c.%5BF]irst__c"])
def test_encoded_patterns_cannot_account_for_a_different_component(sf, selector):
    sf.before[OLD] = field("First__c", "original")
    assert sf.deploy(selector) == _common.EXIT_PRESNAP_FAILED_PROD
    assert not sf.writes


def test_different_cli_spellings_compare_once_from_capture_through_drift(sf):
    name = "Account-Review (Acme)"
    encoded = name.replace("(", "%28").replace(")", "%29")
    source = (f"layouts/{name}.layout-meta.xml", "<Layout/>")
    sf.before[f"layout:{encoded}"] = source
    sf.after[f"Layout:{name}"] = source
    assert sf.deploy(f"LAYOUT:{name}") == 0
    row, = sf.snap["payload"]["after_state"]
    row.update(type="LAYOUT", fullName=name)
    sf.after = {f"LAYOUT:{encoded}": source}
    drift, = stale_detector.classify_metadata_drift(sf.folder, sf.snap, sf.org.alias)
    assert drift.state == stale_detector.DriftState.PRESENT_SAME
    record, = sf.snap["payload"]["files"]
    record.update(type="Layout", fullName=name)
    assert metadata_scope.recovery_files(sf.snap["payload"], sf.folder) == [Path(record["filePath"])]


@pytest.mark.parametrize("sandbox", [False, True])
def test_unreadable_retrieved_file_keeps_os_details_out_of_deploy(sf, monkeypatch, capsys, sandbox):
    if sandbox:
        sf.org = sf.org._replace(is_sandbox=True, detected_org_type="sandbox")
    sf.before[OLD] = field("First__c", "original")

    def denied(path):
        raise PermissionError(13, "private OS text", str(path))

    monkeypatch.setattr(snapshot_pre, "_sha256_file", denied)
    code = sf.deploy(OLD)
    assert code == (_common.EXIT_PRESNAP_FAILED_SANDBOX if sandbox else _common.EXIT_PRESNAP_FAILED_PROD)
    assert len(sf.writes) == int(sandbox)
    message = "Captured source could not be read completely."
    assert sf.snap["phases"]["pre_snapshot"]["error"] == message
    text = capsys.readouterr().err
    assert message in text and "private OS text" not in text and "Errno" not in text


def test_a_literal_retrieved_name_does_not_become_a_pattern_on_the_next_read(sf):
    selector = "Layout:Acme%5BA]"
    sf.before = sf.after = {"Layout:Acme[A]": ("layouts/Acme[A].layout-meta.xml", "<Layout/>")}
    assert sf.deploy(selector) == 0
    assert sf.recover("preview") == 0
    assert sf.reads == [[selector], [selector], [selector]]


def test_bad_baseline_identity_cannot_crash_a_listing_or_authorize_an_undo(sf, capsys):
    sf.before = sf.after = {OLD: field("First__c", "original")}
    assert sf.deploy(OLD) == 0
    sf.snap["payload"]["after_state"][0]["type"] = None
    manifest.save(sf.folder, sf.snap)
    assert sf.recover("show") == 0
    assert "auto-revert=?" in capsys.readouterr().out
    assert sf.recover("run", "--force") == 50


# Paths from Salesforce's own source registry, each read back from a real org.
@pytest.mark.parametrize("kind, name, path", [
    ("ListView", "Acme__c.Open_Requests", "objects/Acme__c/listViews/Open_Requests.listView-meta.xml"),
    ("CompactLayout", "Acme__c.Short", "objects/Acme__c/compactLayouts/Short.compactLayout-meta.xml"),
    ("WebLink", "Acme__c.Open_Guide", "objects/Acme__c/webLinks/Open_Guide.webLink-meta.xml"),
    ("CustomPermission", "Acme_Review", "customPermissions/Acme_Review.customPermission-meta.xml")])
@pytest.mark.parametrize("new", [True, False])
def test_everyday_kinds_are_read_after_the_deploy_and_can_be_undone(sf, capsys, kind, name, path, new):
    selector = f"{kind}:{name}"
    sf.before = {selector: None if new else (path, f"<{kind}><label>before</label></{kind}>")}
    sf.after = {selector: (path, f"<{kind}><label>after</label></{kind}>")}
    assert sf.deploy(selector) == 0
    assert "capture failed" not in capsys.readouterr().err
    assert sf.snap["payload"]["recovery_readiness"] == "captured"
    if not new:
        assert sf.snap["revert_capabilities"]["automatic_revertible"] is True
        assert [Path(p).name for p in metadata_scope.recovery_files(sf.snap["payload"], sf.folder)] == [Path(path).name]


def test_a_kind_without_undo_is_named_after_the_deploy(sf, capsys):
    selector = "Report:Acme/Open_Requests"
    sf.before, sf.after = {selector: None}, {selector: ("reports/Acme/Open_Requests.report-meta.xml", "<Report/>")}
    assert sf.deploy(selector) == 30
    err = capsys.readouterr().err
    assert "Deployment succeeded" in err and "do not retry" in err
    assert "no undo for the component kind report" in err


@pytest.mark.parametrize("finish", ["wait", "poll", "resume", "quick", "abort", "resume-summary", "abort-summary"])
def test_only_the_finished_job_supplies_the_component_names(sf, monkeypatch, capsys, finish):
    finish, _, summary = finish.partition("-")
    sf.before = sf.after = {OLD: field("First__c", "old"), NEW: field("Tier__c", "other")}
    pending = {"id": JOB, "done": False, "status": "Queued", "details": successes(NEW)}
    final = {"id": JOB, "done": True, "success": True, "status": "Succeeded",
             "details": successes(OLD, ":package.xml", ":ignored", "Package:package.xml")}

    def run(command, **kwargs):
        action = command[3]
        if action == "start":
            sf.writes.append(command)
        else:
            assert command[command.index("--job-id") + 1] == JOB
        if summary and action != "start":  # The first report already confirmed success.
            return 0, json.dumps({"result": final if action == "report" else dict(final, details=None)}), ""
        queued = action == "start" or (action == "report" and finish in ("resume", "abort"))
        return 0, json.dumps({"result": pending if queued else final}), ""

    monkeypatch.setattr(_common, "run_sf_subprocess", run)
    if finish == "wait":
        assert sf.deploy("CustomField") == 0
        assert sf.reads == [["CustomField"], [OLD]]
    else:
        assert sf.deploy("CustomField", flags=["--async"]) == 22
        assert "deployed_components" not in sf.snap["payload"]
        if finish == "poll":
            monkeypatch.setattr(post_deploy_polling, "_iso_now", lambda **kw: "2099-01-01T00:00:00Z")

            def report(command, **kw):
                code, out, err = run(command, **kw)
                return CompletedProcess(command, code, out, err)

            monkeypatch.setattr(snapshot_pre.tool_launch, "run", report)
            assert sf.command("post-deploy", "poll", "-o", sf.org.alias) == 0
            sf.snap = manifest.load(sf.folder)
            assert sf.snap["snapshot_status"] == "complete"
            assert sf.snap["payload"]["recovery_readiness"] == "unknown"
            for action, code in (("show", 0), ("preview", 0), ("run", 51)):
                assert sf.recover(action) == code
                output = capsys.readouterr()
                assert "Not part of this deploy, left as it is: CustomField Acme__c.Tier__c" in output.out + output.err
                assert "The state just after deployment is unknown." in output.out + output.err
        else:
            assert sf.command("deploy-" + finish, "-o", sf.org.alias, "--job-id", JOB) == (20 if finish == "abort" else 0)
            followup, = [p.parent for p in sf.folder.parent.glob("*/manifest.json") if p.parent != sf.folder]
            sf.snap = manifest.load(followup)
        assert not sf.snap["revert_capabilities"]["automatic_revertible"]
        assert "after_state" not in sf.snap["payload"] and sf.reads == [["CustomField"]]
    assert sf.snap["payload"]["deployed_components"] == [{"type": "CustomField", "fullName": "Acme__c.First__c"}]


@pytest.mark.parametrize("parents", [("Task",), ("Event",), ("Activity", "Task", "Event")])
def test_activity_report_matches_the_retrieved_field_once(sf, parents):
    member = "CustomField:Activity.Note__c"
    sf.before = sf.after = {
        member: ("objects/Activity/fields/Note__c.field-meta.xml", "<CustomField/>"),
        OLD: field("First__c", "org only"),
    }
    sf.details = successes(*(f"customfield:{parent}%2ENote__c" for parent in parents))
    assert sf.deploy("CustomField") == 0
    assert sf.reads[-1] == [member]
    assert [p.name for p in metadata_scope.recovery_files(sf.snap["payload"], sf.folder)] == ["Note__c.field-meta.xml"]


def test_new_child_can_be_spelled_differently_in_the_report_and_the_read(sf):
    obj = "CustomObject:Acme__c"
    sf.before = {obj: ("objects/Acme__c/Acme__c.object-meta.xml", "<CustomObject/>")}
    sf.after = {**sf.before, NEW: field("Tier__c", "new")}
    sf.details = successes(obj, "customfield:acme__c%2Etier__c")
    assert sf.deploy(obj) == 0
    assert sf.snap["revert_capabilities"]["automatic_revertible"] == "best-effort"
    drift = stale_detector.classify_metadata_drift(sf.folder, sf.snap, sf.org.alias)
    assert len(drift) == 2 and not stale_detector.is_blocking(drift)
