"""Connected mode starts only behind a hook that answers a test call, under every host
`torque launch` can start; the setup command writes that hook for both; and
Antigravity's hook command refuses a call itself when the gate cannot start."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from torque import cli, cli_approval, gate_antigravity as agy, hook_check, hosts, permissions, workspace as ws
from torque.presence import Presence

YES = lambda: Presence(True, "")
CONSENT = {"schema": "torque.consent/1", "status": "active"}
HOSTS = [host.key for host in hosts.HOSTS]


@pytest.fixture
def connected(tmp_path, monkeypatch):
    root = ws.init_workspace(tmp_path / "firm", "Firm")
    ws.add_client(root, "Acme")
    ws.set_ai_access(root, "connected", approval="required", presence=YES)
    monkeypatch.chdir(tmp_path)
    for key in ("TORQUE_CLIENT", "TORQUE_WORKSPACE", "TORQUE_LAUNCH", hosts.HOOK_HOST_ENV):
        monkeypatch.setenv(key, "placeholder")
        monkeypatch.delenv(key)
    monkeypatch.setattr("torque.consent.consent_problems", lambda consent, client=None: [])
    monkeypatch.setattr("torque.consent.load_consent", lambda root, client: dict(CONSENT))
    return Path(root)


def set_up(root):
    """What `torque approval permissions --write --with-hooks` does after its presence check."""
    permissions.write_settings(root, presence=YES, with_hooks=True)
    return hook_check.wire_antigravity(root, sys.executable)


def start(root, host):
    ran = []
    cli_approval.launch(root, "Acme", [], execvp=lambda *a: ran.append(a[0]), presence=YES, host=host)
    return ran


def refused(root, host):
    with pytest.raises(ws.WorkspaceError) as info:
        start(root, host)
    text = str(info.value)
    assert text.startswith("Connected mode did not start: Torque's safety check for "), text
    assert os.environ.get("TORQUE_LAUNCH") is None
    records = root / "clients" / "acme" / "approvals" / "consumed"
    assert not records.is_dir() or not list(records.iterdir()), "a refused start wrote a launch record"
    return text


def hook_file(root, host):
    return root.joinpath(*hosts.get(host).hook_file.split("/"))


def change(root, host, edit):
    path = hook_file(root, host)
    data = json.loads(path.read_text(encoding="utf-8"))
    edit(data)
    path.write_text(json.dumps(data), encoding="utf-8")


def pre_entries(data, host):
    return data["hooks"]["PreToolUse"] if host == "claude" else data[agy.HOOK_NAME]["PreToolUse"]


def test_the_check_knows_every_host_a_launch_can_start():
    # A host added to the registry needs its own answer in hook_check before a launch may start it.
    assert HOSTS == ["claude", "antigravity"]
    with pytest.raises(hosts.UnknownHost):
        hosts.resolve("codex")


@pytest.mark.parametrize("host", HOSTS)
def test_a_connected_session_starts_behind_a_working_hook(connected, host):
    assert set_up(connected)["status"] == "added"
    assert start(connected, host) == [hosts.get(host).binary]


@pytest.mark.parametrize("host", HOSTS)
def test_no_hook_no_start_and_the_command_named_repairs_it(connected, host):
    text = refused(connected, host)
    assert f"is missing from {hosts.get(host).hook_file}" in text
    command = text.split("Repair it with: ")[1]
    assert command == ws.command_text(["torque", "approval", "permissions", "--workspace", str(connected), "--write",
                                       "--with-hooks"])
    set_up(connected)
    assert start(connected, host) == [hosts.get(host).binary]


def test_the_two_refusals_read_the_same_but_for_the_host(connected):
    texts = {host: refused(connected, host) for host in HOSTS}
    neutral = {text.replace(hosts.get(host).name, "HOST").replace(hosts.get(host).hook_file, "FILE")
               for host, text in texts.items()}
    assert len(neutral) == 1, texts


FAULTS = {"moved": "the interpreter is gone", "silent": "the hook answers nothing",
          "permissive": "the hook allows everything", "narrow": "the matcher covers one tool"}


@pytest.mark.parametrize("fault", FAULTS)
@pytest.mark.parametrize("host", HOSTS)
def test_a_changed_or_silent_hook_does_not_start_a_session(connected, tmp_path, host, fault):
    set_up(connected)
    module = "torque.gate" if host == "claude" else agy.HOOK_MODULE
    answer = {"silent": "pass", "permissive": 'print(\'{"decision": "allow"}\')'}.get(fault)

    def edit(data):
        entry = pre_entries(data, host)[0]
        item = entry["hooks"][0]
        if fault == "narrow":
            entry["matcher"] = "Bash" if host == "claude" else "run_command"
        elif fault == "moved":
            gone = str(tmp_path / "moved" / "python")
            if host == "claude":
                item["command"] = gone
            else:
                item["command"] = agy.hook_command(gone)
        elif host == "claude":
            item["args"] = ["-I", "-c", f"{answer} # {module}"]
        else:
            script = tmp_path / "answers.py"
            script.write_text(answer + "\n", encoding="utf-8")
            item["command"] = f'"{sys.executable}" -I "{script}" {module}'
    change(connected, host, edit)
    text = refused(connected, host)
    assert ("does not cover every tool call" if fault == "narrow" else "did not pass a test call") in text


@pytest.mark.parametrize("fault", ["moved", "narrow", "off"])
def test_the_setup_command_repairs_torques_own_antigravity_entry(connected, tmp_path, fault):
    set_up(connected)

    def edit(data):
        spec = data[agy.HOOK_NAME]
        if fault == "off":
            spec["enabled"] = False
        elif fault == "narrow":
            spec["PreToolUse"][0]["matcher"] = "run_command"
        else:
            spec["PreToolUse"][0]["hooks"][0]["command"] = agy.hook_command(str(tmp_path / "moved" / "python"))
    change(connected, "antigravity", edit)
    refused(connected, "antigravity")
    assert set_up(connected)["status"] == "converted"
    assert start(connected, "antigravity") == ["agy"]


def test_hooks_turned_off_in_claude_codes_settings_are_named(connected):
    set_up(connected)
    change(connected, "claude", lambda data: data.update(disableAllHooks=True))
    text = refused(connected, "claude")
    assert "disableAllHooks" in text and "Repair it with" not in text


def test_the_setup_keeps_every_other_antigravity_hook(connected):
    mine = {"type": "command", "command": "echo firm-hook"}
    theirs = {"firm-hook": {"enabled": False, "PreToolUse": [{"matcher": "run_command", "hooks": [mine]}]}}
    path = hook_file(connected, "antigravity")
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(theirs), encoding="utf-8")
    set_up(connected)
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["firm-hook"] == theirs["firm-hook"] and agy.HOOK_NAME in data
    assert set_up(connected)["status"] == "present"


def test_the_setup_leaves_an_unreadable_hook_file_and_says_so(connected):
    path = hook_file(connected, "antigravity")
    path.parent.mkdir(exist_ok=True)
    path.write_text("{ not json", encoding="utf-8")
    row = set_up(connected)
    assert row["status"] == "failed" and path.read_text(encoding="utf-8") == "{ not json"


def with_windows_powershell(monkeypatch):
    """The offline runner's PATH holds its own tools only. Windows always has this folder on
    PATH, and the hook's answer for a gate that cannot start comes from there."""
    if os.name == "nt":
        folder = os.path.join(os.environ["SYSTEMROOT"], "System32", "WindowsPowerShell", "v1.0")
        monkeypatch.setenv("PATH", os.environ["PATH"] + os.pathsep + folder)


