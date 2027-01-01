"""CLI requests keep their format, input and scope."""
import io
import json
import sys
import pytest
from torque import cli, overlay, workspace as ws


@pytest.fixture
def firm(tmp_path):
    root = ws.init_workspace(tmp_path / "Acme", "Acme")
    ws.add_client(root, "Beta")
    return root


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig"])
def test_multibyte_session_input_is_never_silently_shortened(monkeypatch, encoding):
    summary = "é" * (cli.INPUT_LIMIT // 2)
    stream = io.TextIOWrapper(io.BytesIO(("summary: " + summary).encode(encoding)))
    monkeypatch.setattr(sys, "stdin", stream)
    assert len(cli._read_input("-")["summary"]) == len(summary)


@pytest.mark.parametrize("preview", ["--check", "--dry-run"])
def test_preview_cannot_apply_a_rollback(firm, preview):
    run = overlay.upgrade(firm)["run"]
    assert run
    result = cli.main(["workspace", "upgrade", str(firm), "--overlay-rollback", preview])
    assert (firm / overlay.RUNS / run / "run.json").is_file()
    assert result == 2


def test_empty_diff_cannot_apply_an_upgrade(firm):
    path = firm / "AGENTS.md"
    path.write_text("Local notes\n", encoding="utf-8")
    result = cli.main(["workspace", "upgrade", str(firm), "--no-hook", "--diff", ""])
    assert path.read_text(encoding="utf-8") == "Local notes\n"
    assert result == 2


def test_handoff_output_error_keeps_the_json_envelope(firm, capsys, monkeypatch):
    def full(*a, **kwargs):
        raise OSError(28, "disk full")
    monkeypatch.setattr(ws, "replace_output", full)
    result = cli.main(["handoff", "--workspace", str(firm), "--client", "beta",
                       "--output", str(firm / "report.md"), "--json"])
    assert result == 2
    assert json.loads(capsys.readouterr().out)["code"] == "os_error"


def test_recovery_verb_translates_after_leading_scope(firm, monkeypatch):
    from jsc_revert import cli as recovery
    seen = []
    monkeypatch.setattr(recovery, "main", lambda argv: seen.append(argv))
    assert cli.main(["recover", "--workspace", str(firm), "--client", "beta", "run", "snapshot", "--org", "dev"]) == 0
    assert seen == [["revert", "exec", "snapshot", "--org", "dev"]]


def test_an_empty_browser_cache_is_incomplete(tmp_path, monkeypatch):
    build = tmp_path / "chromium-1140"
    build.mkdir()
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(tmp_path))
    assert cli._playwright_browser() is None
    executable = build / "chrome-linux" / "chrome"
    executable.parent.mkdir()
    executable.write_bytes(b"offline")
    executable.chmod(0o700)
    assert cli._playwright_browser() == str(build)


def test_a_broken_journal_is_not_a_missing_dependency(firm, capsys):
    item = ws.add_session(firm, "beta", "Work")
    path = firm / "clients" / "beta" / "sessions" / (item["id"] + ".json")
    path.write_text("{", encoding="utf-8")
    assert cli.main(["doctor", "--workspace", str(firm), "--client", "beta"]) == 3
    out = capsys.readouterr().out
    assert path.name in out
    assert "workspace: missing local dependencies" not in out


@pytest.mark.parametrize("binary", [
    "chrome-mac/Chromium.app/Contents/MacOS/Chromium",
    "chrome-mac-arm64/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing",
    "chrome-win/chrome.exe", "chrome-headless-shell-linux64/chrome-headless-shell",
    "chrome-headless-shell-win64/chrome-headless-shell.exe", "chrome-headless-shell-mac/headless_shell",
])
def test_browser_check_recognizes_downloaded_executables(tmp_path, monkeypatch, binary):
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(tmp_path))
    build = tmp_path / "chromium-1200"
    target = build / binary
    target.parent.mkdir(parents=True)
    target.write_bytes(b"offline")
    target.chmod(0o700)
    (tmp_path / "chromium-1201").mkdir()
    assert cli._playwright_browser() == str(build)


