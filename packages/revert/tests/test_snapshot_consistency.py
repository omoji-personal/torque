"""An interrupted wrapper or a damaged queue must not change another job's evidence."""
import json
import os
from types import SimpleNamespace

import pytest

from jsc_revert import bundle, cli, manifest, org_sequence, post_deploy_polling as poll
from jsc_revert import revert_capabilities, tool_launch

ORG = "00D000000000001"
JOB = "750000000000001"
SNAP = "abc1234500000001"


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("TORQUE_ORG_LOCK_DIR", str(tmp_path / "locks"))
    monkeypatch.setenv("JSC_REVERT_DIR", str(tmp_path / "snapshots"))


def snapshot(org=ORG, job=JOB, sid=SNAP):
    path, _ = bundle.new_snapshot_dir(org, "acme", sid)
    row = {**dict.fromkeys(("operator", "tooling", "phases", "revert_capabilities", "revert"), {}),
           "schema_version": manifest.SCHEMA_VERSION, "snapshot_id": sid, "wrapper_command": "x",
           "operation_type": "data_bulk_update", "snapshot_status": "pending_finalize_required",
           "org": {"org_id_18": org + "AAA", "alias": "acme"}, "payload": {"bulk_job_id": job}}
    manifest.save(path, row)
    return path


def queued(tmp_path, operation="data_bulk_update", job=JOB, retries=0):
    poll.enqueue(SNAP, ORG, "acme", operation, job, queue_dir=tmp_path)
    queue = tmp_path / "queue.jsonl"
    [entry] = poll._load_entries(queue)
    poll._rewrite_queue(queue, [dict(entry, next_poll_at="2020-01-01T00:00:00Z", retry_count=retries)])
    return queue


