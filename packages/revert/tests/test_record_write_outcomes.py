from argparse import Namespace
import json

import pytest

from jsc_revert.wrappers import _common as common, data_update, data_upsert

RECORD_ID = "001000000000001AAA"


@pytest.fixture
def capture(tmp_path, monkeypatch):
    contexts = []
    class Context:
        def __init__(self, **kwargs):
            self.org = Namespace(is_production=False, alias="synthetic")
            self.snap_dir = tmp_path
            self.manifest = {"phases": {name: {} for name in ("pre_snapshot", "underlying_command", "post_finalize")}}
            contexts.append(self)
        def resolve_org(self): return 0
        def acquire_org_lock(self): return 0
        def init_snapshot_dir(self): pass
        def set_revert_capabilities(self): pass
        def update_phase(self, name, **fields): self.manifest["phases"][name].update(fields)
        def save(self): pass
        def release_lock(self): pass
    monkeypatch.setattr(common, "WrapperContext", Context)
    return contexts


def args(**extra):
    return Namespace(target_org="synthetic", sobject="Account", record_id=RECORD_ID,
                     external_id="External__c=key-1", values="Name='Two words'", **extra)


def upsert_response(created=True):
    return json.dumps({"status": 0, "result": {"statusCode": 200, "body": [
        {"id": RECORD_ID, "created": created, "success": True, "errors": []}]}})


def test_atomic_upsert_carries_external_id_and_quoted_values(capture, monkeypatch):
    commands, rows = [], {}
    saved = {"Id": RECORD_ID, "Name": "Two words", "External__c": "key-1"}
    monkeypatch.setattr(data_upsert, "_query_by_external_id_tagged",
                        lambda *a: ("found", saved, RECORD_ID) if rows else ("not_found", None, None))
    monkeypatch.setattr(data_upsert, "_query_record_by_id", lambda *a: saved)
    def submit(command, **kwargs):
        commands.append(command)
        assert command[1:4] == ["api", "request", "rest"]
        assert command[command.index("--method") + 1] == "PATCH"
        from pathlib import Path
        body = json.loads(Path(command[command.index("--body") + 1][1:]).read_text(encoding="utf-8"))
        assert body["records"][0] == {"attributes": {"type": "Account"}, "Name": "Two words", "External__c": "key-1"}
        record = body["records"][0]
        created = record["External__c"] not in rows
        rows[record["External__c"]] = record
        return 0, upsert_response(created=created), ""
    monkeypatch.setattr(common, "run_sf_subprocess", submit)
    assert data_upsert.run(args()) == 0
    assert capture[-1].manifest["payload"]["upsert_mode"] == "insert"
    assert data_upsert.run(args()) == 0
    assert capture[-1].manifest["payload"]["upsert_mode"] == "update"
    assert len(commands) == 2 and len(rows) == 1


@pytest.mark.parametrize("values,external", [("External__c=other", "External__c=key-1"),
    ("Name=value", "External__c"), ("Name='closed' Other='unclosed", "External__c=key-1"),
    ("Name=one name=two", "External__c=key-1")])
def test_invalid_or_conflicting_upsert_values_never_submit(capture, monkeypatch, values, external):
    monkeypatch.setattr(common, "run_sf_subprocess", lambda *a, **k: pytest.fail("must not submit"))
    request = args(); request.values = values; request.external_id = external
    assert data_upsert.run(request) != 0


def test_indeterminate_lookup_never_becomes_sandbox_insert(capture, monkeypatch):
    monkeypatch.setattr(data_upsert, "_query_by_external_id_tagged", lambda *a: ("error", None, None))
    monkeypatch.setattr(common, "run_sf_subprocess", lambda *a, **k: pytest.fail("must not submit"))
    assert data_upsert.run(args()) == common.EXIT_PRESNAP_FAILED_PROD


@pytest.mark.parametrize("payload", [{}, {"result": {}}, {"result": {"records": []}},
    {"result": {"records": [], "done": False, "totalSize": 0}}, {"result": {"records": "bad"}}])
def test_incomplete_lookup_is_error(monkeypatch, payload):
    monkeypatch.setattr(common, "run_sf_subprocess", lambda *a, **k: (0, json.dumps(payload), ""))
    assert data_upsert._query_by_external_id_tagged("synthetic", "Account", "External__c", "key")[0] == "error"