@pytest.mark.parametrize("text", [
    '{"summary":"Acme","summary":"Beta"}',
    "summary: Acme\nstatus: prepared\nstatus: verified",
    "summary: Beta\nas_user: Acme\nas-user: Beta",
])
def test_session_input_cannot_choose_between_two_values(firm, capsys, text):
    source = firm / "draft"
    source.write_text(text, encoding="utf-8")
    assert cli.main(["session", "add", "--workspace", str(firm), "--client", "beta",
                     "--input", str(source), "--json"]) == 2
    assert "duplicate" in json.loads(capsys.readouterr().out)["message"].lower()
    assert ws.list_sessions(firm, "beta") == []


@pytest.mark.parametrize("text", [pytest.param("[" * 20000 + "]" * 20000, id="nested-json"),
                                  pytest.param("summary: " + "[" * 2000, id="nested-yaml"),
                                  "summary: Acme\nprivate draft: Beta", "summary: *private"])
def test_bad_session_input_does_not_crash_or_print_client_text(monkeypatch, capsys, text):
    monkeypatch.setattr(sys, "stdin", io.StringIO(text))
    assert cli.main(["session", "add", "--input", "-", "--workspace", ".", "--client", "beta", "--json"]) == 2
    output = capsys.readouterr()
    assert json.loads(output.out)["code"] != "not_a_workspace"
    assert "private" not in output.out + output.err


@pytest.mark.parametrize("link", [False, True])
def test_session_input_stays_out_of_another_client_journal(firm, capsys, link):
    acme = ws.add_client(firm, "Acme")
    source = acme / "artifacts" / "draft.yaml"
    source.write_text("summary: private draft", encoding="utf-8")
    if link:
        alias = firm / "clients/beta/artifacts/acme.yaml"
        try:
            alias.symlink_to(source)
        except OSError:
            pytest.skip("symlinks unavailable")
        source = alias
    assert cli.main(["session", "add", "--workspace", str(firm), "--client", "beta",
                     "--input", str(source), "--json"]) == 2
    output = capsys.readouterr()
    assert "different" in json.loads(output.out)["message"] and "private" not in output.out + output.err
    assert ws.list_sessions(firm, "beta") == []


def test_session_input_requires_a_regular_file(tmp_path):
    import os
    # A Windows device name can fail resolution before the file-type check.
    with pytest.raises(ws.WorkspaceError, match="regular file"):
        cli._read_input(str(tmp_path) if os.name == "nt" else os.devnull)


@pytest.mark.parametrize("tag", ["!!timestamp acme", "!!bool acme", '!!int ""', '!!float ""'])
def test_invalid_yaml_scalars_are_input_errors(monkeypatch, tag):
    monkeypatch.setattr(sys, "stdin", io.StringIO("summary: " + tag))
    with pytest.raises(ws.WorkspaceError, match="--input"):
        cli._read_input("-")


@pytest.mark.parametrize("options", [
    ["--client", "acme", "--client=beta"],
    ["--client", "beta", "--workspace", "acme"],
    ["--initiative", ""],
    ["--client", "beta", "--input", ""],
])
def test_ambiguous_or_blank_selection_never_appends_a_session(firm, capsys, options):
    ws.add_client(firm, "Acme")
    assert cli.main(["session", "add", *options, "--workspace", str(firm), "--summary", "draft", "--json"]) == 2
    assert json.loads(capsys.readouterr().out)["ok"] is False
    assert ws.list_sessions(firm, "beta") == [] and ws.list_sessions(firm, "acme") == []


def test_empty_workspace_cannot_write_to_the_current_directory(firm, monkeypatch):
    monkeypatch.chdir(firm)
    assert cli.main(["session", "add", "--workspace=", "--client", "beta", "--summary", "draft"]) == 2
    assert ws.list_sessions(firm, "beta") == []


