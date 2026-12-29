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
