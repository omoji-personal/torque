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


@pytest.mark.parametrize("reported", ["001000000000001", "001000000000002", None])
@pytest.mark.parametrize("step", ["resume", "results"])
def test_polled_bulk_upsert_compares_result_ids_with_the_backup(tmp_path, monkeypatch, capsys, reported, step):
    path = snapshot()
    before = path / "before.json"
    before.write_text(json.dumps({"records": [{"Id": "001000000000001AAA"}]}), encoding="utf-8")
    row = manifest.load(path)
    row["operation_type"] = "data_bulk_upsert"
    row["payload"].update(pre_query_status="ok", before_json=str(before), before_record_count=1, input_row_count=1)
    manifest.save(path, row)
    queued(tmp_path, "data_bulk_upsert")
    calls = []

    def answer(command, **kwargs):
        assert command[1:4] in (["data", "upsert", "resume"], ["data", "bulk", "results"])
        assert command[command.index("--job-id") + 1] == JOB
        calls.append(command[3])
        result = {"id": JOB, "state": "JobComplete"}
        if command[3] == step:
            result.update(numberRecordsProcessed=1, numberRecordsFailed=0)
            if reported:
                (path / "success.csv").write_text(f"sf__Id,sf__Created\n{reported},false\n", encoding="utf-8")
                result["successFilePath"] = "success.csv"
        return SimpleNamespace(returncode=0, stdout=json.dumps({"result": result}), stderr="")

    monkeypatch.setattr(tool_launch, "run", answer)
    assert poll.poll_once(tmp_path)["completed"] == 1
    updated = manifest.load(path)
    assert updated["post_deploy_polling"]["final_status"] == "complete"
    assert updated["snapshot_status"] == ("complete" if reported == "001000000000001" else "partial")
    if reported:
        assert updated["payload"]["after_success_csv"] == str(path / "after_success.csv")
    if reported != "001000000000001":
        assert "ID" in updated["phases"]["post_finalize"]["error"]
        assert "ID" in capsys.readouterr().err
    assert calls.count("results") <= 1


@pytest.mark.parametrize("damage", [{"before_record_count": True}, {"input_row_count": 1.0},
                                    {"pre_query_status": None}])
def test_upsert_does_not_confirm_an_uncertain_saved_backup(tmp_path, monkeypatch, damage):
    path = snapshot()
    before = path / "before.json"
    before.write_text('{"records":[{"Id":"001000000000001"}]}', encoding="utf-8")
    row = manifest.load(path)
    row["operation_type"] = "data_bulk_upsert"
    row["payload"].update(pre_query_status="ok", before_json=str(before), before_record_count=1, input_row_count=1)
    row["payload"].update(damage)
    manifest.save(path, row)
    queued(tmp_path, "data_bulk_upsert")
    (path / "success.csv").write_text("sf__Id,sf__Created\n001000000000001,false\n", encoding="utf-8")
    report = {"id": JOB, "successFilePath": "success.csv", "numberRecordsProcessed": 1, "numberRecordsFailed": 0}
    monkeypatch.setattr(tool_launch, "run", lambda *a, **kw: SimpleNamespace(
        returncode=0, stdout=json.dumps({"result": report}), stderr=""))
    assert poll.poll_once(tmp_path)["completed"] == 1
    assert manifest.load(path)["snapshot_status"] == "partial"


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


def test_queue_append_separates_a_last_row_without_a_newline(tmp_path):
    path = queued(tmp_path)
    path.write_bytes(path.read_bytes().rstrip(b"\n\r"))
    poll.enqueue("beta", ORG, "beta", "data_bulk_update", JOB, queue_dir=tmp_path)
    assert [row["snapshot_id"] for row in poll._load_entries(path)] == [SNAP, "beta"]


@pytest.mark.parametrize("bad", [b'{"snapshot_id":', b"\xff"])
def test_a_damaged_queue_line_survives_polling(tmp_path, bad, monkeypatch, capsys):
    path = queued(tmp_path)
    path.write_bytes(bad + b"\n" + path.read_bytes())
    monkeypatch.setattr(poll, "_poll_one", lambda entry: "pending")
    assert poll.poll_once(tmp_path)["polled"] == 1
    lines = path.read_bytes().splitlines()
    assert lines[0] == bad and json.loads(lines[1])["retry_count"] == 1
    assert "queue" in capsys.readouterr().err.lower()


