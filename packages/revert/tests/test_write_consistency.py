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
from jsc_revert.wrappers._common import auto_enqueue_if_pending

A, B = "001000000000001AAA", "001000000000002AAA"
JOB = "750000000000001"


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


def bulk_submission(processed=1):
    result = {"id": JOB, "numberRecordsProcessed": processed, "numberRecordsFailed": 0}
    return 0, json.dumps({"status": 0, "result": result}), ""


def success_file(command, kwargs, rows, *, processed=1, encoding="utf-8"):
    """The successful rows `sf data bulk results` saves for a finished job."""
    assert command == ["sf", "data", "bulk", "results", "--job-id", JOB, "--target-org", "acme", "--json"]
    assert kwargs["timeout_seconds"] == 120
    path = Path(kwargs["cwd"]) / "success.csv"
    assert (path.parent / "input.csv").is_file()
    result = {"jobId": JOB, "state": "JobComplete", "numberRecordsProcessed": processed, "numberRecordsFailed": 0}
    if rows is not None:
        path.write_text("sf__Id,sf__Created\n" + rows, encoding=encoding)
        result["successFilePath"] = str(path)
    return 0, json.dumps({"status": 0, "result": result}), ""


def submitted_csv(command, operation, line_ending, external_id=None):
    path = Path(command[command.index("--file") + 1])
    assert path.name == "input.csv"
    expected = ["sf", "data", operation, "bulk", "--target-org", "acme", "--sobject", "Account"]
    if external_id:
        expected += ["--external-id", external_id]
    expected += ["--file", str(path), "--line-ending", line_ending, "--wait", "30", "--json"]
    if operation == "delete":
        expected.append("--hard-delete")
    assert command == expected
    return path.read_bytes()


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
            assert module is data_bulk_delete
            assert command == ["sf", "sobject", "describe", "--target-org", "acme", "--sobject", "Account", "--json"]
            fields = [{"name": name, "deprecatedAndHidden": False} for name in ("Id", "Name")]
            return 0, json.dumps({"status": 0, "result": {"fields": fields}}), ""
        if command[1:3] == ["data", "query"]:
            columns = "Id,Name" if module is data_bulk_delete else "Id"
            assert command == ["sf", "data", "query", "--target-org", "acme", "--query",
                               f"SELECT {columns} FROM Account WHERE Id IN ('{A}')", "--json"]
            source.write_bytes(f"Id\n{B}\n".encode())
            row = {"Id": A, "Name": "Acme"} if module is data_bulk_delete else {"Id": A}
            return 0, json.dumps({"status": 0, "result": {"records": [row], "done": True, "totalSize": 1}}), ""
        if command[1:4] == ["data", "bulk", "results"]:
            assert module is data_bulk_upsert
            return success_file(command, kwargs, f"{A},false\n")
        operation = {data_bulk_delete: "delete", data_bulk_update: "update", data_bulk_upsert: "upsert"}[module]
        sent.append(submitted_csv(command, operation, "CRLF", "Id" if module is data_bulk_upsert else None))
        return bulk_submission()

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


@pytest.mark.parametrize("asked,found,answer", [
    (["ACME-01"], ["acme-01"], ("ok", 1)), (["ACME-01", "acme-01"], ["acme-01", "ACME-01"], ("ok", 2)),
    (["ACME-01"], ["acme-01", "ACME-01"], ("error", 1)), (["ACME-01"], ["acme-02"], ("error", 0)),
    (["ACME-01", "acme-01"], ["Acme-01"], ("error", 0)),
    (["acme-01", "ACME-01"], ["ACME-01", "Acme-01"], ("error", 1)),
    (["ACME-01", "acme-01"], ["Acme-01", "acme-01"], ("error", 1)),
])
def test_an_external_id_is_found_in_any_case(tmp_path, monkeypatch, asked, found, answer):
    rows = [{"Id": record_id, "Key__c": key} for record_id, key in zip((A, B), found)]
    reply = {"status": 0, "result": {"done": True, "totalSize": len(rows), "records": rows}}

    def query(command, **kwargs):
        keys = ",".join(f"'{key}'" for key in asked)
        assert command == ["sf", "data", "query", "--target-org", "acme", "--query",
                           f"SELECT Id,Key__c FROM Account WHERE Key__c IN ({keys})", "--json"]
        return 0, json.dumps(reply), ""

    monkeypatch.setattr(common, "run_sf_subprocess", query)
    before = tmp_path / "before.csv"
    assert data_bulk_upsert._query_by_ext_ids_tagged(
        "acme", "Account", "Key__c", asked, ["Key__c"], before) == answer
    if len(asked) == 2 and answer[1]:
        assert json.loads(before.with_suffix(".json").read_bytes())["records"] == [
            row for row in rows if row["Key__c"] in asked]


@pytest.mark.parametrize("keys,answer", [
    (["ACME", "acme"], ("error", 0)), (["ACME", "ACME"], ("ok", 1)),
])
def test_query_batches_do_not_disambiguate_an_external_id(tmp_path, monkeypatch, keys, answer):
    monkeypatch.setattr(data_bulk_upsert, "PAGE_SIZE", 1)
    seen = []

    def query(command, **kwargs):
        key = keys[len(seen)]
        assert command == ["sf", "data", "query", "--target-org", "acme", "--query",
                           f"SELECT Id,Key__c FROM Account WHERE Key__c IN ('{key}')", "--json"]
        seen.append(key)
        result = {"records": [{"Id": A, "Key__c": "Acme"}], "done": True, "totalSize": 1}
        return 0, json.dumps({"status": 0, "result": result}), ""

    monkeypatch.setattr(common, "run_sf_subprocess", query)
    assert data_bulk_upsert._query_by_ext_ids_tagged(
        "acme", "Account", "Key__c", keys, ["Key__c"], tmp_path / "before.csv") == answer
    assert seen == keys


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
    Path(write.file).write_bytes(b"Key__c,Name\nacme,Beta\n")
    sent = []

    def respond(command, **kwargs):
        if command[1:3] == ["data", "query"]:
            assert command == ["sf", "data", "query", "--target-org", "acme", "--query",
                               "SELECT Id,Key__c,Name FROM Account WHERE Key__c IN ('acme')", "--json"]
            if lookup_failed:
                return 1, '{"status":1,"name":"REQUEST_LIMIT_EXCEEDED"}', "error"
            return 0, '{"status":0,"result":{"records":[],"done":true,"totalSize":0}}', ""
        if command[1:4] == ["data", "bulk", "results"]:
            return success_file(command, kwargs, f"{A},true\n")
        assert submitted_csv(command, "upsert", "LF", "Key__c") == Path(write.file).read_bytes()
        sent.append(command[1:4])
        return bulk_submission()

    monkeypatch.setattr(common, "run_sf_subprocess", respond)
    code = data_bulk_upsert.run(write)
    assert sent == [["data", "upsert", "bulk"]]
    row = saved(tmp_path)
    assert row["phases"]["underlying_command"]["status"] == "complete"
    assert row["payload"]["pre_query_status"] == ("error" if lookup_failed else "no_match")
    assert row["payload"]["bulk_job_id"] == JOB and row["payload"]["after_success_csv"]
    stderr = capsys.readouterr().err.lower()
    assert ("warning" in stderr) is lookup_failed
    assert ("before-state capture short (0/1 rows)" in stderr) is lookup_failed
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
    monkeypatch.setattr(data_update, "_query_record", lambda *a: {"Id": A, "Name": "Before"})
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
                return 0, json.dumps({"result": {"Id": A, "Name": "Before"}}), ""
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


