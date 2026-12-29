"""Approval progress, view and log output with ordinary file and clock differences."""
from fnmatch import fnmatchcase

import pytest

from test_approval import request, setup
from torque import approval, workspace as ws


def test_payload_name_in_a_different_encoding(tmp_path, monkeypatch):
    # The name returned by a POSIX directory listing for a Latin-1 filename.
    path = tmp_path / b"caf\xe9.txt".decode("utf-8", "surrogateescape")
    monkeypatch.setattr(approval, "_payload_entries", lambda *a, **kw: [(path, "a" * 64)])
    with pytest.raises(ws.WorkspaceError, match="UTF-8"):
        approval.payload_digest(["sf", "project", "deploy", "start", "-d", "."], tmp_path)


def test_decision_does_not_create_missing_folders(setup):
    root, *_ = setup
    req = request(*setup)
    consumed = approval._dirs(root, "Acme", create=False)["consumed"]
    consumed.rename(consumed.with_name("saved"))
    assert approval.decision(root, "Acme", req["id"])[0] == "pending"
    assert not consumed.exists()


def test_view_names_the_deploy_alias():
    assert approval.operation_for("command", "sf start deploy project".split(), None) == "deploy"


def test_log_since_uses_instants():
    cutoff = "2026-12-25T12:00:00+01:00"
    assert not approval._before(cutoff, "2026-12-25T11:30:00+00:00")
    assert approval._before(cutoff, "2026-12-25T12:30:00+02:00")
    assert approval._before("2026-12-25", "2026-12-24T23:59:59+00:00")
    assert not approval._before(cutoff, "unreadable")


def test_no_extra_poll_at_deadline(monkeypatch):
    monkeypatch.setattr(approval, "decision", lambda *a, **kw: ("pending", {}))
    ticks = iter([0, 99, 99.999, 100.001])
    sleeps = []
    state, _ = approval.wait_for_decision(None, None, None, 100, clock=lambda: next(ticks, 101), sleep=sleeps.append)
    assert state == "timeout" and sum(sleeps) < .01


def test_brackets_in_the_working_folder_are_literal():
    reads, _ = approval.delegated_path_patterns("acme", "work/acme [old]/project")
    for filename in ("work/acme [old]/project/A.cls", "work/acme [old]/sfdx-project.json"):
        assert any(fnmatchcase(filename, pattern) for pattern in reads)


def test_wait_requires_positive_interval(monkeypatch):
    monkeypatch.setattr(approval, "decision", lambda *a, **kw: ("pending", {}))
    ticks = iter(range(12))
    with pytest.raises(ws.WorkspaceError, match="poll"):
        approval.wait_for_decision(None, None, None, 10, poll=0, clock=lambda: next(ticks), sleep=lambda n: None)
