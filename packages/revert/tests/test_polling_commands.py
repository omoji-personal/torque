"""The poller asks for the status of a submitted job and does nothing else. Its queue is a plain file in the client's
folder, so nothing read from it may decide which command runs."""
import json
import os
from types import SimpleNamespace

import pytest

from jsc_revert import org_sequence, post_deploy_polling as poll, tool_launch

DEPLOY, BULK, INSTALL = "0Af000000000001AAA", "750000000000001AAA", "0Hf000000000001AAA"


@pytest.fixture
def ran(tmp_path, monkeypatch):
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        return SimpleNamespace(returncode=1, stdout='{"status": 1}', stderr="")
    monkeypatch.setattr(tool_launch, "run", run)
    monkeypatch.setattr(poll.mf, "load_by_id", lambda *a: (tmp_path, {}))
    monkeypatch.setattr(org_sequence, "_is_stale", lambda *a: True)
    return calls


def queue(folder, **changes):
    entry = {"queue_entry_id": "q1", "snapshot_id": "s1", "org_id_short": "00D000000000001", "alias": "acme-prod",
             "operation_type": "deploy_metadata", "job_id": DEPLOY, "submitted_at": "2026-01-01T00:00:00Z",
             "retry_count": 0, "next_poll_at": "2026-01-01T00:00:00Z", "status": "pending", **changes}
    folder.mkdir(exist_ok=True)
    with (folder / "queue.jsonl").open("a", encoding="utf-8") as file:
        file.write(json.dumps(entry) + "\n")
    return folder


@pytest.mark.parametrize("stored", [
    ["sf", "project", "deploy", "start", "--target-org", "beta-prod"],
    ["sf", "data", "query", "-q", "SELECT Id FROM Contact", "--target-org", "beta-prod"], ["touch", "made"]])
def test_a_command_written_into_the_queue_is_never_run(tmp_path, ran, stored):
    poll.poll_once(queue(tmp_path / "q", sf_report_command=stored))
    assert ran == [["sf", "project", "deploy", "report", "--target-org", "acme-prod", "--job-id", DEPLOY, "--json"]]


@pytest.mark.parametrize("operation,job,expected", [
    ("deploy_metadata", DEPLOY, "project deploy report --target-org acme-prod --job-id"),
    ("deploy_quick_promote", DEPLOY, "project deploy report --target-org acme-prod --job-id"),
    ("deploy_resume", DEPLOY, "project deploy report --target-org acme-prod --job-id"),
    ("revert", DEPLOY, "project deploy report --target-org acme-prod --job-id"),
    ("data_bulk_update", BULK, "data update resume --target-org acme-prod --job-id"),
    ("data_bulk_upsert", BULK, "data upsert resume --target-org acme-prod --job-id"),
    ("data_bulk_import", BULK, "data import resume --target-org acme-prod --job-id"),
    ("data_bulk_delete", BULK, "data delete resume --target-org acme-prod --job-id"),
    ("package_install", INSTALL, "package install report --target-org acme-prod --request-id"),
    ("package_uninstall", INSTALL, "package uninstall report --target-org acme-prod --request-id")])
def test_each_kind_of_job_has_one_status_command(tmp_path, ran, operation, job, expected):
    poll.poll_once(queue(tmp_path / "q", operation_type=operation, job_id=job))
    assert ran[0] == ["sf", *expected.split(), job, "--json"]


@pytest.mark.parametrize("changes", [
    {"job_id": "--help"}, {"job_id": DEPLOY + " --target-org x"}, {"job_id": ""}, {"job_id": None}, {"job_id": [DEPLOY]},
    {"alias": "--target-org=beta-prod"}, {"alias": ""}, {"alias": None}, {"alias": "a\nb"},
    {"operation_type": "org_shell"}, {"operation_type": ""}, {"operation_type": None}, {"operation_type": ["revert"]}])
def test_an_entry_that_names_no_plain_job_runs_nothing_and_stays_pending(tmp_path, ran, changes):
    folder = queue(tmp_path / "q", **changes)
    assert poll.poll_once(folder)["polled"] == 1
    assert ran == [] and json.loads((folder / "queue.jsonl").read_text(encoding="utf-8"))["status"] == "pending"


