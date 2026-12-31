"""Exercise backup decisions at the wrapper boundary. All CLI replies are local fakes."""
import json
from pathlib import Path
import subprocess
from subprocess import CompletedProcess
import sys

import pytest

from jsc_revert import (cli, manifest, org_detect, post_deploy_polling, revert_capabilities,
                        revert_executor, revert_planner, snapshot_pre)
from jsc_revert.wrappers import (_common as common, data_bulk_update, data_bulk_upsert,
                                data_create, data_update, data_upsert, deploy)
from packages.revert.tests.test_undo_says_what_is_left import created_snapshot, world
from packages.revert.tests.test_write_consistency import A, B, saved, write


def sandbox(monkeypatch):
    org = org_detect.resolve_org("acme")._replace(is_sandbox=True, detected_org_type="sandbox")
    monkeypatch.setattr(org_detect, "resolve_org", lambda *a: org)


FLOW = {"type": "Flow", "fullName": "Acme", "state": "Created"}
ABSENT = "Entity of type 'Flow' named 'Acme' cannot be found"
JOB = "0Af000000000001AAA"


def deploy_flow(monkeypatch, before, *, selectors=("Flow:Acme",), pending=False, details=None):
    writes = []

    def retrieve(command, *, cwd, **kwargs):
        assert command[1:4] == ["project", "retrieve", "start"]
        path = Path(cwd) / "retrieved" / "flows" / "Acme.flow-meta.xml"
        result = {"status": "Succeeded", "files": [FLOW], **({} if writes else before)}
        if any(f["state"] == "Created" for f in result.get("files", [])):
            path.parent.mkdir(parents=True)
            path.write_text("<Flow/>", encoding="utf-8")
        return CompletedProcess(command, 0, json.dumps({"status": 0, "result": result}), "")

    def submit(command, **kwargs):
        assert command[1:4] == ["project", "deploy", "start"]
        writes.append(command)
        status = "Queued" if pending else "Succeeded"
        result = {"id": JOB, "status": status, "done": not pending, "success": not pending}
        if details is not None:
            result["details"] = details
        return 0, json.dumps({"result": result}), ""

    monkeypatch.setattr(snapshot_pre.tool_launch, "run", retrieve)
    monkeypatch.setattr(common, "run_sf_subprocess", submit)
    args = ["deploy", "-o", "acme", *[s for key in selectors for s in ("--metadata", key)]]
    if pending:
        args.append("--async")
    return deploy.run(cli.build_parser().parse_args(args)), writes


@pytest.mark.parametrize("before", [
    {"status": "Failed"}, {"status": "PartialSuccess"}, {"success": False}, {"done": False},
    {"files": [{**FLOW, "state": "Failed"}]}, {"files": []},
    {"messages": [{"problem": "acme private"}]},
    {"messages": [{"problem": ABSENT}]},  # contradicted by an actual file
    {"files": [{**FLOW, "state": "Failed"}], "messages": [{"problem": ABSENT}, {"problem": "acme private"}]},
    {"files": [{**FLOW, "error": "acme private"}]},
    {"files": [{**FLOW, "success": False}]},
    {"files": [{**FLOW, "errors": ["acme private"]}]},
    {"files": [{**FLOW, "state": "Failed", "error": ABSENT + " or access denied"}]},
    {"files": [{**FLOW, "state": "Changed"}]},  # No corresponding file on disk
])
def test_bad_retrieve_with_exit_zero_never_submits_in_production(write, tmp_path, monkeypatch, capsys, before):
    code, writes = deploy_flow(monkeypatch, before)
    assert not writes and code == common.EXIT_PRESNAP_FAILED_PROD
    snap = saved(tmp_path)
    assert snap["snapshot_status"] == snap["phases"]["pre_snapshot"]["status"] == "failed"
    assert not revert_capabilities.effective_capabilities(snap)["automatic_revertible"]
    assert "acme private" not in capsys.readouterr().err


def test_one_file_does_not_cover_two_selectors(write, monkeypatch):
    code, writes = deploy_flow(monkeypatch, {}, selectors=("Flow:Acme", "Flow:Beta"))
    assert not writes and code == common.EXIT_PRESNAP_FAILED_PROD


