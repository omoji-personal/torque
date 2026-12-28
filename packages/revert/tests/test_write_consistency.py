"""Submitted rows and completed operations must agree with the saved evidence."""
import json
from argparse import Namespace
from pathlib import Path

import pytest

from jsc_revert import cli, org_detect, snapshot_pre, stale_detector
from jsc_revert.wrappers import (
    _common as common, data_bulk_delete, data_bulk_import, data_bulk_update, data_bulk_upsert,
    data_create, data_delete, data_import, data_undelete, data_update, data_upsert,
    deploy, package_install, package_uninstall,
)

A, B = "001000000000001AAA", "001000000000002AAA"


@pytest.fixture
def write(tmp_path, monkeypatch):
    monkeypatch.setenv("TORQUE_ORG_LOCK_DIR", str(tmp_path / "locks"))
    monkeypatch.setenv("JSC_REVERT_DIR", str(tmp_path / "store"))
    org = org_detect.OrgInfo("acme", "00D000000000001EAA", "00D000000000001",
                             False, "https://example.com", "https://example.com", "production")
    monkeypatch.setattr(org_detect, "resolve_org", lambda *a, **kw: org)
    monkeypatch.setattr(common.mf, "get_sf_cli_version", lambda: "offline")
    monkeypatch.setattr(common, "auto_enqueue_if_pending", lambda *a: None)
    return Namespace(target_org="acme", sobject="Account", record_id=A, values="Name=Acme",
                     use_tooling_api=False, external_id="Key__c=acme", package="04t000000000001",
                     file=str(tmp_path / "rows.csv"), hard_delete=True)


def saved(tmp_path):
    [file] = tmp_path.rglob("manifest.json")
    return json.loads(file.read_text(encoding="utf-8"))


@pytest.mark.parametrize("module", [data_bulk_delete, data_bulk_update, data_bulk_upsert])
def test_export_replaced_during_capture_is_never_submitted(module, write, monkeypatch):
    source = Path(write.file)
    write.external_id = "Id"
    original = f"Id\r\n{A}\r\n".encode()
    source.write_bytes(original)
    sent = []

    def submit(command, **kwargs):
        if command[1:3] == ["sobject", "describe"]:
            return 0, '{"result":{"fields":[{"name":"Id"}]}}', ""
        if command[1:3] == ["data", "query"]:
            source.write_bytes(f"Id\n{B}\n".encode())
            return 0, json.dumps({"result": {"records": [{"Id": A}], "done": True, "totalSize": 1}}), ""
        if command[1:4] == ["data", "bulk", "results"]:
            return 0, "{}", ""
        sent.append(Path(command[command.index("--file") + 1]).read_bytes())
        return 0, '{"result":{"id":"750000000000001","numberRecordsProcessed":1,"numberRecordsFailed":0}}', ""

    monkeypatch.setattr(common, "run_sf_subprocess", submit)
    assert module.run(write) == 0
    assert sent == [original]
    assert B in source.read_text(encoding="utf-8")


@pytest.mark.parametrize("row", [{}, {"Id": B}, None])
def test_delete_requires_the_requested_record(row, write, monkeypatch):
    response = {"status": 0}
    if row is not None:
        response["result"] = row
    calls = []

    def submit(command, **kwargs):
        calls.append(command[2])
        return 0, json.dumps(response), ""

    monkeypatch.setattr(common, "run_sf_subprocess", submit)
    assert data_delete.run(write) == common.EXIT_PRESNAP_FAILED_PROD
    assert calls == ["get"]


@pytest.mark.parametrize("result", [{"done": False, "totalSize": 1, "records": []},
                                    {"done": True, "totalSize": 1, "records": []}, {}])
def test_unfinished_bulk_query_is_not_an_insert(tmp_path, monkeypatch, result):
    monkeypatch.setattr(common, "run_sf_subprocess", lambda *a, **k: (0, json.dumps({"result": result}), ""))
    assert data_bulk_upsert._query_by_ext_ids_tagged(
        "acme", "Account", "Key__c", ["a"], ["Key__c"], tmp_path / "before.csv") == ("error", 0)


