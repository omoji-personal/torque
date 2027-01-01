"""The demo remains useful without auth or executable dependencies, and never overwrites."""
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import socket
import subprocess
from concurrent.futures import ThreadPoolExecutor
import xml.etree.ElementTree as ET

import pytest
from torque import demo
from torque import workspace as ws


@pytest.fixture
def offline(monkeypatch):
    def blocked(*args, **kwargs):
        raise AssertionError("offline demo attempted a process or network call")
    monkeypatch.setattr(subprocess, "run", blocked)
    monkeypatch.setattr(subprocess, "Popen", blocked)
    monkeypatch.setattr(socket, "create_connection", blocked)
    monkeypatch.setenv("PATH", "")


def test_demo_is_a_private_resumable_workflow_without_external_commands(tmp_path, monkeypatch, offline):
    monkeypatch.setenv("TORQUE_WORKSPACE", str(tmp_path / "unrelated-private-client"))
    before_environment = dict(os.environ)
    result = demo.create_demo(tmp_path / "new-demo")
    root = Path(result["workspace"])
    client = Path(result["client_root"])
    assert result["synthetic"] is True and result["org_calls"] is False
    assert dict(os.environ) == before_environment
    assert not (tmp_path / "unrelated-private-client").exists()
    _, firm, config = ws.load_client(root, result["client"])
    assert firm["profile"] == "generic" and config["org"] is None
    # POSIX only; Windows has no equivalent mode bits.
    if os.name != "nt":
        assert root.stat().st_mode & 0o777 == 0o700
        assert client.stat().st_mode & 0o777 == 0o700
        for path in root.rglob("*"):
            if path.is_file():
                assert path.stat().st_mode & 0o777 == 0o600
    assert (root / ".gitignore").read_text(encoding="utf-8").splitlines()[-1] == "*"
    context = ws.get_context(root, result["client"])
    assert "AC1" in json.dumps(context) and "fictional" in json.dumps(context)
    sessions = ws.list_sessions(root, result["client"], limit=None)
    assert len(sessions) == 2
    assert {entry["status"] for entry in sessions} == {"prepared", "incomplete"}
    assert all(entry["independently_verified"] is False for entry in sessions)
    assert Path(result["handoff"]).read_text(encoding="utf-8") == ws.render_handoff(root, result["client"])
    assert "NOT_RUN" in Path(result["handoff"]).read_text(encoding="utf-8")
    from torque.changes import get_change
    change = get_change(root, result["client"], result["change_id"])
    assert change["assessment"]["reported_pass"] == 0
    assert change["assessment"]["not_yet_reported_pass"] == ["AC1", "AC2", "AC3"]
    assert "torque context --workspace . --client synthetic-community-center" in Path(result["start_here"]).read_text(encoding="utf-8")


def test_starter_and_evidence_connect_to_requirements_without_live_claims(tmp_path, offline):
    result = demo.create_demo(tmp_path / "demo")
    project = Path(result["project"])
    evidence = json.loads(Path(result["evidence"]).read_text(encoding="utf-8"))
    project_config = json.loads((project / "sfdx-project.json").read_text(encoding="utf-8"))
    assert project_config["packageDirectories"] == [{"path": "force-app", "default": True}]
    assert "target-org" not in project_config
    assert len(list(project.rglob("*.xml"))) == 4
    for path in project.rglob("*.xml"):
        ET.parse(path)
    assert evidence["scope"] == "local files only"
    assert evidence["deployment"] == {"status": "NOT_RUN", "job_id": None}
    assert {item["criterion"] for item in evidence["acceptance"]} == {"AC1", "AC2", "AC3"}
    assert all(item["status"] == "NOT_RUN" for item in evidence["acceptance"])
    assert all(item["status"] == "OBSERVED_LOCAL" for item in evidence["observations"])
    assert evidence["observations"][0]["xml_file_count"] == 4
    assert evidence["observations"][1]["sample_count"] == 2
    assert {Path(result["client_root"]) / ref["path"] for ref in evidence["files"]} == set(project.rglob("*.xml"))
    for reference in evidence["files"]:
        assert hashlib.sha256((Path(result["client_root"]) / reference["path"]).read_bytes()).hexdigest() == reference["sha256"]
    prepared = next(entry for entry in ws.list_sessions(result["workspace"], result["client"]) if entry["status"] == "prepared")
    assert prepared["evidence"]["sha256"] == hashlib.sha256(Path(result["evidence"]).read_bytes()).hexdigest()