@pytest.mark.parametrize("module", [data_update, data_upsert])
def test_postcapture_failure_preserves_successful_mutation(capture, monkeypatch, capsys, module):
    if module is data_update:
        rows = iter([{"Id": RECORD_ID}, None])
        monkeypatch.setattr(module, "_query_record", lambda *a: next(rows))
        response = '{"result":{"success":true}}'
    else:
        monkeypatch.setattr(module, "_query_by_external_id_tagged", lambda *a: ("not_found", None, None))
        monkeypatch.setattr(module, "_query_record_by_id", lambda *a: None)
        response = upsert_response()
    monkeypatch.setattr(common, "run_sf_subprocess", lambda *a, **k: (0, response, ""))
    assert module.run(args()) == common.EXIT_POST_FINALIZE_FAILED
    record = capture[-1].manifest
    assert record["snapshot_status"] == "partial"
    assert record["phases"]["underlying_command"]["status"] == "complete"
    assert record["mutation_succeeded"] is True
    assert "do not retry" in capsys.readouterr().err.lower()


def test_failed_sandbox_precapture_is_not_full_pipeline_success(capture, monkeypatch):
    rows = iter([None, {"Id": RECORD_ID, "Name": "Two words"}])
    monkeypatch.setattr(data_update, "_query_record", lambda *a: next(rows))
    monkeypatch.setattr(common, "run_sf_subprocess", lambda *a, **k: (0, '{"result":{"success":true}}', ""))
    assert data_update.run(args()) == common.EXIT_PRESNAP_FAILED_SANDBOX
    assert capture[-1].manifest["snapshot_status"] == "partial"


@pytest.mark.parametrize("module", [data_update, data_upsert])
def test_invalid_mutation_json_is_never_complete(capture, monkeypatch, module):
    monkeypatch.setattr(data_update, "_query_record", lambda *a: {"Id": RECORD_ID})
    monkeypatch.setattr(data_upsert, "_query_by_external_id_tagged", lambda *a: ("not_found", None, None))
    monkeypatch.setattr(common, "run_sf_subprocess", lambda *a, **k: (0, "not JSON", ""))
    assert module.run(args()) == common.EXIT_POST_FINALIZE_FAILED
    assert capture[-1].manifest["mutation_succeeded"] is None
    assert capture[-1].manifest["snapshot_status"] == "partial"


def test_upsert_retains_cli_quotes_backslashes_and_value_types(capture, monkeypatch):
    monkeypatch.setattr(data_upsert, "_query_by_external_id_tagged", lambda *a: ("not_found", None, None))
    monkeypatch.setattr(data_upsert, "_query_record_by_id", lambda *a: {
        "Id": RECORD_ID, "External__c": "true", "Name": "Synthetic's record", "Description": "C:\\sample\\folder",
        "Enabled__c": True, "Parent__c": "001000000000002AAA"})
    def submit(command, **kwargs):
        from pathlib import Path
        body = json.loads(Path(command[command.index("--body") + 1][1:]).read_text(encoding="utf-8"))
        assert body["records"][0] == {"attributes": {"type": "Account"}, "External__c": "true",
            "Name": "Synthetic's record", "Description": "C:\\sample\\folder", "Enabled__c": True,
            "Parent__r": {"Key__c": "synthetic"}}
        return 0, upsert_response(), ""
    monkeypatch.setattr(common, "run_sf_subprocess", submit)
    request = args()
    request.external_id = "External__c=true"
    request.values = '''Name="Synthetic's record" Description=C:\\sample\\folder Enabled__c=true Parent__r='{"Key__c":"synthetic"}' '''
    assert data_upsert.run(request) == 0


@pytest.mark.parametrize("after,status,code", [
    ({"Id": RECORD_ID, "Name": "Two words"}, "partial", common.EXIT_POST_FINALIZE_FAILED),
    (None, "partial", common.EXIT_POST_FINALIZE_FAILED),
    ({"Id": RECORD_ID, "Name": "Old"}, "failed", common.EXIT_UNDERLYING_FAILED),
    ({"Id": RECORD_ID, "Name": "Old", "Phone": "2"}, "failed", common.EXIT_UNDERLYING_FAILED)])
