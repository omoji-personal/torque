"""The overlay upgrade: shipped files are build output, local edits live in overlay/ and stay in force at
their host paths, and a rollback puts the tree back byte for byte. Synthetic package and workspace; no processes,
no network."""
import hashlib
import json
import os
from pathlib import Path
import shutil

import pytest
from torque import cli, overlay
from torque import template_updates as updates
from torque import workspace as ws

RULE = ".claude/rules/standing.md"
AGY_RULE = ".agents/rules/standing.md"
RECIPE = ".claude/commands/alpha.md"
OVERLAY_RULE = "overlay/claude/rules/standing.md"
BUILD_RULE = ".torque/build/claude/rules/standing.md"


def put(root, relative, text):
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    return path


def read(root, relative):
    return (root / relative).read_text(encoding="utf-8")


def tree(root):
    """{path: SHA-256} of every file under root: the view a rollback must restore exactly."""
    return {item.relative_to(root).as_posix(): hashlib.sha256(item.read_bytes()).hexdigest()
            for item in sorted(root.rglob("*")) if item.is_file()}


def rows(report, action):
    return [row["path"] for row in report["rows"] if row["action"] == action]


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    package = tmp_path / "package"
    put(package, "data/commands/alpha.md", "---\ndescription: Alpha recipe\n---\n\nalpha v1\n")
    put(package, "data/rules/standing.md", "# Standing rule\n\nrule v1\n")
    put(package, "data/skills/review/SKILL.md", "review v1\n")
    root = tmp_path / "private"
    root.mkdir(mode=0o700)
    (root / "clients").mkdir()
    put(root, "workspace.json", json.dumps({"schema": "torque.workspace/1", "name": "Synthetic", "profile": "generic"}))
    put(root, "AGENTS.md", ws.agent_notes())
    put(root, "CLAUDE.md", ws.CLAUDE_NOTES)
    monkeypatch.setattr(updates.resources, "files", lambda _: package)
    monkeypatch.setattr(updates, "__version__", "test-v1")
    monkeypatch.setattr(overlay, "__version__", "test-v1")
    ws._materialize_workflows(root)
    updates.record_initial_templates(root)
    return root, package


def test_runs_the_checkout_under_test():
    assert Path(overlay.__file__).resolve().parents[2] == Path(__file__).resolve().parents[1]


def test_dry_run_writes_nothing(workspace):
    root, package = workspace
    put(package, "data/rules/standing.md", "# Standing rule\n\nrule v2\n")
    put(root, RECIPE, read(root, RECIPE) + "local line\n")
    before = tree(root)
    report = overlay.upgrade(root, dry_run=True)
    assert tree(root) == before
    assert not (root / "overlay").exists() and not (root / ".torque" / "build").exists()
    assert set(rows(report, "replaced")) == {RULE, AGY_RULE}
    assert rows(report, "moved") == [RECIPE]
    assert report["run"] is None and report["writes"] > 0


def test_unmodified_default_is_replaced_and_the_build_copy_kept(workspace):
    root, package = workspace
    put(package, "data/rules/standing.md", "# Standing rule\n\nrule v2\n")
    report = overlay.upgrade(root)
    assert read(root, RULE) == "# Standing rule\n\nrule v2\n"
    assert read(root, BUILD_RULE) == "# Standing rule\n\nrule v2\n"
    assert "rule v2" in read(root, AGY_RULE) and read(root, AGY_RULE).startswith("---\ntrigger: always_on\n")
    assert set(rows(report, "replaced")) == {RULE, AGY_RULE}
    assert not (root / "overlay").exists()