def test_poll_does_not_use_a_different_org_from_the_snapshot(tmp_path, monkeypatch):
    snapshot()
    path = queued(tmp_path)
    [entry] = poll._load_entries(path)
    poll._rewrite_queue(path, [dict(entry, alias="beta")])
    monkeypatch.setattr(tool_launch, "run", lambda *a, **kw: pytest.fail("queried another org"))
    assert not poll.poll_once(tmp_path)["completed"]
    assert poll._load_entries(path)[0]["status"] == "pending"


def test_missing_manifest_at_finalization_keeps_the_queue_pending(tmp_path, monkeypatch):
    path = queued(tmp_path)
    monkeypatch.setattr(poll, "_poll_one", lambda entry: "complete")
    assert not poll.poll_once(tmp_path)["completed"]
    assert poll._load_entries(path)[0]["status"] == "pending"


def test_two_snapshots_with_a_common_prefix_do_not_reuse_a_folder(monkeypatch):
    monkeypatch.setattr(bundle.time, "strftime", lambda *a: "20260101T010203Z")
    first = snapshot()
    previous = (first / "manifest.json").read_bytes()
    with pytest.raises(FileExistsError):
        snapshot(sid=SNAP[:-1] + "2")
    assert (first / "manifest.json").read_bytes() == previous


def test_duplicate_full_id_is_not_resolved_by_timestamp():
    path = snapshot()
    other = bundle.org_dir(ORG, "beta") / ("20990101T010203Z-" + SNAP[:8])
    other.mkdir()
    manifest.save(other, dict(manifest.load(path), payload={"bulk_job_id": "750000000000002"}))
    with pytest.raises(ValueError, match="(?i)ambiguous"):
        manifest.load_by_id(ORG, "acme", SNAP)


@pytest.mark.parametrize("link", ["org", "folder", "manifest"])
def test_snapshot_lookup_ignores_paths_linked_to_other_clients(tmp_path, link):
    path = snapshot()
    source = {"org": path.parent, "folder": path, "manifest": path / "manifest.json"}[link]
    moved = tmp_path / "beta"
    source.rename(moved)
    try:
        source.symlink_to(moved, target_is_directory=moved.is_dir())
    except (OSError, NotImplementedError):
        pytest.skip('links unavailable')
    with pytest.raises((FileNotFoundError, ValueError)):
        manifest.load_by_id(ORG, "acme", SNAP)
    assert manifest.list_snapshots(ORG, "acme") == []


def test_listing_a_broken_snapshot_does_not_claim_there_are_none(monkeypatch, capsys):
    (snapshot() / "manifest.json").write_bytes(b"{")
    monkeypatch.setattr(cli.org_detect, "resolve_org", lambda _: SimpleNamespace(
        alias="acme", org_id_short=ORG, org_id_18=ORG + "AAA"))
    assert cli.cmd_revert_show(SimpleNamespace(org="acme", limit=5)) == 1
    out, err = capsys.readouterr()
    assert "No snapshots" not in out
    assert "unreadable" in err.lower()


def test_discard_does_not_race_a_wrapper(monkeypatch):
    path = snapshot()
    owner = org_sequence.acquire_lock(ORG, "acme", SNAP, "data_bulk_update")
    monkeypatch.setattr(cli.org_detect, "resolve_org", lambda _: SimpleNamespace(alias="acme", org_id_short=ORG))
    args = SimpleNamespace(org="acme", snapshot_id=SNAP)
    try:
        assert cli.cmd_revert_discard(args) != 0
        assert manifest.load(path)["snapshot_status"] == "pending_finalize_required"
    finally:
        org_sequence.release(ORG, "acme", owner["owner_token"])
    assert cli.cmd_revert_discard(args) == 0
    assert manifest.load(path)["snapshot_status"] == "abandoned"


def test_poller_cannot_finalize_over_an_active_wrapper(tmp_path, monkeypatch):
    path = snapshot()
    queue = queued(tmp_path)
    monkeypatch.setattr(poll, "_poll_one", lambda *_: "complete")
    owner = org_sequence.acquire_lock(ORG, "acme", SNAP, "data_bulk_update")
    try:
        assert poll.poll_once(tmp_path)["deferred"] == 1
        assert manifest.load(path)["snapshot_status"] == "pending_finalize_required"
        assert poll._load_entries(queue)[0]["status"] == "pending"
    finally:
        org_sequence.release(ORG, "acme", owner["owner_token"])
    assert poll.poll_once(tmp_path)["completed"] == 1