@pytest.mark.parametrize("prior", [[{"Id": A, "Name": "Old", "Key__c": "acme"}], []])
def test_upsert_identifies_a_reassigned_external_key(write, monkeypatch, tmp_path, prior):
    def answer(command, **kwargs):
        if command[1:3] == ["data", "query"]:
            assert command == ["sf", "data", "query", "--target-org", "acme", "--query",
                               "SELECT FIELDS(ALL) FROM Account WHERE Key__c='acme' LIMIT 2", "--json"]
            result = {"done": True, "totalSize": len(prior), "records": prior}
        elif command[1:3] == ["data", "get"]:
            assert command == ["sf", "data", "get", "record", "--target-org", "acme", "--sobject", "Account",
                               "--record-id", B, "--json"]
            result = {"Id": B, "Name": "Acme", "Key__c": "acme"}
        else:
            request, = tmp_path.rglob("upsert-request.json")
            assert command == ["sf", "api", "request", "rest", "/services/data/v66.0/composite/sobjects/Account/Key__c",
                               "--target-org", "acme", "--method", "PATCH", "--header", "Content-Type: application/json",
                               "--body", "@" + str(request), "--json"]
            assert json.loads(request.read_bytes()) == {"allOrNone": True, "records": [
                {"attributes": {"type": "Account"}, "Name": "Acme", "Key__c": "acme"}]}
            result = {"statusCode": 200, "body": [{"success": True, "id": B, "created": False, "errors": []}]}
        return 0, json.dumps({"status": 0, "result": result}), ""

    monkeypatch.setattr(common, "run_sf_subprocess", answer)
    assert data_upsert.run(write) == common.EXIT_POST_FINALIZE_FAILED
    row = saved(tmp_path)
    assert row["snapshot_status"] == "partial" and row["mutation_succeeded"] is True
    assert row["payload"]["before_record_id"] == (A if prior else None)
    assert row["payload"]["after_row"]["Id"] == B
    assert "Cannot confirm the upsert mode" in row["phases"]["post_finalize"]["error"]
    advice = row["revert_capabilities"]["manual_recovery_path"]
    assert "same record" in advice and "after_record_id" in advice


def test_upsert_can_confirm_an_update_with_both_id_lengths(write, monkeypatch, tmp_path):
    def answer(command, **kwargs):
        if command[1:3] == ["data", "query"]:
            result = {"done": True, "totalSize": 1, "records": [{"Id": B[:15], "Name": "Before", "Key__c": "acme"}]}
        elif command[1:3] == ["data", "get"]:
            result = {"Id": B, "Name": "After", "Key__c": "acme"}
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
        assert path.name == "input.csv" and path != source
        rows = count(path)
        source.write_bytes(b"Name\nBeta\n")
        return rows

    def submit(command, **kwargs):
        if command[1:4] == ["data", "bulk", "results"]:
            return success_file(command, kwargs, f"{A},true\n")
        sent.append(submitted_csv(command, "import", "CRLF"))
        return bulk_submission()

    monkeypatch.setattr(data_bulk_import, "_csv_row_count", replace)
    monkeypatch.setattr(common, "run_sf_subprocess", submit)
    assert data_bulk_import.run(write) == 0
    assert sent == [b"Name\r\nAcme\r\n"]
    assert source.read_bytes() == b"Name\nBeta\n"
    assert saved(source.parent)["payload"]["inserted_record_ids"] == [A]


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


@pytest.mark.parametrize("sandbox", [False, True])
@pytest.mark.parametrize("key", ["beta", None, False, ["acme"]])
def test_bulk_upsert_does_not_back_up_an_unrequested_key(write, tmp_path, monkeypatch, sandbox, key, capsys):
    if sandbox:
        org = org_detect.resolve_org("acme")._replace(detected_org_type="sandbox", is_sandbox=True)
        monkeypatch.setattr(org_detect, "resolve_org", lambda *a: org)
    write.external_id = "Key__c"
    Path(write.file).write_text("key__c\nacme\n", encoding="utf-8")
    sent = []

    def answer(command, **kwargs):
        if command[1:3] == ["data", "query"]:
            return 0, json.dumps({"result": {"records": [{"Id": A, "Key__c": key}]}}), ""
        if command[1:4] == ["data", "bulk", "results"]:
            return 0, "{}", ""
        sent.append(command[1:4])
        return 0, '{"result":{"id":"750000000000001","numberRecordsProcessed":1,"numberRecordsFailed":0}}', ""

    monkeypatch.setattr(common, "run_sf_subprocess", answer)
    code = data_bulk_upsert.run(write)
    row = saved(tmp_path)
    assert row["payload"]["before_record_count"] == 0 and row["payload"]["pre_query_status"] == "error"
    assert row["phases"]["pre_snapshot"]["status"] == "failed"
    assert sent == ([["data", "upsert", "bulk"]] if sandbox else [])
    assert code == (common.EXIT_PRESNAP_FAILED_SANDBOX if sandbox else common.EXIT_PRESNAP_FAILED_PROD)
    assert row["snapshot_status"] == ("partial" if sandbox else "failed")
    assert "before" in capsys.readouterr().err.lower() or sandbox


def test_upsert_keeps_just_the_asked_for_rows_in_a_mixed_answer(tmp_path, monkeypatch):
    rows = [{"Id": A, "Key__c": "acme"}, {"Id": B, "Key__c": "beta"}]
    monkeypatch.setattr(common, "run_sf_subprocess", lambda *a, **k: (0, json.dumps({"result": {"records": rows}}), ""))
    before = tmp_path / "before.csv"
    assert data_bulk_upsert._query_by_ext_ids_tagged(
        "acme", "Account", "key__c", ["acme"], ["key__c"], before) == ("error", 1)
    assert json.loads(before.with_suffix(".json").read_text(encoding="utf-8"))["records"] == rows[:1]


