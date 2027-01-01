"""Offline checks of lesson files as kept by consultants."""
import json
import os
from pathlib import Path, PureWindowsPath
from types import SimpleNamespace

import pytest

from jsc_memory import cli, feedback, intake, lesson, promote, recall, review, scrubber, storage


def link(path, target, *, folder=False):
    try:
        path.symlink_to(target, target_is_directory=folder)
    except (OSError, NotImplementedError):
        pytest.skip("Links unavailable")


def active(client, **kw):
    return intake.add(client, do="Review the field", source="consultant", **kw).lesson


def test_registration_signature_does_not_hide_the_org_alias(workspace):
    path = workspace / "clients" / "alpha" / "client.json"
    path.write_bytes(json.dumps(dict(json.loads(path.read_bytes()), org="beta-dev")).encode("utf-8-sig"))
    _, found = scrubber.scrub("Check beta-dev", firm_terms=scrubber.workspace_terms(workspace))
    assert "org alias" in found.refused


@pytest.mark.parametrize("encoding,stamp", [("utf-8-sig", "2026-11-01T05:30:00Z"),
                                            ("utf-8", "2026-11-01T05:30:00.1Z")])
def test_feedback_preserves_both_occurrences_of_the_autumn_hour(scopes, encoding, stamp):
    client = scopes()
    path = storage.events_path(client.engagement)
    path.parent.mkdir(parents=True, exist_ok=True)
    times = ["2026-11-01T01:30:00-05:00", stamp]
    path.write_bytes("".join(json.dumps({"event": "helpful", "id": "acme", "at": t}) + "\r\n"
                             for t in times).encode(encoding))
    damaged = []
    assert [row["at"] for row in storage.events_for(client, damaged)] == times[::-1]
    assert not damaged


def test_duplicate_lesson_choice_is_stable_on_case_sensitive_volumes(scopes, monkeypatch):
    client = scopes()
    item = active(client)
    upper = item.path.rename(item.path.with_name("Acme.md"))
    lower = upper.with_name("acme.md")
    if not lower.exists():
        lower.write_bytes(upper.read_bytes())
    # Supply both spellings even when this volume maps them to the same bytes.
    original = Path.iterdir
    for order in ([lower, upper], [upper, lower]):
        monkeypatch.setattr(Path, "iterdir", lambda p: iter(order) if p == upper.parent else original(p))
        problems = []
        [loaded] = storage.load(client, problems, only="client")
        assert loaded.path.name == upper.name
        assert len(problems) == 1 and problems[0]["path"].endswith(lower.name)


def test_a_loop_is_not_a_python_error(scopes, tmp_path):
    path = tmp_path / "loop"
    link(path, path)
    assert recall.path_types([path], scopes()) == []


def test_an_edited_review_survives_a_second_run(scopes):
    client = scopes()
    report = review.build(client)
    path = review.write(client, report)
    path.write_text("acme")
    other = review.write(client, report)
    assert other != path and other.is_file() and path.read_text() == "acme"


def test_unwritable_feedback_returns_an_error(scopes, monkeypatch, capsys):
    client = scopes()
    item = active(client)
    monkeypatch.setenv("TORQUE_WORKSPACE", str(client.engagement))
    storage.events_path(client.engagement).mkdir()
    assert cli.main(["helpful", item.id, "--json"]) != 0
    assert json.loads(capsys.readouterr().out)["error"]


def test_shared_session_reference_is_checked(scopes):
    client = scopes()
    item = active(client, scope="firm")
    with pytest.raises(intake.Refused):
        feedback.helpful(client, item.id, session="beta")
    assert storage.read_events(client.workspace) == []


def test_private_replacement_cannot_displace_shared_guidance(scopes):
    client = scopes()
    shared = active(client, scope="firm")
    private = active(client)
    with pytest.raises(lesson.LessonError):
        feedback.stale(client, shared.id, "locally replaced", private.id)
    assert not feedback.tally_of(scopes("beta"), shared).stale_mark