def test_final_save_raises_a_useful_private_cli_error(monkeypatch, capsys):
    path = snapshot()
    monkeypatch.setattr(cli.org_detect, "resolve_org", lambda _: SimpleNamespace(alias="acme", org_id_short=ORG))
    def fail(*args):
        raise PermissionError("private acme details")
    monkeypatch.setattr(manifest, "save", fail)
    assert cli.main(["revert", "discard", SNAP, "--org", "acme"]) == 30
    assert manifest.load(path)["snapshot_status"] == "pending_finalize_required"
    out, err = capsys.readouterr()
    assert "private acme" not in err and "retry" in err and "abandoned" not in out


def test_whitespace_version_is_unknown(monkeypatch):
    monkeypatch.setattr(tool_launch, "run", lambda *a, **kw: SimpleNamespace(returncode=0, stdout=" \n"))
    assert manifest.get_sf_cli_version() == ""


def test_snapshot_lookup_treats_an_id_literally():
    path = snapshot()
    with pytest.raises(FileNotFoundError):
        manifest.load_by_id(ORG, "acme", "*")
    with pytest.raises(manifest.ManifestValidationError):
        manifest.save(path, dict(manifest.load(path), snapshot_id=[]))


@pytest.mark.parametrize("phase", ["pre_snapshot", "underlying_command", "post_finalize"])
def test_each_snapshot_phase_must_be_an_object(phase):
    path = snapshot()
    previous = manifest.load(path)
    with pytest.raises(manifest.ManifestValidationError, match=f"expected a phase object for {phase}"):
        manifest.save(path, dict(previous, phases={phase: "complete"}))
    assert manifest.load(path) == previous


@pytest.mark.parametrize("with_results", [True, False])
def test_polling_bulk_import_checks_the_inserted_ids(tmp_path, monkeypatch, with_results):
    path = snapshot()
    row = manifest.load(path)
    row["operation_type"] = "data_bulk_import"
    row["payload"].update(input_row_count=1, inserted_record_ids=[])
    manifest.save(path, row)
    queued(tmp_path, "data_bulk_import")
    def run(cmd, **kw):
        result = {"id": JOB, "state": "JobComplete", "processedRecords": 1, "failedRecords": 0}
        if cmd[1:4] == ["data", "bulk", "results"] and with_results:
            (path / "acme.csv").write_text("sf__Id,sf__Created\n001000000000001,true\n", encoding="utf-8")
            result["successFilePath"] = "acme.csv"
        return SimpleNamespace(returncode=0, stdout=json.dumps({"result": result}), stderr="")
    monkeypatch.setattr(tool_launch, "run", run)
    assert poll.poll_once(tmp_path)["completed"] == 1
    updated = manifest.load(path)
    assert updated["snapshot_status"] == ("complete" if with_results else "partial")
    assert updated["payload"]["inserted_record_ids"] == (["001000000000001"] if with_results else [])


def test_polling_bulk_update_keeps_the_short_backup_visible(tmp_path, monkeypatch):
    path = snapshot()
    row = manifest.load(path)
    row["payload"].update(input_record_count=2, before_record_count=1)
    row["phases"]["pre_snapshot"] = {"status": "partial"}
    manifest.save(path, row)
    queued(tmp_path)
    monkeypatch.setattr(poll, "_poll_one", lambda *_: "complete")
    assert poll.poll_once(tmp_path)["completed"] == 1
    updated = manifest.load(path)
    assert updated["snapshot_status"] == "partial" and updated["mutation_succeeded"] is True


def test_a_linked_org_directory_cannot_receive_a_new_snapshot(tmp_path):
    beta = tmp_path / "beta"
    beta.mkdir()
    try:
        (bundle.revert_dir() / f"{ORG}-acme").symlink_to(beta, target_is_directory=True)
    except OSError:
        pytest.skip("directory links unavailable")
    with pytest.raises((OSError, ValueError)):
        bundle.new_snapshot_dir(ORG, "acme", SNAP)
    assert not list(beta.iterdir())


