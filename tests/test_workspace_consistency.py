"""Keep exports, client registrations and context consistent across ordinary file edits."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
import os
from threading import Event

import pytest
from torque import workspace as ws


@pytest.fixture
def firm(tmp_path):
    root = ws.init_workspace(tmp_path / "Acme team", "Acme")
    return root, ws.add_client(root, "Beta", "dev")


def test_edited_alternative_handoff_survives_another_export(firm):
    _, client = firm
    path = client / "handoff.md"
    path.write_text("first edit", encoding="utf-8")
    other = ws.replace_output(path, "new draft", client)["written"]
    other.write_text("second edit", encoding="utf-8")
    with pytest.raises(ws.WorkspaceError, match="new"):
        ws.replace_output(path, "later draft", client)
    assert other.read_text(encoding="utf-8") == "second edit"
    assert path.read_text(encoding="utf-8") == "first edit"


def test_editor_save_after_publication_is_not_owned_by_torque(firm, monkeypatch):
    _, client = firm
    path = client / "handoff.md"
    publish = ws.atomic_write_new

    def edit(target, *args, **kwargs):
        publish(target, *args, **kwargs)
        if target == path:
            target.write_text("my notes", encoding="utf-8")

    monkeypatch.setattr(ws, "atomic_write_new", edit)
    ws.replace_output(path, "original", client)
    ws.replace_output(path, "changed", client)
    assert path.read_text(encoding="utf-8") == "my notes"


def test_two_org_changes_record_both_transitions(firm, monkeypatch):
    root, client = firm
    publish = ws._atomic_replace_text
    started, finished = Event(), Event()

    def pause_first(path, *args, **kwargs):
        if path == client / "client.json" and not started.is_set():
            started.set()
            finished.wait(1)
        return publish(path, *args, **kwargs)

    monkeypatch.setattr(ws, "_atomic_replace_text", pause_first)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(ws.set_client_org, root, "beta", "uat")
        assert started.wait(5)
        second = pool.submit(ws.set_client_org, root, "beta", "qa")
        second.add_done_callback(lambda _: finished.set())
        first.result()
        second.result()
    history = ws.load_client(root, "beta")[2]["org_history"]
    assert [(r["from"], r["to"]) for r in history] == [("dev", "uat"), ("uat", "qa")]
    assert len(ws.list_sessions(root, "beta")) == 2


def test_set_org_names_a_saved_change_if_its_session_fails(firm, monkeypatch):
    root, _ = firm

    def disk_full(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(ws, "add_session", disk_full)
    with pytest.raises(ws.WorkspaceError, match=r"uat.*session"):
        ws.set_client_org(root, "beta", "uat")
    assert ws.load_client(root, "beta")[2]["org"] == "uat"


def test_no_handoff_can_be_its_own_tracking_file(firm):
    _, client = firm
    target = client / ws.EXPORTS
    target.parent.mkdir(exist_ok=True)
    with pytest.raises(ws.WorkspaceError):
        ws.replace_output(target, "report", client)
    assert not target.exists()


@pytest.mark.skipif(os.name == "nt", reason="backslash is a separator")
def test_reject_an_unreadable_evidence_reference_before_saving(firm):
    root, client = firm
    path = client / "artifacts" / "run\\one.txt"
    path.write_text("test", encoding="utf-8")
    with pytest.raises(ws.WorkspaceError, match="evidence"):
        ws.add_session(root, "beta", "checked", evidence=path)
    assert ws.list_sessions(root, "beta") == []


def test_large_latest_record_respects_the_complete_text_budget(firm):
    root, _ = firm
    ws.add_session(root, "beta", "ä" * 5000)
    text = ws.context_text(ws.get_context(root, "beta"), "client", 2000)
    assert len(text) <= 2000
    assert "Cut to fit" in text and "Where things stand" in text
    assert "Lessons" in text and "--json" in text


def test_empty_date_range_is_distinct_from_an_empty_journal(firm):
    root, _ = firm
    ws.add_session(root, "beta", "done")
    since = datetime(2099, 1, 1, tzinfo=timezone.utc)
    for body in (ws.context_text(ws.get_context(root, "beta", since=since), "client"),
                 ws.render_handoff(root, "beta", since=since)):
        assert "No session records yet" not in body
        assert "0 of 1" in body


def test_unreadable_agent_instructions_are_not_reported_as_loaded(firm, monkeypatch):
    root, _ = firm
    path = root / "AGENTS.md"
    path.write_bytes(b"a" * 49999 + b"\xe9")
    report = ws.floor_report(root)
    assert "50000" in report["hosts"]["codex"]["how"]
    assert not any(item["loads"] for item in report["hosts"].values())
    read = type(path).read_bytes

    def fail(target):
        if target == path:
            raise PermissionError()
        return read(target)

    monkeypatch.setattr(type(path), "read_bytes", fail)
    assert not any(item["loads"] for item in ws.floor_report(root)["hosts"].values())


def test_cut_history_command_handles_spaces_and_shows_every_record(firm):
    root, _ = firm
    for i in range(22):
        ws.add_session(root, "beta", str(i) * 800)
    text = ws.context_text(ws.get_context(root, "beta", limit=None), "client", 4000, workspace=root)
    command = ws.command_text(["torque", "context", "--workspace", str(root), "--client", "beta", "--all", "--json"])
    assert command in text


@pytest.mark.skipif(os.name == "nt", reason="POSIX modes")
def test_initialization_keeps_the_existing_ignore_file_mode(tmp_path):
    ignore = tmp_path / ".gitignore"
    ignore.write_text("acme\n", encoding="utf-8")
    ignore.chmod(0o644)
    ws.init_workspace(tmp_path, "Acme")
    assert ignore.stat().st_mode & 0o777 == 0o644


def test_long_note_inventory_and_lessons_leave_room_for_the_full_history_command(firm):
    root, client = firm
    notes = client / "context"
    notes.mkdir(exist_ok=True)
    for i in range(45):
        (notes / f"Project note {i}.md").write_text("Details", encoding="utf-8")
    context = ws.get_context(root, "beta")
    context["lessons"]["lines"] = ["Example " * 900]
    context["lessons"]["note"] = "Review"
    for limit in (2000, 4000, 8500):
        text = ws.context_text(context, "client", limit, workspace=root)
        assert len(text) <= limit
        assert "Where things stand" in text and "Lessons" in text
        assert "Cut to fit" in text and "notes" in text.splitlines()[-1]
        assert "--all --json" in text.splitlines()[-1]