def test_both_instructions_survive(scopes):
    item = intake.add(scopes(), text="When: save. Do: compare. Do: verify.").lesson
    assert "compare" in item.do and "verify" in item.do


def test_an_undated_record_is_not_proof_of_a_second_occasion(scopes):
    client = scopes()
    item = intake.add(client, do="Review the field").lesson
    item.evidence.clear()
    storage.save(item, client.folder("client"))
    assert intake.add(client, do=item.do).lesson.state == "candidate"


def test_evidence_extensions_survive_locally_only(scopes):
    client = scopes()
    item = active(client)
    item.evidence[0]["ticket"] = "local-only"
    storage.save(item, client.folder("client"))
    feedback.verify(client, item.id)
    assert storage.load(client)[0].evidence[0]["ticket"] == "local-only"
    proposal = promote.propose(client, item.id, "firm")
    assert "local-only" not in Path(proposal["proposal"]).read_text(encoding="utf-8")


@pytest.mark.parametrize("field", ["title: [acme]", "title: acme\ndo: {acme: beta}", "title: acme\ntitle: beta",
                                    "title: acme\napplies:\n  tasks: [first]\n  tasks: [second]"])
def test_bad_lesson_shape_is_reported(field):
    with pytest.raises(lesson.LessonError):
        lesson.parse("---\nid: L-20260101-acme\n" + field + "\n---\n")


@pytest.mark.parametrize("field", ["supersedes", "promoted_to"])
def test_shared_references_are_checked(scopes, field):
    client = scopes()
    item = active(client, scope="firm")
    with pytest.raises(intake.Refused):
        feedback.edit(client, item.id, [field + "=beta"])


def test_extra_keys_must_remain_distinct():
    item = lesson.Lesson(id="L-20260101-acme", title="Read",
                         extra={"acme@example.com": "acme", "beta@example.com": "beta"})
    with pytest.raises(lesson.LessonError):
        scrubber.scrub_lesson(item)


@pytest.mark.parametrize("folder", ["lessons", ".torque"])
def test_writes_refuse_linked_directories(scopes, folder):
    client, other = scopes(), scopes("beta")
    dest = other.engagement / folder
    dest.mkdir()
    link(client.engagement / folder, dest, folder=True)
    with pytest.raises((OSError, lesson.LessonError)):
        active(client)
    assert not list(dest.iterdir())


def test_no_client_switch_by_link(scopes):
    client = scopes()
    alias = client.engagement.parent / "acme"
    link(alias, scopes("beta").engagement, folder=True)
    with pytest.raises(lesson.LessonError):
        storage.scopes_for(alias)


def test_a_linked_events_log_cannot_receive_feedback(scopes):
    client, other = scopes(), scopes("beta")
    active(other)
    item = active(client)
    dest = storage.events_path(other.engagement)
    dest.write_bytes(b"")
    link(storage.events_path(client.engagement), dest)
    with pytest.raises((OSError, lesson.LessonError)):
        feedback.stale(client, item.id, "wrong")
    assert dest.read_bytes() == b""


@pytest.mark.parametrize("unfinished,ending", [(True, b""), (False, b""), (False, b"\n"), (False, b"\r\n")])
def test_event_append_keeps_one_line_per_event(scopes, unfinished, ending):
    client = scopes()
    item = active(client)
    earlier = b'{"event":"helpful","id":"a","at":"2026-01-01"}'
    previous = earlier[:-4] if unfinished else earlier + ending
    path = storage.events_path(client.engagement)
    path.write_bytes(previous)
    feedback.stale(client, item.id, "wrong")
    assert feedback.tally_of(client, item).stale_mark["reason"] == "wrong"
    contents = path.read_bytes()
    assert contents.startswith(previous)
    assert len(contents.splitlines()) == 2
    assert len(storage.read_events(client.engagement)) == (1 if unfinished else 2)


