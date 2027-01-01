"""Offline QA requests, reports and compatibility records."""
import json
import os
from types import SimpleNamespace

import pytest

from jsc_qa import cli, dispatcher, qa_skip_token as legacy

ORG = "00D000000000001AAA"
NOTE = "private Acme note"


@pytest.fixture
def selected(tmp_path, monkeypatch):
    monkeypatch.setenv("TORQUE_WORKSPACE", str(tmp_path))
    monkeypatch.setattr(cli, "_get_org_id_18", lambda alias: ORG)
    return legacy._token_path()


def grant(*args):
    return cli.main(["token-grant", "--org", "acme", "--skip-target", "A3", "--reason", NOTE, *args])


def test_failed_save_preserves_the_previous_record(selected, monkeypatch):
    legacy.mint("skip_surface", ORG, "Vision", "Acme example reason")
    before = selected.read_bytes()

    def full(*args):
        raise OSError("full")

    monkeypatch.setattr(os, "write", full)
    monkeypatch.setattr(os, "fsync", full)
    with pytest.raises(OSError):
        legacy.mint("skip_change_type", ORG, "A3", NOTE)
    assert selected.read_bytes() == before


def test_legacy_path_consistent_for_show_and_explicit_read(tmp_path, monkeypatch):
    monkeypatch.delenv("TORQUE_WORKSPACE", raising=False)
    monkeypatch.setenv("JSC_ROOT", str(tmp_path / "acme"))
    monkeypatch.setenv("JSC_QA_SKIP_TOKEN_PATH", str(tmp_path / "acme.json"))
    legacy.mint("skip_surface", ORG, "Vision", NOTE)
    assert legacy.show()["skip_target"] == "Vision"
    other = tmp_path / "beta.json"
    legacy.mint("skip_change_type", ORG, "A3", NOTE, target_path=other)
    assert legacy.validate_for_skip(ORG, "A3", target_path=other)[0]
    assert legacy.show()["skip_target"] == "Vision"


@pytest.mark.parametrize("action", ["token-show", "token-revoke", "token-grant"])
@pytest.mark.parametrize("old", [b'{"note":"private Acme note"}', b'{"unfinished":', b"[]", b"\xff"])
def test_foreign_or_damaged_qa_record_kept(selected, capsys, action, old):
    selected.parent.mkdir(parents=True)
    selected.write_bytes(old)
    status = grant() if action == "token-grant" else cli.main([action])
    shown = capsys.readouterr()
    assert status != 0 and selected.read_bytes() == old
    assert NOTE not in shown.out + shown.err and "No QA skip token" not in shown.out


def test_qa_record_does_not_follow_a_link(selected, capsys):
    selected.parent.mkdir(parents=True)
    note = selected.with_name("beta.json")
    note.write_text(NOTE, encoding="utf-8")
    try:
        selected.symlink_to(note)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable")
    assert grant() != 0 and note.read_text(encoding="utf-8") == NOTE
    assert selected.is_symlink()


@pytest.mark.parametrize("change", [[], {"schema_version": True}, {"operation_type": []}, {"reason": None},
                                    {"expiry_iso": "bad date"}])
def test_damaged_qa_record_is_not_consumed(selected, change):
    legacy.mint("skip_change_type", ORG, "A3", NOTE)
    body = {**legacy.show(), **change} if isinstance(change, dict) else change
    selected.write_text(json.dumps(body), encoding="utf-8")
    ok, detail = legacy.validate_for_skip(ORG, "A3")
    assert not ok and selected.exists() and NOTE not in detail


def test_concurrent_qa_record_replacement_is_preserved(selected, monkeypatch):
    legacy.mint("skip_change_type", ORG, "A3", NOTE)
    newer = selected.with_name("beta.json")
    legacy.mint("skip_surface", ORG, "Vision", NOTE, target_path=newer)
    user = legacy._current_user_name()

    def replace_during_read():
        newer.replace(selected)
        return user

    monkeypatch.setattr(legacy, "_current_user_name", replace_during_read)
    assert not legacy.validate_for_skip(ORG, "A3")[0]
    assert legacy.show()["skip_target"] == "Vision"


def test_zero_expiry_is_not_the_default(selected):
    assert grant("--expires-in", "0") != 0
    assert not selected.exists()