@pytest.mark.parametrize("arguments", [
    ["context", "--max-chars", "0"], ["handoff", "--since", ""], ["handoff", "--output="],
])
def test_empty_limits_and_destinations_cannot_print_the_whole_journal(firm, capsys, arguments):
    ws.add_session(firm, "Beta", "private draft")
    assert cli.main([*arguments, "--workspace", str(firm), "--client", "beta"]) == 2
    assert "private draft" not in capsys.readouterr().out


def test_consistent_repetition_and_end_of_options_are_safe(firm):
    assert cli.main(["session", "add", "--client=beta", "--workspace", str(firm),
                     "--client", "beta", "--summary=--client=acme"]) == 0
    assert ws.list_sessions(firm, "beta")[0]["summary"] == "--client=acme"


@pytest.mark.parametrize("source", ["wrong-parent", "copy", "link"])
def test_inherited_client_must_be_the_registration_selected(firm, monkeypatch, source):
    from jsc_qa import cli as qa
    beta = firm / "clients/beta"
    if source == "link":
        path = firm / "clients/acme"
        try:
            path.symlink_to(beta, target_is_directory=True)
        except OSError:
            pytest.skip("symlinks unavailable")
    else:
        path = firm / ("drafts/beta" if source == "wrong-parent" else "clients/Beta!")
        path.mkdir(parents=True)
        (path / "client.json").write_text("{}", encoding="utf-8")
    started = []
    monkeypatch.setattr(qa, "main", lambda argv: started.append(argv))
    monkeypatch.setenv("TORQUE_WORKSPACE", str(path))
    assert cli.main(["workflows", "show", "salesforce-build", "--json"]) == 2
    assert cli.main(["qa", "run", "draft"]) == 2
    assert started == []
    assert cli.main(["workflows", "show", "salesforce-build"]) == 2
    monkeypatch.setenv("TORQUE_WORKSPACE", str(beta))
    assert cli.main(["qa", "run", "draft"]) == 0
    assert started == [["run", "draft"]]


def test_empty_upgrade_path_cannot_write_to_the_current_directory(firm, monkeypatch):
    monkeypatch.chdir(firm)
    (firm / "AGENTS.md").write_text("Acme", encoding="utf-8")
    assert cli.main(["workspace", "upgrade", "", "--no-hook"]) == 2
    assert (firm / "AGENTS.md").read_text(encoding="utf-8") == "Acme"


def test_conflicting_targets_cannot_change_the_recorded_org(firm):
    assert cli.main(["client", "set-org", "--workspace", str(firm), "--client", "beta",
                     "--target-org=acme", "--target-org", "beta"]) == 2
    assert ws.load_client(firm, "beta")[2]["org"] is None


@pytest.mark.parametrize("as_json", [True, False])
def test_doctor_discloses_each_attempt_to_check_live_identity(firm, monkeypatch, capsys, as_json):
    from torque import doctor_connected, host_checks
    from torque.presence import Presence

    ws.set_ai_access(firm, "connected", approval="required", presence=lambda: Presence(True, ""))
    monkeypatch.setattr(host_checks, "_sf", lambda run: {"resolves": False, "detail": "offline", "json_clean": None})

    def lookup(root, client, live):
        assert live and client == "beta"
        return {"client": {"orgs": [{"alias": "beta", "live": None}]}, "ready": False, "advice": [],
                "approval_verify": "hmac", "probes": [], "problems": ["beta could not be resolved"]}

    monkeypatch.setattr(doctor_connected, "report", lookup)
    args = ["doctor", "--workspace", str(firm), "--client", "beta", "--live"]
    assert cli.main(args + (["--json"] if as_json else [])) == 3
    out = capsys.readouterr().out
    if as_json:
        assert json.loads(out)["org_calls"] is True
    else:
        assert "Local inspection only" not in out and "1" in out.splitlines()[-1]