@pytest.mark.parametrize("kind", ["file", "empty-directory", "nonempty-directory", "symlink", "dangling-symlink"])
def test_existing_destination_is_untouched(tmp_path, kind, offline):
    destination = tmp_path / "existing"
    other = tmp_path / "other"
    other.mkdir()
    marker = other / "keep.txt"
    marker.write_text("existing private content", encoding="utf-8")
    if kind == "file":
        destination.write_text("keep this file", encoding="utf-8")
    elif kind == "empty-directory":
        destination.mkdir()
    elif kind == "nonempty-directory":
        destination.mkdir()
        (destination / "keep.txt").write_text("keep this directory", encoding="utf-8")
    else:
        destination.symlink_to(other if kind == "symlink" else tmp_path / "missing", target_is_directory=True)
    before = sorted((str(path.relative_to(tmp_path)), path.is_symlink(), path.read_bytes() if path.is_file() and not path.is_symlink() else None) for path in tmp_path.rglob("*"))
    with pytest.raises(ws.WorkspaceError, match="already exists"):
        demo.create_demo(destination)
    after = sorted((str(path.relative_to(tmp_path)), path.is_symlink(), path.read_bytes() if path.is_file() and not path.is_symlink() else None) for path in tmp_path.rglob("*"))
    assert before == after
    assert marker.read_text(encoding="utf-8") == "existing private content"


def test_init_failure_removes_only_the_new_destination(tmp_path, monkeypatch, offline):
    marker = tmp_path / "keep.txt"
    marker.write_text("untouched", encoding="utf-8")
    def fail(root, *args):
        (root / "partial.txt").write_text("interrupted generation", encoding="utf-8")
        raise ws.WorkspaceError("synthetic initialization failure")
    monkeypatch.setattr(ws, "init_workspace", fail)
    with pytest.raises(ws.WorkspaceError, match="synthetic initialization failure"):
        demo.create_demo(tmp_path / "new-demo")
    assert sorted(path.name for path in tmp_path.iterdir()) == ["keep.txt"]
    assert marker.read_text(encoding="utf-8") == "untouched"


def test_late_generation_failure_leaves_no_partial_workspace(tmp_path, monkeypatch, offline):
    def fail(*args):
        raise ws.WorkspaceError("synthetic evidence failure")
    monkeypatch.setattr(demo, "_evidence", fail)
    with pytest.raises(ws.WorkspaceError, match="synthetic evidence failure"):
        demo.create_demo(tmp_path / "new-demo")
    assert not list(tmp_path.iterdir())


def test_refuses_source_checkout_or_missing_parent_without_creating_dirs(tmp_path, monkeypatch, offline):
    source = tmp_path / "source"
    source.mkdir()
    monkeypatch.setattr(ws, "_source_checkout", lambda: source)
    with pytest.raises(ws.WorkspaceError, match="outside"):
        demo.create_demo(source / "new-demo")
    assert not list(source.iterdir())
    with pytest.raises(ws.WorkspaceError, match="parent"):
        demo.create_demo(tmp_path / "missing-parent" / "new-demo")
    assert not (tmp_path / "missing-parent").exists()


def test_two_creators_do_not_merge_or_remove_each_others_workspace(tmp_path, offline):
    target = tmp_path / "demo"
    def create():
        try:
            return demo.create_demo(target)
        except (ws.WorkspaceError, FileExistsError):
            return None
    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(lambda _: create(), range(2)))
    assert sum(result is not None for result in results) == 1
    assert (target / "START-HERE.md").is_file()
    assert len(ws.list_sessions(target, demo.CLIENT, limit=None)) == 2


