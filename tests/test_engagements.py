"""Initiatives: the same tracking as clients, never the client-only powers."""
import json
import os
import stat

import pytest

from torque import engagements as eng
from torque import workspace as ws


@pytest.fixture
def root(tmp_path):
    root = ws.init_workspace(tmp_path / "firm", "Synthetic firm")
    ws.add_client(root, "Alpha")
    return root


def test_add_initiative_creates_binding_state_and_folders(root):
    folder = eng.add_initiative(root, "Secure Workspace", owner="lead")
    assert folder == root / "initiatives" / "secure-workspace"
    binding = json.loads((folder / "binding.json").read_text())
    assert binding["schema"] == "torque.binding/1" and binding["kind"] == "initiative"
    assert binding["slug"] == "secure-workspace" and binding["repositories"] == []
    state = json.loads((folder / "state" / "engagement.json").read_text())
    assert state["schema"] == "torque.engagement/1" and state["state"] == "active"
    assert state["name"] == "Secure Workspace" and state["owner"] == "lead"
    for name in ("sessions", "changes", "artifacts", "context", "config"):
        assert (folder / name).is_dir()
    assert (folder / "context.md").is_file()


@pytest.mark.skipif(os.name == "nt", reason="Windows has no mode bits")
@pytest.mark.parametrize("add", [ws.add_client, eng.add_initiative])
def test_only_the_owner_can_open_what_a_new_engagement_creates(tmp_path, add):
    root = ws.init_workspace(tmp_path / "firm", "Synthetic firm")
    staging = root / ".torque" / "client-staging"
    assert not staging.exists()
    (root / "clients").rmdir()                            # git-ignored, so a fresh clone has none: add_client makes it
    before = os.umask(0)                                  # so the rights seen are the ones Torque asks for
    try:
        folder = add(root, "Plan")
    finally:
        os.umask(before)
    rights = {p.relative_to(root).as_posix(): oct(stat.S_IMODE(p.stat().st_mode))
              for p in (staging, folder.parent, folder, *folder.rglob("*"))}
    files = {name for name in rights if (root / name).is_file()}
    assert files and rights == {name: "0o600" if name in files else "0o700" for name in rights}


@pytest.mark.parametrize("owner", ["", "   ", "lead\nextra", "lead\rextra", "lead\0"])
def test_an_owner_that_is_blank_or_not_one_line_is_refused(root, owner):
    with pytest.raises(ws.WorkspaceError, match="owner"):
        eng.add_initiative(root, "Plan", owner=owner)
    assert eng.list_engagements(root, "initiative") == []


@pytest.mark.parametrize("name, damage", [
    ("state/engagement.json", {"schema": "torque.engagement/2"}), ("state/engagement.json", {"state": "shipped"}),
    ("state/engagement.json", {"name": " "}), ("state/engagement.json", {"name": 7}),
    ("state/engagement.json", {"history": {}}),
    ("binding.json", {"schema": "torque.binding/2"}), ("binding.json", {"kind": "client"}),
    ("binding.json", {"slug": "other"}), ("binding.json", {"repositories": None})])
def test_one_wrong_value_in_a_record_is_enough_to_refuse_it(root, name, damage):
    path = eng.add_initiative(root, "Plan") / name
    path.write_text(json.dumps({**json.loads(path.read_text(encoding="utf-8")), **damage}), encoding="utf-8")
    with pytest.raises(ws.WorkspaceError, match="invalid initiative"):
        eng.load_initiative(root, "Plan")


def test_duplicate_initiative_is_refused(root):
    eng.add_initiative(root, "Plan")
    with pytest.raises(ws.WorkspaceError, match="already exists"):
        eng.add_initiative(root, "Plan")


def test_list_engagements_covers_both_kinds(root):
    eng.add_initiative(root, "Plan")
    rows = eng.list_engagements(root)
    assert {(r["kind"], r["slug"]) for r in rows} == {("client", "alpha"), ("initiative", "plan")}
    assert [r["slug"] for r in eng.list_engagements(root, "initiative")] == ["plan"]


def test_a_folder_or_file_without_a_binding_is_not_listed(root):
    eng.add_initiative(root, "Plan")
    (root / "initiatives" / "draft-notes").mkdir()
    (root / "initiatives" / ".DS_Store").write_bytes(b"")
    assert [r["slug"] for r in eng.list_engagements(root, "initiative")] == ["plan"]


def test_set_state_records_history_and_rules(root):
    eng.add_initiative(root, "Plan")
    with pytest.raises(ws.WorkspaceError, match="reason"):
        eng.set_state(root, "Plan", "paused")
    config = eng.set_state(root, "Plan", "paused", reason="waiting", review_date="2026-11-01")
    assert config["state"] == "paused" and config["history"][-1]["reason"] == "waiting"
    with pytest.raises(ws.WorkspaceError, match="outcome"):
        eng.set_state(root, "Plan", "closed")
    assert eng.set_state(root, "Plan", "closed", outcome="done")["state"] == "closed"
    history = eng.load_initiative(root, "Plan")[2]["history"]
    assert history[-2].get("review_date") == "2026-11-01" and history[-1].get("outcome") == "done"


