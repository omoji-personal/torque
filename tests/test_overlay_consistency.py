"""Overlay changes and their recovery records must agree about what was written."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
import os
from threading import Event
from types import SimpleNamespace

import pytest
from torque import overlay, template_updates as updates
from test_overlay import OVERLAY_RULE, RULE, put, read, workspace


def newer(package, number):
    put(package, "data/rules/standing.md", f"# Standing rule\n\nrule v{number}\n")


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