def test_only_one_wrapper_can_replace_an_abandoned_lock(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    path = org_sequence.org_lock_path(ORG)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch()
    os.utime(path, (1, 1))
    first_read, second_done = Event(), Event()

    def pause_first(*args):
        if not first_read.is_set():
            first_read.set()
            second_done.wait(1)

    def acquire(sid):
        try:
            return org_sequence.acquire_lock(ORG, "acme", sid, "deploy_metadata")["snapshot_id"]
        except org_sequence.LockConflictError:
            return None

    monkeypatch.setattr(org_sequence, "_audit_steal", pause_first)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(acquire, "first")
        assert first_read.wait(5)
        second = pool.submit(acquire, "second")
        second.add_done_callback(lambda _: second_done.set())
        owners = [sid for sid in (first.result(), second.result()) if sid]
    assert owners == [json.loads(path.read_text(encoding="utf-8"))["snapshot_id"]]


def test_completion_cannot_move_between_jobs(tmp_path, monkeypatch):
    path = snapshot()
    other = "750000000000002"
    queued(tmp_path, job=other)
    result = {"id": other, "state": "JobComplete", "numberRecordsProcessed": 10, "numberRecordsFailed": 0}
    monkeypatch.setattr(tool_launch, "run", lambda *a, **kw: SimpleNamespace(
        returncode=0, stdout=json.dumps({"result": result}), stderr=""))
    stats = poll.poll_once(tmp_path)
    assert manifest.load(path)["snapshot_status"] == "pending_finalize_required"
    assert not stats["completed"]


def test_finishing_a_bulk_upsert_does_not_complete_a_missing_backup(tmp_path, monkeypatch):
    path = snapshot()
    row = manifest.load(path)
    row["operation_type"] = "data_bulk_upsert"
    row["payload"]["pre_query_status"] = "error"
    row["phases"]["pre_snapshot"] = {"status": "failed"}
    manifest.save(path, row)
    queued(tmp_path, "data_bulk_upsert")
    result = {"id": JOB, "state": "JobComplete", "numberRecordsProcessed": 1, "numberRecordsFailed": 0}
    monkeypatch.setattr(tool_launch, "run", lambda *a, **kw: SimpleNamespace(
        returncode=0, stdout=json.dumps({"result": result}), stderr=""))
    assert poll.poll_once(tmp_path)["completed"] == 1
    updated = manifest.load(path)
    assert updated["post_deploy_polling"]["final_status"] == "complete"
    assert updated["snapshot_status"] == "partial"


@pytest.mark.parametrize("queued_id,reported,complete", [
    ("0HU000000000001", "0HU000000000002", False),
    ("0HU000000000001AAA", "0HU000000000001", True),
])
def test_package_report_belongs_to_the_saved_request(tmp_path, monkeypatch, queued_id, reported, complete):
    path = snapshot()
    saved = dict(manifest.load(path), operation_type="package_uninstall",
                 payload={"uninstall_request_id": "0HU000000000001"})
    manifest.save(path, saved)
    queued(tmp_path, "package_uninstall", queued_id)
    response = {"Id": reported, "Status": "Success"}
    monkeypatch.setattr(tool_launch, "run", lambda *a, **kw: SimpleNamespace(
        returncode=0, stdout=json.dumps({"result": response}), stderr=""))
    stats = poll.poll_once(tmp_path)
    assert stats["completed"] == int(complete)
    assert manifest.load(path)["snapshot_status"] == ("complete" if complete else "pending_finalize_required")


@pytest.mark.parametrize("state,status", [("suc-CEE_ded ", "complete"), (" Error ", "failed"),
                                         ("In Progress", "pending_finalize_required"),
                                         ("other", "pending_finalize_required")])
def test_package_poll_uses_the_same_status_spellings(tmp_path, monkeypatch, state, status):
    path = snapshot()
    request = "0HU000000000001"
    manifest.save(path, dict(manifest.load(path), operation_type="package_install",
                             payload={"install_request_id": request}))
    queued(tmp_path, "package_install", request)
    response = {"Id": request, "status": state}
    monkeypatch.setattr(tool_launch, "run", lambda *a, **kw: SimpleNamespace(
        returncode=0, stdout=json.dumps({"result": response}), stderr=""))
    poll.poll_once(tmp_path)
    assert manifest.load(path)["snapshot_status"] == status


def test_preview_prints_the_entire_manual_recovery_path(monkeypatch, capsys):
    path = snapshot()
    manifest.save(path, dict(manifest.load(path), operation_type="revert", snapshot_status="complete"))
    org = SimpleNamespace(alias="acme", org_id_short=ORG, detected_org_type="sandbox", is_sandbox=True)
    monkeypatch.setattr(cli.org_detect, "resolve_org", lambda _: org)
    assert cli.cmd_revert_preview(SimpleNamespace(org="acme", snapshot_id=SNAP)) == 0
    advice = revert_capabilities.compute_revertibility("revert", {})["manual_recovery_path"]
    assert "would repeat the revert" in advice and advice in capsys.readouterr().out


def test_recovery_advice_does_not_repeat_the_original_undo():
    advice = revert_capabilities.compute_revertibility("revert", {})["manual_recovery_path"]
    assert "<parent>/metadata-before" not in advice
    assert "before the revert" in advice


def test_org_ids_differing_only_by_case_keep_separate_histories():
    a, b = ORG[:-1] + "a", ORG[:-1] + "A"
    first = snapshot(a)
    second = snapshot(b, sid="bbb1234500000002")
    assert [p for p, _ in manifest.list_snapshots(a, "acme")] == [first]
    assert [p for p, _ in manifest.list_snapshots(b, "acme")] == [second]
    assert manifest.load_by_id(b, "acme", "bbb1234500000002")[0] == second
    with pytest.raises((ValueError, FileNotFoundError)):
        manifest.load_by_id(a, "acme", "bbb1234500000002")


def test_absence_before_a_failed_deploy_is_no_proof_of_creation():
    snap = {"operation_type": "deploy_metadata", "snapshot_status": "failed",
            "payload": {"files": [{"before_state": "absent", "fullName": "Acme"}]}}
    advice = revert_capabilities.effective_capabilities(snap)["manual_recovery_path"]
    assert "CREATED them" not in advice
    assert "delete the components yourself" not in advice


def test_waiting_for_the_wrapper_does_not_use_up_report_attempts(tmp_path):
    path = snapshot()
    row = manifest.load(path)
    job = "0Af000000000001"
    manifest.save(path, dict(row, operation_type="deploy_metadata", payload={"deploy_id": job}))
    retries = poll.DEFAULT_MAX_RETRIES - 1
    queue = queued(tmp_path, "deploy_metadata", job, retries)
    org_sequence.acquire_lock(ORG, "acme", SNAP, "deploy_metadata")
    stats = poll.poll_once(tmp_path)
    assert not stats["exhausted"] and stats["deferred"] == 1
    assert poll._load_entries(queue)[0]["retry_count"] == retries
    assert manifest.load(path)["snapshot_status"] == "pending_finalize_required"


@pytest.mark.parametrize("data", [b"[]", b'{"schema_version":3}', b"\xff"])
def test_bad_manifest_is_local_to_one_snapshot(tmp_path, data):
    (snapshot() / "manifest.json").write_bytes(data)
    queued(tmp_path)
    assert poll.poll_once(tmp_path)["completed"] == 0
    assert manifest.list_snapshots(ORG, "acme") == []
    with pytest.raises(ValueError):
        manifest.load_by_id(ORG, "acme", SNAP)


@pytest.mark.parametrize("item", [5, {"status": "pending"}, {"next_poll_at": None}])
def test_an_incomplete_queue_line_does_not_block_other_jobs(tmp_path, item):
    queue = queued(tmp_path)
    queue.write_text(json.dumps(item) + "\n" + queue.read_text(encoding="utf-8"), encoding="utf-8")
    poll.poll_once(tmp_path)
    rows = poll._load_entries(queue)
    assert any(isinstance(r, dict) and r.get("snapshot_id") == SNAP and r["retry_count"] == 1 for r in rows)


def test_missing_observation_list_does_not_stop_the_next_job(tmp_path, monkeypatch):
    snapshot()
    queue = queued(tmp_path)
    [valid] = poll._load_entries(queue)
    damaged = dict(valid, observation_paths=None, queue_entry_id="incomplete")
    poll._rewrite_queue(queue, [damaged, valid])
    monkeypatch.setattr(tool_launch, "run", lambda *a, **kw: SimpleNamespace(
        returncode=0, stdout="{}", stderr=""))
    poll.poll_once(tmp_path)
    first, second = poll._load_entries(queue)
    assert first == damaged
    assert second["retry_count"] == 1


def test_list_can_print_a_missing_time_and_status(monkeypatch, capsys):
    path = snapshot()
    manifest.save(path, dict(manifest.load(path), snapshot_status=None))
    org = SimpleNamespace(alias="acme", org_id_short=ORG, org_id_18=ORG + "AAA")
    monkeypatch.setattr(cli.org_detect, "resolve_org", lambda _: org)
    assert cli.cmd_revert_show(SimpleNamespace(org="acme", limit=1)) == 0
    assert SNAP in capsys.readouterr().out


def test_zero_limit_does_not_return_the_first_snapshot():
    snapshot()
    assert manifest.list_snapshots(ORG, "acme", limit=0) == []


@pytest.mark.parametrize("change", [{"bulk_job_id": None}, {"bulk_job_id": "750000000000002"}])
def test_exhausting_a_queue_entry_cannot_finalize_an_unrelated_snapshot(tmp_path, change):
    path = snapshot()
    manifest.save(path, dict(manifest.load(path), payload=change))
    queue = queued(tmp_path)
    [entry] = poll._load_entries(queue)
    poll._update_snapshot_manifest(entry, "polling_exhausted")
    assert manifest.load(path)["snapshot_status"] == "pending_finalize_required"
    assert "post_deploy_polling" not in manifest.load(path)


def test_already_mixed_history_uses_the_org_in_each_manifest():
    a, b = ORG[:-1] + "a", ORG[:-1] + "A"
    old = snapshot(a)
    moved = snapshot(b, sid="bbb1234500000002")
    assert not old.parent.samefile(moved.parent)
    mixed = old.parent / moved.name
    moved.rename(mixed)
    assert [p for p, _ in manifest.list_snapshots(a, "acme")] == [old]
    assert [p for p, _ in manifest.list_snapshots(b, "acme")] == [mixed]
    assert manifest.load_by_id(b, "acme", "bbb1234500000002")[0] == mixed
    with pytest.raises((ValueError, FileNotFoundError)):
        manifest.load_by_id(a, "acme", "bbb1234500000002")


@pytest.mark.parametrize("org", ["acme", {"org_id_18": 5}, {"org_id_18": "short"}])
def test_bad_org_data_gives_a_normal_command_error(org, monkeypatch, capsys):
    from jsc_revert import revert_executor

    path = snapshot()
    row = dict(manifest.load(path), org=org)
    (path / "manifest.json").write_text(json.dumps(row), encoding="utf-8")
    target = SimpleNamespace(alias="acme", org_id_short=ORG)
    monkeypatch.setattr(cli.org_detect, "resolve_org", lambda _: target)
    args = SimpleNamespace(org="acme", snapshot_id=SNAP)
    assert cli.cmd_revert_preview(args) == 1
    assert cli.cmd_revert_discard(args) == 1
    assert revert_executor.execute_revert(SNAP, "acme") == revert_executor.EXIT_SNAPSHOT_NOT_FOUND
    assert capsys.readouterr().err.count("error:") == 3
    assert not manifest.list_snapshots(ORG, "acme")


def test_preview_can_print_a_missing_time_and_status(monkeypatch, capsys):
    path = snapshot()
    manifest.save(path, dict(manifest.load(path), snapshot_status=None))
    org = SimpleNamespace(alias="acme", org_id_short=ORG, detected_org_type="sandbox", is_sandbox=True)
    monkeypatch.setattr(cli.org_detect, "resolve_org", lambda _: org)
    assert cli.cmd_revert_preview(SimpleNamespace(org="acme", snapshot_id=SNAP)) == 0
    text = capsys.readouterr().out
    for label in ("captured_at", "snapshot_status"):
        assert any(label in line and line.endswith("?") for line in text.splitlines())
