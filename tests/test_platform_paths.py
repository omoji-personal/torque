"""Cross-platform checks for Windows paths, output streams and process lifetimes."""
import io
import json
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import subprocess
import sys
from types import SimpleNamespace

import pytest

from torque import before_state, changes, cli, engagements, overlay, template_updates, workspace as ws


def test_redirected_ansi_stream_handles_non_ansi_output(monkeypatch):
    raw = io.BytesIO()
    stream = io.TextIOWrapper(raw, encoding="cp1252", write_through=True)
    monkeypatch.setattr(cli, "os", SimpleNamespace(name="nt", environ={}))
    monkeypatch.setattr(cli, "sys", SimpleNamespace(stdout=stream, stderr=stream))
    cli._utf8_output()
    stream.write("Acmé → Beta")
    assert raw.getvalue() == "Acmé → Beta".encode("utf-8")


def test_fresh_process_can_reacquire_file_locks_after_abrupt_exit(tmp_path):
    script = """
import os, sys
from pathlib import Path
from jsc_memory import storage
from jsc_revert import org_sequence, post_deploy_polling
from torque import template_updates

root = Path(sys.argv[1]).resolve()
handle = template_updates._open_root(root)
try:
    with (storage.transaction(root), org_sequence._lease_edit(root / "acme.json"),
          post_deploy_polling._queue_lock(root), template_updates._locked(handle, check=False)):
        if sys.argv[2] == "exit":
            os._exit(42)
finally:
    template_updates._close_root(handle)
"""
    for mode, expected in (("exit", 42), ("return", 0)):
        done = subprocess.run([sys.executable, "-c", script, str(tmp_path), mode], capture_output=True, timeout=45)
        assert done.returncode == expected, done.stderr.decode("utf-8", "replace")
        for name in (".torque/lessons/.lock", "acme.lock", ".lock", ".torque/templates.lock"):
            assert (tmp_path / name).is_file()


@pytest.mark.parametrize("add", [ws.add_client, engagements.add_initiative])
def test_new_engagement_names_can_be_copied_to_windows(tmp_path, add):
    root = ws.init_workspace(tmp_path / "firm", "Acme")
    for name in ("Con", "aux.", " NUL ", "PRN", "com1", "Lpt9"):
        with pytest.raises(ws.WorkspaceError, match="reserved.*Windows"):
            add(root, name)
    assert add(root, "Con Acme").name == "con-acme"
    assert add(root, "com10").name == "com10"


@pytest.mark.skipif(os.name == "nt", reason="Windows cannot create an old Unix device-name folder")
def test_existing_unix_registration_with_a_reserved_name_stays_readable(tmp_path):
    root = ws.init_workspace(tmp_path / "firm", "Acme")
    client = ws.add_client(root, "Acme").rename(root / "clients/con")
    record = client / "client.json"
    data = json.loads(record.read_bytes())
    record.write_text(json.dumps(dict(data, slug="con", name="CON")), encoding="utf-8")
    assert ws.load_client(root, "CON")[0] == client
    assert ws.add_session(root, "con", "Acme")["summary"] == "Acme"


def junction(monkeypatch, folder):
    """Report the Windows lstat tag for a junction. Its mode still says directory."""
    original = Path.lstat

    def lstat(path):
        info = original(path)
        if path == folder:
            return SimpleNamespace(st_mode=info.st_mode, st_reparse_tag=0xA0000003)
        return info

    monkeypatch.setattr(Path, "lstat", lstat)


@pytest.mark.skipif(os.name != "nt", reason="requires a real Windows mount-point reparse tag")
def test_windows_junction_without_symbolic_link_privilege(tmp_path):
    import _winapi

    real = tmp_path / "Acme"
    real.mkdir()
    link = tmp_path / "Beta"
    try:
        _winapi.CreateJunction(str(real), str(link))
    except (AttributeError, OSError) as exc:
        pytest.skip(f"this Windows filesystem cannot make a junction ({exc})")
    assert not ws.is_link(real)
    assert ws.is_link(link)
    with pytest.raises(ws.BoundaryError):
        ws._inside(tmp_path, link / "context.md")