@pytest.mark.parametrize("scope", [[], ["--client", "beta"]])
def test_doctor_cannot_pass_a_live_check_without_a_connected_client(firm, capsys, scope):
    assert cli.main(["doctor", "--workspace", str(firm), *scope, "--live", "--json"]) == 2
    assert "--live" in json.loads(capsys.readouterr().out)["message"]


def test_an_explicit_firm_does_not_reuse_lessons_from_an_inherited_client(firm, tmp_path, monkeypatch, capsys):
    other = ws.init_workspace(tmp_path / "other", "Beta")
    assert cli.main(["lesson", "add", "--workspace", str(firm), "--client", "beta", "--source", "consultant",
                     "--when", "you deploy a flow", "--do", "review the private draft"]) == 0
    capsys.readouterr()
    client = firm / "clients/beta"
    monkeypatch.setenv("TORQUE_WORKSPACE", str(client))
    assert cli.main(["advisory", "notes", "--command", "sf project deploy start --metadata Flow:Acme",
                     "--workspace", str(other), "--with-lessons", "--json"]) == 0
    assert "private draft" not in capsys.readouterr().out
    assert not (client / ".torque/lessons/events.jsonl").exists()
    assert cli.os.environ["TORQUE_WORKSPACE"] == str(client)


@pytest.mark.parametrize("option", ["--video", "--transcript", "--output"])
def test_scoped_meeting_never_sends_input_or_output_to_another_engagement(firm, monkeypatch, option):
    from meeting_processor import cli as meeting
    acme = ws.add_client(firm, "Acme")
    path = acme / "artifacts" / "draft"
    path.write_text("Acme", encoding="utf-8")
    observed = []
    monkeypatch.setattr(meeting, "main", lambda argv: observed.append(argv))
    args = [f"{option}={path.parent if option == '--output' else path}"]
    if option != "--video":
        args.extend(["--video", "beta.mp4"])
    assert cli.main(["meeting", "--workspace", str(firm), "--client", "beta", *args]) == 2
    assert observed == []


def test_a_meeting_with_explicit_output_does_not_cross_a_link(firm, monkeypatch):
    from meeting_processor import cli as meeting
    acme = ws.add_client(firm, "Acme")
    output = firm / "clients/beta/artifacts/meeting"
    output.mkdir()
    try:
        (output / "frames").symlink_to(acme / "artifacts", target_is_directory=True)
    except OSError:
        pytest.skip("symlinks unavailable")
    observed = []
    monkeypatch.setattr(meeting, "main", lambda argv: observed.append(argv))
    assert cli.main(["meeting", "--workspace", str(firm), "--client", "beta",
                     "--video", "beta.mp4", "--output", str(output)]) == 2
    assert observed == []


@pytest.mark.parametrize("target", ["timeline.json", "meta.json", "frames/0001_00m00s.jpg"])
def test_a_hard_link_in_a_meeting_cannot_replace_another_file(firm, monkeypatch, target):
    from meeting_processor import cli as meeting
    acme = ws.add_client(firm, "Acme")
    report = acme / "artifacts/report"
    report.write_bytes(b"Acme")
    output = firm / "clients/beta/artifacts/meeting"
    (output / "frames").mkdir(parents=True)
    try:
        (output / target).hardlink_to(report)
    except OSError:
        pytest.skip("hard links unavailable")
    monkeypatch.setattr(meeting, "main", lambda argv: 0)
    assert cli.main(["meeting", "--workspace", str(firm), "--client", "beta",
                     "--video", "beta.mp4", "--output", str(output)]) == 2


def test_a_meeting_accepts_an_explicit_external_folder(firm, monkeypatch):
    from meeting_processor import cli as meeting
    seen = []
    monkeypatch.setattr(meeting, "main", lambda argv: seen.append(argv))
    args = ["--video", "acmé.mp4", "--transcript", "private transcript", "--output", str(firm / "new meeting")]
    assert cli.main(["meeting", "--workspace", str(firm), "--client", "beta", *args]) == 0
    assert seen == [args]