def test_grant_confirmation_omits_private_reason(selected, capsys):
    assert grant() == 0
    shown = capsys.readouterr()
    assert NOTE not in shown.out + shown.err
    assert legacy.show()["reason"] == NOTE


def test_revoke_removes_the_record_once(selected, capsys):
    legacy.mint("skip_surface", ORG, "Vision", NOTE)
    assert cli.main(["token-revoke"]) == 0
    assert "QA skip token revoked" in capsys.readouterr().out
    assert not selected.exists()
    assert cli.main(["token-revoke"]) == 0
    assert "No token to revoke" in capsys.readouterr().out


@pytest.mark.parametrize("action", ["token-grant", "token-revoke", "token-show"])
def test_qa_record_storage_errors_are_command_failures(selected, monkeypatch, action, capsys):
    def deny(*args, **kwargs):
        raise PermissionError("read-only")

    monkeypatch.setattr(legacy, {"token-grant": "mint", "token-revoke": "revoke", "token-show": "show"}[action], deny)
    assert (grant() if action == "token-grant" else cli.main([action])) == 2
    assert "could not read or save QA data" in capsys.readouterr().err


@pytest.mark.parametrize("status,records", [
    (1, [{"Id": ORG}]), (False, [{"Id": ORG}]), (0, [{"Id": ORG}, {"Id": ORG}]),
    (0, {"a": 1}), (0, 3), (0, [{"Id": ORG[:-1] + " "}]),
])
def test_ambiguous_organization_cannot_identify_the_target(monkeypatch, status, records):
    payload = json.dumps({"status": status, "result": {"records": records}})
    monkeypatch.setattr("jsc_common.tools.run", lambda *a, **k: SimpleNamespace(returncode=0, stdout=payload))
    assert cli._get_org_id_18("acme") is None


@pytest.mark.parametrize("description,extra,expected", [
    ("C5", ["--change-type", "Z99"], 2), (NOTE, [], 2), ("C5 C6 " + NOTE, [], 0),
])
def test_report_covers_requested_types_and_keeps_notes_private(monkeypatch, capsys, description, extra, expected):
    monkeypatch.setattr(cli, "_is_production_alias", lambda alias: False)
    monkeypatch.setattr(dispatcher, "dispatch_surface", lambda name, *a, **k: dispatcher.DispatchResult(name, "PASS", "ok"))
    assert cli.main(["run", description, "--org", "acme", *extra]) == expected
    shown = capsys.readouterr()
    assert NOTE not in shown.out + shown.err


def test_manual_steps_do_not_redisplay_the_description(monkeypatch, capsys, tmp_path):
    monkeypatch.setenv("TORQUE_WORKSPACE", str(tmp_path))
    monkeypatch.setattr(cli, "_is_production_alias", lambda alias: False)
    monkeypatch.setattr(dispatcher, "dispatch_surface",
                        lambda name, org, description, **kw: dispatcher.dispatch_funct_mcp(org, description))
    assert cli.main(["run", "C5 " + NOTE, "--org", "acme"]) == 3
    assert NOTE not in capsys.readouterr().out


def test_explicitly_empty_selection_cannot_fall_back_to_another_record(monkeypatch, tmp_path):
    legacy_file = tmp_path / "beta.json"
    legacy.mint("skip_surface", ORG, "Vision", NOTE, target_path=legacy_file)
    monkeypatch.setenv("TORQUE_WORKSPACE", "")
    monkeypatch.setenv("JSC_QA_SKIP_TOKEN_PATH", str(legacy_file))
    assert not legacy.validate_for_skip(ORG, "Vision")[0]
    assert legacy_file.exists()


def test_duplicate_record_keys_are_not_consumed(selected):
    legacy.mint("skip_surface", ORG, "Vision", NOTE)
    old = selected.read_bytes()
    selected.write_bytes(b'{"skip_target":"A3",' + old[1:])
    assert not legacy.validate_for_skip(ORG, "Vision")[0]
    assert selected.exists()


def test_only_one_qa_reader_consumes_the_record(selected):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    legacy.mint("skip_change_type", ORG, "A3", NOTE)
    start = Barrier(4)

    def read(_):
        start.wait(timeout=10)
        return legacy.validate_for_skip(ORG, "A3")[0]

    with ThreadPoolExecutor(max_workers=4) as pool:
        assert sum(pool.map(read, range(4))) == 1