def test_capabilities(root):
    eng.require("client", "consent")
    eng.require("initiative", "sessions")
    for capability in ("org", "consent", "approvals", "connected", "verify_deploy"):
        with pytest.raises(ws.WorkspaceError, match="clients only"):
            eng.require("initiative", capability)


def test_private_rule_and_workspace_notes(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / ".gitignore").write_text("node_modules/\n")
    root = ws.init_workspace(repo, "Synthetic firm")
    assert "/initiatives/" in (root / ".gitignore").read_text().splitlines()
    assert "initiatives/SLUG" in (root / "AGENTS.md").read_text()


def test_existing_workspace_gains_the_private_rule_on_first_initiative(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / ".gitignore").write_text("/clients/\n/workspace.json\n/profile.md\n/.torque/\n")
    root = ws.init_workspace(repo, "Synthetic firm")
    eng.add_initiative(root, "Plan")
    assert "/initiatives/" in (root / ".gitignore").read_text().splitlines()


def test_a_gitignore_that_ignores_everything_is_left_as_it_is(root):
    ignore = root / ".gitignore"
    ignore.write_text("# all of it is private\n*\n", encoding="utf-8")
    eng.add_initiative(root, "Plan")
    assert ignore.read_text(encoding="utf-8") == "# all of it is private\n*\n"


def test_initiative_add_respects_maintenance(root):
    (root / ws.MAINTENANCE_FLAG).write_text("x\n")
    with pytest.raises(ws.WorkspaceError, match="maintenance"):
        eng.add_initiative(root, "Plan")


def test_concurrent_lifecycle_updates_keep_both_history_entries(root, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor, TimeoutError
    from threading import Event

    folder = eng.add_initiative(root, "Plan")
    path = folder / "state" / "engagement.json"
    writing, release, second_started = Event(), Event(), Event()
    replace = ws._atomic_replace_text

    def hold_first_write(target, text, **kwargs):
        if target == path and json.loads(text)["state"] == "paused":
            writing.set()
            assert release.wait(10), "first writer was not released"
        return replace(target, text, **kwargs)

    def close():
        second_started.set()
        return eng.set_state(root, "Plan", "closed", outcome="complete")

    monkeypatch.setattr(ws, "_atomic_replace_text", hold_first_write)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(eng.set_state, root, "Plan", "paused", reason="waiting")
        try:
            assert writing.wait(10)
            second = pool.submit(close)
            assert second_started.wait(10)
            with pytest.raises(TimeoutError):
                second.result(timeout=0.2)
        finally:
            release.set()
        assert first.result(timeout=10)["state"] == "paused"
        assert second.result(timeout=10)["state"] == "closed"
    state = eng.load_initiative(root, "Plan")[2]
    assert [entry["state"] for entry in state["history"]] == ["active", "paused", "closed"]


def test_lifecycle_rechecks_maintenance_after_waiting_for_lock(root, monkeypatch):
    from contextlib import contextmanager

    folder = eng.add_initiative(root, "Plan")
    path = folder / "state" / "engagement.json"
    original = path.read_bytes()
    lock = ws._client_creation_lock

    @contextmanager
    def maintenance_while_waiting(workspace):
        (workspace / ws.MAINTENANCE_FLAG).write_text("migration", encoding="utf-8")
        with lock(workspace):
            yield

    monkeypatch.setattr(ws, "_client_creation_lock", maintenance_while_waiting)
    with pytest.raises(ws.WorkspaceError, match="maintenance"):
        eng.set_state(root, "Plan", "closed", outcome="complete")
    assert path.read_bytes() == original


@pytest.mark.parametrize("damage", [
    {"name": "Beta"}, {"owner": ["Beta"]}, {"created_at": "late"}, {"history": []}, {"history": [None]},
    {"state": "active"}, {"history": [{"state": "archived", "by": "Acme", "at": "late"}]},
])
def test_a_misplaced_or_inconsistent_initiative_record_cannot_be_updated(root, damage):
    folder = eng.add_initiative(root, "Acme")
    eng.set_state(root, "Acme", "archived")
    path = folder / "state" / "engagement.json"
    path.write_text(json.dumps({**json.loads(path.read_text(encoding="utf-8")), **damage}), encoding="utf-8")
    original = path.read_bytes()
    with pytest.raises(ws.WorkspaceError, match="invalid initiative"):
        eng.set_state(root, "Acme", "active")
    assert path.read_bytes() == original


def test_a_lifecycle_change_validates_the_record_it_is_about_to_replace(root, monkeypatch):
    from contextlib import contextmanager

    folder = eng.add_initiative(root, "Acme")
    path = folder / "state" / "engagement.json"
    lock = ws._client_creation_lock

    @contextmanager
    def changed_before_lock(workspace):
        path.write_text("{}", encoding="utf-8")
        with lock(workspace):
            yield

    monkeypatch.setattr(ws, "_client_creation_lock", changed_before_lock)
    with pytest.raises(ws.WorkspaceError, match="invalid initiative"):
        eng.set_state(root, "Acme", "closed", outcome="done")
    assert path.read_text(encoding="utf-8") == "{}"


@pytest.mark.parametrize("kind,add", [("clients", ws.add_client), ("initiatives", eng.add_initiative)])
def test_a_waiting_registration_rechecks_maintenance_before_publication(root, monkeypatch, kind, add):
    from contextlib import contextmanager

    lock = ws._client_creation_lock

    @contextmanager
    def paused(workspace):
        (root / ws.MAINTENANCE_FLAG).write_text("upgrading", encoding="utf-8")
        with lock(workspace):
            yield

    monkeypatch.setattr(ws, "_client_creation_lock", paused)
    with pytest.raises(ws.WorkspaceError, match="maintenance"):
        add(root, "Acme")
    assert not (root / kind / "acme").exists()


@pytest.mark.parametrize("add,config", [(ws.add_client, "client.json"), (eng.add_initiative, "binding.json")])
def test_listing_a_renamed_folder_does_not_repeat_another_engagement(root, add, config):
    folder = add(root, "Acme")
    other = folder.with_name("Acme!")
    other.mkdir()
    (other / config).write_text("{}", encoding="utf-8")
    with pytest.raises(ws.WorkspaceError, match="Acme!"):
        eng.list_engagements(root)


@pytest.mark.parametrize("identifier", [None, "", ["Acme"]])
def test_an_initiative_needs_a_saved_identity(root, identifier):
    path = eng.add_initiative(root, "Acme") / "binding.json"
    binding = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps({**binding, "id": identifier}), encoding="utf-8")
    with pytest.raises(ws.WorkspaceError, match="invalid initiative binding"):
        eng.load_initiative(root, "Acme")