@pytest.mark.parametrize("command", ["session", "context", "handoff", "change"])
def test_a_damaged_journal_does_not_mean_no_work(firm, capsys, command):
    from torque import changes

    cid = changes.create_change(firm, "beta", "Acme", "Beta")["id"]
    entry = ws.add_session(firm, "beta", "Acme", change=cid)
    saved = firm / "clients/beta/sessions" / (entry["id"] + ".json")
    saved.write_text("{", encoding="utf-8")
    args = {"session": ["list"], "change": ["show", cid]}.get(command, [])
    assert cli.main([command, *args, "--workspace", str(firm), "--client", "beta"]) == 0
    out = capsys.readouterr().out
    assert saved.name in out and "incomplete" in out
    assert "No session entries" not in out and "No session records yet" not in out
    assert "None yet. Link" not in out


def test_a_damaged_change_does_not_mean_no_changes(firm, capsys):
    from torque import changes

    cid = changes.create_change(firm, "beta", "Acme", "Beta")["id"]
    path = firm / "clients/beta/changes" / cid / "change.json"
    path.write_text("{", encoding="utf-8")
    assert cli.main(["change", "list", "--workspace", str(firm), "--client", "beta"]) == 0
    out = capsys.readouterr().out
    assert cid in out and "incomplete" in out
    assert "No changes yet" not in out


@pytest.mark.parametrize("extra", [[], ["--json"]])
def test_session_show_names_an_unreadable_correction(firm, capsys, extra):
    first = ws.add_session(firm, "beta", "Acme", "verified")
    correction = ws.add_session(firm, "beta", "Beta", "incomplete", corrects=first["id"])
    saved = firm / "clients/beta/sessions" / (correction["id"] + ".json")
    saved.write_text("{", encoding="utf-8")
    assert cli.main(["session", "show", first["id"], "--workspace", str(firm), "--client", "beta", *extra]) == 0
    out, err = capsys.readouterr()
    if extra:
        assert json.loads(out)["id"] == first["id"]
    assert saved.name in out + err and "incomplete" in out + err


@pytest.mark.parametrize("command", ["change", "handoff"])
def test_handoff_uses_the_change_it_already_checked(firm, monkeypatch, capsys, command):
    from torque import changes

    cid = changes.create_change(firm, "beta", "Acme", "Beta", ["Acme"])["id"]
    changes.add_check(firm, "beta", cid, "AC1", "fail", "Retry")
    original = changes.get_change

    def read_then_update(*args, **kwargs):
        item = original(*args, **kwargs)
        if len(item["events"]) == 1:
            changes.add_check(firm, "beta", cid, "AC1", "pass", "Rechecked")
        return item

    monkeypatch.setattr(changes, "get_change", read_then_update)
    args = ["change", "handoff", cid] if command == "change" else ["handoff"]
    assert cli.main([*args, "--workspace", str(firm), "--client", "beta"]) == 0
    out = capsys.readouterr().out
    assert "**fail**" in out and "Rechecked" not in out


@pytest.mark.parametrize("broken", ["change", "event"])
@pytest.mark.parametrize("extra", [[], ["--json"]])
def test_a_skipped_change_keeps_local_folders_out_of_the_handoff(firm, capsys, broken, extra):
    from torque import changes

    cid = changes.create_change(firm, "beta", "Acme", "Beta")["id"]
    folder = firm / "clients/beta/changes" / cid
    if broken == "event":
        eid = changes.add_note(firm, "beta", cid, "Acme")["id"]
        path = folder / "events" / (eid + ".json")
    else:
        path = folder / "change.json"
    path.write_text("{", encoding="utf-8")
    assert cli.main(["handoff", "--workspace", str(firm), "--client", "beta", *extra]) == 0
    out = capsys.readouterr().out
    assert path.name in out and firm.parent.name not in out


@pytest.mark.parametrize("field", ["check", "status"])
def test_unknown_check_or_status_does_not_repeat_private_input(firm, capsys, field, monkeypatch):
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"summary": "Beta", field: "Acme draft text"})))
    assert cli.main(["session", "add", "--workspace", str(firm), "--client", "beta",
                     "--input", "-", "--json"]) == 2
    out, err = capsys.readouterr()
    assert field in json.loads(out)["message"]
    assert "Acme draft text" not in out + err


