import os
import pytest

from jsc_revert import bundle, org_detect, org_sequence


def test_alias_and_client_changes_still_contend_for_same_org(tmp_path, monkeypatch):
    org = "00D000000000001"
    monkeypatch.setenv("TORQUE_WORKSPACE", str(tmp_path / "client-a"))
    first_snapshot = bundle.new_snapshot_dir(org, "first")[0]
    owner = org_sequence.acquire_lock(org, "first", "snapshot-a", "deploy_metadata")
    try:
        monkeypatch.setenv("TORQUE_WORKSPACE", str(tmp_path / "client-b"))
        second_snapshot = bundle.new_snapshot_dir(org, "second")[0]
        with pytest.raises(org_sequence.LockConflictError):
            org_sequence.acquire_lock(org_detect._pad_to_18(org), "second", "snapshot-b", "deploy_metadata")
        assert first_snapshot.parent != second_snapshot.parent
    finally:
        org_sequence.release(org, "first", owner["owner_token"])


@pytest.mark.parametrize("org", ["../outside", "alias", "00D000000000001AAA", "001000000000001"])
def test_org_lock_rejects_unvalidated_identity(org):
    with pytest.raises(ValueError):
        org_sequence.acquire_lock(org, "alias", "snapshot", "deploy_metadata")


def test_case_distinct_orgs_have_distinct_keys_even_on_windows():
    assert org_sequence.org_lock_path("00D00000000000a").name.lower() != org_sequence.org_lock_path("00D00000000000A").name.lower()


def test_idle_check_does_not_lose_a_live_lease_when_exists_hides_a_lookup_error(tmp_path, monkeypatch):
    org = "00D000000000001"
    monkeypatch.setenv("TORQUE_ORG_LOCK_DIR", str(tmp_path))
    path = org_sequence.org_lock_path(org)
    owner = org_sequence.acquire_lock(org, "acme", "acme", "deploy_metadata")
    try:
        # Since 3.14 Path.exists() also returns False for a failed lookup.
        with monkeypatch.context() as local:
            exists = type(path).exists
            local.setattr(type(path), "exists", lambda p: p != path and exists(p))
            with pytest.raises(org_sequence.LockConflictError):
                with org_sequence.idle_org(org):
                    pytest.fail("idle check ignored the lease")
    finally:
        org_sequence.release(org, "acme", owner["owner_token"])


@pytest.mark.parametrize("encoding,stamp", [("utf-8-sig", "2026-11-01T05:30:00Z"),
                                            ("utf-8", "2026-11-01T05:30:00.5Z")])
def test_valid_lease_still_checks_its_owner_after_delayed_heartbeat(tmp_path, monkeypatch, encoding, stamp):
    import json
    import socket

    lease = tmp_path / "acme.json"
    record = dict(owner_pid=123, owner_hostname=socket.gethostname(), owner_token="acme",
                  heartbeat_at_iso=stamp, acquired_at_iso=stamp)
    lease.write_bytes(json.dumps(record).encode(encoding))
    os.utime(lease, (1_700_000_000, 1_700_000_000))
    monkeypatch.setattr(org_sequence.time, "time", lambda: 1_800_000_000)
    monkeypatch.setattr(org_sequence, "_check_pid_is_jsc_wrapper", lambda pid: org_sequence.PidStatus.WRAPPER)
    assert not org_sequence._is_stale(lease, org_sequence._try_read_lock(lease))


@pytest.mark.parametrize("change", [None, {"owner_pid": -1}, {"owner_pid": 2**64},
                                    {"heartbeat_at_iso": "bad"}, {"owner_hostname": " "}])