def test_an_update_whose_answer_was_lost_is_not_called_failed(capture, monkeypatch, capsys, after, status, code):
    """The CLI can end with an error after Salesforce wrote the record; then the snapshot must stay usable."""
    rows = iter([{"Id": RECORD_ID, "Name": "Old", "Phone": "1"}, after])
    monkeypatch.setattr(data_update, "_query_record", lambda *a: next(rows))
    monkeypatch.setattr(common, "run_sf_subprocess", lambda *a, **k: (1, '{"status":1,"name":"ECONNRESET"}', ""))
    assert data_update.run(args()) == code
    assert capture[-1].manifest["snapshot_status"] == status
    assert capture[-1].manifest["mutation_succeeded"] is (False if status == "failed" else None)
    assert ("outcome is unknown" in capsys.readouterr().err) is (status == "partial")


@pytest.mark.parametrize("key,status,extra", [
    ("beta", 0, {}), (None, 0, {}), ("acme", False, {}), ("acme", 0, {"nextRecordsUrl": "more"}),
])
def test_single_upsert_needs_a_matching_key(monkeypatch, key, status, extra):
    row = {"Id": RECORD_ID, "Name": "Old"}
    if key is not None:
        row["External__c"] = key
    result = {"status": status, "result": {"records": [row], "totalSize": 1, "done": True, **extra}}
    monkeypatch.setattr(common, "run_sf_subprocess", lambda *a, **kw: (0, json.dumps(result), ""))
    assert data_upsert._query_by_external_id_tagged("acme", "Account", "External__c", "acme")[0] == "error"


def run_single_upsert(monkeypatch, tmp_path, before, reply):
    get = ["sf", "data", "get", "record", "--target-org", "synthetic", "--sobject", "Account",
           "--record-id", RECORD_ID, "--json"]
    query = ["sf", "data", "query", "--target-org", "synthetic", "--query",
             "SELECT FIELDS(ALL) FROM Account WHERE External__c='key-1' LIMIT 2", "--json"]
    patch = ["sf", "api", "request", "rest", "/services/data/v66.0/composite/sobjects/Account/External__c",
             "--target-org", "synthetic", "--method", "PATCH", "--header", "Content-Type: application/json",
             "--body", "@" + str(tmp_path / "upsert-request.json"), "--json"]
    calls = []

    def respond(command, **kwargs):
        assert command == [query, patch, get][len(calls)]
        calls.append(command)
        if command == query:
            result = {"records": before, "totalSize": len(before), "done": True}
        elif command == patch:
            assert json.loads((tmp_path / "upsert-request.json").read_bytes()) == {"allOrNone": True, "records": [
                {"attributes": {"type": "Account"}, "Name": "Two words", "External__c": "key-1"}]}
            return 0, reply, ""
        else:
            result = {"Id": RECORD_ID, "Name": "Two words", "External__c": "key-1"}
        return 0, json.dumps({"status": 0, "result": result}), ""

    monkeypatch.setattr(common, "run_sf_subprocess", respond)
    return data_upsert.run(args()), len(calls)


@pytest.mark.parametrize("status,change,written", [
    (False, {"created": True}, None), (0, {"created": True, "errors": ["failed"]}, None),
    (0, {"created": "true"}, True), (0, {}, True), (0, {"created": True, "success": 1}, None),
])
def test_single_upsert_needs_a_consistent_result(monkeypatch, capture, tmp_path, capsys, status, change, written):
    body = {"success": True, "id": RECORD_ID, **change}
    reply = {"status": status, "result": {"statusCode": 200, "body": [body]}}
    assert run_single_upsert(monkeypatch, tmp_path, [], json.dumps(reply)) == (
        common.EXIT_POST_FINALIZE_FAILED, 3 if written else 2)
    saved = capture[-1].manifest
    assert saved["snapshot_status"] == "partial" and saved["mutation_succeeded"] is written
    assert saved["phases"]["pre_snapshot"]["status"] == "complete"
    assert saved["phases"]["underlying_command"]["status"] == ("complete" if written else "partial")
    if written:
        assert "Cannot confirm the upsert mode" in saved["phases"]["post_finalize"]["error"]
        assert "do not retry the write" in capsys.readouterr().err
    else:
        assert saved["payload"]["after_record_id"] is None
        assert "Mutation outcome is unknown" in capsys.readouterr().err