@pytest.mark.parametrize("name", ["C:proof.txt", "C:/proof.txt", "con.txt", "LPT1", "aux .csv",
                                  "proof.", "proof ", "acme:other", "com¹.txt"])
def test_windows_cannot_match_a_different_file_for_a_unix_reference(monkeypatch, name):
    client = PureWindowsPath("D:/Acmé Consulting/clients/acme")
    relative = "clients/acme/artifacts/" + name
    row = {"path": "/firm/" + relative, "workspace_path": relative,
           "basis": ws.EVIDENCE_BASIS, "sha256": "0" * 64}
    monkeypatch.setattr(ws, "_check_evidence", lambda *args: pytest.fail("opened an unrepresentable name"))
    assert ws._session_evidence(client, row) == ("unavailable", relative)
    assert ws._moved_reference(client, row["path"]) is None


def test_moved_unc_reference_keeps_the_current_share_and_the_original_spelling():
    client = PureWindowsPath(r"\\acme\beta\Acmé Consulting\clients\acme")
    previous = r"\\beta\acme\old\CLIENTS\Acme\artifacts\Beta Proof.txt"
    assert ws._moved_reference(client, previous) == client / "artifacts" / "Beta Proof.txt"


@pytest.mark.parametrize("client", [PurePosixPath("/new/clients/acme"), PureWindowsPath("D:/new/clients/acme")])
def test_moved_unix_reference_keeps_a_literal_backslash(client):
    previous = r"/old/clients/acme/artifacts/beta\proof.txt"
    expected = None if isinstance(client, PureWindowsPath) else client / "artifacts" / r"beta\proof.txt"
    assert ws._moved_reference(client, previous) == expected
    assert ws._moved_reference(client, r"/old/clients\acme/proof.txt") is None
    assert ws._moved_reference(client, r"C:\old\CLIENTS\Acme\proof.txt") == client / "proof.txt"


@pytest.fixture
def windows_match(monkeypatch):
    monkeypatch.setattr(Path, "match", lambda path, pattern: PureWindowsPath(path.name).match(pattern))


def test_record_extensions_on_windows(tmp_path, windows_match):
    notes = ["a.md", "b.MD", "c.Md", "d.mD"]
    for name in [*notes, "one.json", "two.JSON", "three.Json"]:
        (tmp_path / name).touch()
    assert [p.name for p in ws._record_files(tmp_path, "*.[mM][dD]")] == notes
    assert [p.name for p in ws._record_files(tmp_path, "*.json")] == ["one.json"]


def test_only_lowercase_json_is_a_change_event_on_windows(tmp_path, windows_match):
    root = tmp_path / "changes" / "example"
    (root / "events").mkdir(parents=True)
    for name in ("one.json", "two.JSON", "three.Json"):
        (root / "events" / name).touch()
    problems = []
    assert changes._events(root, {}, problems) == []
    assert [p["path"] for p in problems] == ["changes/example/events/one.json"]


@pytest.fixture
def reverse_listing(monkeypatch):
    walk = os.walk

    def backwards(*args, **kwargs):
        for base, dirs, files in walk(*args, **kwargs):
            dirs.sort(reverse=True)
            files.sort(reverse=True)
            yield base, dirs, files

    monkeypatch.setattr(os, "walk", backwards)


def test_source_components_skip_a_junction_and_keep_order(tmp_path, monkeypatch, reverse_listing):
    folder = tmp_path / "classes"
    folder.mkdir()
    for name in ("Beta", "Acme"):
        (folder / (name + ".cls")).touch()
    linked = tmp_path / "extra"
    linked.mkdir()
    (linked / "Beta.txt").touch()
    junction(monkeypatch, linked)
    assert before_state._source_components(tmp_path) == ["ApexClass:Acme", "ApexClass:Beta"]