@pytest.mark.parametrize("pending", [False, True])
@pytest.mark.parametrize("before", [
    {"messages": [{"problem": "acme private"}]}, {"files": []}, {"status": "Failed"},
    {"files": [FLOW, {**FLOW, "state": "Failed", "fullName": "Beta"}]},
])
def test_sandbox_deploy_cannot_complete_a_failed_backup(write, tmp_path, monkeypatch, capsys, before, pending):
    sandbox(monkeypatch)
    code, writes = deploy_flow(monkeypatch, before, pending=pending)
    assert len(writes) == 1 and "warning" in capsys.readouterr().err
    folder = next(tmp_path.rglob("manifest.json")).parent
    snap = manifest.load(folder)
    if pending:
        assert code == common.EXIT_IN_PROGRESS and snap["snapshot_status"] == "pending_finalize_required"
        entry = {"queue_entry_id": "acme", "job_id": JOB, "retry_count": 1}
        post_deploy_polling._save_outcome(folder, snap, entry, "complete", False)
        snap = manifest.load(folder)
        assert snap["post_deploy_polling"]["final_status"] == "complete"
    else:
        assert snap["phases"]["underlying_command"]["status"] == "complete"
    assert snap["snapshot_status"] == "partial" and snap["mutation_succeeded"] is True
    assert snap["phases"]["pre_snapshot"]["status"] != "complete"
    assert not snap["revert_capabilities"]["automatic_revertible"]
    assert not revert_capabilities.effective_capabilities(snap)["automatic_revertible"]
    assert revert_planner.build_revert_command(snap, folder) is None


def test_confirmed_new_component_needs_no_prior_file(write, tmp_path, monkeypatch):
    before = {"files": [{**FLOW, "state": "Failed"}], "messages": [{"problem": ABSENT}]}
    _, writes = deploy_flow(monkeypatch, before)
    snap = saved(tmp_path)
    assert len(writes) == 1 and snap["phases"]["pre_snapshot"]["status"] == "complete"
    assert snap["payload"]["files"][0]["before_state"] == "absent"
    assert not revert_capabilities.effective_capabilities(snap)["automatic_revertible"]


@pytest.mark.parametrize("selector", ["Flow:Acme", "Flow:Ac*", "Flow"])
def test_successful_retrieve_still_offers_restore(write, tmp_path, monkeypatch, selector):
    # A broad selector needs the finished deploy to confirm which flows it sent.
    details = None if selector == "Flow:Acme" else {"componentSuccesses": [{"componentType": "Flow", "fullName": "Acme"}]}
    code, writes = deploy_flow(monkeypatch, {}, selectors=(selector,), details=details)
    assert len(writes) == 1 and code == 0
    folder = next(tmp_path.rglob("manifest.json")).parent
    snap = manifest.load(folder)
    assert snap["snapshot_status"] == "complete"
    expected = [{"type": "Flow", "fullName": "Acme"}] if details else []
    assert snap["payload"]["deployed_components"] == expected
    assert revert_capabilities.effective_capabilities(snap)["automatic_revertible"] is True
    assert "--source-dir" in revert_planner.build_revert_command(snap, folder)


UPDATES = (data_update, data_upsert, data_bulk_update, data_bulk_upsert)
OLD = {"Id": A, "Key__c": "acme-key", "Name": "acme-private", "Note__c": None}