@pytest.mark.parametrize("success,reason", [
    (f"{A[:15]},false\n{B},true\n", None),
    (f"{B},false\n{A},true\n", "record IDs do not match"),
    (f"{B},false\n", "record IDs do not match"),
    (f"{A},false\n", "Cannot verify bulk upsert record IDs"),
    (f"{A},false\n{B},\n", "Cannot verify bulk upsert record IDs"),
    (f"{A},false\n{B},0\n", "Cannot verify bulk upsert record IDs"),
    (f"{A},false\n{A},false\n", "Cannot verify bulk upsert record IDs"),
    (None, "No successful results file"),
])
def test_bulk_upsert_compares_updated_ids_with_backup(write, tmp_path, monkeypatch, capsys, success, reason):
    ok = reason is None
    write.external_id = "Key__c"
    Path(write.file).write_bytes(b"Key__c\nacme\nbeta\n")
    sent = []

    def answer(command, **kwargs):
        if command[1:3] == ["data", "query"]:
            assert command == ["sf", "data", "query", "--target-org", "acme", "--query",
                               "SELECT Id,Key__c FROM Account WHERE Key__c IN ('acme','beta')", "--json"]
            result = {"records": [{"Id": A, "Key__c": "acme"}], "done": True, "totalSize": 1}
        elif command[1:4] == ["data", "bulk", "results"]:
            return success_file(command, kwargs, success, processed=2, encoding="utf-8-sig")
        else:
            assert submitted_csv(command, "upsert", "LF", "Key__c") == Path(write.file).read_bytes()
            sent.append(command[1:4])
            return bulk_submission(2)
        return 0, json.dumps({"status": 0, "result": result}), ""

    monkeypatch.setattr(common, "run_sf_subprocess", answer)
    code = data_bulk_upsert.run(write)
    row = saved(tmp_path)
    assert sent == [["data", "upsert", "bulk"]]
    assert row["phases"]["underlying_command"]["status"] == "complete"
    assert row["snapshot_status"] == ("complete" if ok else "partial")
    assert code == (0 if ok else common.EXIT_POST_FINALIZE_FAILED)
    if not ok:
        assert row["mutation_succeeded"] is True
        error = row["phases"]["post_finalize"]["error"]
        assert "ID" in error and reason in error
        text = capsys.readouterr().err
        assert "ID" in text and "do not retry" in text


@pytest.mark.parametrize("extra", [[], [{"name": "Name", "deprecatedAndHidden": True}],
                                   [{"name": "attributes", "deprecatedAndHidden": False}]])
@pytest.mark.parametrize("sandbox", [False, True])
def test_bulk_delete_stops_before_submitting_an_id_only_capture(write, tmp_path, monkeypatch, extra, sandbox):
    if sandbox:
        org = org_detect.resolve_org("acme")._replace(detected_org_type="sandbox", is_sandbox=True)
        monkeypatch.setattr(org_detect, "resolve_org", lambda alias: org)
    Path(write.file).write_text(f"Id\n{A}\n", encoding="utf-8")
    fields = [{"name": "Id", "deprecatedAndHidden": False}, *extra]
    calls = []

    def answer(command, **kwargs):
        calls.append(command)
        assert command[1:3] == ["sobject", "describe"], "an Id-only inventory must stop before the query"
        return 0, json.dumps({"status": 0, "result": {"fields": fields}}), ""

    monkeypatch.setattr(common, "run_sf_subprocess", answer)
    assert data_bulk_delete.run(write) == common.EXIT_PRESNAP_FAILED_PROD
    assert calls == [["sf", "sobject", "describe", "--target-org", "acme", "--sobject", "Account", "--json"]]
    row = saved(tmp_path)
    capture = row["payload"]["field_capture"]
    assert not capture["complete"] and "only Id" in capture["error"]
    assert row["snapshot_status"] == "failed" and not row["payload"]["before_json"]


@pytest.mark.parametrize("sandbox", [False, True])
@pytest.mark.parametrize("flag", [{}, {"deprecatedAndHidden": "false"}, {"deprecatedAndHidden": 0},
                                  {"deprecatedAndHidden": None}, {"deprecatedAndHidden": False},
                                  {"deprecatedAndHidden": True}])
def test_bulk_delete_requires_a_boolean_hidden_flag(write, tmp_path, monkeypatch, flag, sandbox):
    if sandbox:
        org = org_detect.resolve_org("acme")._replace(detected_org_type="sandbox", is_sandbox=True)
        monkeypatch.setattr(org_detect, "resolve_org", lambda *a: org)
    Path(write.file).write_text(f"Id\n{A}\n", encoding="utf-8")
    sent = []

    def answer(command, **kwargs):
        if command[1:3] == ["sobject", "describe"]:
            result = {"fields": [{"name": "Id", "deprecatedAndHidden": False}, {"name": "Name", **flag},
                                 {"name": "Phone", "deprecatedAndHidden": False}]}
        elif command[1:3] == ["data", "query"]:
            result = {"records": [{"Id": A, "Name": "Acme", "Phone": None}], "done": True}
        else:
            sent.append(command[1:4])
            result = {"id": "750000000000001", "numberRecordsProcessed": 1, "numberRecordsFailed": 0}
        return 0, json.dumps({"result": result}), ""

    monkeypatch.setattr(common, "run_sf_subprocess", answer)
    code = data_bulk_delete.run(write)
    capture = saved(tmp_path)["payload"]["field_capture"]
    if isinstance(flag.get("deprecatedAndHidden"), bool):
        assert sent == [["data", "delete", "bulk"]] and code == 0 and capture["complete"]
        assert ("Name" in capture["fields_captured"]) is not flag["deprecatedAndHidden"]
    else:
        assert not capture["complete"] and "Name" in capture["error"]
        assert code == common.EXIT_PRESNAP_FAILED_PROD and not sent


@pytest.mark.parametrize("page", [{"done": "false"}, {"totalSize": 2}, {"nextRecordsUrl": "more"}])
def test_delete_does_not_use_an_unfinished_field_query(tmp_path, monkeypatch, page):
    def answer(command, **kwargs):
        if command[1:3] == ["sobject", "describe"]:
            result = {"fields": [{"name": name, "deprecatedAndHidden": False} for name in ("Id", "Name")]}
        else:
            assert f"SELECT Id,Name FROM Account WHERE Id IN ('{A}')" in command
            result = {"records": [{"Id": A, "Name": "Acme"}], "done": True, "totalSize": 1, **page}
        return 0, json.dumps({"result": result}), ""

    monkeypatch.setattr(common, "run_sf_subprocess", answer)
    capture = {}
    assert data_bulk_delete._query_all_fields("acme", "Account", [A], tmp_path / "before.csv", capture=capture) == 0
    assert not capture["complete"] and "Query response" in capture["error"]


def test_upsert_rejects_results_naming_another_job(tmp_path, monkeypatch):
    path = tmp_path / "other.csv"
    path.write_text(f"sf__Id,sf__Created\n{A},false\n", encoding="utf-8")
    reply = {"result": {"jobId": "750000000000002", "successFilePath": str(path)}}
    monkeypatch.setattr(common, "run_sf_subprocess", lambda *a, **kw: (0, json.dumps(reply), ""))
    assert not data_bulk_upsert._fetch_bulk_results("acme", "750000000000001", tmp_path / "success.csv")


def test_delete_keeps_binary_and_uncertain_flag_diagnostics(tmp_path, monkeypatch):
    fields = [{"name": "Id", "deprecatedAndHidden": False}, {"name": "Name"},
              {"name": "Body", "type": "base64", "deprecatedAndHidden": False}]
    monkeypatch.setattr(common, "run_sf_subprocess",
                        lambda *a, **kw: (0, json.dumps({"result": {"fields": fields}}), ""))
    capture = {}
    assert data_bulk_delete._query_all_fields("acme", "Account", [A], tmp_path / "before.csv", capture=capture) == 0
    assert "Name" in capture["error"] and "Body" in capture["error"]


