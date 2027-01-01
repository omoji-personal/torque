"""Overlay changes and their recovery records must agree about what was written."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
import os
from pathlib import Path
from threading import Event
from types import SimpleNamespace

import pytest
from torque import overlay, template_updates as updates
from test_overlay import OVERLAY_RULE, RULE, put, read, workspace


def newer(package, number):
    put(package, "data/rules/standing.md", f"# Standing rule\n\nrule v{number}\n")


@pytest.mark.skipif(os.name == "nt", reason="POSIX file permissions")
def test_snapshot_is_private_even_before_upgrade_finishes(tmp_path):
    plan = SimpleNamespace(writes={RULE: (b"new", b"old")})
    previous = os.umask(0o002)
    try:
        folder = overlay._write_snapshot(tmp_path, "20260101T000000Z-00000000", plan, [], [])
    finally:
        os.umask(previous)
    record = json.loads((folder / "run.json").read_bytes())
    saved = folder / record["entries"][0]["before"]
    assert saved.read_bytes() == b"old"
    assert [(file.stat().st_mode & 0o777) for file in (saved, folder / "run.json")] == [0o600, 0o600]


@pytest.mark.parametrize("floor", [False, True])
def test_editing_only_the_overlay_is_preserved(workspace, floor):
    root, _ = workspace
    local, copy = ("AGENTS.md", "overlay/floor/AGENTS-floor.md") if floor else (RULE, OVERLAY_RULE)
    marker = "<!-- torque:floor:end -->" if floor else "rule v1"
    put(root, local, read(root, local).replace(marker, "Acme first\n" + marker))
    overlay.upgrade(root)
    put(root, copy, read(root, copy).replace("Acme first", "Acme second"))
    overlay.upgrade(root)
    assert "Acme second" in read(root, copy)
    assert "Acme second" in read(root, local)


def test_rollback_waits_for_the_upgrade_to_finish_writing(workspace, monkeypatch):
    root, package = workspace
    newer(package, 2)
    save = overlay._write_snapshot
    ready, finished = Event(), Event()

    def pause(*args):
        path = save(*args)
        ready.set()
        finished.wait(1)
        return path

    monkeypatch.setattr(overlay, "_write_snapshot", pause)
    with ThreadPoolExecutor(max_workers=2) as pool:
        upgrading = pool.submit(overlay.upgrade, root)
        assert ready.wait(5)
        rollback = pool.submit(overlay.rollback, root)
        rollback.add_done_callback(lambda _: finished.set())
        assert rollback.result()["run"] == upgrading.result()["run"]
    assert "rule v1" in read(root, RULE)


def test_truncated_overlay_backup_is_not_restored(workspace):
    root, package = workspace
    newer(package, 2)
    run = overlay.upgrade(root)["run"]
    folder = root / overlay.RUNS / run
    record = json.loads(read(folder, "run.json"))
    entry = next(e for e in record["entries"] if e["path"] == RULE)
    (folder / entry["before"]).write_bytes(b"")
    result = overlay.rollback(root)
    assert "rule v2" in read(root, RULE)
    assert RULE in result["conflicts"] and result["snapshot_kept"] and folder.is_dir()


def test_rollback_leaves_a_file_that_another_writer_published(workspace, monkeypatch):
    root, package = workspace
    path = ".claude/rules/another.md"
    put(package, "data/rules/another.md", "another\n")
    publish = updates._publish

    def concurrent(fd, name, contents, expected):
        if name == path:
            (root / path).write_bytes(contents)
        return publish(fd, name, contents, expected)

    monkeypatch.setattr(updates, "_publish", concurrent)
    assert path in overlay.upgrade(root)["failed"]
    overlay.rollback(root)
    assert read(root, path) == "another\n"


@pytest.mark.parametrize("rounded_clock", [False, True])
def test_two_snapshots_with_the_same_clock_second_roll_back_newest_first(workspace, monkeypatch, rounded_clock):
    root, package = workspace
    ids = iter(["ffffffff", "00000000"])
    instant = datetime(2026, 1, 1, tzinfo=timezone.utc)
    monkeypatch.setattr(overlay, "datetime", SimpleNamespace(now=lambda tz: instant))
    monkeypatch.setattr(overlay, "uuid4", lambda: SimpleNamespace(hex=next(ids)))
    newer(package, 2)
    first = overlay.upgrade(root)["run"]
    newer(package, 3)
    last = overlay.upgrade(root)["run"]
    if rounded_clock:
        runs = root / overlay.RUNS
        for name in (first, last):
            os.utime(runs / name / "run.json", (instant.timestamp(),) * 2)
        # Filesystem enumeration need not be in creation order.
        listing = type(root).iterdir
        monkeypatch.setattr(type(root), "iterdir", lambda path: iter([runs / last, runs / first])
                            if path == runs and (runs / last).exists() else listing(path))
    assert overlay.rollback(root)["run"] == last
    assert "rule v2" in read(root, RULE)
    assert overlay.rollback(root)["run"] == first


def test_unreadable_latest_run_does_not_make_rollback_select_an_older_one(workspace, monkeypatch):
    root, _ = workspace
    runs = root / overlay.RUNS
    for name in ("20260101T000000Z-ffffffff", "20260102T000000Z-00000000"):
        newest = runs / name / "run.json"
        newest.parent.mkdir(parents=True)
        newest.write_text(json.dumps({"schema": overlay._RUN_SCHEMA, "id": name, "entries": []}), encoding="utf-8")
    stat, is_file = Path.stat, Path.is_file

    def unavailable(path, *args, **kwargs):
        if path == newest:
            raise PermissionError("lookup failed")
        return stat(path, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", unavailable)
    monkeypatch.setattr(Path, "lstat", lambda p: unavailable(p, follow_symlinks=False))
    monkeypatch.setattr(Path, "is_file", lambda p: False if p == newest else is_file(p))  # Python 3.14
    with pytest.raises((OSError, overlay.ws.WorkspaceError)):
        overlay.rollback(root)
    assert len(list(runs.iterdir())) == 2


def test_rollback_keeps_snapshots_when_tied_runs_cannot_be_ordered(workspace):
    from torque.workspace import WorkspaceError
    root, _ = workspace
    runs = root / overlay.RUNS
    names = ["20260101T000000Z-ffffffff", "20260101T000000Z-00000000"]
    for name in names:
        path = runs / name / "run.json"
        path.parent.mkdir(parents=True)
        record = {"schema": overlay._RUN_SCHEMA, "id": name, "entries": []}
        path.write_text(json.dumps(record), encoding="utf-8")
        os.utime(path, (10, 10))
    with pytest.raises(WorkspaceError, match="order"):
        overlay.rollback(root)
    assert all((runs / name / "run.json").exists() for name in names)


@pytest.mark.skipif(os.name == "nt", reason="colon in a POSIX filename")
def test_unportable_overlay_name_does_not_break_rollback(workspace):
    root, _ = workspace
    put(root, "overlay/claude/rules/acme:qa.md", "local rule\n")
    report = overlay.upgrade(root)
    assert overlay.rollback(root)["run"] == report["run"]
    assert not (root / ".claude/rules/acme:qa.md").exists()


def test_line_endings_do_not_prevent_dropping_a_customization(workspace):
    root, _ = workspace
    (root / RULE).write_bytes(b"local\r\n")
    put(root, OVERLAY_RULE, "local\n")
    overlay.upgrade(root)
    (root / OVERLAY_RULE).unlink()
    overlay.upgrade(root)
    assert "rule v1" in read(root, RULE)
    assert not (root / OVERLAY_RULE).exists()


def test_interrupted_snapshot_preparation_does_not_hide_the_previous_run(workspace, monkeypatch):
    root, package = workspace
    newer(package, 2)
    previous = overlay.upgrade(root)["run"]
    newer(package, 3)

    def interrupted(record, stream, **kwargs):
        stream.write("{")
        raise OSError("disk full")

    with monkeypatch.context() as patch:
        patch.setattr(overlay.json, "dump", interrupted)
        with pytest.raises(OSError, match="disk full"):
            overlay.upgrade(root)
    assert overlay.rollback(root)["run"] == previous
    assert "rule v1" in read(root, RULE)


def test_interrupted_snapshot_completion_keeps_recovery_possible(workspace, monkeypatch):
    root, package = workspace
    newer(package, 2)
    write = type(root).write_text
    replace = os.replace

    def short_write(path, text, **kwargs):
        if path.name == "run.json":
            write(path, "{", **kwargs)
            raise OSError("disk full")
        return write(path, text, **kwargs)

    def no_space(source, destination, **kwargs):
        if str(destination).endswith("run.json"):
            raise OSError("disk full")
        return replace(source, destination, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(type(root), "write_text", short_write)
        patch.setattr(os, "replace", no_space)
        with pytest.raises(OSError, match="disk full"):
            overlay.upgrade(root)
    assert "rule v2" in read(root, RULE)
    assert not overlay.rollback(root)["conflicts"]
    assert "rule v1" in read(root, RULE)


def test_an_overlay_save_during_capture_survives_a_retry(workspace, monkeypatch):
    root, _ = workspace
    put(root, RULE, "Acme first")
    overlay.upgrade(root)
    put(root, RULE, "Acme local")
    publish = updates._publish

    def save(fd, path, contents, expected):
        if path == OVERLAY_RULE:
            put(root, path, "Acme overlay")
        return publish(fd, path, contents, expected)

    with monkeypatch.context() as patch:
        patch.setattr(updates, "_publish", save)
        report = overlay.upgrade(root)
    assert OVERLAY_RULE in report["failed"]
    with pytest.raises(overlay.ws.WorkspaceError, match="overlay"):
        overlay.upgrade(root)
    assert read(root, RULE) == "Acme local"
    assert read(root, OVERLAY_RULE) == "Acme overlay"


def test_the_summary_counts_only_successful_writes(workspace, monkeypatch):
    root, _ = workspace
    put(root, RULE, "Acme")
    publish = updates._publish
    written = []

    def conflict(fd, path, contents, expected):
        if path == OVERLAY_RULE:
            return False
        if publish(fd, path, contents, expected):
            written.append(path)
            return True
        return False

    monkeypatch.setattr(updates, "_publish", conflict)
    report = overlay.upgrade(root)
    text = overlay.summary(report, str(root))
    assert report["writes"] == len(written) and report["write_paths"] == sorted(written)
    assert f"{len(written)} files written" in text and f"Not written: {OVERLAY_RULE}" in text
    assert "Moved to the overlay:" not in text and report["from_overlay"] == 0


@pytest.mark.parametrize("damage", ["client note", "created_files", "created_dirs", "failed", "duplicate keys"])
def test_rollback_cannot_remove_unrelated_work(workspace, damage):
    root, package = workspace
    newer(package, 2)
    folder = root / overlay.RUNS / overlay.upgrade(root)["run"]
    record = json.loads(read(folder, "run.json"))
    extra = root / "clients/acme/context"
    extra.mkdir(parents=True)
    note = "clients/acme/context.md"
    put(root, note, "Acme" if damage != "created_files" else "")
    if damage == "client note":
        fresh = next(e for e in record["entries"] if e["before"] is None)
        fresh.update(path=note, after_sha256=overlay._sha(b"Acme"))
    elif damage == "created_files":
        record["created_files"].append(note)
    elif damage == "created_dirs":
        record["created_dirs"].append("clients/acme/context")
    elif damage == "failed":
        record["failed"] = [{}]
    raw = json.dumps(record)
    put(folder, "run.json", '{"failed": [],' + raw[1:] if damage == "duplicate keys" else raw)
    with pytest.raises(overlay.ws.WorkspaceError, match="run.json"):
        overlay.rollback(root)
    assert "rule v2" in read(root, RULE) and folder.is_dir()
    assert (root / note).is_file() and extra.is_dir()


@pytest.mark.parametrize("subfolder", ["before/extra", "extra"])
def test_rollback_refuses_junctions_in_snapshot_folders(workspace, monkeypatch, subfolder):
    root, package = workspace
    newer(package, 2)
    folder = root / overlay.RUNS / overlay.upgrade(root)["run"]
    junction = folder / subfolder
    junction.mkdir()
    note = junction / ".acme"
    note.write_bytes(b"Acme")
    lstat = Path.lstat

    def windows_entry(path):
        result = lstat(path)
        if path == junction:
            return SimpleNamespace(st_mode=result.st_mode, st_reparse_tag=0xA0000003)
        return result

    monkeypatch.setattr(Path, "lstat", windows_entry)
    with pytest.raises(overlay.ws.WorkspaceError, match="link|junction"):
        overlay.rollback(root)
    assert note.read_bytes() == b"Acme"
    assert "rule v2" in read(root, RULE)


@pytest.mark.parametrize("target", ["record", "copy"])
def test_rollback_rejects_a_link_in_the_snapshot(workspace, target):
    root, package = workspace
    newer(package, 2)
    folder = root / overlay.RUNS / overlay.upgrade(root)["run"]
    entry = next(e for e in json.loads(read(folder, "run.json"))["entries"] if e["path"] == RULE)
    path = folder / ("run.json" if target == "record" else entry["before"])
    other = path.rename(root / "saved")
    path.symlink_to(other)
    with pytest.raises(overlay.ws.WorkspaceError):
        overlay.rollback(root)
    assert path.is_symlink() and "rule v2" in read(root, RULE)