def write_record(write, monkeypatch, wrapper, result, *, read_exit=0, insert=False):
    """Use the real capture, submission and result checks for one input row."""
    bulk = wrapper in (data_bulk_update, data_bulk_upsert)
    upsert = wrapper in (data_upsert, data_bulk_upsert)
    write.values = "Name=beta-private Note__c=beta-note"
    write.external_id = "Key__c" if bulk else "Key__c=acme-key"
    key = "Key__c" if upsert else "Id"
    Path(write.file).write_text(f"{key},Name,Note__c\n{OLD[key]},beta-private,beta-note\n", encoding="utf-8")
    writes = []

    def run(command, **kwargs):
        action = command[1:4]
        if not writes and (action == ["data", "get", "record"] or action[:2] == ["data", "query"]):
            if isinstance(result, Exception):
                raise result
            return read_exit, json.dumps({"status": 0, "result": result}), "acme-private"
        if action == ["data", "get", "record"]:
            reply = {**OLD, "Name": "beta-private", "Note__c": "beta-note"}
        elif action == ["data", "bulk", "results"]:
            path = Path(kwargs["cwd"]) / "success.csv"
            path.write_text(f"sf__Id,sf__Created\n{A},{str(insert).lower()}\n", encoding="utf-8")
            reply = {"successFilePath": str(path), "id": "750000000000001"}
        else:
            writes.append(action)
            if bulk:
                reply = {"id": "750000000000001", "numberRecordsProcessed": 1, "numberRecordsFailed": 0}
            elif upsert:
                assert "--method" in command and "PATCH" in command
                reply = {"statusCode": 200, "body": [{"id": A, "created": insert, "success": True}]}
            else:
                reply = {"success": True, "id": A}
        return 0, json.dumps({"status": 0, "result": reply}), ""

    monkeypatch.setattr(common, "run_sf_subprocess", run)
    return wrapper.run(write), writes


def lookup(wrapper, *rows):
    if wrapper == data_update:
        return rows[0] if rows else {}
    return {"records": list(rows), "done": True, "totalSize": len(rows)}


@pytest.mark.parametrize("wrapper", UPDATES)
@pytest.mark.parametrize("problem", [
    {"success": False}, {"done": False}, {"errors": ["acme-private"]}, {"status": "Failed"},
])
def test_explicit_read_failure_overrides_exit_zero(write, tmp_path, monkeypatch, capsys, wrapper, problem):
    result = {**lookup(wrapper, OLD), **problem}
    code, writes = write_record(write, monkeypatch, wrapper, result)
    assert not writes and code == common.EXIT_PRESNAP_FAILED_PROD
    assert saved(tmp_path)["snapshot_status"] == "failed"
    text = capsys.readouterr().err
    assert "0/1" in text and "Name" in text and "Note__c" in text
    assert not any(private in text for private in (A, "acme-private", "acme-key", "beta-private", "beta-note"))


@pytest.mark.parametrize("wrapper", UPDATES)
@pytest.mark.parametrize("failure", ["read", "columns", "unreadable"])
@pytest.mark.parametrize("production", [True, False])
def test_failed_read_or_missing_columns_report_coverage(write, tmp_path, monkeypatch, capsys, wrapper, failure, production):
    if not production:
        sandbox(monkeypatch)
    result = lookup(wrapper, {"Id": A, "Key__c": "acme-key"})
    if failure == "unreadable":
        result = common.IncompleteSubprocessOutput("acme-private")
    code, writes = write_record(write, monkeypatch, wrapper, result, read_exit=int(failure == "read"))
    snap = saved(tmp_path)
    # Without its lookup a single upsert could insert or update: it stops in every org.
    stops = production or wrapper is data_upsert
    if stops:
        assert not writes and code == common.EXIT_PRESNAP_FAILED_PROD
        assert snap["snapshot_status"] == "failed"
    else:
        assert len(writes) == 1 and code == common.EXIT_PRESNAP_FAILED_SANDBOX
        assert snap["snapshot_status"] == "partial" and snap["mutation_succeeded"] is True
    text = capsys.readouterr().err
    assert ("error" if stops else "warning") in text
    assert "0/1" in text and "Name" in text and "Note__c" in text
    assert not any(private in text for private in (A, "acme-private", "acme-key", "beta-private", "beta-note"))


@pytest.mark.parametrize("wrapper", UPDATES)
def test_interrupted_read_does_not_authorize_a_sandbox_write(write, monkeypatch, wrapper):
    sandbox(monkeypatch)
    code, writes = write_record(write, monkeypatch, wrapper, {}, read_exit=130)
    assert not writes and code == common.EXIT_POST_FINALIZE_FAILED