@pytest.mark.parametrize("status", [False, 0.0, None, 1])
@pytest.mark.parametrize("step", ["lookup", "describe", "results"])
def test_bulk_responses_must_not_treat_an_invalid_status_as_success(tmp_path, monkeypatch, status, step):
    path = tmp_path / "results.csv"
    path.write_text(f"sf__Id,sf__Created\n{A},false\n", encoding="utf-8")
    result = {"records": [{"Id": A, "Name": "Acme"}], "done": True, "totalSize": 1,
              "fields": [{"name": name, "deprecatedAndHidden": False} for name in ("Id", "Name")],
              "jobId": JOB, "successFilePath": str(path)}

    def answer(command, **kwargs):
        bad = step != "describe" or command[1:3] == ["sobject", "describe"]
        return 0, json.dumps({"status": status if bad else 0, "result": result}), ""

    monkeypatch.setattr(common, "run_sf_subprocess", answer)
    out = tmp_path / "capture.csv"
    if step == "lookup":
        assert data_bulk_upsert._query_by_ext_ids_tagged("acme", "Account", "Id", [A], ["Id"], out) == ("error", 0)
    elif step == "describe":
        assert data_bulk_delete._query_all_fields("acme", "Account", [A], out) == 0
    else:
        assert not data_bulk_upsert._fetch_bulk_results("acme", "750000000000001", out)
    assert not out.exists()


def test_bulk_delete_requires_a_whole_record_id(tmp_path, monkeypatch):
    def answer(command, **kwargs):
        result = {"fields": [{"name": name, "deprecatedAndHidden": False} for name in ("Id", "Name")],
                  "records": [{"Id": A[:16], "Name": "Acme"}], "done": True, "totalSize": 1}
        return 0, json.dumps({"result": result}), ""

    monkeypatch.setattr(common, "run_sf_subprocess", answer)
    capture = {}
    assert data_bulk_delete._query_all_fields("acme", "Account", [A], tmp_path / "before.csv", capture=capture) == 0
    assert "Query response" in capture["error"]


@pytest.mark.parametrize("line", ["Acme", '"Acme,acme', "Acme,acme,extra"])
def test_incomplete_bulk_rows_never_become_blank_insert_keys(write, tmp_path, monkeypatch, line):
    write.external_id = "Key__c"
    Path(write.file).write_text(f"Name,Key__c\nBeta,beta\n{line}\n", encoding="utf-8")
    monkeypatch.setattr(common, "run_sf_subprocess", lambda *a, **kw: pytest.fail("ambiguous input"))
    assert data_bulk_upsert.run(write) == common.EXIT_PRESNAP_FAILED_PROD
    assert saved(tmp_path)["phases"]["pre_snapshot"]["status"] == "failed"


@pytest.mark.parametrize("text", [f"Id,ID\n{A},{B}", f"Id\n{A}\n{B},other", f'Id\n{A}\n""'])
def test_bulk_delete_needs_an_unambiguous_id_per_row(write, tmp_path, monkeypatch, text):
    Path(write.file).write_text(text, encoding="utf-8")
    monkeypatch.setattr(common, "run_sf_subprocess", lambda *a, **kw: pytest.fail("ambiguous delete"))
    assert data_bulk_delete.run(write) != 0
    assert saved(tmp_path)["snapshot_status"] == "failed"


@pytest.mark.parametrize("value", ["Acme\rBeta", "#N/A"])
def test_replay_preserves_rows_without_clearing_literal_text(tmp_path, capsys, value):
    import csv
    from jsc_revert.wrappers import _bulk_csv
    assert _bulk_csv.write_capture(tmp_path / "before.csv", ["Name"], [{"Id": A, "Name": value}])
    for file in ("before.csv", "replay.csv"):
        with (tmp_path / file).open(encoding="utf-8", newline="") as stream:
            rows = list(csv.DictReader(stream))
        manual = file == "replay.csv" and value == "#N/A"
        assert rows == [{"Id": A, "Name": "" if manual else value}]
        if manual:
            assert "#N/A" in capsys.readouterr().err


@pytest.mark.parametrize("rows", [[{"Id": A[:16], "Name": "Acme"}],
                                  [{"Id": A, "Name": "Acme"}, {"Id": A, "Name": "Beta"}]])
def test_bulk_update_cannot_use_an_ambiguous_before_row(tmp_path, rows, monkeypatch):
    monkeypatch.setattr(common, "run_sf_subprocess", lambda *a, **kw: (0, json.dumps({"result": {"records": rows}}), ""))
    assert not data_bulk_update._bulk_query_before("acme", "Account", [A], ["Id", "Name"], tmp_path / "before.csv")


def test_short_sandbox_bulk_backup_is_incomplete_after_success(write, tmp_path, monkeypatch):
    org = org_detect.resolve_org("acme")._replace(detected_org_type="sandbox", is_sandbox=True)
    monkeypatch.setattr(org_detect, "resolve_org", lambda *a: org)
    Path(write.file).write_text(f"Id,Name\n{A},Acme\n{B},Beta\n", encoding="utf-8")
    def reply(command, **kw):
        if command[1:3] == ["data", "query"]:
            result = {"records": [{"Id": A, "Name": "Acme"}]}
        else:
            result = {"id": "750000000000001", "numberRecordsProcessed": 2, "numberRecordsFailed": 0}
        return 0, json.dumps({"result": result}), ""
    monkeypatch.setattr(common, "run_sf_subprocess", reply)
    assert data_bulk_update.run(write) == common.EXIT_PRESNAP_FAILED_SANDBOX
    row = saved(tmp_path)
    assert row["snapshot_status"] == "partial" and row["mutation_succeeded"] is True


def test_bulk_id_is_durable_before_another_read_or_queue(write, tmp_path, monkeypatch):
    job = "750000000000001"
    Path(write.file).write_text("Name\nAcme\n", encoding="utf-8")
    checked = []
    def check(*a, **kw):
        row = saved(tmp_path)
        assert row["payload"]["bulk_job_id"] == job
        assert row["snapshot_status"] == "pending_finalize_required"
        checked.append(1)
    def run(command, **kw):
        if "--file" in command:
            return 0, json.dumps({"result": {"id": job, "state": "InProgress"}}), ""
        check()
        return 0, "{}", ""
    monkeypatch.setattr(common, "run_sf_subprocess", run)
    monkeypatch.setattr(common, "auto_enqueue_if_pending", check)
    assert data_bulk_import.run(write) == common.EXIT_IN_PROGRESS
    assert len(checked) == 3


@pytest.mark.parametrize("mode", ["hard", "soft"])
def test_bulk_delete_advice_names_the_actual_backup_and_explicit_org(mode):
    advice = common.revert_capabilities.compute_revertibility(
        "data_bulk_delete", {"delete_mode": mode, "before_csv": "before.csv"})["manual_recovery_path"]
    assert "payload.before_csv" in advice and "before_csv_path" not in advice
    assert "--target-org" in advice and "read-only" in advice