def test_missing_feedback_is_not_evidence_of_good_standing(scopes):
    client = scopes()
    active(client)
    storage.events_path(client.engagement).mkdir()
    with pytest.raises((OSError, lesson.LessonError)):
        recall.find(client)
    assert review.stats(client)["damaged_events"]


def test_unreadable_events_are_counted_one_line_at_a_time(scopes):
    client = scopes()
    active(client)
    path = storage.events_path(client.engagement)
    path.write_bytes(b'{"event":"helpful","id":"\xff","at":"2026-01-01"}\n' + b"[" * 2000 + b"\n")
    assert review.stats(client)["damaged_events"] == 2


def test_uppercase_extension_read_and_list_failure_named(scopes, monkeypatch):
    client = scopes()
    item = active(client)
    folder = item.path.parent
    item.path.rename(folder / "acme.MD")
    assert storage.load(client)[0].id == item.id
    real = Path.iterdir

    def denied(path):
        if str(path) == str(folder):
            raise PermissionError
        return real(path)

    monkeypatch.setattr(Path, "iterdir", denied)
    problems = []
    assert not storage.load(client, problems) and problems


def test_only_markdown_filenames_reserve_ids(scopes):
    client = scopes()
    folder = client.folder("client")
    folder.mkdir()
    for name in ("L-20260101-acme.md", "L-20260101-beta.MD", "L-20260101-test.txt"):
        (folder / name).touch()
    assert storage.readable_ids(client) == {"L-20260101-acme", "L-20260101-beta"}


def test_a_wrong_id_prefix_does_not_target_another_lesson():
    item = lesson.Lesson(id="L-20260101-acme", title="Read")
    with pytest.raises(storage.NotFound):
        storage.resolve([item], "A-20260101-acme")


@pytest.mark.parametrize("new", [True, False])
def test_a_changed_or_newly_taken_file_is_preserved(scopes, new):
    client = scopes()
    item = active(client)
    loaded = storage.load(client)[0]
    item.path.write_text("acme")
    if new:
        loaded = lesson.Lesson(id=item.id, title="Another")
    with pytest.raises((lesson.LessonError, OSError)):
        storage.save(loaded, client.folder("client"))
    assert item.path.read_text() == "acme"


def test_save_refuses_a_link_even_if_the_bytes_match(scopes):
    client = scopes()
    item = active(client)
    original = item.path.rename(item.path.with_suffix(".bak"))
    link(item.path, original)
    item.title = "Changed"
    with pytest.raises(OSError, match="linked lesson path"):
        storage.save(item, client.folder("client"))
    assert item.path.is_symlink() and original.read_bytes() == item.saved_bytes


def test_client_name_in_an_edited_shared_lesson_is_not_recalled(scopes):
    client = scopes()
    item = active(client, scope="firm")
    item.path.write_text(item.path.read_text(encoding="utf-8").replace("do: Review", "do: beta Review"),
                         encoding="utf-8")
    report = recall.context_section(client)
    assert not report["shown"] and report["unreadable"]
    assert "beta" not in json.dumps(report)


def test_harvest_skips_a_linked_personal_rules_file(scopes, tmp_path, monkeypatch):
    path = tmp_path / "GEMINI.md"
    target = scopes("beta").engagement / "acme.md"
    target.write_text("private-beta")
    link(path, target)
    monkeypatch.setattr(intake, "antigravity_places", lambda workspace: [path])
    report = intake.harvest(scopes(), "antigravity")
    assert not report["files"] and report["skipped"]["links"] == 1


def test_harvest_order_agrees_across_platforms(monkeypatch):
    root = PureWindowsPath("D:/Acmé Consulting")
    monkeypatch.setattr(intake, "Path", PureWindowsPath)
    import ntpath
    winpath = SimpleNamespace(realpath=str, join=ntpath.join, normcase=ntpath.normcase)
    walk = lambda *a, **kw: [(str(root), [], ["acme.md", "Beta.md"])]
    monkeypatch.setattr(intake, "os", SimpleNamespace(path=winpath, walk=walk))
    found, _ = intake._walk(storage.Scopes(), root)
    assert [path.name for path in found] == ["Beta.md", "acme.md"]