def test_cancelled_backup_for_an_undo_update_stops_the_sandbox_write(write, monkeypatch):
    sandbox(monkeypatch)
    write.operation_type = "revert"
    code, writes = write_record(write, monkeypatch, data_update, {}, read_exit=130)
    assert not writes and code == common.EXIT_POST_FINALIZE_FAILED


@pytest.mark.parametrize("wrapper", UPDATES)
@pytest.mark.parametrize("invalid", [{"success": False}, {"Name": {"error": "acme-private"}}])
def test_incomplete_record_in_a_successful_reply_is_not_a_backup(write, monkeypatch, wrapper, invalid):
    result = lookup(wrapper, {**OLD, **invalid})
    code, writes = write_record(write, monkeypatch, wrapper, result)
    assert not writes and code == common.EXIT_PRESNAP_FAILED_PROD


@pytest.mark.parametrize("wrapper", [data_update, data_bulk_update])
def test_empty_update_read_cannot_cover_a_row(write, monkeypatch, capsys, wrapper):
    code, writes = write_record(write, monkeypatch, wrapper, lookup(wrapper))
    assert not writes and code == common.EXIT_PRESNAP_FAILED_PROD
    assert "0/1" in capsys.readouterr().err


@pytest.mark.parametrize("wrapper", UPDATES)
def test_only_uncaptured_columns_are_named(write, monkeypatch, capsys, wrapper):
    result = lookup(wrapper, {"Id": A, "Key__c": "acme-key", "Name": None})
    code, writes = write_record(write, monkeypatch, wrapper, result)
    assert not writes and code == common.EXIT_PRESNAP_FAILED_PROD
    text = capsys.readouterr().err
    assert "Note__c" in text and "Name" not in text and "0/1" in text


@pytest.mark.parametrize("wrapper", [data_bulk_update, data_bulk_upsert])
def test_partial_backup_keeps_complete_rows_without_inventing_nulls(write, tmp_path, monkeypatch, capsys, wrapper):
    write.external_id = "Id"
    Path(write.file).write_text(f"Id,Name,Note__c\n{A},Acme,acme-note\n{B},Beta,beta-note\n", encoding="utf-8")

    def query(command, **kwargs):
        assert command[2] == "query"
        rows = [{"Id": A, "Name": "Acme"}, {"Id": B, "Name": "Beta", "Note__c": None}]
        return 0, json.dumps({"result": lookup(wrapper, *rows)}), ""

    monkeypatch.setattr(common, "run_sf_subprocess", query)
    assert wrapper.run(write) == common.EXIT_PRESNAP_FAILED_PROD
    text = capsys.readouterr().err
    assert "1/2" in text and "Note__c" in text and A not in text and B not in text
    payload = saved(tmp_path)["payload"]
    assert json.loads(Path(payload["before_json"]).read_text(encoding="utf-8"))["records"] == [
        {"Id": B, "Name": "Beta", "Note__c": None}]


@pytest.mark.parametrize("wrapper", UPDATES)
def test_null_old_value_is_a_complete_backup(write, tmp_path, monkeypatch, wrapper):
    code, writes = write_record(write, monkeypatch, wrapper, lookup(wrapper, OLD))
    assert len(writes) == 1 and code == 0
    snap = saved(tmp_path)
    assert snap["snapshot_status"] == "complete"
    payload = snap["payload"]
    row = payload.get("before_row") or json.loads(Path(payload["before_json"]).read_text(encoding="utf-8"))["records"][0]
    assert row["Name"] == OLD["Name"] and row["Note__c"] is None


@pytest.mark.parametrize("wrapper", [data_bulk_update, data_bulk_upsert])
def test_later_query_failure_keeps_only_the_verified_page(write, tmp_path, monkeypatch, capsys, wrapper):
    monkeypatch.setattr(wrapper, "PAGE_SIZE", 1)
    write.external_id = "Id"
    Path(write.file).write_text(f"Id,Name\n{A},Beta\n{B},Acme\n", encoding="utf-8")

    def query(command, **kwargs):
        assert command[1:3] == ["data", "query"]
        if B in command[command.index("--query") + 1]:
            return 1, "", "acme-private"
        return 0, json.dumps({"result": lookup(wrapper, OLD)}), ""

    monkeypatch.setattr(common, "run_sf_subprocess", query)
    assert wrapper.run(write) == common.EXIT_PRESNAP_FAILED_PROD
    text = capsys.readouterr().err
    assert "1/2" in text and "Name" in text and "acme-private" not in text
    payload = saved(tmp_path)["payload"]
    assert json.loads(Path(payload["before_json"]).read_text(encoding="utf-8"))["records"] == [
        {"Id": A, "Name": OLD["Name"]}]


