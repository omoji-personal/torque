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


def test_workspace_init_can_resume_after_template_tracking_failure(tmp_path, monkeypatch):
    from torque import template_updates as updates

    root = tmp_path / "acme"
    publish = updates._publish

    def fail_manifest(fd, path, *args):
        if path == updates.MANIFEST:
            raise OSError("disk full")
        return publish(fd, path, *args)

    with monkeypatch.context() as patch:
        patch.setattr(updates, "_publish", fail_manifest)
        with pytest.raises(OSError, match="disk full"):
            ws.init_workspace(root, "Acme")
    assert not (root / ws.CONFIG).exists()
    (root / "profile.md").write_text("acme note", encoding="utf-8")
    created = ws.init_workspace(root, "Acme")
    assert (created / updates.MANIFEST).is_file()
    assert (created / "profile.md").read_text(encoding="utf-8") == "acme note"


@pytest.mark.parametrize("filename", ["AGENTS.md", "profile.md", "CLAUDE.md"])
def test_workspace_init_requires_real_files_for_existing_notes(tmp_path, filename):
    root = tmp_path / "acme"
    (root / filename).mkdir(parents=True)
    with pytest.raises(ws.WorkspaceError, match=filename):
        ws.init_workspace(root, "Acme")
    assert not (root / ws.CONFIG).exists()


@pytest.mark.parametrize("path", ["workspace.json", ".gitignore"])
def test_workspace_local_files_do_not_open_pipes(tmp_path, path, monkeypatch):
    from pathlib import Path
    import stat

    folder = tmp_path.resolve()
    target = folder / path
    target.write_text("{}", encoding="utf-8")
    original = Path.stat

    def special(file, *args, **kwargs):
        result = original(file, *args, **kwargs)
        return os.stat_result((stat.S_IFIFO, *result[1:])) if file == target else result

    monkeypatch.setattr(Path, "stat", special)
    # From Python 3.14, Path.is_file no longer asks Path.stat.
    monkeypatch.setattr(Path, "is_file", lambda file: os.path.lexists(file) and stat.S_ISREG(file.stat().st_mode))
    with pytest.raises(ws.WorkspaceError, match="regular file"):
        if path == "workspace.json":
            ws._read_json(target)
        else:
            ws.init_workspace(folder, "Acme")


@pytest.mark.parametrize("damage", ["duplicate", "depth"])
def test_json_record_damage_is_a_local_configuration_error(tmp_path, monkeypatch, damage):
    path = tmp_path / "acme.json"
    path.write_text('{"name": "beta", "name": "acme"}', encoding="utf-8")
    if damage == "depth":
        def too_deep(*args, **kwargs):
            raise RecursionError
        monkeypatch.setattr(json, "loads", too_deep)
    with pytest.raises(ws.WorkspaceError, match="valid local configuration"):
        ws._read_json(path)


def test_doctor_does_not_assume_an_unreadable_import_works(firm):
    root, _ = firm
    (root / "CLAUDE.md").write_bytes(b"@AGENTS.md\n\xff")
    assert not ws.floor_report(root)["hosts"]["claude-code"]["loads"]


def test_invalid_floor_markers_do_not_cause_a_second_block():
    text = "<!-- torque:floor:begin unknown -->\nAcme\n<!-- torque:floor:end -- >\n"
    report = ws.floor_splice(text)
    assert report["status"] == "damaged" and report["text"] is None


@pytest.mark.parametrize("damage", [
    {"name": "Acme"}, {"org": []}, {"org_history": 3}, {"org_history": "old"},
    {"org_history": [None]}, {"org_history": [{"from": "dev", "to": "uat", "at": "2026-01-01T11:00:00+00:00"}]},
])
def test_set_org_keeps_a_mismatched_or_broken_registration(firm, damage):
    root, folder = firm
    path = folder / "client.json"
    bad = {**json.loads(path.read_text(encoding="utf-8")), **damage}
    path.write_text(json.dumps(bad), encoding="utf-8")
    with pytest.raises(ws.WorkspaceError, match="client configuration"):
        ws.set_client_org(root, "beta", "qa")
    assert json.loads(path.read_text(encoding="utf-8")) == bad