def test_polling_one_org_leaves_the_other_orgs_entries_alone(tmp_path, ran, capsys):
    folder = queue(queue(tmp_path / "q"), alias="beta-prod", queue_entry_id="q2")
    assert poll.main(["poll", "--queue-dir", str(folder), "--target-org", "acme-prod"]) == 0
    assert [c[c.index("--target-org") + 1] for c in ran] == ["acme-prod"]
    assert json.loads(capsys.readouterr().out)["polled"] == 1
    kept = [json.loads(line) for line in (folder / "queue.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [e["retry_count"] for e in kept] == [1, 0]


def test_the_command_line_passes_the_org_on(monkeypatch):
    from jsc_revert.cli import build_parser
    seen = []
    monkeypatch.setattr(poll, "main", lambda args: seen.append(args) or 0)
    args = build_parser().parse_args(["post-deploy", "poll", "--target-org", "acme-prod"])
    assert args.func(args) == 0 and seen == [["poll", "--target-org", "acme-prod"]]


def test_a_new_entry_holds_no_command(tmp_path):
    poll.enqueue("s1", "00D000000000001", "acme-prod", "deploy_metadata", DEPLOY, queue_dir=tmp_path)
    [entry] = poll._load_entries(tmp_path / "queue.jsonl")
    assert "sf_report_command" not in entry


@pytest.mark.skipif(os.name == "nt", reason="POSIX file mode bits")
def test_first_queue_write_is_as_private_as_a_rewrite(tmp_path):
    path = tmp_path / "queue.jsonl"
    previous = os.umask(0o002)
    try:
        poll.enqueue("s1", "00D000000000001", "acme", "deploy_metadata", DEPLOY, queue_dir=tmp_path)
        initial = path.stat().st_mode & 0o777
        poll._rewrite_queue(path, poll._load_entries(path))
    finally:
        os.umask(previous)
    assert initial == path.stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize("failed_lookup", [1, 2])
def test_failed_lookup_cannot_empty_a_queue(tmp_path, ran, monkeypatch, failed_lookup):
    folder = queue(tmp_path / "q", next_poll_at="2099-01-01T00:00:00Z")
    path = folder / "queue.jsonl"
    exists = type(path).exists
    lookups = 0

    def sometimes_unavailable(p):
        nonlocal lookups
        if p == path:
            lookups += 1
            if lookups == failed_lookup:
                return False  # Path.exists() after a transient I/O error on 3.14
        return exists(p)

    monkeypatch.setattr(type(path), "exists", sometimes_unavailable)
    stats = poll.poll_once(folder)
    assert json.loads(path.read_bytes())["queue_entry_id"] == "q1"
    assert stats["deferred"] == 1 and ran == []


@pytest.mark.parametrize("operation", ["_lock_exclusive", "_unlock"])
def test_queue_lock_always_closes_its_handle(tmp_path, monkeypatch, operation):
    closed = []
    fake = SimpleNamespace(open=lambda *args: 42, close=closed.append, O_CREAT=1, O_RDWR=2)
    monkeypatch.setattr(poll, "os", fake)
    monkeypatch.setattr(poll, "_lock_exclusive", lambda fd: None)

    def failed(fd):
        raise OSError("lock busy")

    monkeypatch.setattr(poll, operation, failed)
    with pytest.raises(OSError, match="lock busy"):
        with poll._queue_lock(tmp_path):
            pass
    assert closed == [42]


@pytest.fixture
def signals(monkeypatch):
    handlers = {2: "original interrupt", 15: "original termination"}

    def install(number, handler):
        earlier = handlers[number]
        handlers[number] = handler
        return earlier

    monkeypatch.setattr(poll, "signal", SimpleNamespace(SIGINT=2, SIGTERM=15, signal=install))
    return handlers


@pytest.mark.parametrize("stop", [2, 15, "error"])
def test_daemon_returns_signal_handlers_to_the_caller(tmp_path, monkeypatch, signals, stop):
    before = signals.copy()

    def poll_once(*args):
        if stop == "error":
            raise OSError("queue unavailable")
        signals[stop](stop, None)
        return dict(polled=0, completed=0, failed=0, exhausted=0)

    monkeypatch.setattr(poll, "poll_once", poll_once)
    if stop == "error":
        with pytest.raises(OSError, match="queue unavailable"):
            poll.run_daemon(tmp_path)
    else:
        assert poll.run_daemon(tmp_path) == 0
    assert signals == before


def test_daemon_does_not_start_another_poll_after_timeout(tmp_path, monkeypatch, signals):
    sleeps, calls = [], []
    monkeypatch.setattr(poll, "time", SimpleNamespace(monotonic=lambda: sum(sleeps), sleep=sleeps.append))
    monkeypatch.setattr(poll, "poll_once", lambda *a: calls.append(sum(sleeps)) or
                        dict(polled=0, completed=0, failed=0, exhausted=0))
    assert poll.run_daemon(tmp_path, poll_interval_s=60, timeout_s=2) == 0
    assert calls == [0] and sum(sleeps) == 2


def test_the_poller_hands_over_exact_arguments_when_sf_is_a_cmd_file(tmp_path, windows_sf_cmd, monkeypatch):
    entry = {"operation_type": "data_bulk_update", "org_id_short": "00D000000000001",
             "snapshot_id": "test", "alias": "acme", "job_id": BULK}

    def report(command, **kwargs):
        assert command == poll.report_command(entry)
        result = {"id": BULK, "state": "JobComplete", "numberRecordsProcessed": 3, "numberRecordsFailed": 0}
        return SimpleNamespace(returncode=0, stdout=json.dumps({"result": {"jobInfo": result}}), stderr="")
    monkeypatch.setattr(tool_launch, "run", report)
    monkeypatch.setattr(poll.mf, "load_by_id", lambda *a: (tmp_path, {}))

    assert poll._poll_one(entry) == "complete"