def test_component_retrieve_failure_stops_production_deployment(tmp_path, monkeypatch, write):
    row = {"type": "Flow", "fullName": "Acme", "state": "Failed", "error": "Access denied"}
    files = snapshot_pre.classify_retrieve_result({"result": {"files": [row]}}, tmp_path)
    assert files[0].state == "retrieve_failed"
    retrieval = snapshot_pre.RetrieveResult("Succeeded", files, tmp_path / "result.json")
    monkeypatch.setattr(snapshot_pre, "run_pre_snapshot_retrieve", lambda *a, **k: retrieval)
    monkeypatch.setattr(common, "run_sf_subprocess", lambda *a, **k: pytest.fail("submitted deploy"))
    args = cli.build_parser().parse_args(["deploy", "-o", "acme", "--metadata", "Flow:Acme"])
    assert deploy.run(args) == common.EXIT_PRESNAP_FAILED_PROD
    assert saved(tmp_path)["phases"]["pre_snapshot"]["status"] == "failed"


def test_two_copies_of_one_record_do_not_cover_two_rows(tmp_path, monkeypatch):
    data = {"result": {"done": True, "totalSize": 2, "records": [{"Id": A}, {"Id": A}]}}
    monkeypatch.setattr(common, "run_sf_subprocess", lambda *a, **k: (0, json.dumps(data), ""))
    # One of two: production stops on the short count, a sandbox keeps the row it has.
    assert data_bulk_update._bulk_query_before("acme", "Account", [A, B], ["Id"], tmp_path / "before.csv") == 1


def test_a_record_that_is_gone_does_not_cost_the_backup_of_the_others(tmp_path, monkeypatch):
    data = {"result": {"done": True, "totalSize": 1, "records": [{"Id": B, "Name": "Before"}]}}
    monkeypatch.setattr(common, "run_sf_subprocess", lambda *a, **k: (0, json.dumps(data), ""))
    before = tmp_path / "before.csv"
    assert data_bulk_update._bulk_query_before("acme", "Account", [A, B], ["Id", "Name"], before) == 1
    assert "Before" in before.read_text(encoding="utf-8") and before.with_suffix(".json").is_file()


def test_a_record_nobody_asked_for_is_not_counted(tmp_path, monkeypatch):
    data = {"result": {"done": True, "totalSize": 1, "records": [{"Id": B}]}}
    monkeypatch.setattr(common, "run_sf_subprocess", lambda *a, **k: (0, json.dumps(data), ""))
    assert data_bulk_update._bulk_query_before("acme", "Account", [A], ["Id"], tmp_path / "before.csv") == 0


def test_short_bulk_update_records_an_incomplete_backup(write, monkeypatch, tmp_path):
    Path(write.file).write_text(f"Id,Name\n{A},Acme\n{B},Beta\n", encoding="utf-8")

    def respond(command, **kwargs):
        assert command[1:3] == ["data", "query"]
        result = {"records": [{"Id": A, "Name": "Acme"}], "done": True, "totalSize": 1}
        return 0, json.dumps({"result": result}), ""

    monkeypatch.setattr(common, "run_sf_subprocess", respond)
    assert data_bulk_update.run(write) == common.EXIT_PRESNAP_FAILED_PROD
    row = saved(tmp_path)
    assert row["payload"]["before_record_count"] == 1
    assert row["phases"]["pre_snapshot"]["status"] == "partial"