def test_rule_with_utf8_signature_is_still_a_default(scopes, tmp_path, monkeypatch):
    rule = tmp_path / "acme.md"
    rule.write_bytes("# Acmé\r\n".encode("utf-8-sig"))
    monkeypatch.setattr(intake, "antigravity_places", lambda workspace: [rule])
    monkeypatch.setattr(intake, "_torque_wrote", lambda workspace: {os.path.normcase(str(rule)): "# Acmé\n"})
    report = intake.harvest(scopes(), "antigravity")
    assert not report["files"] and report["skipped"]["written by Torque"] == 1


def test_plain_note_heading_after_utf8_signature(scopes, tmp_path):
    folder = tmp_path / "acme"
    folder.mkdir()
    (folder / "note.md").write_bytes("# Acmé\r\n".encode("utf-8-sig"))
    [note] = intake.harvest(scopes(), "codex", str(folder))["files"]
    assert note["description"] == "Acmé"


@pytest.mark.parametrize("different", ["folder", "client"])
def test_harvest_cannot_inherit_another_cutoff(scopes, tmp_path, different):
    for slug in ("acme", "beta"):
        folder = tmp_path / slug
        folder.mkdir()
        path = folder / "note.md"
        path.write_text("Keep")
        os.utime(path, (1, 1))
    intake.harvest(scopes(), "codex", str(tmp_path / "acme"))
    client = scopes("beta") if different == "client" else scopes()
    folder = tmp_path / ("acme" if different == "client" else "beta")
    assert len(intake.harvest(client, "codex", str(folder))["files"]) == 1
    assert not intake.harvest(client, "codex", str(folder))["files"]


def test_a_failed_note_read_can_be_retried(scopes, tmp_path, monkeypatch):
    folder = tmp_path / "acme"
    folder.mkdir()
    note = folder / "acme.md"
    note.write_text("acme")
    original = open

    def denied(path, *a, **kw):
        if path == note:
            raise PermissionError
        return original(path, *a, **kw)

    with monkeypatch.context() as patch:
        patch.setattr("builtins.open", denied)
        with pytest.raises((lesson.LessonError, OSError)):
            intake.harvest(scopes(), "codex", str(folder))
    assert intake.harvest(scopes(), "codex", str(folder))["files"]


def test_harvest_scrubs_type(scopes, tmp_path):
    folder = tmp_path / "acme"
    folder.mkdir()
    (folder / "note.md").write_text("---\ntype: acme@example.com\n---\nRead")
    report = intake.harvest(scopes(), "codex", str(folder))
    assert report["files"][0]["type"] == "<email>"


@pytest.mark.parametrize("damage", ["{", "[]", '{"codex":{"seen":1e300}}'])
def test_damaged_harvest_history_survives(scopes, tmp_path, damage):
    client = scopes()
    path = intake._harvest_state(client.workspace)
    path.parent.mkdir(parents=True)
    path.write_text(damage)
    with pytest.raises(lesson.LessonError):
        intake.harvest(client, "codex", str(tmp_path))
    assert path.read_text() == damage


def test_two_harvest_updates_do_not_lose_a_host(scopes, tmp_path, monkeypatch):
    client = scopes()
    path = intake._harvest_state(client.workspace)
    walk = intake._walk

    def interleaved(*args):
        rows = walk(*args)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"claude": {"files": 1}}))
        return rows

    monkeypatch.setattr(intake, "_walk", interleaved)
    intake.harvest(client, "codex", str(tmp_path))
    assert set(json.loads(path.read_text())) == {"claude", "codex"}