@pytest.mark.parametrize("rows", [1, [{"alias": []}], [{"alias": None}]])
def test_change_of_alias_can_report_unreadable_consent(firm, rows):
    root, folder = firm
    record = {"schema": "torque.consent/1", "client": "beta", "approved_orgs": rows}
    (folder / "consent.json").write_text(json.dumps(record), encoding="utf-8")
    result = ws.set_client_org(root, "beta", "qa")
    assert any("could not be read" in note for note in result["notes"])


def test_set_org_does_not_show_a_foreign_consent_alias(firm):
    root, folder = firm
    record = {"schema": "torque.consent/1", "client": "acme", "approved_orgs": [{"alias": "acme-org"}]}
    (folder / "consent.json").write_text(json.dumps(record), encoding="utf-8")
    result = ws.set_client_org(root, "beta", "qa")
    assert "acme-org" not in str(result["notes"])
    assert any("could not be read" in note for note in result["notes"])


def test_a_damaged_clients_folder_is_not_a_new_workspace(tmp_path):
    folder = ws.init_workspace(tmp_path / "acme", "Acme")
    (folder / "clients").rename(folder / "saved")
    (folder / "clients").write_bytes(b"bad")
    with pytest.raises(ws.WorkspaceError, match="clients"):
        ws.list_clients(folder)


@pytest.mark.parametrize("status", ["pending", "suspended"])
def test_setting_a_client_alias_does_not_call_pending_or_suspended_consent_approval(firm, status):
    root, folder = firm
    record = {"schema": "torque.consent/1", "client": "beta", "status": status, "approved_orgs": [
        {"alias": "qa", "org_id_18": "00D000000000001AAA", "kind": "sandbox"}]}
    (folder / "consent.json").write_text(json.dumps(record), encoding="utf-8")
    result = ws.set_client_org(root, "beta", "qa")
    assert "Consent approves" not in str(result["notes"])
    assert status in str(result["notes"])


def test_set_org_change_note_command_gives_the_workspace_and_client(firm):
    from torque import changes

    root, _ = firm
    change = changes.create_change(root, "beta", "Acme", "Beta", [], "dev")
    notes = ws.set_client_org(root, "beta", "qa")["notes"]
    expected = ws.command_text(["torque", "change", "note", change["id"], "--workspace", str(root),
                                "--client", "beta", "--kind", "decision", "--text", "Target org is now qa"])
    assert any(expected in item for item in notes)


def test_two_exports_keep_both_tracking_entries(firm, monkeypatch):
    _, client = firm
    one, two = client / "a.md", client / "b.md"
    store = client / ws.EXPORTS
    publishing, finished = Event(), Event()
    publish = ws._atomic_replace_text

    def pause_first(path, *args, **kwargs):
        if path == store and not publishing.is_set():
            publishing.set()
            finished.wait(1)
        return publish(path, *args, **kwargs)

    monkeypatch.setattr(ws, "_atomic_replace_text", pause_first)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(ws.replace_output, one, "Acme", client)
        assert publishing.wait(5)
        second = pool.submit(ws.replace_output, two, "Beta", client)
        second.add_done_callback(lambda _: finished.set())
        first.result(timeout=10)
        second.result(timeout=10)
    tracking = json.loads(store.read_text(encoding="utf-8"))
    assert set(tracking) == {ws._export_key(one), ws._export_key(two)}
    for path in (one, two):
        assert not ws.replace_output(path, "new draft", client)["kept"]


@pytest.mark.parametrize("data", ["{", "null", '{"draft":"other text"}'])
def test_damaged_export_tracking_is_preserved(firm, data):
    _, client = firm
    destination = client / "report.md"
    store = client / ws.EXPORTS
    store.parent.mkdir(exist_ok=True)
    store.write_text(data, encoding="utf-8")
    with pytest.raises(ws.WorkspaceError, match="exports.json"):
        ws.replace_output(destination, "Acme", client)
    assert store.read_text(encoding="utf-8") == data
    assert not destination.exists()