@pytest.mark.parametrize("lookup_failed", [True, False])
def test_sandbox_bulk_upsert_distinguishes_failed_lookup_from_no_match(
        write, monkeypatch, tmp_path, capsys, lookup_failed):
    org = org_detect.resolve_org("acme")._replace(detected_org_type="sandbox", is_sandbox=True)
    monkeypatch.setattr(org_detect, "resolve_org", lambda *a: org)
    write.external_id = "Key__c"
    Path(write.file).write_text("Key__c,Name\nacme,Beta\n", encoding="utf-8")
    sent = []

    def respond(command, **kwargs):
        if command[1:3] == ["data", "query"]:
            return (1, "", "error") if lookup_failed else (0, '{"result":{"records":[],"done":true}}', "")
        if command[1:4] == ["data", "bulk", "results"]:
            return 0, "{}", ""
        sent.append(command[1:4])
        return 0, '{"result":{"id":"750000000000001","numberRecordsProcessed":1,"numberRecordsFailed":0}}', ""

    monkeypatch.setattr(common, "run_sf_subprocess", respond)
    code = data_bulk_upsert.run(write)
    assert sent == [["data", "upsert", "bulk"]]
    row = saved(tmp_path)
    assert row["phases"]["underlying_command"]["status"] == "complete"
    assert ("warning" in capsys.readouterr().err.lower()) is lookup_failed
    assert row["snapshot_status"] == ("partial" if lookup_failed else "complete")
    assert code == (common.EXIT_PRESNAP_FAILED_SANDBOX if lookup_failed else common.EXIT_SUCCESS)