def test_metadata_scans_skip_a_junction_and_keep_order(tmp_path, monkeypatch, reverse_listing):
    from torque.checks import components

    for name in ("acme", "Beta", "extra"):
        folder = tmp_path / "lwc" / name
        folder.mkdir(parents=True)
        (folder / (name + ".js")).touch()
    junction(monkeypatch, tmp_path / "lwc/extra")
    assert [item.name for item in components.bundles(str(tmp_path))] == ["Beta", "acme"]
    assert [Path(p).name for p in components.walk(str(tmp_path))] == ["Beta.js", "acme.js"]
    assert [item[0] for item in components.bundle_files(str(tmp_path / "lwc"))] == [
        "Beta/Beta.js", "acme/acme.js"]


def test_lesson_hints_skip_a_junction_and_keep_order(tmp_path, monkeypatch, reverse_listing):
    from jsc_memory import recall

    (tmp_path / "acme.cls").touch()
    (tmp_path / "Beta.cls").touch()
    linked = tmp_path / "extra"
    linked.mkdir()
    (linked / "Beta.flow").touch()
    junction(monkeypatch, linked)
    assert list(recall._names_under(tmp_path, None)) == ["Beta.cls", "acme.cls"]


def test_draft_discovery_does_not_report_classes_under_a_junction(tmp_path, monkeypatch, capsys):
    from jsc_probes import cli as probes

    linked = tmp_path / "extra"
    linked.mkdir()
    (linked / "Beta.cls").touch()
    (tmp_path / "Acme.cls").write_text("public class Acme { public void run() {} }", encoding="utf-8")
    junction(monkeypatch, linked)
    assert probes.main(["--target-dir", str(tmp_path)]) == 0
    out, err = capsys.readouterr()
    assert "Beta" not in out + err


def test_configured_flow_discovery_skips_junctions_and_keeps_order(tmp_path, monkeypatch):
    from jsc_browser_tests import suite

    linked = tmp_path / "extra"
    linked.mkdir()
    for path in (tmp_path / "acme.py", tmp_path / "Beta.py", linked / "Other.py"):
        path.write_text("from types import SimpleNamespace\n"
                        f"FLOW = SimpleNamespace(spec=SimpleNamespace(name={path.stem!r}))\n", encoding="utf-8")
    junction(monkeypatch, linked)
    monkeypatch.setenv("TORQUE_BROWSER_FLOWS", str(tmp_path))
    assert [flow.spec.name for flow in suite.discover_flows()][1:] == ["Beta", "acme"]


def test_capture_inventory_refuses_a_junction_before_descending(tmp_path, monkeypatch):
    from jsc_revert import metadata_scope

    linked = tmp_path / "extra"
    linked.mkdir()
    (linked / "Acme.cls").touch()
    junction(monkeypatch, linked)
    with pytest.raises(metadata_scope.MetadataScopeError, match="link|junction"):
        metadata_scope.write_capture_inventory(tmp_path)
    assert not (tmp_path / metadata_scope.INVENTORY_FILE).exists()


def test_capture_inventory_never_indexes_only_the_readable_folders(tmp_path, monkeypatch):
    from jsc_revert import metadata_scope

    blocked = tmp_path / "extra"
    blocked.mkdir()
    (blocked / "Acme.cls").touch()
    scan = os.scandir

    def denied(path):
        if str(path) == str(blocked):
            raise PermissionError("cannot list")
        return scan(path)

    monkeypatch.setattr(os, "scandir", denied)
    with pytest.raises((metadata_scope.MetadataScopeError, PermissionError)):
        metadata_scope.write_capture_inventory(tmp_path)
    assert not (tmp_path / metadata_scope.INVENTORY_FILE).exists()