def ask(root, command, call):
    return subprocess.run(command, shell=True, cwd=root / ".agents", capture_output=True, text=True, timeout=120,
                          input=json.dumps({"hookEventName": "PreToolUse", "toolCall": call, "stepIdx": 1,
                                            "workspacePaths": [str(root)], "conversationId": "c"}))


def bare_python(tmp_path):
    """An interpreter that starts and has no Torque: `-I` leaves this checkout off its path."""
    base = getattr(sys, "_base_executable", None) or sys.executable
    probe = subprocess.run([base, "-I", "-c", "import torque"], capture_output=True)
    if probe.returncode == 0:
        pytest.skip("the base interpreter holds Torque")
    return base


@pytest.mark.parametrize("cause", ["no such program", "no Torque in it"])
def test_antigravitys_hook_refuses_the_call_itself_when_the_gate_cannot_start(connected, tmp_path, monkeypatch, cause):
    with_windows_powershell(monkeypatch)
    (connected / ".agents").mkdir(exist_ok=True)
    python = str(tmp_path / "moved" / "python") if cause == "no such program" else bare_python(tmp_path)
    run = ask(connected, agy.hook_command(python), {"name": "run_command", "args": {"CommandLine": "touch ran.txt"}})
    # Antigravity uses the answer only of a hook that exits 0 and prints one JSON object.
    assert run.returncode == 0, run
    answer = json.loads(run.stdout)
    assert answer["decision"] == "deny" and "torque doctor" in answer["reason"]


