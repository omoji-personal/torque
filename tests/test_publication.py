"""Publication durability: directory fsync and mode-preserving replace."""
import os
import stat
from pathlib import Path

import pytest

from torque import workspace as ws


@pytest.mark.parametrize("writer", ["workspace", "lesson", "bundle"])
def test_temporary_name_fits_a_deep_windows_folder(tmp_path, monkeypatch, writer):
    from jsc_memory import storage
    from jsc_revert import bundle

    target = tmp_path / "acme-long-record-name.json"
    original = os.open

    def limited(name, flags, *args, **kwargs):
        # The parent already consumes 232 UTF-16 units including the slash.
        if flags & os.O_CREAT and 232 + ws.windows_length(Path(name).name) >= 260:
            raise OSError("path too long")
        return original(name, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", limited)
    monkeypatch.setattr(bundle, "_windows_private_file",
                        lambda path: limited(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
    write = {"workspace": ws._atomic_replace_text, "lesson": storage._atomic_write,
             "bundle": bundle.atomic_write_text}[writer]
    write(target, "Acmé")
    assert target.read_bytes() == "Acmé".encode()
    assert list(tmp_path.iterdir()) == [target]


@pytest.mark.parametrize("writer", ["workspace", "lesson", "bundle", "workflow"])
def test_short_file_at_the_windows_directory_limit(tmp_path, monkeypatch, writer):
    from jsc_memory import storage
    from jsc_revert import bundle
    from torque import template_updates

    # A folder can reach 247 UTF-16 units with long paths disabled. This leaves
    # room for a slash and eleven units, including the temporary filename.
    parent = tmp_path.resolve()
    folder = parent / ("a" * (246 - ws.windows_length(parent)))
    folder.mkdir()
    target = folder / "Acme.md"
    original = os.open

    def limited(name, flags, *a, **kw):
        if flags & os.O_CREAT and ws.windows_length(folder / Path(name).name) >= 260:
            raise OSError("long path")
        return original(name, flags, *a, **kw)

    monkeypatch.setattr(os, "open", limited)
    monkeypatch.setattr(bundle, "_windows_private_file",
                        lambda path: limited(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
    if writer == "workflow":
        monkeypatch.setattr(template_updates, "_WINDOWS", True)
        assert template_updates._publish(folder, target.name, b"Acme", None)
    else:
        write = {"workspace": ws._atomic_replace_text, "lesson": storage._atomic_write,
                 "bundle": bundle.atomic_write_text}[writer]
        write(target, "Acme")
    assert target.read_bytes() == b"Acme"
    assert list(folder.iterdir()) == [target]


@pytest.mark.parametrize("writer", ["workspace", "lesson"])
@pytest.mark.parametrize("edit", [True, False])
def test_replace_rechecks_the_original_after_a_windows_reader_closes(tmp_path, monkeypatch, writer, edit):
    from jsc_memory import storage

    target = tmp_path / "acme.md"
    target.write_bytes(b"old")
    replace = os.replace
    calls = []

    def busy(source, destination):
        calls.append(destination)
        if len(calls) == 1:
            if edit:
                target.write_bytes(b"newer edit")
            exc = PermissionError("sharing violation")
            exc.winerror = 32
            raise exc
        return replace(source, destination)

    monkeypatch.setattr(os, "replace", busy)
    if writer == "workspace":
        write, previous, changed = ws._atomic_replace_text, ws._file_hash(target), ws._OutputChanged
    else:
        write, previous, changed = storage._atomic_write, target.read_bytes(), storage.LessonError
    if edit:
        with pytest.raises(changed):
            write(target, "new", expected=previous)
        assert len(calls) == 1 and target.read_bytes() == b"newer edit"
    else:
        write(target, "new", expected=previous)
        assert len(calls) == 2 and target.read_bytes() == b"new"
    assert list(tmp_path.iterdir()) == [target]


@pytest.mark.parametrize("winerror", [5, 32, None])
def test_permanent_permission_error_stops_without_losing_the_original(tmp_path, monkeypatch, winerror):
    target = tmp_path / "acme.md"
    target.write_bytes(b"old")
    calls = []

    def busy(source, destination):
        calls.append(destination)
        exc = PermissionError("busy")
        exc.winerror = winerror
        raise exc

    monkeypatch.setattr(os, "replace", busy)
    with pytest.raises(PermissionError):
        ws._atomic_replace_text(target, "new")
    assert (1 < len(calls) <= 10) if winerror else len(calls) == 1
    assert target.read_bytes() == b"old" and list(tmp_path.iterdir()) == [target]


@pytest.mark.skipif(os.name != "nt", reason="Win32 file sharing while a Python reader is open")
def test_windows_replaces_a_file_after_the_reader_closes(tmp_path, monkeypatch):
    target = tmp_path / "acme.md"
    target.write_bytes(b"old")
    replace = os.replace
    failures = []
    with target.open("rb") as reader:
        def try_replace(source, destination):
            try:
                return replace(source, destination)
            except PermissionError as exc:
                failures.append(exc.winerror)
                reader.close()
                raise

        monkeypatch.setattr(os, "replace", try_replace)
        ws._atomic_replace_text(target, "new", expected=ws._file_hash(target))
    assert failures and set(failures) <= {5, 32}
    assert target.read_bytes() == b"new" and list(tmp_path.iterdir()) == [target]


def test_create_only_syncs_the_directory(tmp_path, monkeypatch):
    synced = []
    monkeypatch.setattr(ws, "_fsync_dir", lambda d: synced.append(Path(d)))
    ws.atomic_write_new(tmp_path / "a.txt", "one\n")
    assert synced == [tmp_path]


def test_replace_syncs_the_directory(tmp_path, monkeypatch):
    target = tmp_path / "a.txt"
    target.write_text("one\n")
    synced = []
    monkeypatch.setattr(ws, "_fsync_dir", lambda d: synced.append(Path(d)))
    ws._atomic_replace_text(target, "two\n")
    assert target.read_text() == "two\n" and synced == [tmp_path]


@pytest.mark.skipif(os.name == "nt", reason="POSIX modes")
def test_replace_keeps_the_existing_mode(tmp_path):
    target = tmp_path / "shared.json"
    target.write_text("{}\n")
    target.chmod(0o660)
    ws._atomic_replace_text(target, '{"a": 1}\n', keep_mode=True)
    assert stat.S_IMODE(target.stat().st_mode) == 0o660


@pytest.mark.skipif(os.name == "nt", reason="POSIX modes")
def test_replace_without_keep_mode_resets_to_a_private_file(tmp_path):
    """Fix round 1 finding 1: preservation must be opt-in. A caller that manages
    its own mode afterward (set_ai_access, _connected_rule) must not have an
    existing 0644 file's mode silently carried forward into the replacement;
    the default replace is a fresh, private (mkstemp 0600) file, exactly as
    before durable-publication work touched this function."""
    target = tmp_path / "workspace.json"
    target.write_text("{}\n")
    target.chmod(0o644)
    ws._atomic_replace_text(target, '{"a": 1}\n')
    assert stat.S_IMODE(target.stat().st_mode) == 0o600


def test_create_only_still_refuses_an_existing_file(tmp_path):
    target = tmp_path / "a.txt"
    target.write_text("keep\n")
    with pytest.raises(ws.WorkspaceError, match="already exists"):
        ws.atomic_write_new(target, "replace\n")
    assert target.read_text() == "keep\n"


@pytest.mark.skipif(os.name != "nt", reason="Windows DACLs")
def test_windows_replace_without_keep_mode_resets_to_a_private_file(tmp_path):
    """The Windows counterpart: a replace gives a file only the user, SYSTEM and Administrators."""
    from jsc_common import winacl
    # A folder that hands Everyone read to its new files, as a drive root can.
    winacl.protect(tmp_path, winacl.private_sddl() + "(A;OICI;FR;;;WD)")
    target = tmp_path / "workspace.json"
    target.write_text("{}\n")
    assert winacl.problem(target) == "access"
    ws._atomic_replace_text(target, '{"a": 1}\n', private=True)
    assert target.read_text() == '{"a": 1}\n' and winacl.problem(target) == ""