def test_bulk_result_is_published_as_a_private_file(write, tmp_path, monkeypatch):
    Path(write.file).write_text("Name\nAcme\n", encoding="utf-8")
    writes = []
    original = common.bundle.atomic_write_bytes
    def record(path, *a, **kw):
        writes.append(path.name)
        return original(path, *a, **kw)
    monkeypatch.setattr(common.bundle, "atomic_write_bytes", record)
    monkeypatch.setattr(common, "run_sf_subprocess", lambda *a, **kw: (1, "{}", ""))
    data_bulk_import.run(write)
    assert "underlying-result.json" in writes


@pytest.mark.parametrize("raw", [b"", b"Name\n", b"Name\n\xff", b"Name,Name\nAcme,Beta\n", b"Name,Phone\nAcme\n"])
def test_invalid_bulk_import_is_not_sent(tmp_path, write, monkeypatch, raw):
    Path(write.file).write_bytes(raw)
    monkeypatch.setattr(common, "run_sf_subprocess", lambda *a, **kw: pytest.fail("bad import"))
    assert data_bulk_import.run(write) == common.EXIT_PRESNAP_FAILED_PROD
    assert saved(tmp_path)["snapshot_status"] == "failed"


@pytest.mark.parametrize("other,rows", [
    (True, f"{A},true\n{B},true"), (False, None), (False, f"{A},true"),
    (False, f"{A},true\n{A},true"), (False, f"{A},false\n{B},true"),
    (False, f"{A},true\nbad,true"), (False, f"{A},true\n{B},true,other")])
def test_bulk_import_never_recommends_unverified_ids(tmp_path, write, monkeypatch, other, rows, capsys):
    Path(write.file).write_text("Name\nAcme\nBeta\n", encoding="utf-8")
    def run(command, **kw):
        if "--file" in command:
            result = {"id": "750000000000001", "numberRecordsProcessed": 2, "numberRecordsFailed": 0}
        else:
            result = {"jobId": "750000000000002" if other else "750000000000001"}
            if rows is not None:
                file = Path(kw["cwd"]) / "results.csv"
                file.write_text("sf__Id,sf__Created\n" + rows, encoding="utf-8")
                result["successFilePath"] = str(file)
        return 0, json.dumps({"result": result}), ""
    monkeypatch.setattr(common, "run_sf_subprocess", run)
    assert data_bulk_import.run(write) == common.EXIT_POST_FINALIZE_FAILED
    row = saved(tmp_path)
    assert row["mutation_succeeded"] is True and row["snapshot_status"] == "partial"
    assert not row["payload"]["inserted_record_ids"]
    assert "do not retry" in capsys.readouterr().err.lower()


def test_bulk_import_handles_excel_results(tmp_path):
    path = tmp_path / "acmé.csv"
    path.write_text(f"sf__Id,sf__Created\n{A},true\n", encoding="utf-8-sig")
    assert data_bulk_import._ids_from_success_csv(path) == [A]


@pytest.mark.parametrize("action,operation", [
    ("create", "data_record_create"), ("update", "data_record_update"),
    ("delete", "data_record_delete"), ("undelete", "data_undelete"), ("deploy", "deploy_metadata"),
])
def test_only_deploy_keeps_the_operation_choices_out_of_help(action, operation, capsys):
    args = ["deploy"] if action == "deploy" else ["data", action]
    with pytest.raises(SystemExit) as exit_info:
        cli.build_parser().parse_args([*args, "--help"])
    assert exit_info.value.code == 0
    help_text = " ".join(capsys.readouterr().out.split())
    choices = "{" + operation + ",revert}"
    if action == "deploy":
        assert "--operation-type OPERATION_TYPE" in help_text and choices not in help_text
    else:
        assert f"--operation-type {choices}" in help_text


def test_update_cannot_be_labelled_as_create():
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["data", "update", "-o", "acme", "--sobject", "Account",
                                       "--record-id", A, "--values", "Name=Acme",
                                       "--operation-type", "data_record_create"])


@pytest.mark.parametrize("module", [data_delete, data_update])
@pytest.mark.parametrize("change", [{"id": B}, {"errors": [{"message": "private"}]}, {"success": "false"}])
def test_record_write_requires_consistent_evidence(write, tmp_path, monkeypatch, module, change):
    def run(command, **kwargs):
        result = {"Id": A, "Name": "Acme"} if command[2] == "get" else {"success": True, "id": A, **change}
        return 0, json.dumps({"result": result}), ""
    monkeypatch.setattr(common, "run_sf_subprocess", run)
    assert module.run(write) != 0
    assert saved(tmp_path)["snapshot_status"] != "complete"


@pytest.mark.parametrize("module", [data_create, data_delete, data_undelete])
@pytest.mark.parametrize("reply", ['{"result":null}', '[]', '{"result":{"id":"001000000000001AAA","success":"false"}}',
                                   '{"status":false,"result":{"id":"001000000000001AAA","success":true}}'])
def test_unconfirmed_record_command_cannot_claim_success(write, tmp_path, monkeypatch, module, reply):
    def run(command, **kwargs):
        return 0, json.dumps({"result": {"Id": A, "Name": "Acme"}}) if command[2] == "get" else reply, ""
    monkeypatch.setattr(common, "run_sf_subprocess", run)
    assert module.run(write) != 0
    row = saved(tmp_path)
    assert row["snapshot_status"] != "complete"
    if module == data_delete:
        assert row["phases"]["post_finalize"]["status"] == "partial"
    if module == data_create:
        from jsc_revert.revert_planner import build_revert_command
        assert build_revert_command(row, None) is None


def test_tooling_delete_backs_up_using_the_same_api(write, tmp_path, monkeypatch):
    write.use_tooling_api = True
    calls = []
    def run(command, **kwargs):
        calls.append(command)
        result = {"Id": A, "Name": "Acme"} if command[2] == "get" else {"id": A, "success": True}
        return 0, json.dumps({"result": result}), ""
    monkeypatch.setattr(common, "run_sf_subprocess", run)
    assert data_delete.run(write) == 0
    assert len(calls) == 2 and all("--use-tooling-api" in command for command in calls)
    from jsc_revert.revert_planner import build_revert_command
    row = saved(tmp_path)
    assert row["phases"]["post_finalize"]["status"] == "complete"
    assert build_revert_command(row, None) is None
    assert row["revert_capabilities"]["automatic_revertible"] is False


@pytest.mark.parametrize("phase", ["before", "after"])
def test_a_production_update_must_capture_its_fields(write, tmp_path, monkeypatch, phase):
    rows = iter([{"Id": A}] if phase == "before" else [{"Id": A, "Name": None}, {"Id": A}])
    monkeypatch.setattr(data_update, "_query_record", lambda *_: next(rows, None))
    calls = []
    def submit(cmd, **kw):
        calls.append(cmd)
        return 0, '{"result":{"success":true}}', ""
    monkeypatch.setattr(common, "run_sf_subprocess", submit)
    code = data_update.run(write)
    assert code == (common.EXIT_PRESNAP_FAILED_PROD if phase == "before" else common.EXIT_POST_FINALIZE_FAILED)
    assert len(calls) == (0 if phase == "before" else 1)
    assert saved(tmp_path)["snapshot_status"] != "complete"