@pytest.mark.parametrize("mode", ["full", "build-only", "connected"])
def test_a_working_antigravity_hook_answers_as_the_gate_does(tmp_path, monkeypatch, mode):
    root = Path(ws.init_workspace(tmp_path / "firm", "Firm"))
    ws.add_client(root, "Acme")
    if mode != "full":
        ws.set_ai_access(root, mode, approval="required" if mode == "connected" else None, presence=YES)
    permissions.wire_gate_hooks(root, claude=False, antigravity=True)
    command = json.loads(hook_file(root, "antigravity").read_text())[agy.HOOK_NAME]["PreToolUse"][0]["hooks"][0]["command"]
    plain = command.split(" || ")[0]
    # The argument names Antigravity CLI 1.6.4 was seen to send on Linux.
    calls = [("read_file", {"Path": str(root / "AGENTS.md")}, "allow"),
             ("write_file", {"Path": str(root / "notes.md"), "Content": "x", "Overwrite": True}, "ask"),
             ("edit_file", {"Path": str(root / "notes.md"), "Target": "x", "Replacement": "y"}, "ask"),
             # Connected mode cannot check this one, and under Antigravity its question is a refusal.
             ("run_command", {"CommandLine": "git --version", "WaitMsBeforeAsync": 500, "toolSummary": "version"},
              "deny" if mode == "connected" else "ask"),
             ("run_command", {"CommandLine": "ls docs", "WaitMsBeforeAsync": 500, "toolSummary": "list"}, "ask")]
    for name, args, expected in calls:
        now, before = (json.loads(ask(root, text, {"id": "1", "name": name, "args": args}).stdout)
                       for text in (command, plain))
        assert now == before and now["decision"] == expected, (mode, name, args, now)


def older(python):
    """The command Torque wrote before 2.0.0a29."""
    return (f'"{python}"' if " " in python else python) + " -I -m torque.gate_antigravity"


@pytest.mark.parametrize("mode", ["full", "build-only", "connected"])
def test_upgrade_renews_torques_older_antigravity_command_and_nothing_else(tmp_path, capsys, mode):
    root = Path(ws.init_workspace(tmp_path / "firm", "Firm"))
    if mode != "full":
        ws.set_ai_access(root, mode, approval="required" if mode == "connected" else None, presence=YES)
    own = "env A=1 " + older(sys.executable)
    data = {agy.HOOK_NAME: {"PreToolUse": [{"matcher": "run_command", "hooks": [
        {"type": "command", "command": older("/some/python"), "timeout": 30}]}]},
            "mine": {"PreToolUse": [{"matcher": "*", "hooks": [{"type": "command", "command": own}]}]}}
    path = hook_file(root, "antigravity")
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")
    assert cli.main(["workspace", "upgrade", str(root), "--check"]) == 0
    assert "does not answer when the gate cannot start" in capsys.readouterr().out
    assert json.loads(path.read_text(encoding="utf-8")) == data
    assert cli.main(["workspace", "upgrade", str(root)]) == 0
    assert "now refuses the call itself when the gate cannot start" in capsys.readouterr().out
    after = json.loads(path.read_text(encoding="utf-8"))
    entry = after[agy.HOOK_NAME]["PreToolUse"][0]
    assert entry["hooks"][0]["command"] == agy.hook_command("/some/python") and entry["matcher"] == "run_command"
    assert after["mine"] == data["mine"]
    assert cli.main(["workspace", "upgrade", str(root)]) == 0
    assert "Antigravity" not in capsys.readouterr().out