def test_package_poll_does_not_promise_a_final_inventory_without_one(tmp_path, monkeypatch):
    path = snapshot()
    row = manifest.load(path)
    row.update(operation_type="package_install", payload={"install_request_id": JOB, "after_installed_count": None})
    row["phases"]["post_finalize"] = {"status": "deferred"}
    manifest.save(path, row)
    queued(tmp_path, "package_install")
    monkeypatch.setattr(poll, "_poll_one", lambda *_: "complete")
    assert poll.poll_once(tmp_path)["completed"] == 1
    result = manifest.load(path)
    assert result["snapshot_status"] == "partial" and result["mutation_succeeded"] is True
    assert result["post_deploy_polling"]["final_status"] == "complete"


def test_unusable_metadata_does_not_get_a_recovery_check(monkeypatch, capsys):
    path = snapshot()
    row = manifest.load(path)
    row.update(snapshot_status="complete", operation_type="deploy_metadata", payload={
        "selectors": {"metadata_args": ["Flow:Acme"]},
        "files": [{"type": "Flow", "fullName": "Acme", "before_state": "present", "filePath": "missing"}]})
    manifest.save(path, row)
    monkeypatch.setattr(cli.org_detect, "resolve_org", lambda _: SimpleNamespace(alias="acme", org_id_short=ORG,
                                                                                 org_id_18=ORG + "AAA"))
    assert cli.cmd_revert_show(SimpleNamespace(org="acme", limit=2)) == 0
    assert "auto-revert=?" in capsys.readouterr().out


@pytest.mark.parametrize("bad", [None, {}, "finished"])
def test_damaged_status_cannot_trigger_poll(tmp_path, monkeypatch, bad):
    path = queued(tmp_path)
    [entry] = poll._load_entries(path)
    poll._rewrite_queue(path, [dict(entry, status=bad)])
    monkeypatch.setattr(poll, "_poll_one", lambda *_: pytest.fail("unexpected poll"))
    assert not poll.poll_once(tmp_path)["polled"]


def test_poll_never_forwards_a_damaged_working_directory(tmp_path, monkeypatch):
    path = snapshot()
    job = "0Af000000000001"
    row = manifest.load(path)
    row.update(operation_type="deploy_metadata", payload={"deploy_id": job, "report_cwd": ["acme"]})
    manifest.save(path, row)
    queued(tmp_path, "deploy_metadata", job)
    monkeypatch.setattr(tool_launch, "run", lambda *a, **kw: pytest.fail("invalid report path"))
    assert poll.poll_once(tmp_path)["completed"] == 0


def test_poll_never_keeps_transport_headers_from_a_partial_reply(tmp_path, monkeypatch):
    path = snapshot()
    queued(tmp_path)
    response = {"result": {"id": JOB, "state": "JobComplete", "processedRecords": 1, "failedRecords": 0,
                           "headers": {"example": "private"}}}
    monkeypatch.setattr(tool_launch, "run", lambda *a, **kw: SimpleNamespace(
        returncode=0, stdout=json.dumps(response), stderr=""))
    poll.poll_once(tmp_path)
    assert "private" not in next(path.glob("poll-*.json")).read_text(encoding="utf-8")


@pytest.mark.parametrize("linked", [True, False])
def test_bad_temporary_project_ownership_cannot_trigger_cleanup(tmp_path, monkeypatch, linked):
    from jsc_revert import deploy_stage

    stage = tmp_path / "tqds-acme"
    stage.mkdir()
    marker = tmp_path / "marker"
    marker.write_text(json.dumps({"snapshot_id": SNAP}), encoding="utf-8")
    if linked:
        try:
            (stage / ".torque-stage.json").symlink_to(marker)
        except OSError:
            pytest.skip("file links unavailable")
    monkeypatch.setattr(deploy_stage.tempfile, "gettempdir", lambda: str(tmp_path))
    monkeypatch.setattr(deploy_stage.shutil, "rmtree", lambda *_: pytest.fail("unverified cleanup"))
    deploy_stage.cleanup(dict(snapshot_id=SNAP, snapshot_status="complete",
                              payload={"staged_project": str(stage) if linked else ["acme"]}))