def test_a_junction_is_not_a_client_notes_folder(tmp_path, monkeypatch):
    root = ws.init_workspace(tmp_path / "firm", "Acme")
    folder = ws.add_client(root, "Beta") / "context"
    (folder / "note.md").write_text("Acme", encoding="utf-8")
    junction(monkeypatch, folder)
    with pytest.raises(ws.BoundaryError):
        ws.get_context(root, "Beta")


def test_before_state_refuses_a_junction_before_copying(tmp_path, monkeypatch):
    root = ws.init_workspace(tmp_path / "firm", "Acme")
    ws.add_client(root, "Beta")
    change = changes.create_change(root, "Beta", "Acme", "Acme")
    folder = tmp_path / "export" / "files"
    folder.mkdir(parents=True)
    (folder / "note.txt").write_text("Acme", encoding="utf-8")
    junction(monkeypatch, folder)
    monkeypatch.setattr(before_state.shutil, "copyfile", lambda *a, **kw: pytest.fail("already copying"))
    with pytest.raises(ws.WorkspaceError, match="links"):
        before_state.import_before_state(root, "Beta", change["id"], folder.parent)


def test_windows_limit_does_not_descend_into_a_junction(tmp_path, monkeypatch):
    folder = tmp_path / "files"
    folder.mkdir()
    junction(monkeypatch, folder)
    with pytest.raises(ws.WorkspaceError, match="links"):
        before_state.path_limit_problem(tmp_path, tmp_path / "acme", limited=True)