def test_only_commands_torque_wrote_are_recognised():
    for python in ("/opt/venv/bin/python", "/opt/my venv/python", r"C:\venv\python.exe"):
        assert agy.torque_hook(older(python)) == (python, False)
        assert agy.torque_hook(agy.hook_command(python)) == (python, True)
    for other in ("env A=1 " + older("/p/python"), older("/p/python") + " || true", "echo hi", "", None, 3):
        assert agy.torque_hook(other) is None, other


@pytest.mark.parametrize("host", HOSTS)
def test_the_setup_command_itself_writes_both_hooks(connected, monkeypatch, capsys, host):
    monkeypatch.setattr("torque.presence.operator_present", YES)
    monkeypatch.setattr("torque.presence.confirm_code", lambda *a, **k: True)
    assert cli.main(["approval", "permissions", "--workspace", str(connected), "--write", "--with-hooks"]) == 0
    assert "Gate hook for Antigravity: added to .agents/hooks.json." in capsys.readouterr().out
    assert start(connected, host) == [hosts.get(host).binary]


def test_a_hook_file_that_cannot_be_written_fails_the_setup_only_where_it_is_needed(connected, monkeypatch, capsys):
    monkeypatch.setattr("torque.presence.operator_present", YES)
    monkeypatch.setattr("torque.presence.confirm_code", lambda *a, **k: True)
    path = hook_file(connected, "antigravity")
    path.parent.mkdir(exist_ok=True)
    path.write_text("[]", encoding="utf-8")
    command = ["approval", "permissions", "--workspace", str(connected), "--write", "--with-hooks"]
    assert cli.main(command) == 0 and "Gate hook for Antigravity: NOT ADDED" in capsys.readouterr().out
    config = json.loads((connected / "workspace.json").read_text(encoding="utf-8"))
    (connected / "workspace.json").write_text(json.dumps({**config, "host": "antigravity"}), encoding="utf-8")
    assert cli.main(command) == 3


@pytest.mark.parametrize("form", ["exec", "shell"])
def test_a_hook_that_names_its_python_through_the_project_folder_works(connected, form):
    """The spelling Claude Code's own guide uses. Claude Code sets the variable and fills in the placeholder."""
    set_up(connected)
    link = connected / "project" / "env"
    try:
        link.symlink_to(Path(sys.executable).parent, target_is_directory=True)
    except OSError:
        pytest.skip("no links here")
    if os.name == "nt" and form == "shell":
        pytest.skip("Git Bash is not on every machine")
    name = Path(sys.executable).name

    def edit(data):
        item = pre_entries(data, "claude")[0]["hooks"][0]
        if form == "exec":
            item["command"] = "${CLAUDE_PROJECT_DIR}/project/env/" + name
        else:
            pre_entries(data, "claude")[0]["hooks"][0] = {
                "type": "command", "command": f'"$CLAUDE_PROJECT_DIR/project/env/{name}" -I -m torque.gate'}
    change(connected, "claude", edit)
    assert start(connected, "claude") == ["claude"]


@pytest.mark.parametrize("host", HOSTS)
def test_the_command_named_does_not_write_a_recorded_python_that_is_gone(connected, tmp_path, host):
    set_up(connected)
    gone = str(tmp_path / "old" / "python")
    sidecar = connected / ".claude" / "torque-permissions.json"
    data = json.loads(sidecar.read_text(encoding="utf-8")) if sidecar.exists() else {}
    sidecar.write_text(json.dumps({**data, "hook_python": gone}), encoding="utf-8")
    change(connected, host, lambda data: pre_entries(data, host)[0]["hooks"][0].update(
        command=gone if host == "claude" else agy.hook_command(gone)))
    text = refused(connected, host)
    repair = text.partition("Repair it with: ")[2]
    assert repair and gone not in repair and Path(sys.executable).name in repair