def test_an_editor_signature_does_not_turn_a_rule_into_an_override(workspace):
    root, package = workspace
    (root / RULE).write_bytes(read(root, RULE).replace("\n", "\r\n").encode("utf-8-sig"))
    put(package, "data/rules/standing.md", "# Standing rule\n\nrule v2\n")
    local = ws.floor_block()[0].replace("<!-- torque:floor:end -->", "Acme override\n<!-- torque:floor:end -->")
    path = put(root, "overlay/floor/AGENTS-floor.md", "")
    path.write_bytes(local.replace("\n", "\r\n").encode("utf-8-sig"))
    before = tree(root)
    overlay.upgrade(root)
    assert "Acme override" in read(root, "AGENTS.md") and "\ufeff" not in read(root, "AGENTS.md")
    assert "rule v2" in read(root, RULE)
    assert not (root / OVERLAY_RULE).exists()
    overlay.rollback(root)
    assert tree(root) == before


def test_edited_rule_moves_to_the_overlay_and_stays_in_force_at_its_path(workspace):
    root, package = workspace
    edited = read(root, RULE) + "Firm line: never skip the check-only deploy.\n"
    put(root, RULE, edited)
    put(package, "data/rules/standing.md", "# Standing rule\n\nrule v2\n")
    report = overlay.upgrade(root)
    # The host path still holds the edit (the effect is unchanged); the overlay holds its source; the shipped text
    # is beside it for comparison.
    assert read(root, RULE) == edited
    assert read(root, OVERLAY_RULE) == edited
    assert read(root, BUILD_RULE) == "# Standing rule\n\nrule v2\n"
    moved = [row for row in report["rows"] if row["action"] == "moved"]
    assert [(row["path"], row["reason"], row["shipped_changed"]) for row in moved] == [(RULE, "edited", True)]
    lines = [line for line in overlay.summary(report, str(root)).splitlines() if line.startswith("Moved")]
    assert len(lines) == 1 and RULE in lines[0] and "shipped text changed" in lines[0]
    again = overlay.upgrade(root)
    assert rows(again, "applied") == [RULE] and again["writes"] == 0
    assert read(root, RULE) == edited


def test_today_merge_after_an_overlay_run_reports_no_conflict(workspace):
    root, package = workspace
    put(root, RULE, read(root, RULE) + "local\n")
    put(package, "data/rules/standing.md", "# Standing rule\n\nrule v2\n")
    assert updates.update_templates(root, check=True)["conflicts"]
    overlay.upgrade(root)
    report = updates.update_templates(root, check=True)
    assert report["conflicts"] == []
    assert RULE in [row["path"] for row in report["actions"] if row["action"] == "customized"]


def test_local_addition_is_left_in_place(workspace):
    root, _package = workspace
    put(root, ".claude/rules/firm.md", "# Firm rule\n")
    report = overlay.upgrade(root)
    assert read(root, ".claude/rules/firm.md") == "# Firm rule\n"
    assert rows(report, "local") == [".claude/rules/firm.md"]
    assert not (root / "overlay" / "claude" / "rules" / "firm.md").exists()


def test_overlay_addition_is_applied_at_its_host_path(workspace):
    root, _package = workspace
    put(root, "overlay/claude/rules/firm.md", "# Firm rule\n")
    report = overlay.upgrade(root)
    assert read(root, ".claude/rules/firm.md") == "# Firm rule\n"
    assert rows(report, "reapplied") == [".claude/rules/firm.md"]


def test_an_overlay_addition_whose_file_is_deleted_leaves_its_host_path(workspace):
    root, _package = workspace
    put(root, "overlay/claude/rules/firm.md", "# Firm rule\n")
    overlay.upgrade(root)
    (root / "overlay" / "claude" / "rules" / "firm.md").unlink()
    report = overlay.upgrade(root)
    assert rows(report, "removed") == [".claude/rules/firm.md"]
    assert not (root / ".claude" / "rules" / "firm.md").exists()


def test_old_claude_code_recipe_names_go_when_untouched_and_stay_when_edited(workspace):
    root, package = workspace
    put(package, "data/commands/help.md", "---\ndescription: Help recipe\n---\n\nhelp v1\n")
    put(package, "data/commands/status.md", "---\ndescription: Status recipe\n---\n\nstatus v1\n")
    put(root, ".claude/commands/help.md", "---\ndescription: Help recipe\n---\n\nhelp v1\n")  # as a21 installed it
    put(root, ".claude/commands/status.md", "---\ndescription: Status recipe\n---\n\nstatus v1, edited\n")
    report = overlay.upgrade(root)
    assert rows(report, "removed") == [".claude/commands/help.md"]
    assert set(rows(report, "added")) >= {".claude/commands/torque-help.md", ".claude/commands/torque-status.md"}
    assert "edited" in read(root, ".claude/commands/status.md")
    assert [row["reason"] for row in report["rows"] if row["path"] == ".claude/commands/status.md"] == [
        "no_longer_shipped"]