@pytest.mark.parametrize("status,rid", [(False, A), (0.0, A), (0, A[:16])])
@pytest.mark.parametrize("lookup", [data_update._query_record, data_create._get_record])
def test_record_queries_reject_incomplete_or_mistyped_evidence(monkeypatch, status, rid, lookup):
    reply = json.dumps({"status": status, "result": {"Id": rid}})
    monkeypatch.setattr(common, "run_sf_subprocess", lambda *a, **kw: (0, reply, ""))
    assert lookup("acme", "Account", A) is None


@pytest.mark.parametrize("sent,got", [("9007199254740993", 9007199254740992), (True, 1), (False, 0)])
def test_restored_values_do_not_round_or_coerce_booleans(sent, got):
    assert data_update._not_kept({"Count__c": sent}, {"Count__c": got}) == ["Count__c"]


@pytest.mark.parametrize("module,key", [(data_create, "record_id"), (data_upsert, "after_record_id")])
def test_created_id_is_saved_before_readback(module, key, write, tmp_path, monkeypatch):
    monkeypatch.setattr(data_upsert, "_query_by_external_id_tagged", lambda *_: ("not_found", None, None))
    def run(command, **kw):
        result = {"success": True, "created": True, "id": A}
        if command[2] == "get":
            row = saved(tmp_path)
            assert row["payload"][key] == A
            assert row["snapshot_status"] == "partial"
            result = {"Id": A, "Name": "Acme", "Key__c": "acme"}
        elif module is data_upsert:
            result = {"statusCode": 200, "body": [result], "headers": {"example": "private"}}
        return 0, json.dumps({"result": result}), ""
    monkeypatch.setattr(common, "run_sf_subprocess", run)
    assert module.run(write) == 0
    assert "private" not in next(tmp_path.rglob("underlying-result.json")).read_text(encoding="utf-8")


def test_upsert_does_not_keep_response_headers(write, tmp_path, monkeypatch):
    response = {"result": {"headers": {"example": "private"}, "statusCode": 200,
                           "body": [{"success": True, "id": A, "created": True}]}}
    monkeypatch.setattr(data_upsert, "_query_by_external_id_tagged", lambda *_: ("not_found", None, None))
    monkeypatch.setattr(data_upsert, "_query_record_by_id", lambda *_: {"Id": A, "Name": "Acme", "Key__c": "acme"})
    monkeypatch.setattr(common, "run_sf_subprocess", lambda *a, **kw: (0, json.dumps(response), ""))
    assert data_upsert.run(write) == 0
    data = json.loads(next(tmp_path.rglob("underlying-result.json")).read_text(encoding="utf-8"))
    assert "headers" not in data["result"] and data["result"]["body"] == response["result"]["body"]


def test_an_omitted_field_after_an_error_cannot_prove_no_change():
    assert data_update._may_be_written(["Name"], {"Id": A, "Name": None}, {"Id": A})


@pytest.mark.parametrize("module", [data_delete, data_undelete, data_create, data_update])
def test_all_record_results_use_the_private_writer(module, write, tmp_path, monkeypatch):
    writes = []
    original = common.bundle.atomic_write_bytes
    def record(path, *a, **kw):
        writes.append(path.name)
        return original(path, *a, **kw)
    def reply(command, **kw):
        result = {"Id": A, "Name": "Acme"} if command[2] == "get" else {"success": True, "id": A}
        return 0, json.dumps({"result": result}), ""
    monkeypatch.setattr(common.bundle, "atomic_write_bytes", record)
    monkeypatch.setattr(common, "run_sf_subprocess", reply)
    assert module.run(write) == 0
    assert "underlying-result.json" in writes


def test_undo_saves_a_partial_outcome_when_the_org_changed_the_value(write, tmp_path, monkeypatch):
    write.operation_type = "revert"
    write.parent_snapshot_id = "acme"
    rows = iter([{"Id": A, "Name": "Current"}, {"Id": A, "Name": "Beta"}])
    monkeypatch.setattr(data_update, "_query_record", lambda *_: next(rows))
    monkeypatch.setattr(common, "run_sf_subprocess", lambda *a, **kw: (0, '{"result":{"success":true}}', ""))
    assert data_update.run(write) == common.EXIT_SUCCEEDED_PARTIAL
    row = saved(tmp_path)
    assert row["snapshot_status"] == "partial"
    assert row["phases"]["post_finalize"]["status"] == "partial"
    assert row["payload"]["unrestored_fields"] == ["Name"]


def tree_args(write, tmp_path):
    write.plan = str(tmp_path / "acmé plan.json")
    entries = [{"sobject": "Account", "files": ["acmé rows.json"]}]
    Path(write.plan).write_bytes((json.dumps(entries, ensure_ascii=False) + "\r\n").encode())
    (tmp_path / "acmé rows.json").write_text(json.dumps({"records": [
        {"attributes": {"type": "Account", "referenceId": "Acme1"}, "Name": "Acme"}]}), encoding="utf-8")
    return write


@pytest.mark.parametrize("raw", [b"  ", b"[]", b"{}", b"{", b"\xff"])
def test_tree_import_rejects_unreadable_plans(write, tmp_path, monkeypatch, raw):
    args = tree_args(write, tmp_path)
    Path(args.plan).write_bytes(raw)
    monkeypatch.setattr(common, "run_sf_subprocess", lambda *a, **kw: pytest.fail("submitted"))
    assert data_import.run(args) == common.EXIT_PRESNAP_FAILED_PROD
    assert saved(tmp_path)["snapshot_status"] == "failed"


@pytest.mark.parametrize("result", [None, [], [None], [{"type": "Account", "id": "bad"}],
                                    [{"type": "Account", "id": A}, None],
                                    [{"type": "Account", "id": A, "success": False}],
                                    [{"type": [], "id": A}], [{"type": "Account", "id": A}] * 2])
def test_tree_import_never_claims_unverified_ids(write, tmp_path, monkeypatch, result):
    monkeypatch.setattr(common, "run_sf_subprocess", lambda *a, **kw: (0, json.dumps({"result": result}), ""))
    assert data_import.run(tree_args(write, tmp_path)) == common.EXIT_POST_FINALIZE_FAILED
    row = saved(tmp_path)
    assert row["snapshot_status"] == "partial"
    assert not row["payload"]["inserted_record_ids"]


def test_tree_import_submits_the_saved_files(write, tmp_path, monkeypatch):
    args = tree_args(write, tmp_path)
    original = Path(args.plan).read_bytes()
    def run(command, **kwargs):
        Path(args.plan).write_text("[]", encoding="utf-8")
        (tmp_path / "acmé rows.json").write_text("{}", encoding="utf-8")
        plan = Path(command[command.index("--plan") + 1])
        item = json.loads(plan.read_text(encoding="utf-8"))[0]
        data = json.loads((plan.parent / item["files"][0]).read_text(encoding="utf-8"))
        assert data["records"][0]["Name"] == "Acme"
        return 0, json.dumps({"result": [{"type": "Account", "id": A, "refId": "Acme1"}]}), ""
    monkeypatch.setattr(common, "run_sf_subprocess", run)
    assert data_import.run(args) == 0
    assert saved(tmp_path)["payload"]["plan_size_bytes"] == len(original)
    assert next(tmp_path.rglob("import_plan.json")).read_bytes() == original