@pytest.mark.parametrize("kind,add", [("client", ws.add_client), ("initiative", eng.add_initiative)])
def test_a_combining_accent_does_not_select_a_different_engagement(root, kind, add):
    plain = add(root, "Acme")
    accented = add(root, "Acmé")
    with pytest.raises(ws.WorkspaceError, match="slug"):
        ws.add_session(root, "Acme\u0301", "Beta", kind=kind)
    assert not list((plain / "sessions").iterdir())
    assert ws.load_engagement(root, "ACMÉ", kind)[0] == accented
    assert ws.load_engagement(root, accented.name, kind)[0] == accented
    assert ws.load_engagement(root, plain.name, kind)[0] == plain


@pytest.mark.parametrize("kind,add,filename", [
    ("client", ws.add_client, "client.json"), ("initiative", eng.add_initiative, "binding.json"),
])
def test_a_broken_registration_link_is_not_an_empty_folder(root, kind, add, filename):
    path = add(root, "Acme") / filename
    path.rename(path.with_suffix(".saved"))
    try:
        path.symlink_to("beta.json")
    except (OSError, NotImplementedError):
        pytest.skip("symlink unavailable")
    with pytest.raises(ws.WorkspaceError):
        eng.list_engagements(root, kind)


def test_a_file_in_place_of_the_initiatives_folder_is_not_an_empty_list(root):
    (root / "initiatives").write_text("Beta", encoding="utf-8")
    with pytest.raises(ws.WorkspaceError, match="initiatives"):
        eng.list_engagements(root, "initiative")


@pytest.mark.parametrize("earlier", ["/initiatives/", "*"])
def test_an_earlier_ignore_rule_can_be_cancelled_in_an_old_workspace(root, earlier):
    path = root / ".gitignore"
    original = earlier + "\n!/initiatives/\n!/initiatives/**\n"
    path.write_text(original, encoding="utf-8")
    eng.add_initiative(root, "Acme")
    saved = path.read_text(encoding="utf-8")
    assert saved.startswith(original) and saved.splitlines()[-1] == "/initiatives/"


def test_an_editor_signature_does_not_make_an_existing_ignore_rule_disappear(root):
    path = root / ".gitignore"
    original = "*\r\n".encode("utf-8-sig")
    path.write_bytes(original)
    eng.add_initiative(root, "Acme")
    assert path.read_bytes() == original


def test_adding_an_initiative_never_opens_a_pipe_as_the_ignore_file(root, monkeypatch):
    if not hasattr(os, "mkfifo"):
        pytest.skip("POSIX named pipe")
    from pathlib import Path
    path = root / ".gitignore"
    path.rename(root / "acme.saved")
    os.mkfifo(path)
    read = Path.read_text

    def no_pipe(file, *args, **kwargs):
        if file == path:
            pytest.fail("tried to read from a pipe")
        return read(file, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", no_pipe)
    with pytest.raises(ws.WorkspaceError, match="regular file"):
        eng.add_initiative(root, "Acme")