@pytest.mark.parametrize("wrapper", [data_bulk_update, data_bulk_upsert])
def test_late_sandbox_success_does_not_replace_a_failed_bulk_backup(write, tmp_path, monkeypatch, capsys, wrapper):
    sandbox(monkeypatch)
    write.external_id = "Key__c"
    key, value = ("Key__c", "acme") if wrapper == data_bulk_upsert else ("Id", A)
    Path(write.file).write_text(f"{key},Name\n{value},Beta\n", encoding="utf-8")
    job = "750000000000001"

    def respond(command, **kwargs):
        if command[1:3] == ["data", "query"]:
            return 1, "", "acme-private"
        return 0, json.dumps({"result": {"id": job, "state": "InProgress"}}), ""

    monkeypatch.setattr(common, "run_sf_subprocess", respond)
    assert wrapper.run(write) == common.EXIT_IN_PROGRESS
    assert "warning" in capsys.readouterr().err
    folder = next(tmp_path.rglob("manifest.json")).parent
    (folder / "after_success.csv").write_text(f"sf__Id,sf__Created\n{A},true\n", encoding="utf-8")
    entry = {"queue_entry_id": "acme", "job_id": job, "retry_count": 1}
    post_deploy_polling._save_outcome(folder, manifest.load(folder), entry, "complete", True)
    snap = manifest.load(folder)
    assert snap["snapshot_status"] == "partial" and snap["mutation_succeeded"] is True


@pytest.mark.parametrize("wrapper", [data_upsert, data_bulk_upsert])
def test_confirmed_insert_needs_no_old_values(write, tmp_path, monkeypatch, wrapper):
    code, writes = write_record(write, monkeypatch, wrapper, lookup(wrapper), insert=True)
    assert len(writes) == 1 and code == 0
    assert saved(tmp_path)["snapshot_status"] == "complete"


@pytest.mark.parametrize("wrapper", [data_upsert, data_bulk_upsert])
@pytest.mark.parametrize("reply", [{"records": []}, {"done": True, "records": [], "totalSize": 1},
                                  {"done": True, "records": [], "totalSize": 0, "success": False}])
def test_unconfirmed_empty_lookup_does_not_prove_insert(write, monkeypatch, wrapper, reply):
    code, writes = write_record(write, monkeypatch, wrapper, reply, insert=True)
    assert not writes and code == common.EXIT_PRESNAP_FAILED_PROD


@pytest.mark.parametrize("wrapper", [data_bulk_update, data_bulk_upsert])
@pytest.mark.parametrize("extra", [{"name": "beta-private"}, {"attributes": {"type": "Contact"}}])
def test_wrong_or_ambiguous_bulk_record_cannot_supply_old_values(write, monkeypatch, wrapper, extra):
    code, writes = write_record(write, monkeypatch, wrapper, lookup(wrapper, {**OLD, **extra}))
    assert not writes and code == common.EXIT_PRESNAP_FAILED_PROD


STAMP = "2026-12-01T12:00:00.000+0000"
LATER = "2026-12-01T12:00:01.000+0000"
AUTOMATION = "005000000000001AAA"
MODIFIED = {"LastModifiedDate": STAMP, "LastModifiedById": AUTOMATION}