@pytest.mark.parametrize("module", [package_install, package_uninstall])
def test_request_id_and_pending_inventory_saved_before_queue(write, tmp_path, monkeypatch, module):
    job = "0Hf000000000001"
    monkeypatch.setattr(common, "installed_packages", lambda *_: [{"Id": "033000000000001"}])
    response = json.dumps({"result": {"Id": job, "Status": "InProgress"}})
    monkeypatch.setattr(common, "run_sf_subprocess", lambda *a, **kw: (0, response, ""))

    def enqueue(ctx, status, request_id):
        row = saved(tmp_path)
        assert row["snapshot_status"] == "pending_finalize_required"
        assert job in row["payload"].values()
        return auto_enqueue_if_pending(ctx, status, request_id)

    monkeypatch.setattr(common, "auto_enqueue_if_pending", enqueue)
    assert module.run(write) == common.EXIT_IN_PROGRESS
    row = saved(tmp_path)
    queued = json.loads(next(tmp_path.rglob("queue.jsonl")).read_bytes())
    assert queued["snapshot_id"] == row["snapshot_id"] and queued["job_id"] == job
    assert queued["queue_entry_id"] == row["payload"]["polling_queue_entry_id"]
    assert row["payload"]["after_installed_count"] is None
    assert row["phases"]["post_finalize"]["status"] == "deferred"


def test_package_inventory_keeps_all_rows_and_version_changes(write, tmp_path, monkeypatch):
    rows = [{"SubscriberPackageId": f"033{n:012d}", "SubscriberPackageVersionId": "04t000000000001"}
            for n in range(21)]
    newer = [dict(row, SubscriberPackageVersionId="04t000000000002") for row in rows]
    installed = iter([rows, newer])
    monkeypatch.setattr(common, "installed_packages", lambda *_: next(installed))
    monkeypatch.setattr(common, "run_sf_subprocess", lambda *a, **kw: (0, '{"result":{"Status":"Success"}}', ""))
    assert package_install.run(write) == 0
    payload = saved(tmp_path)["payload"]
    assert payload["before_installed_packages"] == rows
    assert payload["after_installed_packages"] == newer
    assert payload["newly_installed"] == newer
    assert common.package_difference(rows, []) == rows


@pytest.mark.parametrize("module", [package_install, package_uninstall, deploy])
def test_package_and_deploy_use_private_results(write, tmp_path, monkeypatch, module):
    paths = []
    original = common.bundle.atomic_write_bytes
    def save(path, *args, **kw):
        paths.append(path.name)
        return original(path, *args, **kw)
    monkeypatch.setattr(common.bundle, "atomic_write_bytes", save)
    monkeypatch.setattr(common, "run_sf_subprocess", lambda *a, **kw: (0, "{}", ""))
    module.run(cli.build_parser().parse_args(["deploy", "-o", "acme", "--dry-run"]) if module is deploy else write)
    assert "underlying-result.json" in paths


def test_short_tree_results_cannot_pass(write, tmp_path, monkeypatch):
    args = tree_args(write, tmp_path)
    file = tmp_path / "acmé rows.json"
    tree = json.loads(file.read_text(encoding="utf-8"))
    tree["records"].append({"attributes": {"type": "Account", "referenceId": "Acme2"}, "Name": "Beta"})
    file.write_text(json.dumps(tree), encoding="utf-8")
    monkeypatch.setattr(common, "run_sf_subprocess", lambda *a, **kw: (
        0, json.dumps({"result": [{"id": A, "type": "Account", "refId": "Acme1"}]}), ""))
    assert data_import.run(args) != 0
    assert saved(tmp_path)["snapshot_status"] == "partial"


@pytest.mark.parametrize("rows", [[{"Id": "033000000000001", "SubscriberPackageVersionId": []}],
                                  [{"Id": "033000000000001"}] * 2])
def test_package_inventory_requires_distinct_rows(monkeypatch, rows):
    monkeypatch.setattr(common, "run_sf_subprocess", lambda *a, **kw: (0, json.dumps({"result": rows}), ""))
    assert common.installed_packages("acme") is None


@pytest.mark.parametrize("kind", ["assignment", "tree", "query", "retrieve", "upsert", "upsert_body", "bulk", "describe"])
def test_ambiguous_reply_never_establishes_backup_or_write(kind, monkeypatch, tmp_path):
    from jsc_revert.wrappers import _bulk_csv, org_assign_permset

    def reply(result):
        return '{"status":1,"status":0,"result":' + json.dumps(result) + '}'

    if kind == "assignment":
        assert not org_assign_permset._assignment_result(reply([{"success": True}]))["assignment_success_count"]
    if kind == "tree":
        assert data_import._extract_inserted_ids(reply([{"type": "Account", "id": A}])) == ([], {})
    if kind == "query":
        assert _bulk_csv.query_records(reply({"records": []})) is None
    if kind == "upsert":
        assert data_upsert._upsert_result(reply({"statusCode": 200, "body": [{"success": True}]})) is None
    if kind == "upsert_body":
        body = '[{"success":false,"success":true}]'
        assert data_upsert._upsert_result(json.dumps({"result": {"statusCode": 200, "body": body}})) is None
    if kind == "retrieve":
        import subprocess

        def retrieve(command, **kw):
            (Path(kw["cwd"]) / "retrieved").mkdir(exist_ok=True)
            return subprocess.CompletedProcess(command, 0, reply({"status": "Succeeded", "files": []}), "")

        monkeypatch.setattr(snapshot_pre.subprocess, "run", retrieve)
        with pytest.raises(ValueError):
            snapshot_pre.run_pre_snapshot_retrieve(["ApexClass:Acme"], "acme", tmp_path / "metadata-before")
    if kind == "bulk":
        job = "750000000000001"
        path = tmp_path / "success.csv"
        path.write_bytes(b"sf__Id\n")
        data = reply({"jobId": job, "successFilePath": str(path)})
        monkeypatch.setattr(common, "run_sf_subprocess", lambda *a, **kw: (0, data, ""))
        assert not data_bulk_upsert._fetch_bulk_results("acme", job, tmp_path / "after.csv")
    if kind == "describe":
        def call(command, **kw):
            if command[1] == "sobject":
                return 0, reply({"fields": [{"name": name, "deprecatedAndHidden": False}
                                            for name in ("Id", "Name")]}), ""
            pytest.fail("a contradictory describe led to a backup query")
        monkeypatch.setattr(common, "run_sf_subprocess", call)
        assert not data_bulk_delete._query_all_fields("acme", "Account", [A], tmp_path / "before.csv")