def test_a_broken_hook_in_the_local_settings_is_named_with_its_file(connected, tmp_path):
    set_up(connected)
    local = connected / ".claude" / "settings.local.json"
    local.write_text(json.dumps({"hooks": {"PreToolUse": [
        {"matcher": ".*", "hooks": [permissions.gate_hook_item(str(tmp_path / "gone"))]}]}}), encoding="utf-8")
    text = refused(connected, "claude")
    assert "in .claude/settings.local.json did not pass" in text and "Take Torque's hook out of " in text
    assert "Repair it with" not in text
    local.unlink()
    assert start(connected, "claude") == ["claude"]


@pytest.mark.parametrize("host", HOSTS)
def test_an_entry_shared_with_another_hook_is_left_to_its_owner(connected, host):
    set_up(connected)

    def edit(data):
        entry = pre_entries(data, host)[0]
        entry["matcher"] = "Bash" if host == "claude" else "run_command"
        entry["hooks"].append({"type": "command", "command": "echo firm"})
    change(connected, host, edit)
    text = refused(connected, host)
    assert "does not cover every tool call" in text and "Take Torque's hook out of " in text
    assert ("under the name torque-gate another name" in text) == (host == "antigravity")

    def by_hand(data):
        pre_entries(data, host)[0]["hooks"].pop(0)
        if host == "antigravity":
            data["firm"] = data.pop(agy.HOOK_NAME)
    change(connected, host, by_hand)
    set_up(connected)
    assert start(connected, host) == [hosts.get(host).binary]


@pytest.mark.parametrize("field, value", [("async", True), ("asyncRewake", True), ("if", "Bash(git *)")])
def test_a_hook_claude_code_does_not_wait_for_starts_no_session(connected, field, value):
    set_up(connected)
    change(connected, "claude", lambda data: pre_entries(data, "claude")[0]["hooks"][0].update({field: value}))
    text = refused(connected, "claude")
    assert f'"{field}"' in text and "Repair it with: " in text
    set_up(connected)
    assert start(connected, "claude") == ["claude"]


@pytest.mark.parametrize("host", HOSTS)
@pytest.mark.parametrize("kind", ["prompt", "http", "agent", None])
def test_a_hook_of_another_type_starts_no_session(connected, host, kind):
    # Its command answers the test call, but the host runs a command only for the type "command".
    set_up(connected)
    change(connected, host, lambda data: pre_entries(data, host)[0]["hooks"][0].update(type=kind))
    text = refused(connected, host)
    assert ("has no type" if kind is None else f'has the type "{kind}"') in text and "Repair it with: " in text
    set_up(connected)
    assert start(connected, host) == [hosts.get(host).binary]


def test_an_entry_without_a_type_starts_no_session(connected):
    set_up(connected)
    change(connected, "claude", lambda data: pre_entries(data, "claude")[0]["hooks"][0].pop("type"))
    assert "has no type" in refused(connected, "claude")


@pytest.mark.parametrize("host", HOSTS)
def test_the_test_call_gets_no_more_time_than_the_entry_gives(connected, tmp_path, host):
    set_up(connected)
    module = "torque.gate" if host == "claude" else agy.HOOK_MODULE

    def edit(data):
        item = pre_entries(data, host)[0]["hooks"][0]
        item["timeout"] = 0.2
        if host == "claude":
            item["args"] = ["-I", "-c", f"import time; time.sleep(20) # {module}"]
        else:
            script = tmp_path / "slow.py"
            script.write_text("import time; time.sleep(3)\n", encoding="utf-8")
            item["command"] = f'"{sys.executable}" -I "{script}" {module}'
    change(connected, host, edit)
    assert "did not finish within 0.2 seconds" in refused(connected, host)