def test_damaged_fresh_lock_keeps_the_grace_period(tmp_path, change):
    import json

    path = tmp_path / "acme.lock"
    row = dict(owner_token="acme", owner_pid=1, owner_hostname="beta",
               heartbeat_at_iso=org_sequence._iso_now(), acquired_at_iso=org_sequence._iso_now())
    path.write_bytes(b"\xff" if change is None else json.dumps(dict(row, **change)).encode())
    read = org_sequence._try_read_lock(path)
    assert not org_sequence._is_stale(path, read)
    assert read.status is org_sequence.LockReadStatus.MALFORMED


@pytest.mark.parametrize("code", [0, 1])
def test_inconclusive_local_process_check_keeps_the_lock(monkeypatch, code):
    import subprocess

    with monkeypatch.context() as local:
        local.setattr(org_sequence.sys, "platform", "darwin")
        local.setattr(org_sequence.os, "kill", lambda *_: None)
        local.setattr(subprocess, "run", lambda *a, **kw: subprocess.CompletedProcess([], code, stdout=""))
        status = org_sequence._check_pid_is_jsc_wrapper(1)
    assert status == org_sequence.PidStatus.UNKNOWN


@pytest.mark.parametrize("system", ["linux", "darwin"])
@pytest.mark.parametrize("command,expected", [
    (["python", "-m", "torque", "deploy"], org_sequence.PidStatus.WRAPPER),
    (["python", "-m", "acme"], org_sequence.PidStatus.NOT_WRAPPER),
])
def test_org_lock_recognizes_a_live_module_launch(monkeypatch, system, command, expected):
    import subprocess

    with monkeypatch.context() as local:
        local.setattr(org_sequence.sys, "platform", system)
        local.setattr(org_sequence.os, "kill", lambda *_: None)
        local.setattr(org_sequence.Path, "read_bytes", lambda _: b"\0".join(map(str.encode, command)) + b"\0")
        local.setattr(subprocess, "run", lambda *a, **kw: subprocess.CompletedProcess([], 0, " ".join(command)))
        status = org_sequence._check_pid_is_jsc_wrapper(123)
    assert status == expected


@pytest.mark.parametrize("wait,expected", [(0, None), (258, True), (0xffffffff, False)])
def test_windows_process_object_may_outlive_its_owner(monkeypatch, wait, expected):
    import ctypes
    from types import SimpleNamespace
    from unittest.mock import Mock

    handle = 2**33 + 4
    kernel = SimpleNamespace(OpenProcess=Mock(return_value=handle), CloseHandle=Mock(),
                             WaitForSingleObject=Mock(return_value=wait))
    monkeypatch.setattr(ctypes, "windll", SimpleNamespace(kernel32=kernel), raising=False)
    assert org_sequence._win_pid_alive(123) is expected
    kernel.OpenProcess.assert_called_once_with(0x00100000, False, 123)
    kernel.WaitForSingleObject.assert_called_once_with(handle, 0)
    kernel.CloseHandle.assert_called_once_with(handle)


@pytest.mark.skipif(os.name != "nt", reason="needs a real Windows process handle after exit")
def test_windows_exited_child_no_longer_holds_stale_lease():
    import subprocess
    import sys

    with subprocess.Popen([sys.executable, "-c", "pass"]) as child:
        assert child.wait(timeout=20) == 0
        assert org_sequence._check_pid_is_jsc_wrapper(child.pid) is org_sequence.PidStatus.NOT_WRAPPER


def test_repeated_heartbeat_cannot_turn_a_fresh_lock_into_a_stale_one(tmp_path):
    import json

    path = tmp_path / "acme.lock"
    row = dict(owner_token="acme", owner_pid=1, owner_hostname="beta",
               heartbeat_at_iso=org_sequence._iso_now(), acquired_at_iso=org_sequence._iso_now())
    path.write_text(json.dumps(row)[:-1] + ',"heartbeat_at_iso":"2000-01-01T00:00:00+00:00"}', encoding="utf-8")
    read = org_sequence._try_read_lock(path)
    assert not org_sequence._is_stale(path, read)
    assert read.status == org_sequence.LockReadStatus.MALFORMED