@pytest.mark.parametrize("row,known", [(f"{A},true,Acme", True), (f"{A},true", False)], ids=["whole", "short"])
def test_a_short_result_row_does_not_confirm_a_bulk_write(row, known, tmp_path):
    success = tmp_path / "after.csv"
    success.write_text(f"sf__Id,sf__Created,Name\n{row}\n", encoding="utf-8")
    payload = {"before_record_count": 0, "input_row_count": 1, "before_json": None, "pre_query_status": "no_match"}
    assert (data_bulk_upsert.check_results(payload, success, True, True) is None) == known
    assert (data_bulk_import.check_results(payload, success, True, True) is None) == known


@pytest.mark.parametrize("source", ["plan", "tree", "backup"])
def test_ambiguous_saved_records_refuse_replay(source, tmp_path):
    if source == "backup":
        success = tmp_path / "after.csv"
        success.write_text(f"sf__Id,sf__Created\n{A},false\n", encoding="utf-8")
        backup = tmp_path / "before.json"
        backup.write_text('{"records":[],"records":[{"Id":"' + A + '"}]}', encoding="utf-8")
        payload = {"before_record_count": 1, "input_row_count": 1,
                   "before_json": str(backup), "pre_query_status": "ok"}
        assert data_bulk_upsert.check_results(payload, success, True, True)
        return
    plan = tmp_path / "plan.json"
    plan.write_text('[{' + ('"files":[],' if source == "plan" else '') +
                    '"files":["tree.json"]}]', encoding="utf-8")
    (tmp_path / "tree.json").write_text('{' + ('"records":[],' if source == "tree" else '') +
                                        '"records":[{"Name":"acme"}]}', encoding="utf-8")
    with pytest.raises(ValueError):
        data_import._stage_plan(plan, tmp_path)


@pytest.mark.parametrize("before", [
    {}, {"Name": "Acme", "name": "Beta"}, {"Name": "Acme", "attributes": {"type": "Contact"}},
])
def test_upsert_requires_a_backup_of_the_fields_it_overwrites(write, tmp_path, monkeypatch, before):
    calls = []
    def answer(command, **kwargs):
        calls.append(command[1:3])
        row = {"Id": A, "Key__c": "acme", **before}
        return 0, json.dumps({"result": {"done": True, "totalSize": 1, "records": [row]}}), ""

    monkeypatch.setattr(common, "run_sf_subprocess", answer)
    assert data_upsert.run(write) == common.EXIT_PRESNAP_FAILED_PROD
    assert calls == [["data", "query"]]
    assert saved(tmp_path)["phases"]["pre_snapshot"]["status"] == "failed"


@pytest.mark.parametrize("after,ok", [
    ({"Id": A}, False), ({"Id": A, "Name": "Acme", "Key__c": "acme"}, False),
    ({"Id": A, "NAME": "Acme", "Key__c": "acme", "Parent__c": None}, True),
])
def test_upsert_checks_the_written_fields_case_insensitively(write, tmp_path, monkeypatch, after, ok):
    write.values = """Name=Acme Parent__r='{"Key__c":"acme"}'"""
    def answer(command, **kwargs):
        if command[1:3] == ["data", "query"]:
            row = {"Id": A, "KEY__c": "acme", "Name": None, "Parent__c": None}
            result = {"done": True, "totalSize": 1, "records": [row]}
        elif command[1:3] == ["data", "get"]:
            result = after
        else:
            result = {"statusCode": 200, "body": [{"success": True, "id": A, "created": False}]}
        return 0, json.dumps({"result": result}), ""

    monkeypatch.setattr(common, "run_sf_subprocess", answer)
    assert data_upsert.run(write) == (0 if ok else common.EXIT_POST_FINALIZE_FAILED)
    row = saved(tmp_path)
    assert row["mutation_succeeded"] is True and row["payload"]["after_record_id"] == A
    assert row["snapshot_status"] == ("complete" if ok else "partial")
    assert row["payload"]["after_row"] == after


@pytest.mark.parametrize("tooling", [False, True])
@pytest.mark.parametrize("row", [{"Id": A}, {"Id": A, "attributes": {"type": "Account"}},
                                  {"Id": A, "Name": "Acme", "name": "Beta"}])
def test_delete_needs_values_for_the_backup(write, tmp_path, monkeypatch, row, tooling):
    write.use_tooling_api = tooling
    calls = []

    def answer(command, **kwargs):
        calls.append(command[2])
        return 0, json.dumps({"result": row if command[2] == "get" else {"success": True, "id": A}}), ""

    monkeypatch.setattr(common, "run_sf_subprocess", answer)
    assert data_delete.run(write) == common.EXIT_PRESNAP_FAILED_PROD
    assert calls == ["get"] and saved(tmp_path)["phases"]["pre_snapshot"]["status"] == "failed"


@pytest.mark.parametrize("after,ok", [
    ({"Id": A}, False), ({"Id": A, "Name": "Acme"}, False),
    ({"Id": A, "name": "Acme", "Note__c": None}, True),
])
def test_create_preserves_the_id_when_requested_fields_are_missing(write, tmp_path, monkeypatch, after, ok):
    write.values = "Name=Acme Note__c=beta"

    def answer(command, **kwargs):
        result = after if command[2] == "get" else {"success": True, "id": A}
        return 0, json.dumps({"result": result}), ""

    monkeypatch.setattr(common, "run_sf_subprocess", answer)
    assert data_create.run(write) == (0 if ok else common.EXIT_POST_FINALIZE_FAILED)
    snap = saved(tmp_path)
    assert snap["payload"]["record_id"] == A and snap["payload"]["after_row"] == after
    assert snap["snapshot_status"] == ("complete" if ok else "partial")
    assert (snap["payload"]["after_row_capture_status"] == "captured") is ok


@pytest.mark.parametrize("phase", ["write", "readback"])
@pytest.mark.parametrize("code", [130, 137, 143, 3221225786, -2, -15, None])
def test_interrupt_after_a_complete_update_backup_keeps_the_prior_value(
        write, tmp_path, monkeypatch, phase, code, capsys):
    calls = []

    def answer(command, **kwargs):
        calls.append(command[2])
        if len(calls) == 1:
            return 0, json.dumps({"result": {"Id": A, "Name": "Beta"}}), ""
        if phase == "readback" and command[2] == "update":
            return 0, json.dumps({"result": {"success": True, "id": A}}), ""
        if phase == "readback":
            pending = saved(tmp_path)
            assert pending["snapshot_status"] == "partial"
            assert pending["phases"]["underlying_command"]["status"] == "complete"
        if code is None:
            raise KeyboardInterrupt
        return code, "", ""

    monkeypatch.setattr(common, "run_sf_subprocess", answer)
    assert data_update.run(write) == common.EXIT_POST_FINALIZE_FAILED
    row = saved(tmp_path)
    assert row["snapshot_status"] == "partial" and row["payload"]["before_row"]["Name"] == "Beta"
    assert row["mutation_succeeded"] is (True if phase == "readback" else None)
    assert calls.count("update") == 1 and "retry" in capsys.readouterr().err.lower()
    assert not common.org_sequence.org_lock_path("00D000000000001").exists()