def test_the_setup_command_gives_antigravitys_hook_its_time_back(connected):
    set_up(connected)
    change(connected, "antigravity", lambda data: pre_entries(data, "antigravity")[0]["hooks"][0].update(timeout=1))
    set_up(connected)
    data = json.loads(hook_file(connected, "antigravity").read_text(encoding="utf-8"))
    assert pre_entries(data, "antigravity")[0]["hooks"][0]["timeout"] == agy.HOOK_TIMEOUT


SOURCES = "when --setting-sources leaves out project. Add project to it, or leave --setting-sources out"


@pytest.mark.parametrize("extra, says", [
    (["--bare"], "with --bare. Leave --bare out"),
    (["--safe-mode"], "with --safe-mode. Leave --safe-mode out"),
    (["--restricted"], "with --restricted. Leave --restricted out"),
    (["--setting-sources", "user"], SOURCES),
    (["--setting-sources=user,local"], SOURCES),
    (["--settings", '{"disableAllHooks": true}'], "with disableAllHooks in --settings. Leave disableAllHooks out"),
])
def test_an_option_that_turns_claude_codes_hooks_off_starts_no_session(connected, extra, says):
    set_up(connected)
    ran = []
    with pytest.raises(ws.WorkspaceError) as stop:
        cli_approval.launch(connected, "Acme", extra, execvp=lambda *a: ran.append(a), presence=YES, host="claude")
    assert str(stop.value).endswith(f"does not run {says}, then launch again.")
    assert not ran and os.environ.get("TORQUE_LAUNCH") is None


@pytest.mark.parametrize("extra", [["--setting-sources", "user,project"], ["--settings", '{"model": "opus"}'], ["-p", "hello"],
                                   ["--settings", "missing.json"], ["--model", "opus"]])
def test_other_options_start_as_before(connected, extra):
    set_up(connected)
    ran = []
    cli_approval.launch(connected, "Acme", extra, execvp=lambda *a: ran.append(a[1]), presence=YES, host="claude")
    assert ran == [["claude", *extra]]


def launched(root, extra):
    ran = []
    cli_approval.launch(root, "Acme", extra, execvp=lambda *a: ran.append(a[1]), presence=YES, host="claude")
    return ran == [["claude", *extra]]


def test_a_settings_file_is_read_from_the_workspace_the_program_starts_in(connected, tmp_path, monkeypatch):
    set_up(connected)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (connected / "off.json").write_text('{"disableAllHooks": true}', encoding="utf-8")
    (elsewhere / "other.json").write_text('{"disableAllHooks": true}', encoding="utf-8")
    monkeypatch.chdir(elsewhere)
    for path in ("off.json", str(connected / "off.json"), str(elsewhere / "other.json")):
        with pytest.raises(ws.WorkspaceError, match="Leave disableAllHooks out, then launch again"):
            launched(connected, ["--settings", path])
    assert launched(connected, ["--settings", "other.json"])  # no such file in the workspace


def test_a_broken_entry_in_a_file_the_session_does_not_read_stops_no_start(connected):
    set_up(connected)
    broken = json.loads(hook_file(connected, "claude").read_text(encoding="utf-8"))
    pre_entries(broken, "claude")[0]["hooks"][0]["async"] = True
    (connected / ".claude" / "settings.local.json").write_text(json.dumps(broken), encoding="utf-8")
    for extra in ([], ["--setting-sources", "project,local"], ["--setting-sources="]):
        with pytest.raises(ws.WorkspaceError, match=r'settings.local.json has "async" set|leaves out project'):
            launched(connected, extra)
    assert launched(connected, ["--setting-sources", "project"])
    assert launched(connected, ["--setting-sources=user,project"])