def test_harvest_limit_does_not_lose_undisplayed_files(scopes, tmp_path, monkeypatch, capsys):
    client = scopes()
    monkeypatch.setenv("TORQUE_WORKSPACE", str(client.engagement))
    folder = tmp_path / "acme"
    folder.mkdir()
    for name in ("one.md", "two.md"):
        (folder / name).write_text(name)
    cmd = ["harvest", "--host", "codex", "--dir", str(folder)]
    assert cli.main([*cmd, "--limit", "1"]) == 0
    capsys.readouterr()
    assert cli.main([*cmd, "--json"]) == 0
    assert len(json.loads(capsys.readouterr().out)["files"]) == 2


def old_store(client):
    path = client.engagement / "state" / "memory" / "lessons" / "active.json"
    path.parent.mkdir(parents=True)
    return path


def test_legacy_lessons_and_harvest_history_with_editor_signature(scopes):
    client = scopes()
    path = old_store(client)
    path.write_bytes('[{"id": "acme", "full_text": "Acmé"}]\r\n'.encode("utf-8-sig"))
    assert len(intake.migrate(client)["imported"]) == 1
    history = path.parent / "harvest.json"
    history.write_bytes("{}\r\n".encode("utf-8-sig"))
    assert intake._harvest_history(history) == {}


def test_legacy_folders_only_import_lowercase_json_on_windows(scopes, monkeypatch):
    client = scopes()
    folder = old_store(client).parent
    for name in ("_review_queue", "_archive"):
        directory = folder / name
        directory.mkdir()
        (directory / "one.json").write_text(json.dumps({"id": name}), encoding="utf-8")
        (directory / "two.JSON").touch()
        (directory / "three.Json").touch()
    monkeypatch.setattr(Path, "match", lambda path, pattern: PureWindowsPath(path.name).match(pattern))
    problems = []
    assert intake._v1_records(client.engagement, problems) == [{"id": "_review_queue"}, {"id": "_archive"}]
    assert problems == []


@pytest.mark.parametrize("blocked", ["_review_queue", "active.json"])
def test_unreadable_legacy_lessons_are_not_reported_as_absent(scopes, monkeypatch, blocked):
    client = scopes()
    folder = old_store(client).parent
    path = folder / blocked
    if blocked == "_review_queue":
        path.mkdir()
        (path / "acme.json").write_bytes(b'{"id":"acme"}')
    else:
        path.write_bytes(b'{"id":"acme"}')
    iterdir, stat, glob, is_file = Path.iterdir, Path.stat, Path.glob, Path.is_file

    def denied_listing(directory):
        if directory == path:
            raise PermissionError("cannot list")
        return iterdir(directory)

    def denied_stat(file, *a, **kw):
        if file == path and blocked == "active.json":
            raise PermissionError("cannot inspect")
        return stat(file, *a, **kw)

    # Python 3.13 hides listing failures in glob, 3.14 hides lookup failures in is_file.
    monkeypatch.setattr(Path, "iterdir", denied_listing)
    monkeypatch.setattr(Path, "glob", lambda p, pat: iter([]) if p == path else glob(p, pat))
    monkeypatch.setattr(Path, "stat", denied_stat)
    monkeypatch.setattr(Path, "is_file", lambda p: False if p == path else is_file(p))
    problems = []
    assert intake._v1_records(client.engagement, problems) == []
    assert len(problems) == 1 and blocked in problems[0]["path"]


@pytest.mark.parametrize("folder", [True, False])
def test_migration_does_not_follow_links(scopes, folder):
    client = scopes()
    target = old_store(scopes("beta"))
    target.write_text(json.dumps([{"id": "acme", "full_text": "beta"}]))
    if folder:
        link(client.engagement / "state", scopes("beta").engagement / "state", folder=True)
    else:
        link(old_store(client), target)
    result = intake.migrate(client)
    assert not result["imported"] and result["problems"]
    assert not storage.load(client)