def test_update_in_deep_windows_workspace_uses_a_short_temporary_name(tmp_path, monkeypatch):
    monkeypatch.setattr(template_updates, "_WINDOWS", True)
    original = os.open

    def limited(path, flags, *args, **kwargs):
        if flags & os.O_CREAT and 230 + ws.windows_length(Path(path).name) >= 260:
            raise OSError("path too long")
        return original(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", limited)
    assert template_updates._publish(tmp_path, "SKILL.md", b"Acme", None)
    assert (tmp_path / "SKILL.md").read_bytes() == b"Acme"


@pytest.mark.parametrize("record", ["maintenance", "archive", "workflow"])
def test_failed_stat_must_not_mean_a_missing_control_file(tmp_path, monkeypatch, record):
    path = tmp_path / {"maintenance": ws.MAINTENANCE_FLAG, "archive": "state/engagement.json",
                       "workflow": "SKILL.md"}[record]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b'{"state":"archived"}')
    stat, exists, is_symlink = Path.stat, Path.exists, Path.is_symlink

    def denied(p, *args, **kwargs):
        if p == path:
            raise PermissionError("access denied")
        return stat(p, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", denied)
    monkeypatch.setattr(Path, "lstat", lambda p: denied(p, follow_symlinks=False))
    monkeypatch.setattr(Path, "exists", lambda p: False if p == path else exists(p))  # Python 3.14
    monkeypatch.setattr(Path, "is_symlink", lambda p: False if p == path else is_symlink(p))
    monkeypatch.setattr(template_updates, "_WINDOWS", True)
    with pytest.raises((OSError, ws.WorkspaceError)):
        if record == "maintenance":
            ws.require_writable(tmp_path)
        elif record == "archive":
            ws.require_engagement_writable(tmp_path)
        else:
            template_updates._read_at(tmp_path, path.name)


@pytest.mark.parametrize("edit", [False, True])
def test_workflow_update_rechecks_after_a_windows_reader_closes(tmp_path, monkeypatch, edit):
    monkeypatch.setattr(template_updates, "_WINDOWS", True)
    path = tmp_path / "SKILL.md"
    path.write_bytes(b"old")
    replace = os.replace
    calls = []

    def busy(source, target):
        calls.append(target)
        if len(calls) == 1:
            if edit:
                path.write_bytes(b"local")
            exc = PermissionError("sharing violation")
            exc.winerror = 32
            raise exc
        return replace(source, target)

    monkeypatch.setattr(os, "replace", busy)
    assert template_updates._publish(tmp_path, path.name, b"new", b"old") is (not edit)
    assert len(calls) == (1 if edit else 2)
    assert path.read_bytes() == (b"local" if edit else b"new")
    assert list(tmp_path.iterdir()) == [path]


def test_new_workflow_reports_a_directory_that_appears_before_publication(tmp_path, monkeypatch):
    monkeypatch.setattr(template_updates, "_WINDOWS", True)
    path = tmp_path / "SKILL.md"
    path.mkdir()
    with pytest.raises(ws.WorkspaceError, match="regular file"):
        template_updates._publish(tmp_path, path.name, b"new", None)
    assert path.is_dir() and list(tmp_path.iterdir()) == [path]


def test_overlay_ignores_both_forms_of_interrupted_workflow_writes(tmp_path):
    folder = tmp_path / "overlay" / "claude" / "rules"
    folder.mkdir(parents=True)
    for name in (".torque-update-abcd", ".tq1234abcd", ".tq1234abcd.md", "acme.md"):
        (folder / name).touch()
    assert overlay._walk(tmp_path, "overlay", []) == [
        "overlay/claude/rules/.tq1234abcd.md", "overlay/claude/rules/acme.md"]


def test_upgrades_do_not_enter_a_junction(tmp_path, monkeypatch):
    folder = tmp_path / "overlay" / "claude"
    folder.mkdir(parents=True)
    (folder / "acme.md").touch()
    junction(monkeypatch, folder)
    warnings = []
    assert overlay._walk(tmp_path, "overlay", warnings) == []
    assert warnings
    monkeypatch.setattr(template_updates, "_WINDOWS", True)
    with pytest.raises(ws.WorkspaceError):
        template_updates._read(tmp_path, "overlay/claude/acme.md")


def test_windows_error_counts_the_longer_path_in_utf16_units(monkeypatch):
    source = "x" * 248
    target = "x" * 234 + "📁" * 13
    error = FileNotFoundError(2, "missing", source, 3, target)
    monkeypatch.setattr(cli, "os", SimpleNamespace(name="nt"))
    text = cli._os_error_text(error)
    assert target in text and "260 characters" in text


@pytest.fixture
def quoted_path(tmp_path, monkeypatch):
    from jsc_common import tools

    folder = tmp_path / "Acmé Consulting"
    folder.mkdir()
    (folder / "sf.cmd").touch()
    (folder / "gemini.bat").touch()
    monkeypatch.setattr(tools, "os", SimpleNamespace(name="nt", path=os.path, pathsep=os.pathsep,
                                                     fspath=os.fspath, environ={"PATH": f'"{folder}"'}))
    # shutil.which does not strip outer quotes. Nothing here runs a tool.
    monkeypatch.setattr(cli.shutil, "which", lambda name: None)
    return folder


def test_doctor_finds_the_same_windows_cli_as_the_launcher(quoted_path, monkeypatch, capsys):
    from jsc_common import tools

    calls = []

    def answer(argv, **kwargs):
        calls.append(argv)
        return SimpleNamespace(returncode=0, stdout="{}", stderr="")

    monkeypatch.setattr(tools, "run", answer)
    assert cli.main(["doctor", "--for", "browser-login", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    sf = str(quoted_path / "sf.cmd")
    assert report["executables"]["sf"] == report["host"]["salesforce_cli"]["path"] == sf
    assert calls == [[sf, "version", "--json"]]


def test_optional_analysis_finds_a_quoted_windows_path(quoted_path, monkeypatch):
    from jsc_ai_prompt_regression import harness
    from jsc_browser_tests import vision

    monkeypatch.setenv("TORQUE_EXTERNAL_AI", "on")
    assert harness.gemini_available()
    assert vision.gemini_available()
    monkeypatch.setenv("TORQUE_EXTERNAL_AI", "off")
    assert not harness.gemini_available() and not vision.gemini_available()


@pytest.mark.parametrize("reader", ["sessions", "recovery", "browser"])
def test_workspace_readers_accept_a_windows_editor_signature(tmp_path, monkeypatch, reader):
    from jsc_browser_tests import login
    from jsc_revert.wrappers import _common

    root = ws.init_workspace(tmp_path / "firm", "Acmé")
    client = ws.add_client(root, "Beta")
    entry = ws.add_session(root, "Beta", "Acmé")
    for path in (root / "workspace.json", client / "client.json", client / "sessions" / (entry["id"] + ".json")):
        path.write_bytes(path.read_text(encoding="utf-8").replace("\n", "\r\n").encode("utf-8-sig"))
    if reader == "sessions":
        assert ws.list_sessions(root, "Beta")[0]["summary"] == "Acmé"
        return
    if reader == "recovery":
        assert _common._config_mode(root)["name"] == "Acmé"
        return

    monkeypatch.setenv("TORQUE_WORKSPACE", str(client))
    monkeypatch.delenv("TORQUE_TEST_USERS", raising=False)
    org = {"alias": "beta-dev", "org_id_18": "00D000000000001AAA"}
    (client / "consent.json").write_bytes(json.dumps({"approved_orgs": [org]}).encode("utf-8-sig"))
    assert login.client_org_records("beta-dev") == [("consent record", org["org_id_18"])]


@pytest.mark.parametrize("argument", ["force-app", "force-app/linked", "force-app/linked/Acme.cls"])
def test_listing_a_project_does_not_enter_a_junction(tmp_path, monkeypatch, argument):
    from torque import approval

    folder = tmp_path / "force-app" / "linked"
    folder.mkdir(parents=True)
    (folder / "Acme.cls").touch()
    junction(monkeypatch, folder)
    scan = os.scandir

    def direct_only(path):
        if not isinstance(path, int) and Path(path) == folder:
            pytest.fail("listed a Windows junction")
        return scan(path)

    monkeypatch.setattr(os, "scandir", direct_only)
    problems = approval.payload_problems(["sf", "project", "deploy", "start", "-d", argument], tmp_path)
    assert any("link" in problem and "linked" in problem for problem in problems)


def test_browser_run_selects_only_local_screenshots_in_filename_order(tmp_path, monkeypatch):
    from jsc_browser_tests import vision

    (tmp_path / "acme.png").touch()
    (tmp_path / "Beta.PNG").touch()
    for name in ("c1", "c2"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "step.png").touch()
    junction(monkeypatch, tmp_path / "c1")
    manifest = {"cells": [{"artifact_dir": "c2", "profile": "beta"}]}
    (tmp_path / "manifest.json").write_bytes(json.dumps(manifest).encode("utf-8-sig"))
    monkeypatch.setattr(vision, "analyze_screenshot", lambda path, **kw: (
        path.relative_to(tmp_path).as_posix(), kw["profile"]))
    assert vision.analyze_run_screenshots(tmp_path, flow_name="acme") == [
        ("Beta.PNG", "admin"), ("acme.png", "admin"), ("c2/step.png", "beta")]


@pytest.mark.parametrize("reader", ["package", "lessons"])
def test_an_ordinary_client_can_have_a_short_windows_name(tmp_path, monkeypatch, reader):
    from jsc_common import workspace
    from jsc_memory import storage

    root = ws.init_workspace(tmp_path / "Acmé Consulting", "Acme")
    client = ws.add_client(root, "Acme Consulting")
    short = client.with_name("ACMEC~1")
    _alias(monkeypatch, short, client)
    monkeypatch.setenv("TORQUE_WORKSPACE", str(short))
    if reader == "package":
        assert workspace.workspace_root() == client
    else:
        assert storage.scopes_from_env().engagement == client
    junction(monkeypatch, short)
    if reader == "package":
        with pytest.raises(ValueError, match="linked"):
            workspace.workspace_root()
    else:
        with pytest.raises(storage.LessonError, match="linked"):
            storage.scopes_from_env()


def _alias(monkeypatch, short, real):
    # On Python 3.14 lstat and is_dir no longer delegate to Path.stat.
    for name in ("resolve", "stat", "lstat", "is_dir"):
        original = getattr(Path, name)
        monkeypatch.setattr(Path, name, lambda p, *a, fn=original, **kw: fn(real if p == short else p, *a, **kw))


@pytest.mark.skipif(os.name != "nt", reason="requires GetShortPathNameW and Windows 8.3 aliases")
def test_windows_short_name_selects_the_same_registration(tmp_path, monkeypatch):
    import ctypes
    from ctypes import wintypes
    from jsc_common import workspace
    from jsc_memory import storage

    root = ws.init_workspace(tmp_path / "Acmé Consulting", "Acme")
    client = ws.add_client(root, "Acme Consulting")
    short_name = ctypes.WinDLL("kernel32", use_last_error=True).GetShortPathNameW
    short_name.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD]
    short_name.restype = wintypes.DWORD
    buffer = ctypes.create_unicode_buffer(32768)
    size = short_name(str(client), buffer, len(buffer))
    if not size or size >= len(buffer) or Path(buffer.value).name == client.name:
        pytest.skip("this Windows volume has no short name for the registration")
    short = Path(buffer.value)
    monkeypatch.setenv("TORQUE_WORKSPACE", str(short))
    assert not ws.is_link(short)
    assert workspace.workspace_root() == client
    assert storage.scopes_from_env().engagement == client


@pytest.mark.parametrize("reader", ["prompt", "draft", "qa", "harvest"])
def test_short_input_directory_is_not_a_link(tmp_path, monkeypatch, reader):
    from jsc_ai_prompt_regression import harness
    from jsc_memory import intake, storage
    from jsc_probes import cli as probes
    from jsc_qa import dispatcher

    # Both spellings point to the same ordinary directory entry.
    real = tmp_path.resolve() / "Acmé Consulting"
    real.mkdir()
    short = real.with_name("ACMECO~7")
    _alias(monkeypatch, short, real)
    if reader == "prompt":
        spec = {"target_name": "Acme", "mode": "Fields", "field_paths": ["a"]}
        (real / "spec.json").write_text(json.dumps({"specs": [spec]}), encoding="utf-8")
        (real / "prompt.txt").write_text("Check {{INPUT}}", encoding="utf-8")
        (real / "input.txt").write_text("Beta", encoding="utf-8")
        assert harness.load_fixture(short).fixture_dir == real
    elif reader == "draft":
        monkeypatch.setattr(probes, "os", SimpleNamespace(name="nt"))
        assert not probes._linked(short)
    elif reader == "qa":
        monkeypatch.setenv("TORQUE_WORKSPACE", str(tmp_path.resolve()))
        monkeypatch.setenv("TORQUE_AI_FIXTURES", str(short))
        monkeypatch.setattr(harness, "gemini_available", lambda: False)
        result = dispatcher._dispatch_ai_prompt_active("acme", "Beta")
        assert result.status == "MANUAL_REQUIRED"
        assert result.metadata["fixture_count"] == 0
    else:
        monkeypatch.setattr(intake, "_walk", lambda scopes, folder: ([], {}))
        assert intake.harvest(storage.Scopes(workspace=tmp_path.resolve()), "codex", str(short))["found"]


def test_legacy_link_loop_is_reported_before_resolution(tmp_path, monkeypatch):
    from jsc_memory import storage

    selected = tmp_path / "clients" / "acme"
    is_symlink, resolve = Path.is_symlink, Path.resolve

    def loop(path, *a, **kw):
        if path == selected:
            raise RuntimeError("symlink loop")  # Path.resolve through Python 3.12
        return resolve(path, *a, **kw)

    monkeypatch.setattr(Path, "is_symlink", lambda p: p == selected or is_symlink(p))
    monkeypatch.setattr(Path, "resolve", loop)
    with pytest.raises(storage.LessonError, match="linked"):
        storage.scopes_for(selected)