def test_upsert_cannot_have_created_the_record_it_found(monkeypatch, capture, tmp_path, capsys):
    before = [{"Id": RECORD_ID[:15], "Name": "Old", "External__c": "key-1"}]
    assert run_single_upsert(monkeypatch, tmp_path, before, upsert_response(created=True)) == (
        common.EXIT_POST_FINALIZE_FAILED, 3)
    saved = capture[-1].manifest
    assert saved["snapshot_status"] == "partial" and saved["mutation_succeeded"] is True
    assert saved["payload"]["before_row"] == before[0] and saved["payload"]["after_record_id"] == RECORD_ID
    assert saved["phases"]["post_finalize"]["status"] == "partial"
    assert "Cannot confirm the upsert mode" in saved["phases"]["post_finalize"]["error"]
    assert "do not retry" in capsys.readouterr().err


@pytest.mark.parametrize("value", ['{"Key__c":"acme","Key__c":"beta"}',
                                    '{"Key__c":1e999}', '{"a":' * 1500 + '1' + '}' * 1500])
def test_upsert_rejects_ambiguous_relationships_before_lookups(capture, monkeypatch, capsys, value):
    request = args()
    request.values = "Parent__r='" + value + "'"
    calls = []
    monkeypatch.setattr(common, "run_sf_subprocess", lambda *a, **kw: (calls.append(a) or 1, "", ""))
    assert data_upsert.run(request) == 2
    assert not calls and not capture
    assert "beta" not in capsys.readouterr().err


@pytest.mark.parametrize("depth", [1500, 5000])
def test_update_scope_handles_deep_legacy_values(depth):
    from jsc_revert.update_fields import parse_update_fields, read_as_sf
    raw = "Description='" + '{"a":' * depth + '1' + '}' * depth + "'"
    assert read_as_sf(raw) is None
    assert parse_update_fields(raw) == ["Description"]


@pytest.mark.parametrize("before,after", [
    (None, {"Name": "Acme"}), (None, None), ({"Name": 1}, {"Name": True}),
    ({"Name": "Acme"}, {"name": "Beta", "Name": "Acme"}),
])
def test_inconclusive_sandbox_update_error_has_no_known_outcome(capture, monkeypatch, before, after):
    rows = iter((before, after))
    monkeypatch.setattr(data_update, "_query_record", lambda *a: next(rows))
    monkeypatch.setattr(common, "run_sf_subprocess", lambda *a, **kw: (1, '{"status":1}', ""))
    assert data_update.run(args()) == common.EXIT_POST_FINALIZE_FAILED
    saved = capture[-1].manifest
    assert saved["snapshot_status"] == "partial" and saved["mutation_succeeded"] is None


@pytest.mark.parametrize("stored, asked, found", [("ACME-01", "acme-01", True), ("acme-02", "acme-01", False)])
def test_upsert_lookup_takes_the_external_key_in_any_case(monkeypatch, stored, asked, found):
    # Salesforce matches an external ID in any case unless its field is case-sensitive.
    row = {"attributes": {"type": "Account"}, "Id": RECORD_ID, "External__c": stored}
    monkeypatch.setattr(common, "query_before", lambda *a, **kw: json.dumps(
        {"status": 0, "result": {"records": [row], "totalSize": 1, "done": True}}))
    result = data_upsert._query_by_external_id_tagged("synthetic", "Account", "External__c", asked)
    assert (result[0], result[2]) == (("found", RECORD_ID) if found else ("error", None))


def test_upsert_without_a_created_flag_does_not_claim_a_complete_record(capture, monkeypatch):
    saved = {"Id": RECORD_ID, "Name": "Two words", "External__c": "key-1"}
    monkeypatch.setattr(data_upsert, "_query_by_external_id_tagged", lambda *a: ("not_found", None, None))
    monkeypatch.setattr(data_upsert, "_query_record_by_id", lambda *a: saved)
    answer = json.dumps({"status": 0, "result": {"statusCode": 200, "body": [
        {"id": RECORD_ID, "success": True, "errors": []}]}})
    monkeypatch.setattr(common, "run_sf_subprocess", lambda *a, **kw: (0, answer, ""))
    assert data_upsert.run(args()) != 0
    assert capture[-1].manifest["snapshot_status"] != "complete"
    assert capture[-1].manifest["payload"]["upsert_mode"] is None