def test_different_legacy_ids_with_a_shared_prefix_import_once_each(scopes):
    client = scopes()
    old_store(client).write_text(json.dumps([
        {"id": "acme123456789012A", "full_text": "first"},
        {"id": "acme123456789012B", "full_text": "second"},
    ]))
    assert len(intake.migrate(client)["imported"]) == 2
    assert {item.body for item in storage.load(client)} == {"first", "second"}
    assert intake.migrate(client)["already"] == 2
    assert len(storage.load(client)) == 2


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("same_text", [False, True])
def test_a_full_legacy_id_is_not_a_short_reference_to_its_neighbour(scopes, reverse, same_text):
    client = scopes()
    short = "acme123456789012"
    rows = [{"id": short, "full_text": "first"},
            {"id": short + "A", "full_text": "first" if same_text else "second"}]
    path = old_store(client)
    path.write_text(json.dumps(rows[::-1] if reverse else rows), encoding="utf-8")
    result = intake.migrate(client)
    assert not result["problems"] and result["already"] == 0 and len(result["imported"]) == 2
    saved = {item.evidence[0]["ref"]: item for item in storage.load(client)}
    for row in rows:
        assert saved["earlier store, lesson " + row["id"]].body == row["full_text"]
    assert saved["earlier store, lesson " + short].id.endswith("-" + short)
    path.write_text(json.dumps(rows if reverse else rows[::-1]), encoding="utf-8")
    again = intake.migrate(client)
    assert not again["problems"] and not again["imported"] and again["already"] == 2


@pytest.mark.parametrize("texts", [("first", "second"), ("second", "first")])
def test_conflicting_versions_of_one_legacy_id_always_flag_the_same_copy(scopes, texts):
    client = scopes()
    old_store(client).write_text(json.dumps([{"id": "acme", "full_text": text} for text in texts]), encoding="utf-8")
    result = intake.migrate(client)
    saved, = storage.load(client)
    assert saved.body == "first"
    assert result["problems"] == [{"path": saved.id, "reason": "old and imported text differ. Check both copies."}]


@pytest.mark.parametrize("bad", [{"state": []}, {"full_text": {"do": "something"}}, {"title": ["a"]}])
def test_invalid_legacy_entry_is_reported_and_next_imported(scopes, bad):
    client = scopes()
    old_store(client).write_text(json.dumps([{"id": "acme", "full_text": "one", **bad},
                                             {"id": "other", "full_text": "two"}]))
    result = intake.migrate(client)
    assert result["problems"] and [item.body for item in storage.load(client)] == ["two"]


def test_new_proposal_preserves_existing_edits(scopes):
    client = scopes()
    item = active(client)
    original = Path(promote.propose(client, item.id, "firm")["proposal"])
    original.write_text("draft")
    other = Path(promote.propose(client, item.id, "firm")["proposal"])
    assert other != original and original.read_text() == "draft"
    assert "--apply " + other.name in other.read_text(encoding="utf-8")


def test_promotion_name_is_scrubbed(scopes):
    client = scopes()
    result = promote.propose(client, active(client).id, "rule", "acme@example.com")
    assert "acme@example.com" not in result["name"] + Path(result["proposal"]).read_text(encoding="utf-8")


def test_retry_checks_firm_copy(scopes):
    client = scopes()
    made = promote.propose(client, active(client).id, "firm")
    applied = promote.apply(client, made["proposal"])
    dest = Path(applied["path"])
    dest.rename(dest.with_suffix(".saved"))
    with pytest.raises(lesson.LessonError):
        promote.apply(client, made["proposal"])


@pytest.mark.parametrize("changed", ["state", "tags"])
def test_retry_does_not_trust_an_unrelated_copy(scopes, changed):
    client = scopes()
    made = promote.propose(client, active(client).id, "firm")
    copy = lesson.parse(made["text"])
    if changed == "state":
        copy.state = "retired"
    else:
        copy.applies["tasks"] = ["read"]
    storage.save(copy, client.folder("firm"))
    with pytest.raises(lesson.LessonError):
        promote.apply(client, made["proposal"])
    assert not storage.load(client, only="client")[0].promoted_to