def test_handoff_names_the_written_file_if_tracking_fails(firm, monkeypatch):
    _, client = firm
    target = client / "handoff.md"
    replace = ws._atomic_replace_text

    def fail(path, *args, **kwargs):
        if path == client / ws.EXPORTS:
            raise PermissionError("offline")
        return replace(path, *args, **kwargs)

    monkeypatch.setattr(ws, "_atomic_replace_text", fail)
    with pytest.raises(ws.WorkspaceError, match=r"handoff\.md.*exports\.json"):
        ws.replace_output(target, "Acme", client)
    assert target.read_text(encoding="utf-8") == "Acme"


@pytest.mark.parametrize("origin", ["edit", "other export", "untracked"])
def test_handoff_preserves_an_existing_backup_under_the_next_free_name(firm, origin):
    _, client = firm
    path = client / "acme.md"
    backup = client / "acme.md.bak"
    ws.replace_output(path, "first", client)
    if origin == "other export":
        ws.replace_output(backup, "separate", client)
    else:
        if origin == "edit":
            ws.replace_output(path, "second", client)
        backup.write_text("separate", encoding="utf-8")
    occupied = client / "acme.md.bak.1"
    occupied.write_text("notes", encoding="utf-8")
    previous = path.read_bytes()
    result = ws.replace_output(path, "third", client)
    kept = client / "acme.md.bak.2"
    assert kept.read_text(encoding="utf-8") == "separate"
    assert occupied.read_text(encoding="utf-8") == "notes"
    assert backup.read_bytes() == previous and path.read_bytes() == b"third"
    assert str(kept) in " ".join(ws.output_lines(result))
    assert ws.output_report(result)["previous_backup"] == str(kept)


def test_repeated_exports_keep_one_backup_of_their_own(firm):
    _, client = firm
    path, backup = client / "acme.md", client / "acme.md.bak"
    for text in ("one", "two", "three", "four"):
        result = ws.replace_output(path, text, client)
    assert path.read_bytes() == b"four" and backup.read_bytes() == b"three"
    assert "previous_backup" not in result and [p.name for p in client.glob("acme.md.bak*")] == ["acme.md.bak"]
    backup.write_bytes(b"my notes")                         # no longer the backup Torque wrote
    assert ws.replace_output(path, "five", client)["previous_backup"].read_bytes() == b"my notes"
    assert backup.read_bytes() == b"four"


@pytest.mark.parametrize("force", [False, True])
def test_an_edit_while_preparing_the_replacement_keeps_both_versions(firm, monkeypatch, force):
    _, client = firm
    path = client / "acme.md"
    ws.replace_output(path, "original", client)
    alternate = client / "acme.md.new"
    if force:
        alternate.write_text("prior draft", encoding="utf-8")
    replace = ws._atomic_replace_text

    def edit(target, *args, **kwargs):
        if target == path:
            assert (client / "acme.md.bak").read_bytes() == b"original"
            path.write_bytes(b"latest edit")
        return replace(target, *args, **kwargs)

    monkeypatch.setattr(ws, "_atomic_replace_text", edit)
    result = ws.replace_output(path, "next", client, force=force)
    assert path.read_bytes() == b"latest edit" and result["kept"]
    assert result["written"].read_bytes() == b"next"
    if force:
        assert alternate.read_bytes() == b"prior draft"
    assert "changed" in " ".join(ws.output_lines(result)).lower()
    report = ws.output_report(result)
    assert not report["replaced"] and report["kept_edited_file"]
    assert json.loads((client / ws.EXPORTS).read_bytes())[ws._export_key(path)] != ws._file_hash(path)


def test_edit_to_the_previous_backup_during_export_is_also_kept(firm, monkeypatch):
    _, client = firm
    path, backup = client / "acme.md", client / "acme.md.bak"
    ws.replace_output(path, "original", client)
    backup.write_bytes(b"first edit")
    publish = ws.publish_new

    def concurrent_edit(temporary, target, **kwargs):
        publish(temporary, target, **kwargs)
        if target == client / "acme.md.bak.1":
            backup.write_bytes(b"later edit")

    monkeypatch.setattr(ws, "publish_new", concurrent_edit)
    result = ws.replace_output(path, "next", client)
    assert backup.read_bytes() == b"later edit" and path.read_bytes() == b"original"
    assert (client / "acme.md.bak.1").read_bytes() == b"first edit"
    assert result["kept"] and result["written"].read_bytes() == b"next"