@pytest.mark.parametrize("action", ["show", "revoke", "grant"])
@pytest.mark.parametrize("old", [b'{"note":"private Acme note"}', b'{"unfinished":', b"[]"])
def test_legacy_recovery_keeps_unrecognized_files(tmp_path, monkeypatch, capsys, old, action):
    from jsc_revert import intent_marker

    monkeypatch.setenv("TORQUE_WORKSPACE", str(tmp_path))
    monkeypatch.setattr(cli.org_detect, "resolve_org", lambda alias: SimpleNamespace(org_id_18=ORG + "AAA", alias=alias))
    path = intent_marker._token_path()
    path.parent.mkdir(parents=True)
    path.write_bytes(old)
    options = ["--org", "acme", "--operation-type", "revert", "--reason", "Example retry"] if action == "grant" else []
    code = cli.main(["revert-token", action, *options])
    shown = capsys.readouterr()
    assert code != 0 and path.read_bytes() == old
    assert "private Acme note" not in shown.out + shown.err and "No token" not in shown.out


def test_recovery_record_cannot_be_a_directory(tmp_path):
    from jsc_revert import intent_marker

    with pytest.raises(ValueError, match="Cannot recognize the existing recovery record"):
        intent_marker.show(tmp_path)


def test_legacy_recovery_confirmation_omits_reason(tmp_path, monkeypatch, capsys):
    from jsc_revert import intent_marker

    monkeypatch.setenv("TORQUE_WORKSPACE", str(tmp_path))
    monkeypatch.setattr(cli.org_detect, "resolve_org", lambda alias: SimpleNamespace(org_id_18=ORG + "AAA", alias=alias))
    assert cli.main(["revert-token", "grant", "--org", "acme", "--operation-type", "revert",
                     "--reason", "private Acme note"]) == 0
    shown = capsys.readouterr()
    assert "private Acme note" not in shown.out + shown.err
    assert intent_marker.show()["reason"] == "private Acme note"


@pytest.mark.parametrize("extra", [
    '"payload":{"bulk_job_id":"750000000000002"}',
    '"value":NaN', '"value":1e9999', '"value":' + '[' * 1500 + ']' * 1500,
], ids=["duplicate", "nan", "infinity", "nesting"])
def test_ambiguous_manifest_is_not_a_restore_source(extra):
    path = snapshot()
    record = path / "manifest.json"
    text = record.read_text(encoding="utf-8")
    record.write_text(text[:-1] + "," + extra + "}", encoding="utf-8")
    previous = record.read_bytes()
    with pytest.raises(ValueError):
        manifest.load_by_id(ORG, "acme", SNAP)
    assert manifest.list_snapshots(ORG, "acme") == []
    assert record.read_bytes() == previous


def test_poll_preserves_duplicate_keys_without_using_them(tmp_path, monkeypatch):
    path = queued(tmp_path)
    old = path.read_bytes().rstrip()[:-1] + b',"job_id":"750000000000002"}' + b"\n"
    path.write_bytes(old)
    monkeypatch.setattr(poll, "_poll_one", lambda e: "pending")
    assert poll.poll_once(tmp_path)["polled"] == 0
    assert path.read_bytes() == old


@pytest.mark.parametrize("operation", ["data_bulk_update", "data_bulk_delete"])
def test_polled_bulk_counts_must_cover_the_input(tmp_path, monkeypatch, operation):
    path = snapshot()
    row = manifest.load(path)
    row["operation_type"] = operation
    if operation == "data_bulk_update":
        row["payload"]["input_record_count"] = 2
    else:
        row["payload"]["record_ids"] = ["001000000000001", "001000000000002"]
    manifest.save(path, row)
    queued(tmp_path, operation)
    result = {"id": JOB, "state": "JobComplete", "numberRecordsProcessed": 1, "numberRecordsFailed": 0}
    monkeypatch.setattr(tool_launch, "run", lambda *a, **kw: SimpleNamespace(
        returncode=0, stdout=json.dumps({"result": result}), stderr=""))
    assert poll.poll_once(tmp_path)["completed"] == 0
    assert manifest.load(path)["snapshot_status"] != "complete"



def test_package_poll_needs_consistent_status(tmp_path, monkeypatch):
    path = snapshot()
    request = "0HU000000000001"
    manifest.save(path, dict(manifest.load(path), operation_type="package_install",
                             payload={"install_request_id": request}))
    queued(tmp_path, "package_install", request)
    response = {"Id": request, "Status": "Success", "status": "Failed"}
    monkeypatch.setattr(tool_launch, "run", lambda *a, **kw: SimpleNamespace(
        returncode=0, stdout=json.dumps({"result": response}), stderr=""))
    assert poll.poll_once(tmp_path)["completed"] == 0
    assert manifest.load(path)["snapshot_status"] == "pending_finalize_required"