@pytest.mark.parametrize("module", [data_create, data_delete])
def test_timeout_after_submission_is_inconclusive(module, write, monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(data_delete, "_get_record", lambda *a: {"Id": A})
    monkeypatch.setattr(common, "run_sf_subprocess", lambda *a, **k: (-1, "", "TIMEOUT after 600s"))
    assert module.run(write) == common.EXIT_POST_FINALIZE_FAILED
    assert saved(tmp_path)["snapshot_status"] == "partial"
    assert "retry" in capsys.readouterr().err.lower()


@pytest.mark.parametrize("module", [data_create, data_delete])
@pytest.mark.parametrize("code", [-15, -2, None])
def test_interrupted_record_command_is_distinct_from_missing_cli(module, write, monkeypatch, tmp_path, capsys, code):
    from subprocess import CompletedProcess

    def run(cmd, **kwargs):
        if code is None:
            raise FileNotFoundError("missing program")
        return CompletedProcess(cmd, code, '{"partial":', "")

    monkeypatch.setattr(data_delete, "_get_record", lambda *a: {"Id": A})
    monkeypatch.setattr(common.tool_launch, "run", run)
    outcome = module.run(write)
    manifest = saved(tmp_path)
    if code is None:
        assert outcome == common.EXIT_UNDERLYING_FAILED
        assert manifest["snapshot_status"] == "failed"
    else:
        assert outcome == common.EXIT_POST_FINALIZE_FAILED
        assert manifest["snapshot_status"] == "partial" and manifest["mutation_succeeded"] is None
        assert "inspect the target" in capsys.readouterr().err.lower()
        assert (next(tmp_path.rglob("manifest.json")).parent / "underlying-result.json").read_text() == '{"partial":'


@pytest.mark.parametrize("module", [data_create, data_delete, data_update, data_upsert])
@pytest.mark.parametrize("code", [130, 137, 143, 3221225786, -2, -15, None])
def test_interrupted_write_saves_partial_and_releases_org(module, code, write, monkeypatch, tmp_path, capsys):
    lock = common.org_sequence.org_lock_path("00D000000000001")
    monkeypatch.setattr(data_delete, "_get_record", lambda *a: {"Id": A})
    monkeypatch.setattr(data_update, "_query_record", lambda *a: {"Id": A})
    monkeypatch.setattr(data_upsert, "_query_by_external_id_tagged", lambda *a: ("found", {"Id": A}, A))
    calls = []

    def submit(command, **kw):
        assert lock.is_file()
        calls.append(command)
        if code is None:
            raise KeyboardInterrupt
        return code, '{"result":{"success":true}}', ""

    monkeypatch.setattr(common, "run_sf_subprocess", submit)
    try:
        outcome = module.run(write)
    except KeyboardInterrupt:
        pytest.fail("Ctrl+C escaped without recording the outcome")
    assert len(calls) == 1 and not lock.exists()
    assert outcome == common.EXIT_POST_FINALIZE_FAILED
    row = saved(tmp_path)
    assert row["snapshot_status"] == "partial" and row["mutation_succeeded"] is None
    phase = row["phases"]["underlying_command"]
    assert phase["status"] == "partial" and "retry" in phase["error"].lower()
    assert row["phases"]["post_finalize"]["status"] == "partial"
    if code is not None:
        assert phase["exit_code"] == code and Path(phase["raw_artifact_paths"][0]).is_file()
    shown = capsys.readouterr()
    assert "inspect the target" in shown.err.lower() and "retry" in shown.err.lower()
    assert not shown.out and "success" not in shown.err.lower() and "succeeded" not in shown.err.lower()


@pytest.mark.parametrize("module", [data_delete, data_update, data_upsert])
@pytest.mark.parametrize("code", [130, None])
def test_interrupted_initial_read_never_sends_a_sandbox_write(module, code, write, monkeypatch, tmp_path, capsys):
    org = org_detect.resolve_org("acme")._replace(detected_org_type="sandbox", is_sandbox=True)
    monkeypatch.setattr(org_detect, "resolve_org", lambda *a: org)
    calls = []

    def interrupt(command, **kw):
        calls.append(command[1:3])
        if code is None:
            raise KeyboardInterrupt
        return code, "", ""

    monkeypatch.setattr(common, "run_sf_subprocess", interrupt)
    try:
        result = module.run(write)
    except KeyboardInterrupt:
        pytest.fail("Ctrl+C escaped during the initial lookup")
    assert calls == [["data", "query" if module is data_upsert else "get"]]
    assert result == common.EXIT_POST_FINALIZE_FAILED
    row = saved(tmp_path)
    assert row["snapshot_status"] == row["phases"]["pre_snapshot"]["status"] == "partial"
    assert not common.org_sequence.org_lock_path("00D000000000001").exists()
    shown = capsys.readouterr().err.lower()
    assert "inspect the target" in shown and "retry" in shown and "no write" in shown


@pytest.mark.parametrize("module", [data_create, data_update, data_upsert])
@pytest.mark.parametrize("code", [143, None])
def test_ctrl_c_during_readback_cannot_print_success(module, code, write, monkeypatch, tmp_path, capsys):
    result = {"success": True, "id": A}
    if module is data_upsert:
        monkeypatch.setattr(module, "_query_by_external_id_tagged", lambda *a: ("found", {"Id": A}, A))
        result = {"statusCode": 200, "body": [{**result, "created": False}]}
    writes = []

    def respond(command, **kw):
        if command[1:3] == ["data", "get"]:
            if not writes:
                return 0, json.dumps({"result": {"Id": A}}), ""
            if code is None:
                raise KeyboardInterrupt
            return code, "", ""
        writes.append(command)
        return 0, json.dumps({"result": result}), ""

    monkeypatch.setattr(common, "run_sf_subprocess", respond)
    try:
        assert module.run(write) == common.EXIT_POST_FINALIZE_FAILED
    except KeyboardInterrupt:
        pytest.fail("Ctrl+C during readback escaped without advice")
    row = saved(tmp_path)
    assert len(writes) == 1 and row["snapshot_status"] == "partial"
    assert row["mutation_succeeded"] is True and row["phases"]["post_finalize"]["status"] == "partial"
    assert not common.org_sequence.org_lock_path("00D000000000001").exists()
    shown = capsys.readouterr()
    assert not shown.out and "inspect the target org" in shown.err.lower()
    assert "retry" in shown.err.lower() and "succeeded" not in shown.err.lower() and "created:" not in shown.err


@pytest.mark.parametrize("prior", [("found", {"Id": A}, A), ("not_found", None, None)])
def test_upsert_identifies_a_reassigned_external_key(write, monkeypatch, tmp_path, prior):
    monkeypatch.setattr(data_upsert, "_query_by_external_id_tagged", lambda *a: prior)
    monkeypatch.setattr(data_upsert, "_query_record_by_id", lambda *a: {"Id": B})
    result = {"statusCode": 200, "body": [{"success": True, "id": B, "created": False}]}
    monkeypatch.setattr(common, "run_sf_subprocess", lambda *a, **k: (0, json.dumps({"result": result}), ""))
    assert data_upsert.run(write) != 0
    row = saved(tmp_path)
    assert row["snapshot_status"] == "partial" and row["mutation_succeeded"] is True
    advice = row["revert_capabilities"]["manual_recovery_path"]
    assert "same record" in advice and "after_record_id" in advice


def test_upsert_can_confirm_an_update_with_both_id_lengths(write, monkeypatch, tmp_path):
    def answer(command, **kwargs):
        if command[1:3] == ["data", "query"]:
            result = {"done": True, "totalSize": 1, "records": [{"Id": B[:15], "Name": "Before"}]}
        elif command[1:3] == ["data", "get"]:
            result = {"Id": B, "Name": "After"}
        else:
            assert command[1:4] == ["api", "request", "rest"]
            result = {"statusCode": 200, "body": [{"success": True, "id": B, "created": False}]}
        return 0, json.dumps({"result": result}), ""

    monkeypatch.setattr(common, "run_sf_subprocess", answer)
    assert data_upsert.run(write) == 0
    row = saved(tmp_path)
    assert row["snapshot_status"] == "complete" and row["payload"]["upsert_mode"] == "update"


def test_omitted_current_field_cannot_be_treated_as_null(monkeypatch):
    payload = {"before_row": {"Id": A, "Phone": "123"}, "after_row": {"Id": A, "Phone": None},
               "record_id": A, "object_api_name": "Account", "fields_updated": ["Phone"]}
    monkeypatch.setattr(data_update, "_query_record", lambda *a: {"Id": A})
    may_force, problem = stale_detector.record_changes({"payload": payload}, "acme")
    assert not may_force and "Phone" in problem


@pytest.mark.parametrize("row", [None, {}, {"Id": B}])
def test_undelete_requires_a_matching_read_back(write, monkeypatch, tmp_path, capsys, row):
    monkeypatch.setattr(common, "run_sf_subprocess", lambda *a, **k: (0, '{"result":{"success":true}}', ""))
    monkeypatch.setattr(data_undelete, "_get_record", lambda *a: row)
    assert data_undelete.run(write) != 0
    assert "undeleted:" not in capsys.readouterr().err
    assert saved(tmp_path)["snapshot_status"] == "partial"


@pytest.mark.parametrize("module,state,code", [(package_install, "IN_PROGRESS", 0),
                                               (package_install, "QUEUED", 1),
                                               (package_uninstall, "InProgress", 0)])
def test_pending_package_operations_return_in_progress(module, state, code, write, monkeypatch):
    def run(command, **kwargs):
        if command[2] == "installed":
            return 0, '{"result":[]}', ""
        return code, json.dumps({"result": {"Id": "0Hf000000000001", "Status": state}}), ""
    monkeypatch.setattr(common, "run_sf_subprocess", run)
    assert module.run(write) == common.EXIT_IN_PROGRESS


@pytest.mark.parametrize("module", [package_install, package_uninstall])
@pytest.mark.parametrize("reply", ['{"result":null}', '{}', '{', '[]', '{"result":[]}',
                                   '{"result":{"Status":"other"}}', '{"result":{"Status":5}}'])
def test_package_without_known_status_is_inconclusive(module, reply, write, monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(common, "installed_packages", lambda *a: [])
    monkeypatch.setattr(common, "run_sf_subprocess", lambda *a, **kw: (0, reply, ""))
    assert module.run(write) == common.EXIT_POST_FINALIZE_FAILED
    row = saved(tmp_path)
    assert row["snapshot_status"] == "partial"
    assert row["phases"]["underlying_command"]["status"] == "partial"
    assert "unknown" in capsys.readouterr().err.lower()


@pytest.mark.parametrize("state,expected", [
    ("SUCCESS", "complete"), ("Success", "complete"), ("Succeeded", "complete"),
    (" In Progress ", "pending_finalize_required"), ("In-ProGress", "pending_finalize_required"),
    ("IN_PROGRESS", "pending_finalize_required"), ("Unknown", "pending_finalize_required"),
    (" E_r-r Or ", "failed"), ("CANCELLED", "failed"), ("successful-looking", "partial"),
])
def test_package_status_spellings(state, expected):
    assert common.package_outcome(state, 0) == expected


@pytest.mark.parametrize("module,key", [(package_install, "newly_installed"), (package_uninstall, "uninstalled")])
def test_missing_package_list_cannot_show_a_difference(module, key, tmp_path, write, monkeypatch):
    missing = (1, "", "timeout")
    present = (0, '{"result":[{"Id":"033000000000001"}]}', "")
    responses = iter([missing, present] if module is package_install else [present, missing])

    def run(command, **kwargs):
        return next(responses) if command[2] == "installed" else (0, '{"result":{"Status":"SUCCESS"}}', "")

    monkeypatch.setattr(common, "run_sf_subprocess", run)
    assert module.run(write) == common.EXIT_POST_FINALIZE_FAILED
    row = saved(tmp_path)
    assert row["snapshot_status"] == "partial"
    assert row["payload"][key] is None
    missing_count = "before_installed_count" if module is package_install else "after_installed_count"
    assert row["payload"][missing_count] is None
    assert row["phases"]["pre_snapshot" if module is package_install else "post_finalize"]["status"] != "complete"


def test_bulk_delete_reads_excel_ids(tmp_path):
    path = tmp_path / "ids.csv"
    path.write_bytes(f"Id\r\n{A}\r\n".encode("utf-8-sig"))
    assert data_bulk_delete._ids_from_csv(path) == [A]


def test_tree_results_group_by_object():
    data = {"result": [{"type": "Account", "refId": f"AccountRef{i}", "id": rid} for i, rid in enumerate([A, B])]}
    assert data_import._extract_inserted_ids(json.dumps(data)) == ([A, B], {"Account": [A, B]})


def test_bulk_import_uses_the_counted_copy(write, monkeypatch):
    source = Path(write.file)
    source.write_bytes(b"Name\r\nAcme\r\n")
    count = data_bulk_import._csv_row_count
    sent = []

    def replace(path):
        rows = count(path)
        source.write_bytes(b"Name\nBeta\n")
        return rows

    def submit(command, **kwargs):
        if "--file" in command:
            sent.append(Path(command[command.index("--file") + 1]).read_bytes())
        return 0, '{"result":{"id":"750000000000001","numberRecordsProcessed":1,"numberRecordsFailed":0}}', ""

    monkeypatch.setattr(data_bulk_import, "_csv_row_count", replace)
    monkeypatch.setattr(common, "run_sf_subprocess", submit)
    assert data_bulk_import.run(write) == 0
    assert sent == [b"Name\r\nAcme\r\n"]


@pytest.mark.parametrize("module", [package_install, package_uninstall])
def test_failed_package_request_cannot_return_success(module, write, monkeypatch, tmp_path):
    def run(command, **kwargs):
        if command[2] == "installed":
            return 0, '{"result":[]}', ""
        return 0, '{"result":{"Status":"Failed"}}', ""

    monkeypatch.setattr(common, "run_sf_subprocess", run)
    assert module.run(write) == common.EXIT_UNDERLYING_FAILED
    assert saved(tmp_path)["snapshot_status"] == "failed"


@pytest.mark.parametrize("reply,code,expected", [
    ({"status": 1, "name": "InvalidId", "message": "acme is not a package version"}, 1, "failed"),
    ({"status": 1, "name": "InvalidId", "message": "acme is not a package version"}, 130, "partial"),
    ({"status": 1, "result": {}}, 1, "partial"),
])
def test_a_refused_package_request_failed_and_is_not_unknown(reply, code, expected):
    assert common.package_request(json.dumps(reply), code)[2] == expected


def test_a_lookup_that_only_timed_out_is_a_missing_answer(monkeypatch):
    class Active:
        def get(self):
            return Namespace(operation_type="data_record_update")
    monkeypatch.setattr(common, "_ACTIVE_WRAPPER", Active())
    common.check_record_read(-1, "TIMEOUT after 30s")
    with pytest.raises(common.RecordReadInterrupted):
        common.check_record_read(130, "")
