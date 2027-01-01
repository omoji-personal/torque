"""Temporary files for atomic writes: a folder that refuses new files must fail at once, never spin.

Older Python versions on Windows let tempfile.mkstemp take a permission error for a name clash and retry it up to
TMP_MAX times (about two billion there); a CI job on Python 3.10 hung for two hours that way inside
`torque workspace init`. Torque's own helpers retry only a real name clash."""
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace

import pytest

from jsc_memory import storage
from torque import workspace as ws


@pytest.mark.parametrize("kind", ["client", "initiative"])
@pytest.mark.parametrize("depth,slug", [(140, "acme" * 20), (200, "acme" * 4)])
def test_staging_does_not_repeat_a_long_registration_in_a_deeper_folder(tmp_path, monkeypatch, kind, depth, slug):
    from torque import engagements

    root = ws.init_workspace(tmp_path / "firm", "Acme")
    units = ws.windows_length

    def length(name):
        # Give the real workspace a fixed Windows path length on every host.
        if Path(name).is_relative_to(root):
            return depth + units(name) - units(root)
        return units(name)

    def limited(mkdir):
        def create(name, *args, **kwargs):
            path = Path(name)
            if path.is_relative_to(root) and length(path) > 247:
                raise OSError("folder path too long")
            return mkdir(name, *args, **kwargs)
        return create

    monkeypatch.setattr(ws, "windows_length", length)
    # Python 3.10's pathlib keeps its own reference to mkdir.
    monkeypatch.setattr(os, "mkdir", limited(os.mkdir))
    monkeypatch.setattr(Path, "mkdir", limited(Path.mkdir))
    add = ws.add_client if kind == "client" else engagements.add_initiative
    folder = add(root, slug)
    assert folder.name == slug and (folder / "sessions").is_dir()
    assert all(length(p) <= (247 if p.is_dir() else 259) for p in folder.rglob("*"))
    assert not list((root / ".torque" / "client-staging").iterdir())


@pytest.mark.parametrize("operation", ["client", "initiative", "draft", "backup", "meeting", "pictures",
                                       "analyzer", "recovery"])
def test_windows_denial_in_a_chosen_folder_is_not_a_name_clash(tmp_path, monkeypatch, operation):
    from jsc_loganalyzer import code_analyzer
    from jsc_probes import cli as draft
    from jsc_revert import stale_detector
    from meeting_processor import cli as meeting
    from meeting_processor.extract_frames import publish_outputs
    from torque import engagements

    root = ws.init_workspace(tmp_path / "firm", "Acme")
    folder = tmp_path / "output"
    folder.mkdir()
    video = tmp_path / "acme.mp4"
    video.touch()
    target = folder / "Acme.cls"
    if operation == "backup":
        target.write_bytes(b"Acme")
    blocked = root / ".torque/client-staging" if operation in ("client", "initiative") else folder
    calls = []

    def deny(original):
        def create(name, *args, **kwargs):
            path = Path(name)
            if path.parent == blocked and path.name.startswith({
                "backup": ".probe-backup-", "draft": ".probe-", "pictures": ".previous-",
                "meeting": ".meeting-"}.get(operation, "")):
                calls.append(path)
                raise PermissionError(13, "Access is denied", str(path))
            return original(name, *args, **kwargs)
        return create

    # Model the older Windows tempfile branch without changing the host of
    # pathlib. Bound the loop so a regression does not hang the test itself.
    monkeypatch.setattr(os, "mkdir", deny(os.mkdir))
    monkeypatch.setattr(os, "open", deny(os.open))
    windows = SimpleNamespace(**vars(os))
    windows.name = "nt"
    windows.access = lambda *_: True
    monkeypatch.setattr(tempfile, "_os", windows)
    monkeypatch.setattr(tempfile, "TMP_MAX", 3)
    if operation in ("client", "initiative"):
        add = ws.add_client if operation == "client" else engagements.add_initiative
        with pytest.raises(PermissionError):
            add(root, "Acme")
    elif operation in ("draft", "backup"):
        with pytest.raises(PermissionError):
            draft._write_pair({target: "Beta"}, force=operation == "backup")
        if operation == "backup":
            assert target.read_bytes() == b"Acme"
    elif operation == "meeting":
        monkeypatch.setattr(meeting.shutil, "which", lambda program: program)
        monkeypatch.setattr(meeting, "_process", lambda *_: pytest.fail("unexpected video processing"))
        assert meeting.main(["--video", str(video), "--output", str(folder)]) == 1
    elif operation == "pictures":
        with pytest.raises(PermissionError):
            publish_outputs(tmp_path, folder, reports=False)
    elif operation == "analyzer":
        monkeypatch.setattr(code_analyzer, "_run_report", lambda *_: pytest.fail("unexpected analyzer call"))
        with pytest.raises(RuntimeError, match="PermissionError"):
            code_analyzer.run_code_analyzer(None, str(folder / "report.json"))
    else:
        payload = {"selectors": {"metadata_args": ["ApexClass:Acme"]},
                   "files": [{"type": "ApexClass", "fullName": "Acme", "before_state": "present"}]}
        monkeypatch.setattr(stale_detector.snapshot_pre, "run_pre_snapshot_retrieve",
                            lambda *a, **kw: pytest.fail("unexpected retrieve"))
        with pytest.raises(PermissionError):
            stale_detector.capture_deployment_state(folder, {"payload": payload}, "acme")
    assert len(calls) == 1


def refusing_open(calls):
    real = os.open

    def fake(name, flags, mode=0o777, *args, **kwargs):
        if Path(str(name)).name.startswith((".torque-", ".lesson.md.")):
            calls.append(name)
            raise PermissionError(13, "Access is denied", str(name))
        return real(name, flags, mode, *args, **kwargs)
    return fake


def test_a_folder_that_refuses_new_files_fails_at_once(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(os, "open", refusing_open(calls))
    with pytest.raises(PermissionError):
        ws.exclusive_temporary(tmp_path, ".torque-")
    assert len(calls) == 1
    with pytest.raises(PermissionError):
        storage._atomic_write(tmp_path / "lesson.md", "text")
    assert len(calls) == 2


def test_a_name_clash_is_retried_and_the_file_is_new_and_exclusive(tmp_path, monkeypatch):
    names = iter(["a" * 32, "a" * 32, "b" * 32])

    class FixedUuid:
        def __init__(self):
            self.hex = next(names)
    monkeypatch.setattr(ws, "uuid4", FixedUuid)
    first, path_one = ws.exclusive_temporary(tmp_path, ".torque-")
    os.close(first)
    second, path_two = ws.exclusive_temporary(tmp_path, ".torque-")     # the first name is taken: retried
    os.close(second)
    assert Path(path_one).name == ".torque-" + "a" * 32 and Path(path_two).name == ".torque-" + "b" * 32
    if os.name != "nt":
        assert Path(path_two).stat().st_mode & 0o777 == 0o600


def test_an_atomic_write_still_replaces_the_file_and_leaves_no_temporary(tmp_path):
    target = tmp_path / "lesson.md"
    storage._atomic_write(target, "one")
    storage._atomic_write(target, "two")
    assert target.read_text(encoding="utf-8") == "two"
    assert [p.name for p in tmp_path.iterdir()] == ["lesson.md"]
    root = ws.init_workspace(tmp_path / "w", "Synthetic")
    assert (root / "AGENTS.md").is_file()
    assert not [p for p in root.iterdir() if p.name.startswith(".torque-")]