@pytest.mark.parametrize("change", ["basis", "hidden", "source", "short"])
def test_unusable_or_outdated_copy_cannot_displace_source(scopes, change):
    client = scopes()
    item = active(client)
    made = promote.propose(client, item.id, "firm")
    path = Path(made["proposal"])
    body = path.read_text(encoding="utf-8")
    if change == "basis":
        copy = lesson.parse(made["text"])
        copy.evidence.clear()
        copy.source = "agent"
        body = body.replace(made["text"], lesson.render(copy).strip())
    elif change == "hidden":
        body = body.replace("promoted_to: []", "promoted_to: [rule:acme]")
    elif change == "short":
        body = body.replace("lesson: " + item.id, "lesson: " + item.id[:-2])
    else:
        feedback.edit(client, item.id, ["do=keep this revised note"])
    path.write_text(body, encoding="utf-8")
    with pytest.raises(lesson.LessonError):
        promote.apply(client, str(path))
    assert not storage.load(client, only="firm") and not storage.load(client)[0].promoted_to


def test_missing_explicit_proposal_is_not_replaced_by_basename(scopes, tmp_path):
    client = scopes()
    path = Path(promote.propose(client, active(client).id, "firm")["proposal"])
    with pytest.raises(lesson.LessonError):
        promote.apply(client, str(tmp_path / "missing" / path.name))
    assert not storage.load(client, only="firm")


@pytest.mark.parametrize("text", ["---", "a" * (storage.MAX_BYTES + 1)], ids=["empty", "oversized"])
def test_unusable_old_note_does_not_prevent_later_imports(scopes, text):
    client = scopes()
    old_store(client).write_text(json.dumps([{"id": "acme", "full_text": text},
                                            {"id": "other", "full_text": "next"}]))
    outcome = intake.migrate(client)
    assert outcome["problems"] and len(outcome["imported"]) == 1
    assert [item.body for item in storage.load(client)] == ["next"]


def test_migration_reports_a_lesson_too_large_with_its_header(scopes, monkeypatch):
    client = scopes()
    monkeypatch.setattr(storage, "MAX_BYTES", 1024)
    old_store(client).write_text(json.dumps([
        {"id": "acme", "full_text": "Note. " * 170},
        {"id": "beta", "full_text": "next"},
    ]), encoding="utf-8")
    report = intake.migrate(client)
    problem, = report["problems"]
    assert problem["path"] == "v1 lesson" and "including its header" in problem["reason"]
    assert [item.body for item in storage.load(client)] == ["next"]


def test_new_content_in_old_record_is_flagged_for_review(scopes):
    client = scopes()
    path = old_store(client)
    path.write_text(json.dumps([{"id": "acme", "full_text": "first"}]))
    assert len(intake.migrate(client)["imported"]) == 1
    path.write_text(json.dumps([{"id": "acme", "full_text": "updated"}]))
    result = intake.migrate(client)
    assert result["problems"] and not result["already"]
    assert storage.load(client)[0].body == "first"


def test_failed_promotion_event_can_be_completed_once(scopes, monkeypatch):
    client = scopes()
    made = promote.propose(client, active(client).id, "firm")
    with monkeypatch.context() as patch:
        patch.setattr(storage, "log", lambda *a, **k: False)
        with pytest.raises(lesson.LessonError, match="event"):
            promote.apply(client, made["proposal"])
    assert len(storage.load(client)) == 2
    for _ in range(2):
        promote.apply(client, made["proposal"])
    assert [r["event"] for r in storage.read_events(client.engagement)] == ["promoted"]


def test_unusable_timestamp_cannot_restore_a_lesson(scopes):
    client = scopes()
    item = active(client)
    feedback.stale(client, item.id, "review")
    storage.log(client.engagement, [{"id": item.id, "at": "2099-01-01invalid", "event": "restored"}], must=True)
    assert feedback.tally_of(client, item).stale_mark