def test_a_file_no_longer_shipped_is_removed_when_unchanged_and_kept_when_edited(workspace):
    root, package = workspace
    edited = read(root, RULE) + "kept\n"
    put(root, RULE, edited)
    (package / "data" / "rules" / "standing.md").unlink()
    report = overlay.upgrade(root)
    assert not (root / AGY_RULE).exists()
    assert rows(report, "removed") == [AGY_RULE]
    assert read(root, RULE) == edited and read(root, OVERLAY_RULE) == edited
    assert [row["reason"] for row in report["rows"] if row["path"] == RULE] == ["no_longer_shipped"]
    manifest = json.loads(read(root, updates.MANIFEST))
    assert RULE not in manifest["files"] and AGY_RULE not in manifest.get("antigravity_files", {})


def test_deleting_the_overlay_file_takes_the_shipped_text(workspace):
    root, package = workspace
    put(root, RULE, read(root, RULE) + "local\n")
    put(package, "data/rules/standing.md", "# Standing rule\n\nrule v2\n")
    overlay.upgrade(root)
    (root / OVERLAY_RULE).unlink()
    report = overlay.upgrade(root)
    assert rows(report, "dropped") == [RULE]
    assert read(root, RULE) == "# Standing rule\n\nrule v2\n"


def test_an_edit_at_the_host_path_after_the_run_is_captured(workspace):
    root, _package = workspace
    put(root, RULE, read(root, RULE) + "first\n")
    overlay.upgrade(root)
    newer = read(root, RULE) + "second\n"
    put(root, RULE, newer)
    report = overlay.upgrade(root)
    assert rows(report, "captured") == [RULE]
    assert read(root, OVERLAY_RULE) == newer and read(root, RULE) == newer


def test_shipped_text_put_back_at_the_path_is_replaced_by_the_overlay(workspace):
    root, package = workspace
    edited = read(root, RULE) + "local\n"
    put(root, RULE, edited)
    overlay.upgrade(root)
    shutil.copyfile(root / BUILD_RULE, root / RULE)  # as a git checkout or today's merge could leave it
    report = overlay.upgrade(root)
    assert rows(report, "reapplied") == [RULE]
    assert read(root, RULE) == edited


def test_edited_torque_block_is_kept_and_copied_to_the_overlay(workspace):
    root, _package = workspace
    text = read(root, "AGENTS.md")
    end = text.index("<!-- torque:floor:end -->")
    edited = text[:end] + "- Firm: one more standing line.\n" + text[end:]
    put(root, "AGENTS.md", edited)
    assert ws.floor_splice(edited)["status"] == "edited"  # today's upgrade would replace it
    report = overlay.upgrade(root)
    assert report["floor"]["status"] == "moved"
    assert read(root, "AGENTS.md") == edited
    assert "one more standing line" in read(root, "overlay/floor/AGENTS-floor.md")
    (root / "overlay" / "floor" / "AGENTS-floor.md").unlink()
    report = overlay.upgrade(root)
    assert report["floor"]["status"] == "dropped"
    assert "one more standing line" not in read(root, "AGENTS.md")
    assert ws.floor_splice(read(root, "AGENTS.md"))["status"] == "current"


def test_mode_rules_are_left_to_ai_access(workspace):
    root, _package = workspace
    put(root, ".claude/rules/production-approval.md", "# Connected mode, local copy\n")
    put(root, "overlay/claude/rules/build-only.md", "# Build-only, local\n")
    report = overlay.upgrade(root)
    assert rows(report, "mode_rule") == [".claude/rules/production-approval.md"]
    assert not (root / "overlay" / "claude" / "rules" / "production-approval.md").exists()
    assert not (root / ".claude" / "rules" / "build-only.md").exists()
    assert any("build-only.md" in warning for warning in report["warnings"])


