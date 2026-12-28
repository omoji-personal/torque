"""`torque-revert revert-token grant`: the lifetime it prints is the one the token has."""
from types import SimpleNamespace

import pytest

from jsc_revert import cli, intent_marker

ORG = SimpleNamespace(org_id_18="00D000000000001AAA", alias="example-dev")


def grant(monkeypatch, tmp_path, capsys, kind, *more):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(cli.org_detect, "resolve_org", lambda alias: ORG)
    monkeypatch.setattr(intent_marker, "state_dir", lambda name: tmp_path)
    code = cli.main(["revert-token", "grant", "--org", "example-dev", "--operation-type", kind,
                     "--reason", "JIRA-1234: a made-up reason for this test", *more])
    return code, capsys.readouterr()


@pytest.mark.parametrize("kind", sorted(intent_marker.MAX_TTL_BY_OP_TYPE))
def test_the_printed_lifetime_is_the_real_one(monkeypatch, tmp_path, capsys, kind):
    seen = {}
    monkeypatch.setattr(intent_marker, "mint", lambda **given: seen.update(given) or "x")
    code, said = grant(monkeypatch, tmp_path, capsys, kind)
    assert code == 0 and seen["expiry_seconds"] is None
    assert f"expires:        {intent_marker.MAX_TTL_BY_OP_TYPE[kind] // 60} minutes" in said.out
    code, said = grant(monkeypatch, tmp_path, capsys, kind, "--expires-in", "3")
    assert seen["expiry_seconds"] == 180 and "expires:        3 minutes" in said.out


@pytest.mark.parametrize("kind", sorted(intent_marker.MAX_TTL_BY_OP_TYPE))
def test_grant_warning_names_the_requested_operation(monkeypatch, tmp_path, capsys, kind):
    monkeypatch.setattr(intent_marker, "mint", lambda **given: "acme")
    code, said = grant(monkeypatch, tmp_path, capsys, kind)
    assert code == 0
    warning = next(line for line in said.out.splitlines() if "WARNING" in line)
    assert kind in warning and "--command" in warning
    code, said = grant(monkeypatch, tmp_path, capsys, kind, "--command", "acme")
    assert code == 0 and "WARNING" not in said.out


def test_grant_help_explains_which_characters_count(capsys):
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["revert-token", "grant", "--help"])
    assert exit_info.value.code == 0
    help_text = " ".join(capsys.readouterr().out.split())
    assert "5 non-whitespace" in help_text and "20 non-whitespace" in help_text


def test_no_minutes_is_refused_and_gives_no_token(monkeypatch, tmp_path, capsys):
    kind = sorted(intent_marker.MAX_TTL_BY_OP_TYPE)[0]
    code, said = grant(monkeypatch, tmp_path, capsys, kind, "--expires-in", "0")
    assert code == 1 and "positive" in said.err and not list(tmp_path.rglob("token*"))
    assert not intent_marker._token_path().exists()
