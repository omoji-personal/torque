"""`torque doctor` without --workspace, started inside a workspace: it checks no workspace,
so it says which one it left out and how to check it. It never selects one by itself."""
import json

import pytest

from torque import cli, workspace as ws


def doctor(capsys, *args):
    code = cli.main(["doctor", *args])
    return code, capsys.readouterr().out


@pytest.fixture
def firm(tmp_path):
    return ws.init_workspace(tmp_path / "firm folder", "Example Firm")


@pytest.mark.parametrize("below", ["", "clients"])
def test_the_workspace_around_the_folder_is_named_not_checked(firm, monkeypatch, capsys, below):
    monkeypatch.chdir(firm / below)
    code, output = doctor(capsys, "--json")
    report = json.loads(output)
    command = ws.command_text(["torque", "doctor", "--workspace", str(firm.resolve())])
    assert report["workspace"] is None and "ai_access" not in report
    assert report["workspace_not_checked"] == str(firm.resolve())
    assert command in report["next_actions"][0] and "not checked" in report["next_actions"][0]
    monkeypatch.chdir(firm.parent)
    outside, plain = doctor(capsys, "--json")
    assert code == outside and report["ready"] == json.loads(plain)["ready"]  # advice, never a different answer


def test_the_text_says_it_too(firm, monkeypatch, capsys):
    monkeypatch.chdir(firm)
    _, output = doctor(capsys)
    assert ws.command_text(["torque", "doctor", "--workspace", str(firm.resolve())]) in output


def test_a_damaged_workspace_file_does_not_stop_the_installation_check(firm, monkeypatch, capsys):
    monkeypatch.chdir(firm)
    (firm / "workspace.json").write_text("{", encoding="utf-8")
    _, output = doctor(capsys, "--json")
    assert json.loads(output)["workspace_not_checked"] == str(firm.resolve())


def test_silent_when_the_workspace_is_named_or_there_is_none(firm, monkeypatch, capsys):
    monkeypatch.chdir(firm)
    named = json.loads(doctor(capsys, "--workspace", ".", "--json")[1])
    monkeypatch.chdir(firm.parent)
    none = json.loads(doctor(capsys, "--json")[1])
    for report in (named, none):
        assert report["workspace_not_checked"] is None
        assert not any("not checked" in action and "--workspace" in action for action in report["next_actions"])


def test_a_working_folder_that_cannot_be_read_is_no_error(monkeypatch, capsys):
    monkeypatch.setattr(cli.Path, "cwd", classmethod(lambda cls: (_ for _ in ()).throw(FileNotFoundError())))
    assert json.loads(doctor(capsys, "--json")[1])["workspace_not_checked"] is None