def test_antigravity_rule_without_a_trigger_is_reported(workspace):
    root, _package = workspace
    put(root, "overlay/agents/rules/firm.md", "# Firm rule, no header\n")
    report = overlay.upgrade(root)
    assert any("trigger" in warning and "firm.md" in warning for warning in report["warnings"])


def test_rollback_restores_the_tree_byte_for_byte(workspace):
    root, package = workspace
    put(root, RULE, read(root, RULE) + "local\n")
    put(root, ".claude/rules/firm.md", "# Firm rule\n")
    put(root, "overlay/agents/rules/firm.md", "---\ntrigger: always_on\n---\n\n# Firm\n")
    put(package, "data/rules/standing.md", "# Standing rule\n\nrule v2\n")
    put(package, "data/commands/alpha.md", "---\ndescription: Alpha recipe\n---\n\nalpha v2\n")
    before = tree(root)
    report = overlay.upgrade(root)
    assert report["run"] and tree(root) != before
    result = overlay.rollback(root)
    assert result["conflicts"] == [] and not result["snapshot_kept"]
    assert tree(root) == before
    assert not (root / ".torque" / "build").exists() and not (root / ".torque" / "overlay-runs").exists()
    assert not (root / "overlay" / "claude").exists()


def test_rollback_of_a_first_run_without_a_manifest_removes_what_it_created(workspace):
    root, package = workspace
    shutil.rmtree(root / ".torque")
    put(package, "data/rules/standing.md", "# Standing rule\n\nrule v2\n")
    before = tree(root)
    report = overlay.upgrade(root)
    # Without a record, a default that is not the shipped text cannot be told from an edit: it is kept.
    assert set(rows(report, "moved")) == {RULE, AGY_RULE}
    assert {row["reason"] for row in report["rows"] if row["action"] == "moved"} == {"no_record"}
    overlay.rollback(root)
    assert tree(root) == before
    assert not (root / ".torque").exists() and not (root / "overlay").exists()


def test_rollback_leaves_a_path_changed_since_and_keeps_the_snapshot(workspace):
    root, package = workspace
    put(package, "data/rules/standing.md", "# Standing rule\n\nrule v2\n")
    report = overlay.upgrade(root)
    put(root, RULE, "# Changed after the upgrade\n")
    result = overlay.rollback(root)
    assert result["conflicts"] == [RULE] and result["snapshot_kept"]
    assert read(root, RULE) == "# Changed after the upgrade\n"
    assert "rule v1" in read(root, AGY_RULE)
    assert (root / ".torque" / "overlay-runs" / report["run"] / "run.json").is_file()


def test_rollback_refuses_a_record_that_names_a_path_outside_the_workspace(workspace):
    root, package = workspace
    put(package, "data/rules/standing.md", "# Standing rule\n\nrule v2\n")
    run = overlay.upgrade(root)["run"]
    record_path = root / ".torque" / "overlay-runs" / run / "run.json"
    record = json.loads(record_path.read_text(encoding="utf-8"))
    record["entries"][0]["path"] = "../outside.md"
    record_path.write_text(json.dumps(record), encoding="utf-8")
    with pytest.raises(ws.WorkspaceError, match="not an overlay run record"):
        overlay.rollback(root)


@pytest.mark.parametrize("damage", ["missing", "blank", "null", "number", "omitted", "extra"])
def test_rollback_checks_the_whole_snapshot_before_restoring_any_path(workspace, damage):
    root, package = workspace
    put(package, "data/rules/standing.md", "rule v2\n")
    folder = root / overlay.RUNS / overlay.upgrade(root)["run"]
    record = json.loads(read(folder, "run.json"))
    problem = "run.json"
    if damage == "omitted":
        entry = next(e for e in record["entries"] if e["path"] == RULE)
        problem = entry["before"]
        record["entries"].remove(entry)
    elif damage == "extra":
        problem = "before/acme/draft.md"
        put(folder, problem, "local notes")
    elif damage == "missing":
        record.pop("id")
    else:
        record["id"] = {"blank": "  ", "null": None, "number": 1}[damage]
    put(folder, "run.json", json.dumps(record))
    before = tree(root)
    with pytest.raises(ws.WorkspaceError) as exc:
        overlay.rollback(root)
    assert problem in str(exc.value)
    assert tree(root) == before