def test_normalized_duplicate_input_fields_are_rejected_even_when_one_is_empty(monkeypatch):
    monkeypatch.setattr(sys, "stdin", io.StringIO('{"as-user": null, "as_user": "Acme"}'))
    with pytest.raises(ws.WorkspaceError, match="duplicate field"):
        cli._read_input("-")


@pytest.mark.parametrize("catalogue", [
    "{}", "[]", '[{"name":42}]', '[{"name":["acme"]}]', '[{"name":"  "}]',
    '[{"name":"acme","name":"beta"}]', '[{"name":"acme"},{"name":"acme"}]',
    '[{"name":"acme","use_when":{"acme":"beta"}}]', pytest.param("[" * 2000 + "]" * 2000, id="nested"),
])
def test_an_unusable_catalogue_does_not_pass_as_a_workflow_list(monkeypatch, capsys, catalogue):
    monkeypatch.setattr(cli, "_data_text", lambda path: catalogue)
    assert cli.main(["workflows", "list", "--json"]) == 2
    assert "catalogue" in json.loads(capsys.readouterr().out)["message"]


def test_missing_recipe_is_not_a_successful_workflow_show(monkeypatch, capsys):
    monkeypatch.delenv("TORQUE_WORKSPACE", raising=False)
    monkeypatch.setattr(cli, "_data_text", lambda key: '[{"name":"acme"}]' if key == "catalogue.json" else None)
    assert cli.main(["workflows", "show", "acme"]) == 2
    assert not capsys.readouterr().out
    assert cli.main(["workflows", "show", "acme", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == {"name": "acme"}


def test_broken_local_skill_does_not_silently_show_the_packaged_one(firm, capsys):
    local = firm / ".agents/skills/salesforce-build/SKILL.md"
    local.rename(local.with_name("acme.md"))
    local.mkdir()
    assert cli.main(["workflows", "show", "salesforce-build", "--workspace", str(firm), "--json"]) == 2
    assert "skill" in json.loads(capsys.readouterr().out)["message"]


@pytest.mark.parametrize("extra", [["--host", ""], ["--host=claude", "--host", "codex"]])
def test_workflow_host_selection_must_be_unambiguous(firm, capsys, extra):
    assert cli.main(["workflows", "show", "qa", "--workspace", str(firm), *extra]) == 2
    assert not capsys.readouterr().out


@pytest.mark.parametrize("command", ["workspace", "handoff", "session"])
def test_loop_in_a_command_path_is_an_input_error(firm, capsys, command):
    loop = firm / "acme"
    try:
        loop.symlink_to(loop.name)
    except (OSError, NotImplementedError):
        pytest.skip("symlink unavailable")
    args = {"workspace": ["client", "list", "--workspace", str(loop)],
            "handoff": ["handoff", "--workspace", str(firm), "--client", "beta", "--output", str(loop)],
            "session": ["session", "add", "--workspace", str(firm), "--client", "beta",
                        "--summary", "Beta", "--evidence", str(loop)]}[command]
    assert cli.main([*args, "--json"]) == 2
    assert json.loads(capsys.readouterr().out)["ok"] is False


def test_unknown_home_in_a_path_is_an_input_error(monkeypatch, capsys):
    import os

    monkeypatch.setattr(os.path, "expanduser", lambda path: path)
    assert cli.main(["client", "list", "--workspace", "~acme/beta", "--json"]) == 2
    assert json.loads(capsys.readouterr().out)["ok"] is False


def test_session_input_keeps_explicit_yaml_overrides_of_defaults(monkeypatch):
    draft = "<<: {summary: Acme, status: prepared}\nstatus: executed\n"
    monkeypatch.setattr(sys, "stdin", io.StringIO(draft))
    assert cli._read_input("-") == {"summary": "Acme", "status": "executed"}