def test_first_run_review_and_handoff_as_written(tmp_path, monkeypatch, offline, capsys):
    """Run the actual tutorial in a folder with spaces, with all external tools unavailable."""
    from torque import cli
    from torque.changes import get_change

    result = demo.create_demo(tmp_path / "training demo")
    root = Path(result["workspace"])
    guide = Path(result["start_here"]).read_text(encoding="utf-8")
    instructions = (Path(__file__).resolve().parents[1] / "docs/first-run.md").read_text(encoding="utf-8")
    monkeypatch.chdir(root)
    tutorial = guide.split("## 3.")[0]
    commands = [line for line in tutorial.splitlines() if line.startswith("torque ") and "--version" not in line]
    assert len(commands) == 5
    outputs = []
    for command in commands:
        assert command in instructions
        words = shlex.split(command)
        assert cli.main(words[1:]) == 0
        outputs.append(capsys.readouterr().out)
    assert "access.permission-set-removes-grants" in outputs[0]
    assert "Preferred_Contact_Method__c" in outputs[0]
    assert "access.permission-set-removes-grants" not in outputs[1]
    # The end of a long report says what to look at, and that nothing was sent anywhere.
    assert outputs[0].splitlines()[-3] == (
        "Look at this first: 1 warning, access.permission-set-removes-grants in Demo_Service_Request_Access. "
        "This check only read files; it deployed nothing.")
    assert "Look at this first" not in outputs[1] and "No findings in scope." in outputs[1]
    for output in outputs[-2:]:
        assert "Offline review: the draft would drop Preferred Contact Method. The revised file clears the warning." in output
        assert "No deployment." in output
    change = get_change(root, result["client"], result["change_id"])
    assert change["assessment"]["not_yet_reported_pass"] == ["AC1", "AC2", "AC3"]
    assert all("Callback_Window__c" not in p.read_text(encoding="utf-8")
               for p in Path(result["project"]).rglob("*.xml"))


@pytest.mark.parametrize(("started_as", "command"), [
    ("/somewhere/bin/torque", "torque"),
    ("/somewhere/site-packages/torque/__main__.py", "python -m torque"),
])
def test_the_start_page_and_the_next_steps_use_the_command_that_started_the_demo(
        tmp_path, monkeypatch, offline, capsys, started_as, command):
    # Installed with uv or pipx there is no `python -m torque`; on Windows it can be the only one that starts.
    from torque import cli

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("sys.argv", [started_as, "demo", "my demo"])
    assert cli.main(["demo", "my demo"]) == 0
    steps = capsys.readouterr().out.split("Next (skip the first line if you are in that folder already):\n")[1].splitlines()
    assert [line.strip() for line in steps[:2]] == [
        ws.command_text(["cd", "my demo"]),
        f"{command} check metadata training/proposed --baseline training/before --analyzer off"]
    page = (tmp_path / "my demo" / "START-HERE.md").read_text(encoding="utf-8")
    boxes = [line for box in page.split("```sh\n")[1:] for line in box.split("```")[0].splitlines()]
    assert len(boxes) == 11 and all(line.startswith(f"{command} ") for line in boxes)
    assert ("python -m torque" in page) == (command == "python -m torque")


def test_every_command_on_the_start_page_can_be_pasted_as_it_is(tmp_path, monkeypatch, offline, capsys):
    from torque import cli

    result = demo.create_demo(tmp_path / "practice")
    page = Path(result["start_here"]).read_text(encoding="utf-8")
    monkeypatch.chdir(result["workspace"])
    # In a box or inside a sentence: `torque handoff` alone stopped with a missing --workspace.
    commands = re.findall(r"^torque .+$|`(torque [^`]+)`", page, re.M)
    commands = [line for line in page.splitlines() if line.startswith("torque ")] + [c for c in commands if c]
    assert len(commands) >= 11
    for command in commands:
        try:
            code = cli.main(shlex.split(command)[1:])
        except SystemExit as stop:  # --version and a wrong call both leave this way
            code = stop.code
        assert code == 0, command
        capsys.readouterr()