def test_rollback_leaves_an_unlisted_backup_and_no_new_lock(tmp_path):
    put(tmp_path, "workspace.json", json.dumps({"schema": "torque.workspace/1", "name": "acme",
                                                 "profile": "generic"}))
    folder = tmp_path / overlay.RUNS / "acme"
    put(folder, "run.json", json.dumps({"schema": overlay._RUN_SCHEMA, "id": "acme", "entries": []}))
    put(folder, "before/00000", "only copy")
    before = tree(tmp_path)
    with pytest.raises(ws.WorkspaceError, match="before/00000"):
        overlay.rollback(tmp_path)
    assert tree(tmp_path) == before


def test_an_upgrade_that_stopped_while_saving_does_not_block_the_rollback(workspace, monkeypatch):
    root, package = workspace
    old = read(root, RULE)
    put(package, "data/rules/standing.md", "rule v2\n")
    overlay.upgrade(root)
    put(package, "data/rules/standing.md", "rule v3\n")
    with monkeypatch.context() as patch:
        patch.setattr(overlay.json, "dump", lambda *a, **k: (_ for _ in ()).throw(OSError("disk full")))
        with pytest.raises(OSError, match="disk full"):
            overlay.upgrade(root)
    assert read(root, RULE) == "rule v2\n"        # nothing changed before the copies were complete
    stopped = max((root / overlay.RUNS).iterdir(), key=lambda p: p.stat().st_mtime_ns)
    (stopped / "run.json").unlink()               # the process ended before this file existed
    put(stopped, "before/.DS_Store", "Finder")
    report = overlay.rollback(root)
    assert report["conflicts"] == [] and read(root, RULE) == old
    assert (stopped / "before/00000").is_file()


def test_cli_dry_run_then_run_then_rollback(workspace, capsys):
    root, package = workspace
    put(package, "data/rules/standing.md", "# Standing rule\n\nrule v2\n")
    before = tree(root)
    assert cli.main(["workspace", "upgrade", str(root), "--overlay", "--dry-run"]) == 0
    assert "dry run, nothing was written" in capsys.readouterr().out and tree(root) == before
    assert cli.main(["workspace", "upgrade", str(root), "--overlay"]) == 0
    assert "--overlay-rollback" in capsys.readouterr().out
    assert cli.main(["workspace", "upgrade", str(root), "--overlay-rollback"]) == 0
    assert "Rolled back" in capsys.readouterr().out and tree(root) == before
    assert cli.main(["workspace", "upgrade", str(root), "--dry-run"]) == 2
    assert "--dry-run goes with --overlay" in capsys.readouterr().err


@pytest.mark.parametrize("damage", ["client path", "bad hash", "duplicate", "floor"])
def test_damaged_overlay_state_never_removes_client_work(workspace, damage):
    root, _ = workspace
    note = "clients/acme/context.md"
    put(root, note, "Acme")
    before = tree(root)
    state = {"schema": overlay._STATE_SCHEMA, "applied": {}, "floor": None}
    if damage == "client path":
        state["applied"][note] = before[note]
    elif damage == "bad hash":
        state["applied"][RULE] = []
    elif damage == "floor":
        state["floor"] = 1
    raw = json.dumps(state)
    put(root, overlay.STATE, '{"applied": {},' + raw[1:] if damage == "duplicate" else raw)
    before = tree(root)
    with pytest.raises(ws.WorkspaceError, match="overlay.json"):
        overlay.upgrade(root)
    assert tree(root) == before