@pytest.mark.parametrize("after,now", [
    ({"SystemModstamp": STAMP}, {"SystemModstamp": LATER}),
    (MODIFIED, {"LastModifiedDate": LATER}),
    (MODIFIED, {"LastModifiedById": "005000000000002AAA"}),
    ({"SystemModstamp": STAMP}, {"Name": "beta-private"}),  # same second
])
def test_later_edit_to_creation_names_record_and_requires_existing_override(world, capsys, after, now):
    snap = created_snapshot({"Name": "Acme", **after})
    world.now = now
    assert world.preview(snap) == 0
    preview = capsys.readouterr().out
    assert world.undo(snap) == 50 and not world.commands
    refusal = capsys.readouterr().err
    for text in (preview, refusal):
        assert A in text and "--force" in text and "beta-private" not in text
    assert "data delete" not in preview
    assert world.undo(snap, force=True) == 0
    assert len(world.commands) == 1 and "delete" in world.commands[0]


@pytest.mark.parametrize("after", [None, {}, {"Name": "Acme"}, {"LastModifiedDate": STAMP},
                                   {"SystemModstamp": None}, {"SystemModstamp": ""}])
def test_no_saved_version_stops_automatic_deletion(world, capsys, after):
    world.now = {"Name": "Acme"} if after is None else {}
    assert world.undo(created_snapshot(after)) == 50 and not world.commands
    message = capsys.readouterr().err
    assert A in message and "check" in message.lower()


@pytest.mark.parametrize("now", [None, {"SystemModstamp": None}, {"SystemModstamp": ""}])
def test_unreadable_live_version_cannot_be_forced(world, capsys, now):
    world.now = now
    assert world.undo(created_snapshot({"SystemModstamp": STAMP}), force=True) == 50
    assert not world.commands
    message = capsys.readouterr().err
    assert A in message and "check" in message.lower()


@pytest.mark.parametrize("saved_row,now", [(None, {"Name": "Acme"}), (MODIFIED, None)])
def test_preview_does_not_offer_a_delete_command_without_a_comparison(world, capsys, saved_row, now):
    world.now = now
    assert world.preview(created_snapshot(saved_row)) == 0
    preview = capsys.readouterr().out
    assert A in preview and "check" in preview.lower() and "data delete" not in preview
    assert ("--force" in preview) is (now is not None)


@pytest.mark.parametrize("before", [{"LastViewedDate": None, "LastReferencedDate": None}, {}])
def test_opening_the_record_is_no_later_edit(world, before):
    # The message asks for a look at the record first; the org then stamps it as viewed.
    row = {"Id": A, "Name": "Acme", **MODIFIED}
    snap = created_snapshot({**row, **before})
    world.now = {**row, "LastViewedDate": "2026-12-28T17:00:00.000+0000", "LastReferencedDate": "2026-12-28T17:00:00.000+0000"}
    assert world.undo(snap) == 0 and "delete" in world.commands[0]


@pytest.mark.parametrize("selector, kind, name, same", [
    ("customfield:Account.Tier__c", "CustomField", "Account.Tier__c", True),
    ("Layout:Account-Account (Sample) Layout", "Layout", "Account-Account %28Sample%29 Layout", True),
    ("Layout:Account-Account %28Sample%29 Layout", "Layout", "Account-Account (Sample) Layout", True),
    ("CustomField:Account.*", "CustomField", "Account.Tier__c", True), ("Flow", "Flow", "Welcome", True),
    ("CustomField:Account.tier__c", "CustomField", "Account.Tier__c", False), ("Flow:A", "FlowDefinition", "A", False),
])
def test_a_selector_names_a_component_as_the_cli_reads_it(selector, kind, name, same):
    from jsc_revert.metadata_scope import matches_selector
    assert matches_selector(selector, kind, name) is same


def test_missing_saved_creation_reply_names_the_record_for_review(world, capsys):
    snap = created_snapshot(None)
    snap["phases"] = {"underlying_command": {"raw_artifact_paths": ["acme/underlying-result.json"]}}
    assert world.preview(snap) == 0
    preview = capsys.readouterr().out
    assert world.undo(snap, force=True) == 51 and not world.commands
    for text in (preview, capsys.readouterr().err):
        assert A in text and "underlying-result.json" in text and "data delete" not in text


@pytest.mark.parametrize("operation", ["data_undelete", "data_bulk_import", "data_record_import", "data_bulk_upsert"])
def test_no_automatic_delete_for_manual_recovery(world, operation):
    snap = created_snapshot({"SystemModstamp": STAMP})
    snap["operation_type"] = operation
    snap["payload"]["inserted_record_ids"] = [A, B]
    assert world.undo(snap, force=True) == 51 and not world.commands