@pytest.mark.parametrize("host", HOSTS)
def test_a_damaged_hook_file_is_not_called_missing(connected, host):
    set_up(connected)
    path = hook_file(connected, host)
    text = path.read_text(encoding="utf-8")
    path.write_text(text[:-40], encoding="utf-8")
    said = refused(connected, host)
    assert f"could not be read from {hosts.get(host).hook_file}, which is not valid JSON" in said
    assert "is missing" not in said and "Correct the file, or move it away and run: " in said
    path.rename(path.with_name("moved-away.json"))
    set_up(connected)
    assert start(connected, host) == [hosts.get(host).binary]


def test_the_source_that_holds_the_hook_is_the_one_that_has_to_be_read(connected, monkeypatch):
    set_up(connected)
    assert launched(connected, ["--setting-sources", "project"])
    shared, local = hook_file(connected, "claude"), connected / ".claude" / "settings.local.json"
    data = json.loads(shared.read_text(encoding="utf-8"))
    local.write_text(json.dumps({"hooks": data.pop("hooks")}), encoding="utf-8")
    shared.write_text(json.dumps(data), encoding="utf-8")
    monkeypatch.chdir(connected)
    for given in (["--setting-sources", "project"], ["--setting-sources=user,project"],
                  ["--setting-sources", "local", "--setting-sources", "project"]):
        with pytest.raises(ws.WorkspaceError, match="leaves out local. Add local to it, or leave --setting-sources out"):
            launched(connected, given)
    for given in (["--setting-sources", "local"], ["--setting-sources", "user,project,local"], []):
        assert launched(connected, given)
        monkeypatch.chdir(connected)


@pytest.mark.parametrize("name", ["CLAUDE_CODE_SIMPLE", "CLAUDE_CODE_SAFE_MODE"])
def test_the_variable_that_turns_claude_codes_hooks_off_starts_no_session(connected, monkeypatch, name):
    set_up(connected)
    monkeypatch.setenv(name, "1")
    assert refused(connected, "claude").endswith(
        f"does not run while {name} is set. Remove that variable, then launch again.")
    assert start(connected, "antigravity") == ["agy"]
    monkeypatch.setenv(name, "")
    assert start(connected, "claude") == ["claude"]


@pytest.mark.skipif(os.name == "nt", reason="how sh reads a path")
@pytest.mark.parametrize("folder", ["a'b", "a(b)", "a`b", "a$HOME b", "plain", "with space", "venv (1)", "it's a venv"])
def test_antigravitys_command_starts_a_python_in_any_folder(connected, tmp_path, folder):
    (connected / ".agents").mkdir(exist_ok=True)
    place = tmp_path / folder
    place.mkdir()
    python = place / "python"
    python.write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n', encoding="utf-8")
    python.chmod(0o755)
    command = agy.hook_command(str(python))
    assert agy.torque_hook(command) == (str(python), True)
    assert cli._isolated_call(command) and not cli._isolated_call(command.replace(" -I ", " "))
    answer = json.loads(ask(connected, command, {"name": "read_file", "args": {"Path": str(connected / "AGENTS.md")}}).stdout)
    assert answer["decision"] in ("allow", "ask"), answer
    python.unlink()
    answer = json.loads(ask(connected, command, {"name": "read_file", "args": {"Path": "x"}}).stdout)
    assert answer["decision"] == "deny"


@pytest.mark.parametrize("text", ['["abc"]', '"abc"', "5", "null", '{"hooks": ["abc"]}', '{"hooks": {"PreToolUse": 5}}'])
@pytest.mark.parametrize("host", HOSTS)
def test_a_hook_file_in_another_shape_is_a_message_and_not_a_python_error(connected, host, text):
    set_up(connected)
    hook_file(connected, host).write_text(text, encoding="utf-8")
    assert "is missing from" in refused(connected, host)


def test_an_upgrade_reads_past_a_foreign_entry_in_another_shape():
    old = {"type": "command", "command": f"/venv/python -I -m {agy.HOOK_MODULE}"}
    data = {agy.HOOK_NAME: {"PreToolUse": [{"matcher": "*", "hooks": [old]}]}, "x": {"PreToolUse": 5}, "y": {"PreToolUse": True}}
    new, count = permissions._antigravity_converted(data)
    assert count == 1 and new["x"] == {"PreToolUse": 5}