@pytest.mark.parametrize("damage", ["file", "unreadable", "disappeared"])
def test_an_unreadable_overlay_does_not_mean_the_override_was_deleted(workspace, monkeypatch, damage):
    root, _ = workspace
    put(root, OVERLAY_RULE, "Acme")
    overlay.upgrade(root)
    if damage == "file":
        (root / "overlay").rename(root / "previous")
        put(root, "overlay", "Acme")
    elif damage == "disappeared":
        original = updates._read
        monkeypatch.setattr(updates, "_read", lambda fd, p: None if p == OVERLAY_RULE else original(fd, p))
    else:
        scan = os.scandir

        def deny(path):
            if str(path) == str(root / "overlay/claude/rules"):
                raise PermissionError(13, "blocked", str(path))
            return scan(path)

        monkeypatch.setattr(os, "scandir", deny)
    before = (root / overlay.STATE).read_bytes()
    with pytest.raises(ws.WorkspaceError, match="overlay"):
        overlay.upgrade(root)
    assert read(root, RULE) == "Acme" and (root / overlay.STATE).read_bytes() == before


@pytest.mark.parametrize("floor", [False, True])
def test_overlay_does_not_choose_between_two_independent_edits(workspace, floor):
    root, _ = workspace
    local, copy = ("AGENTS.md", "overlay/floor/AGENTS-floor.md") if floor else (RULE, OVERLAY_RULE)
    marker = "<!-- torque:floor:end -->" if floor else "rule v1"
    put(root, local, read(root, local).replace(marker, "Acme\n" + marker))
    overlay.upgrade(root)
    put(root, local, read(root, local).replace("Acme", "Acme local"))
    put(root, copy, read(root, copy).replace("Acme", "Acme overlay"))
    before = tree(root)
    with pytest.raises(ws.WorkspaceError, match="overlay"):
        overlay.upgrade(root)
    assert tree(root) == before


@pytest.mark.parametrize("damage", [b"", b"Acme\n", b"\xff", b"<!-- torque:floor:begin 1 -->\nAcme"])
def test_a_damaged_floor_copy_cannot_replace_a_working_block(workspace, damage):
    root, _ = workspace
    path = put(root, "overlay/floor/AGENTS-floor.md", "")
    path.write_bytes(damage)
    before = tree(root)
    with pytest.raises(ws.WorkspaceError, match="AGENTS-floor.md"):
        overlay.upgrade(root)
    assert tree(root) == before


@pytest.mark.parametrize("notes", [None, "Acme local\r\n"])
def test_a_restored_agents_file_includes_the_overlay_on_the_first_run(workspace, notes):
    root, _ = workspace
    block = ws.floor_block()[0].replace("<!-- torque:floor:end -->", "Acme override\n<!-- torque:floor:end -->")
    put(root, "overlay/floor/AGENTS-floor.md", block)
    if notes is None:
        (root / "AGENTS.md").rename(root / "saved.md")
    else:
        put(root, "AGENTS.md", notes)
    overlay.upgrade(root)
    text = (root / "AGENTS.md").read_bytes()
    assert b"Acme override" in text
    assert notes is None or text.startswith(notes.encode("utf-8"))
    assert not overlay.upgrade(root)["writes"]


def test_a_linked_overlay_does_not_drop_the_working_rule(workspace):
    root, _ = workspace
    path = put(root, OVERLAY_RULE, "Acme")
    overlay.upgrade(root)
    saved = path.rename(root / "saved.md")
    path.symlink_to(saved)
    with pytest.raises(ws.WorkspaceError):
        overlay.upgrade(root)
    assert read(root, RULE) == "Acme"


@pytest.mark.skipif(os.name == "nt", reason="literal backslash in a POSIX file name")
def test_an_overlay_name_that_contains_a_literal_backslash_can_be_rolled_back(workspace):
    root, _ = workspace
    put(root, r"overlay/claude/rules/acme\qa.md", "Acme")
    before = tree(root)
    report = overlay.upgrade(root)
    assert overlay.rollback(root)["run"] == report["run"]
    assert tree(root) == before