@pytest.mark.parametrize("force,final_read,blocked", [
    (False, {}, False),
    (False, {"Id": A[:15]}, False),
    (False, {"LastModifiedDate": LATER}, True),
    (False, {"success": False}, True),
    (False, {"Name": "Beta", "name": "Acme"}, True),
    (True, {}, False),
    (True, {"LastModifiedDate": LATER}, True),
])
def test_create_undo_checks_the_final_read_even_after_same_second_automation(
        write, tmp_path, monkeypatch, capsys, force, final_read, blocked):
    row = {"Id": A, "Name": "Acme", "CreatedDate": STAMP, "CreatedById": "005000000000002AAA", **MODIFIED}
    calls = []

    def run(command, **kwargs):
        calls.append(command[2])
        result = {"id": A, "success": True} if command[2] == "create" else row
        return 0, json.dumps({"result": result}), ""

    monkeypatch.setattr(common, "run_sf_subprocess", run)
    assert data_create.run(write) == 0 and calls == ["create", "get"]
    snap = saved(tmp_path)
    assert snap["payload"]["after_row"] == row
    if force:
        row = {**row, "Name": "Beta"}
    capsys.readouterr()
    original = subprocess.run

    def child(command, **kwargs):
        # Exercise the real delete wrapper and inherited org lock in the child.
        # A second writer can edit Salesforce between the parent's check and this read.
        args = command[len(revert_planner._jsc_command()):]
        assert args[:2] == ["data", "delete"]
        current = {**row, **final_read}
        script = """
import json, sys
from jsc_revert import cli, manifest, org_detect
from jsc_revert.wrappers import _common as c
org_detect.resolve_org = lambda *a: org_detect.OrgInfo(**json.loads(sys.argv[1]))
manifest.get_sf_cli_version = lambda: 'offline'
def fake(command, **kwargs):
    if command[2] == 'get':
        return 0, json.dumps({'result': json.loads(sys.argv[2])}), ''
    assert command[2] == 'delete'
    print('submitted deletion')
    return 0, '{"result":{"success":true}}', ''
c.run_sf_subprocess = fake
sys.exit(cli.main(sys.argv[3:]))
"""
        argv = [sys.executable, "-c", script, json.dumps(org_detect.resolve_org("acme")._asdict()),
                json.dumps(current), *args]
        return original(revert_executor._direct_interpreter(argv, kwargs["env"]), **kwargs)

    monkeypatch.setattr(subprocess, "run", child)
    code = revert_executor.execute_revert(snap["snapshot_id"], "acme", force_ack=force)
    output = capsys.readouterr()
    assert code == (50 if blocked else 0), output.err
    assert ("submitted deletion" in output.out) is not blocked
    if blocked:
        assert A in output.err


def legacy(folder, name):
    """Manifests from the 2.0.0a29 wrappers at b1a804b with fake reads and writes.

    Only the temporary folder name was replaced to let each test move its bundle.
    """
    raw = Path(__file__).with_name("backup_a29.json").read_text(encoding="utf-8")
    snap = json.loads(raw)[name]
    text = json.dumps(snap).replace("@snapshot@", json.dumps(folder.as_posix())[1:-1])
    (folder / "manifest.json").write_text(text, encoding="utf-8")
    (folder / "underlying-result.json").write_text(json.dumps({
        "result": {"id": JOB if name == "deploy" else A, "success": True}}), encoding="utf-8")
    if name == "deploy":
        flow = folder / "metadata-before" / "flows" / "Acme.flow-meta.xml"
        flow.parent.mkdir(parents=True)
        flow.write_text("<Flow/>", encoding="utf-8")
    return manifest.load(folder)


@pytest.mark.parametrize("name,expected", [("deploy", "--source-dir"), ("update", "Name=Acme")])
def test_a29_backup_still_builds_a_scoped_restore(tmp_path, name, expected):
    snap = legacy(tmp_path, name)
    assert revert_capabilities.effective_capabilities(snap)["automatic_revertible"] is True
    assert expected in revert_planner.build_revert_command(snap, tmp_path)


