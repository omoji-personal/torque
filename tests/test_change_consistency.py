"""Captured records, verified inventories and change summaries."""
import json
from subprocess import CompletedProcess

import pytest

from torque import before_state as bs, changes, execution, workspace as ws
from test_before_state import change, retrieved


def test_two_requested_records_cannot_collapse_into_one_file(change):
    root, cid = change
    names = ["00100000000000a", "00100000000000A"]
    calls = []

    def fake(cmd, **kwargs):
        rid = cmd[cmd.index("--record-id") + 1]
        calls.append(rid)
        return CompletedProcess(cmd, 0, json.dumps({"status": 0, "result": {"Id": rid}}), "")

    folder, _ = changes.load_change(root, "acme", cid)
    try:
        item = bs.capture_records(root, "acme", cid, "dev", ["Account:" + n for n in names], run=fake)
    except ws.WorkspaceError as exc:
        assert "same file" in str(exc)
        assert not changes.get_change(root, "acme", cid)["events"]
    else:
        assert {json.loads((folder / entry["path"]).read_text(encoding="utf-8"))["Id"]
                for entry in item["files"]} == set(names)
    assert calls == names


@pytest.mark.parametrize("data", [{}, {"result": {}}, {"result": {"Id": "001000000000002"}}])
def test_missing_or_different_record_is_no_backup(change, data):
    root, cid = change

    def fake(cmd, **kwargs):
        return CompletedProcess(cmd, 0, json.dumps({"status": 0, **data}), "")

    with pytest.raises(ws.WorkspaceError, match="record"):
        bs.capture_records(root, "acme", cid, "dev", ["Account:001000000000001"], run=fake)
    assert not changes.get_change(root, "acme", cid)["events"]


def test_verification_rejects_an_incomplete_inventory(change, tmp_path):
    root, cid = change
    item = bs.import_before_state(root, "acme", cid, retrieved(tmp_path))
    folder, _ = changes.load_change(root, "acme", cid)
    event = folder / "events" / (item["event_id"] + ".json")
    data = json.loads(event.read_text(encoding="utf-8"))
    (folder / data["files"].pop()["path"]).rename(tmp_path / "moved")
    event.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ws.WorkspaceError, match="before-state"):
        bs.load_before_state(root, "acme", cid, item["event_id"])


def test_external_id_option_never_names_a_record(tmp_path):
    args = ["sf", "data", "upsert", "record", "-s", "Contact", "-i", "Key__c", "-v", "Key__c=acme"]
    assert bs.write_components(args, tmp_path) == []


def test_bash_exit_zero_alone_is_not_foreground_evidence():
    event = {"hook_event_name": "PostToolUse", "tool_name": "Bash", "tool_response": {"exitCode": 0}}
    assert execution.outcome(event) == ("unknown", None)


def test_metadata_coverage_accepts_cli_type_case(tmp_path):
    before = {"files": [{"path": "objects/Case/fields/Tier__c.field-meta.xml"}]}
    components = bs.write_components(["sf", "project", "deploy", "start", "-m", "customfield:Case.Tier__c"], tmp_path)
    assert components and bs.coverage(components, before) == []


def test_list_changes_uses_the_instant_not_the_wall_clock(change, monkeypatch):
    root, cid = change
    monkeypatch.setattr(ws, "_now", lambda: "2026-01-01T10:00:00+02:00")
    old = changes.create_change(root, "acme", "Older", "First")
    monkeypatch.setattr(ws, "_now", lambda: "2026-01-01T09:00:00+00:00")
    new = changes.create_change(root, "acme", "Newer", "Last")
    assert [item["id"] for item in changes.list_changes(root, "acme") if item["id"] != cid] == [new["id"], old["id"]]


def test_conflicting_exports_cannot_share_a_normalized_file(change, tmp_path):
    root, cid = change
    source = tmp_path / "accounts.csv"
    source.write_text("Id,Name\n001000000000001,Acme\n001000000000001,Beta\n", encoding="utf-8")
    with pytest.raises(ws.WorkspaceError, match="same file"):
        bs.import_before_state(root, "acme", cid, source, sobject="Account")
    assert not changes.get_change(root, "acme", cid)["events"]