def test_training_material_is_available_for_each_assistant(tmp_path, offline):
    result = demo.create_demo(tmp_path / "practice")
    root = Path(result["workspace"])
    assert "@AGENTS.md" in (root / "CLAUDE.md").read_text(encoding="utf-8")
    for name in ("AGENTS.md", ".agents/skills/qa/SKILL.md", ".claude/commands/qa.md"):
        assert (root / name).is_file()
    assert not (root / ".agents/hooks.json").exists()
    assert not (root / ".claude/settings.json").exists()
    for folder, expected in (("before", {demo.FIELD}), ("proposed", {"Callback_Window__c"}),
                             ("revised", {demo.FIELD, "Callback_Window__c"})):
        xml = root / "training" / folder / f"{demo.PERMSET}.permissionset-meta.xml"
        tree = ET.parse(xml)
        assert {field.text for field in tree.findall("{*}fieldPermissions/{*}field")} == {
            f"{demo.OBJECT}.{name}" for name in expected}
        assert len(tree.findall("{*}objectPermissions")) == 1


SCENARIOS = ["alert-triage", "gift-payments", "grants-outbound-funds", "requirements-to-build"]


def test_demo_ships_breadth_scenarios(tmp_path, offline):
    result = demo.create_demo(tmp_path / "d")
    client = Path(result["client_root"])
    for name in SCENARIOS:
        folder = client / "examples" / name
        assert (folder / "input.md").is_file() and (folder / "walkthrough.md").is_file()
        assert (folder / "walkthrough.md").read_text(encoding="utf-8").strip()
        text = (folder / "input.md").read_text(encoding="utf-8")
        assert "SYNTHETIC" in text
    assert sorted(Path(p).name for p in result["examples"]) == sorted(SCENARIOS)


@pytest.mark.parametrize("fail", [True, False])
def test_demo_leaves_a_file_saved_in_the_destination_during_setup_alone(tmp_path, monkeypatch, offline, fail):
    target = tmp_path / "practice"
    evidence = demo._evidence

    def second_window(client):
        target.mkdir(exist_ok=True)
        (target / "acme.md").write_text("Acme", encoding="utf-8")
        if fail:
            raise ws.WorkspaceError("interrupted")
        return evidence(client)

    monkeypatch.setattr(demo, "_evidence", second_window)
    with pytest.raises(ws.WorkspaceError):
        demo.create_demo(target)
    assert (target / "acme.md").read_text(encoding="utf-8") == "Acme"
    assert list(target.iterdir()) == [target / "acme.md"]


def test_demo_reports_the_final_locations_even_for_older_readers(tmp_path, offline):
    target = (tmp_path / "acme demo").resolve()
    result = demo.create_demo(target)
    assert result["workspace"] == str(target)
    for path in [*(result[key] for key in ("client_root", "start_here", "project", "evidence", "handoff")),
                 *result["examples"]]:
        assert Path(path).exists() and target in Path(path).parents
    records = [json.loads(p.read_text(encoding="utf-8"))
               for p in (Path(result["client_root"]) / "sessions").glob("*.json")]
    assert [r["evidence"]["path"] for r in records if r["evidence"]] == [result["evidence"]]


def test_demo_does_not_remove_or_publish_a_replacement_staging_folder(tmp_path, monkeypatch, offline):
    replaced = []

    def interrupted(root, *args):
        root.rename(tmp_path / "moved")
        root.mkdir()
        note = root / "acme.md"
        note.write_text("Acme", encoding="utf-8")
        replaced.append(note)
        raise OSError("interrupted")

    monkeypatch.setattr(ws, "init_workspace", interrupted)
    with pytest.raises(OSError, match="interrupted"):
        demo.create_demo(tmp_path / "practice")
    assert replaced[0].read_text(encoding="utf-8") == "Acme"
    assert not (tmp_path / "practice").exists()