def test_failed_pre_phase_in_an_old_bundle_overrides_the_stored_promise(tmp_path):
    snap = legacy(tmp_path, "deploy")
    snap["phases"]["pre_snapshot"]["status"] = "failed"
    assert not revert_capabilities.effective_capabilities(snap)["automatic_revertible"]
    assert revert_planner.build_revert_command(snap, tmp_path) is None


@pytest.mark.parametrize("problem", [{"status": "PartialSuccess"}, {"messages": [{"problem": "acme private"}]},
                                    {"files": [{**FLOW, "state": "Failed"}]}])
def test_old_retrieve_reply_can_contradict_the_saved_success(tmp_path, problem):
    snap = legacy(tmp_path, "deploy")
    reply = {"result": {"status": "Succeeded", "files": [FLOW], **problem}}
    (tmp_path / "metadata-before" / ".retrieve-result.json").write_text(json.dumps(reply), encoding="utf-8")
    assert revert_planner.build_revert_command(snap, tmp_path) is None


@pytest.mark.parametrize("name", ["create", "incomplete"])
def test_a29_creation_with_and_without_a_saved_reference(tmp_path, world, capsys, name):
    snap = legacy(tmp_path, name)
    world.now = {"Name": "Beta", "SystemModstamp": STAMP}
    if name == "create":
        assert world.undo(snap) == 0 and len(world.commands) == 1
    else:
        assert world.undo(snap) == 50 and not world.commands
        assert A in capsys.readouterr().err


@pytest.mark.parametrize("key,rows", [
    ("Id", [{"Id": A, "Name": "Acme"}]),
    ("Key__c", [{"Id": A, "Key__c": "acme", "Name": "Acme"}]),
])
def test_bulk_upsert_cannot_guess_an_insert_for_a_missing_row(write, monkeypatch, key, rows):
    write.external_id = key
    first, second = (A, B) if key == "Id" else ("acme", "beta")
    Path(write.file).write_text(f"{key},Name\n{first},Acme\n{second},Beta\n", encoding="utf-8")
    calls = []

    def reply(command, **kwargs):
        calls.append(command[2])
        result = {"records": rows}
        if key == "Id":
            result.update(done=True, totalSize=1)  # Only a blank Salesforce Id can mean insert.
        return 0, json.dumps({"result": result}), ""

    monkeypatch.setattr(common, "run_sf_subprocess", reply)
    assert data_bulk_upsert.run(write) == common.EXIT_PRESNAP_FAILED_PROD
    assert calls == ["query"]


@pytest.mark.parametrize("reversed_ids", [False, True])
def test_confirmed_mixed_upsert_still_checks_each_outcome(write, tmp_path, monkeypatch, reversed_ids):
    write.external_id = "Key__c"
    Path(write.file).write_text("Key__c,Name\nacme-key,Beta\nbeta-key,Acme\n", encoding="utf-8")
    calls = []

    def reply(command, **kwargs):
        calls.append(command[2])
        if command[2] == "query":
            result = lookup(data_bulk_upsert, OLD)
        elif command[2] == "upsert":
            result = {"id": "750000000000001", "numberRecordsProcessed": 2, "numberRecordsFailed": 0}
        else:
            path = Path(kwargs["cwd"]) / "success.csv"
            update, insert = (B, A) if reversed_ids else (A, B)
            path.write_text(f"sf__Id,sf__Created\n{update},false\n{insert},true\n", encoding="utf-8")
            result = {"successFilePath": str(path)}
        return 0, json.dumps({"result": result}), ""

    monkeypatch.setattr(common, "run_sf_subprocess", reply)
    assert data_bulk_upsert.run(write) == (common.EXIT_POST_FINALIZE_FAILED if reversed_ids else 0)
    assert calls == ["query", "upsert", "bulk"]
    snap = saved(tmp_path)
    assert snap["snapshot_status"] == ("partial" if reversed_ids else "complete")
    assert snap["payload"]["before_record_count"] == 1