def test_lesson_on_a_volume_without_hard_links(scopes, monkeypatch):
    import errno

    def unsupported(*args, **kwargs):
        raise OSError(getattr(errno, "EOPNOTSUPP", errno.EPERM), "links unavailable")

    client = scopes()
    monkeypatch.setattr(os, "link", unsupported)
    item = active(client)
    assert storage.load(client)[0].id == item.id
    with pytest.raises(FileExistsError):
        storage._atomic_write(item.path, "new", new=True)
    assert item.path.read_bytes() == item.saved_bytes


def test_a_long_body_cannot_be_silently_cut_off(scopes, tmp_path, monkeypatch):
    client = scopes()
    monkeypatch.setenv("TORQUE_WORKSPACE", str(client.engagement))
    path = tmp_path / "acme.md"
    path.write_text(" " * storage.MAX_BYTES + "Compare both rows.", encoding="utf-8")
    assert cli.main(["add", "--do", "Read", "--body-file", str(path)]) != 0
    assert storage.load(client) == []


def test_feedback_cannot_resolve_again_by_prefix(scopes, monkeypatch):
    client = scopes()
    item = active(client)
    item.id = "L-20260101-acme"
    storage.save(item, client.folder("client"))
    other = intake.add(client, do="Read twice", source="consultant").lesson
    other.id = item.id + "1"
    storage.save(other, client.folder("client"))
    find = feedback.find

    def before_lock(*args):
        chosen = find(*args)
        chosen.path.rename(chosen.path.with_suffix(".moved"))
        return chosen

    monkeypatch.setattr(feedback, "find", before_lock)
    with pytest.raises(lesson.LessonError):
        feedback.edit(client, item.id, ["title=Changed"])
    assert other.path.read_bytes() == other.saved_bytes


def test_ambiguous_feedback_cannot_clear_a_warning(scopes):
    client = scopes()
    item = active(client)
    feedback.stale(client, item.id, "Confirm the record")
    with storage.events_path(client.engagement).open("a", encoding="utf-8") as stream:
        stream.write('{"at":"2099-01-01","id":"' + item.id + '","event":"stale","event":"restored"}\n')
    assert feedback.tally_of(client, item).stale_mark
    assert review.stats(client)["damaged_events"] == 1


def test_clients_link_cannot_switch_workspaces(scopes, tmp_path):
    client = scopes()
    root = tmp_path / "acme"
    root.mkdir()
    (root / "workspace.json").write_text("{}")
    link(root / "clients", client.engagement.parent, folder=True)
    with pytest.raises(lesson.LessonError):
        storage.scopes_for(root / "clients" / client.slug)


def test_local_extensions_are_not_copied_to_json(scopes, monkeypatch, capsys):
    client = scopes()
    item = active(client)
    item.evidence[0]["ticket"] = "local-only"
    storage.save(item, client.folder("client"))
    monkeypatch.setenv("TORQUE_WORKSPACE", str(client.engagement))
    assert cli.main(["show", item.id, "--json"]) == 0
    text = capsys.readouterr().out
    assert json.loads(text)["evidence"] and "local-only" not in text
    assert storage.load(client)[0].evidence[0]["ticket"] == "local-only"


def test_hand_edited_contact_is_not_in_other_clients_context(scopes, monkeypatch, capsys):
    client = scopes()
    item = active(client, scope="firm")
    item.do = "Review with acme@example.com"
    storage.save(item, client.folder("firm"))
    other = scopes("beta")
    monkeypatch.setenv("TORQUE_WORKSPACE", str(other.engagement))
    cli.main(["show", item.id, "--json"])
    assert "acme@example.com" not in capsys.readouterr().out
    assert "acme@example.com" not in json.dumps(recall.context_section(other))
    assert item.path.read_bytes() == item.saved_bytes
