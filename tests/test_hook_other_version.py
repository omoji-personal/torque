"""A workspace whose gate hook runs another installation's Torque: upgrade, ai-access and doctor say so,
and `workspace upgrade --move-hook` points Torque's own entries at this installation."""
import json
import subprocess
import sys

import pytest

import torque
from torque import cli, gate_antigravity as agy, permissions, workspace as ws

HERE = sys.executable.replace("\\", "/")
OLD = "/opt/old torque/bin/python"


@pytest.fixture
def old(tmp_path, monkeypatch):
    """A build-only workspace whose two hooks were written by an older Torque in another place."""
    monkeypatch.setattr(permissions, "torque_version_of", lambda python: "2.0.0a26" if python == OLD else torque.__version__)
    root = ws.init_workspace(tmp_path / "firm", "Firm")
    permissions.wire_gate_hooks(root, antigravity=True, python=OLD)
    ws.set_ai_access(root, "build-only")
    return root


def run(capsys, *argv):
    code = cli.main([str(word) for word in argv])
    return code, capsys.readouterr().out


def claude(root):
    return json.loads((root / ".claude" / "settings.json").read_text(encoding="utf-8"))["hooks"]["PreToolUse"]


def test_other_gate_is_found_with_its_version(old):
    rows = permissions.other_gates(old)
    assert [(row["host"], row["python"], row["version"], row["movable"]) for row in rows] == [
        ("Claude Code", OLD, "2.0.0a26", True), ("Antigravity", OLD, "2.0.0a26", True)]


@pytest.mark.parametrize("argv", [["workspace", "upgrade"], ["workspace", "upgrade", "--check"], ["workspace", "upgrade", "--overlay"]])
def test_upgrade_says_that_the_old_gate_still_runs(old, capsys, argv):
    _, out = run(capsys, *argv, old)
    assert "still runs Torque 2.0.0a26" in out and "--move-hook" in out and torque.__version__ in out
    assert claude(old)[0]["hooks"][0]["command"] == OLD          # said, not done


def test_ai_access_and_doctor_say_it_too(old, capsys):
    _, out = run(capsys, "workspace", "ai-access", "build-only", "--path", old)
    assert "still runs Torque 2.0.0a26" in out
    _, out = run(capsys, "doctor", "--workspace", old)
    assert "still runs Torque 2.0.0a26" in out and "--move-hook" in out


def test_move_hook_points_both_hosts_here_and_keeps_the_rest(old, capsys):
    path = old / ".claude" / "settings.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    mine = {"matcher": "Bash", "hooks": [{"type": "command", "command": "my-own-check"}]}
    data["hooks"]["PreToolUse"].insert(0, mine)
    data["model"] = "mine"
    path.write_text(json.dumps(data), encoding="utf-8")
    code, out = run(capsys, "workspace", "upgrade", old, "--move-hook")
    assert code == 0 and "still runs" not in out and "now runs this Torque" in out
    after = json.loads(path.read_text(encoding="utf-8"))
    assert after["model"] == "mine" and after["hooks"]["PreToolUse"][0] == mine
    assert after["hooks"]["PreToolUse"][1]["hooks"] == [permissions.gate_hook_item(sys.executable)]
    agents = json.loads((old / ".agents" / "hooks.json").read_text(encoding="utf-8"))
    assert agents[agy.HOOK_NAME]["PreToolUse"][0]["hooks"][0]["command"] == agy.hook_command(sys.executable)
    assert permissions.other_gates(old) == []


def test_check_with_move_hook_writes_nothing(old, capsys):
    before = (old / ".claude" / "settings.json").read_bytes()
    _, out = run(capsys, "workspace", "upgrade", old, "--move-hook", "--check")
    assert (old / ".claude" / "settings.json").read_bytes() == before and "still runs Torque 2.0.0a26" in out


def test_an_entry_the_owner_wrote_is_named_and_left(old, capsys):
    path = old / ".claude" / "settings.json"
    own = {"type": "command", "command": OLD, "args": ["-m", "torque.gate"]}
    path.write_text(json.dumps({"hooks": {"PreToolUse": [{"matcher": ".*", "hooks": [own]}]}}), encoding="utf-8")
    _, out = run(capsys, "workspace", "upgrade", old, "--move-hook")
    assert claude(old)[0]["hooks"] == [own] and "still runs Torque 2.0.0a26" in out and "yourself" in out


def test_the_same_version_elsewhere_and_this_one_say_nothing(tmp_path, monkeypatch, capsys):
    root = ws.init_workspace(tmp_path / "firm", "Firm")
    permissions.wire_gate_hooks(root, antigravity=True, python=OLD)
    monkeypatch.setattr(permissions, "torque_version_of", lambda python: torque.__version__)
    assert permissions.other_gates(root) == []
    assert "still runs" not in run(capsys, "workspace", "upgrade", root)[1]


def test_connected_mode_names_its_own_command(old, capsys):
    config = json.loads((old / "workspace.json").read_text(encoding="utf-8"))
    (old / "workspace.json").write_text(json.dumps({**config, "ai_access": "connected", "approval": "required"}), encoding="utf-8")
    before = (old / ".claude" / "settings.json").read_bytes()
    _, out = run(capsys, "workspace", "upgrade", old, "--move-hook")
    assert (old / ".claude" / "settings.json").read_bytes() == before
    assert "torque approval permissions" in out and "--with-hooks" in out


def test_the_version_comes_from_the_other_installation(tmp_path, monkeypatch):
    assert permissions.torque_version_of(HERE) == torque.__version__
    assert permissions.torque_version_of(str(tmp_path / "missing")) is None
    asked = []

    def answer(argv, **_):
        asked.append(argv[:3])
        return subprocess.CompletedProcess(argv, 0, "2.0.0a19\n", "")
    monkeypatch.setattr(permissions.subprocess, "run", answer)
    assert permissions.torque_version_of(OLD) == "2.0.0a19" and asked == [[OLD, "-I", "-c"]]
