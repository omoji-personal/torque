"""Lesson files and feedback must survive ordinary editing and retries."""
import json

import pytest

from jsc_memory import feedback, intake, lesson, promote, storage


def test_stale_source_cannot_be_promoted(scopes):
    client = scopes()
    item = intake.add(client, do="Check the active version", source="consultant").lesson
    proposal = promote.propose(client, item.id, "firm")["proposal"]
    feedback.stale(client, item.id, "Outdated")
    with pytest.raises(lesson.LessonError, match="stale"):
        promote.apply(client, proposal)
    assert not storage.load(scopes(None))


@pytest.mark.parametrize(("first", "second"), [
    ("Proceed if balance > 0", "Proceed if balance < 0"),
    ("Proceed if !(isNew && ready)", "Proceed if (isNew && ready)"),
    ("Proceed if ! (isNew && ready)", "Proceed if (isNew && ready)"),
    ("ذخیره کن", "ادامه بده"),
])
def test_different_instructions_cannot_confirm_each_other(scopes, monkeypatch, first, second):
    client = scopes()
    monkeypatch.setattr(lesson, "today", lambda: "2026-11-01")
    one = intake.add(client, do=first)
    monkeypatch.setattr(lesson, "today", lambda: "2026-11-02")
    two = intake.add(client, do=second)
    assert one.lesson.id != two.lesson.id
    assert [item.state for item in storage.load(client)] == ["candidate", "candidate"]


def test_large_edit_keeps_last_readable_lesson(scopes):
    client = scopes()
    item = intake.add(client, text="Read the version back").lesson
    before = item.path.read_bytes()
    item.body = "ü" * (storage.MAX_BYTES // 2)
    with pytest.raises(lesson.LessonError):
        storage.save(item, client.folder("client"))
    assert item.path.read_bytes() == before


def test_proposal_preserves_inner_markdown_fence(scopes):
    client = scopes()
    text = "First instruction.\n~~~~\nImportant exception."
    item = intake.add(client, body=text, source="consultant").lesson
    proposal = promote.propose(client, item.id, "firm")["proposal"]
    promote.apply(client, proposal)
    assert storage.load(scopes(None))[0].body == text


def test_verify_preserves_quoted_yaml_keys(scopes):
    client = scopes()
    item = intake.add(client, text="Check the version", source="consultant").lesson
    original = item.path.read_text(encoding="utf-8")
    item.path.write_text(original.replace("---\n", '---\n"review: note": keep\n', 1), encoding="utf-8")
    feedback.verify(client, item.id)
    assert lesson.parse(item.path.read_text(encoding="utf-8")).extra == {"review: note": "keep"}


def test_verification_event_uses_same_lock_as_lesson(scopes, monkeypatch):
    client = scopes()
    item = intake.add(client, text="Read the version back").lesson
    feedback.stale(client, item.id, "Needs a new check")
    acquire = storage._acquire
    calls = []

    def competing_writer(fd, path):
        if path in calls:
            raise storage.Busy("Another writer took the lock. Nothing was written.")
        calls.append(path)
        acquire(fd, path)

    monkeypatch.setattr(storage, "_acquire", competing_writer)
    feedback.verify(client, item.id, ["reproduced"])
    assert storage.load(client)[0].state == "active"
    assert feedback.tally_of(client, item).stale_mark is None


def test_fall_back_does_not_reverse_stale_mark(scopes):
    client = scopes()
    item = intake.add(client, text="Verify the version", source="consultant").lesson
    storage.log(client.engagement, [
        {"id": item.id, "event": "verified", "at": "2026-11-01T01:55:00-04:00"},
        {"id": item.id, "event": "stale", "at": "2026-11-01T01:05:00-05:00"},
    ], must=True)
    assert feedback.tally_of(client, item).stale_mark is not None


def test_old_record_with_missing_date_imported_only_once(scopes, monkeypatch):
    client = scopes()
    folder = client.engagement / "state" / "memory" / "lessons"
    folder.mkdir(parents=True)
    record = {"id": "0dd71e5000000000", "full_text": "Read back", "state": "active", "captured_at": 10 ** 18}
    (folder / "active.json").write_text(json.dumps([record]), encoding="utf-8")
    monkeypatch.setattr(lesson, "today", lambda: "2026-11-01")
    assert len(intake.migrate(client)["imported"]) == 1
    monkeypatch.setattr(lesson, "today", lambda: "2026-11-02")
    assert intake.migrate(client)["already"] == 1
    assert len(storage.load(client)) == 1


def test_feedback_reports_a_saved_lesson_if_log_is_full(scopes, monkeypatch):
    client = scopes()
    item = intake.add(client, text="Read back the field").lesson

    def full(*args, **kwargs):
        raise OSError("out of space")

    monkeypatch.setattr(storage, "log", full)
    with pytest.raises(lesson.LessonError, match="saved.*event"):
        feedback.verify(client, item.id, ["reproduced"])
    assert storage.load(client)[0].state == "active"
