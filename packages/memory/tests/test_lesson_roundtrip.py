"""Lesson files and feedback must survive ordinary editing and retries."""
import json
from pathlib import Path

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


@pytest.mark.parametrize(("first", "second"), [
    ("(A && B) || C", "A && (B || C)"),
    ("MAX(A, -B, C)", "MAX(A - B, C)"),
    ("MAX(1.2, 3)", "MAX(1, 2.3)"),
    ('EXACT(Name, "Beta")', 'EXACT(Name, "beta")'),
    ("A ^ -B", "A - B"),
])
def test_different_formulas_remain_two_candidates(scopes, monkeypatch, first, second):
    client = scopes()
    monkeypatch.setattr(lesson, "today", lambda: "2026-11-01")
    intake.add(client, do=first)
    monkeypatch.setattr(lesson, "today", lambda: "2026-11-02")
    intake.add(client, do=second)
    assert sorted((item.do, item.state) for item in storage.load(client)) == sorted(
        [(first, "candidate"), (second, "candidate")])


@pytest.mark.parametrize("legacy", [False, True])
def test_only_the_lesson_fence_is_applied(scopes, legacy):
    client = scopes()
    text = "Check the example.\n~~~~\nImportant exception.\n~~~~~\nEnd."
    item = intake.add(client, body=text, source="consultant").lesson
    made = promote.propose(client, item.id, "firm")
    proposal = Path(made["proposal"])
    body = proposal.read_text(encoding="utf-8")
    if legacy:
        # Earlier proposals used a fixed fence even when the text contained it.
        body = (body.split("## Text")[0] + "## Text\n\n~~~~lesson\n" + made["text"]
                + "\n~~~~\n\n## To confirm\n\n- [ ] Check it.\n")
    proposal.write_text(body + "\nReview notes\n~~~~example\nOutside the lesson\n~~~~\n", encoding="utf-8")
    promote.apply(client, str(proposal))
    assert storage.load(scopes(None))[0].body == text


def test_review_notes_between_the_fence_and_checklist_stay_out(scopes):
    client = scopes()
    item = intake.add(client, body="Check it.", source="consultant").lesson
    path = Path(promote.propose(client, item.id, "firm")["proposal"])
    body = path.read_text(encoding="utf-8")
    body = body.replace("## To confirm", "Review\n~~~~example\nNot for the firm\n~~~~\n\n## To confirm")
    path.write_text(body, encoding="utf-8")
    promote.apply(client, str(path))
    assert storage.load(scopes(None))[0].body == "Check it."


def test_extra_applies_keys_survive_local_edits_but_stay_out_of_promotions(scopes):
    client = scopes()
    item = intake.add(client, do="Review the formula", source="consultant").lesson
    original = item.path.read_text(encoding="utf-8")
    item.path.write_text(original.replace("applies:\n", 'applies:\n  "review: note": {keep: [local, 3]}\n'
                                          '  "on": "no"\n'), encoding="utf-8")
    feedback.verify(client, item.id)
    feedback.edit(client, item.id, ["applies.types=Flow"])
    data = lesson.load_yaml(lesson.split_front_matter(item.path.read_text(encoding="utf-8"))[0])
    assert data["applies"]["review: note"] == {"keep": ["local", 3]}
    assert data["applies"]["on"] == "no"
    assert data["applies"]["types"] == ["Flow"]
    made = promote.propose(client, item.id, "firm")
    assert made["left_out"] == ["applies.review: note", "applies.on"]
    assert "local" not in Path(made["proposal"]).read_text(encoding="utf-8")
    promote.apply(client, made["proposal"])
    assert "review: note" not in storage.load(scopes(None))[0].front_matter()["applies"]
    assert "review: note" in item.path.read_text(encoding="utf-8")


def test_extra_applies_values_added_to_a_proposal_are_scrubbed(scopes):
    client = scopes()
    item = intake.add(client, do="Review the formula", source="consultant").lesson
    path = Path(promote.propose(client, item.id, "firm")["proposal"])
    body = path.read_text(encoding="utf-8").replace("applies:\n", 'applies:\n  "review: note": acme@example.com\n')
    path.write_text(body, encoding="utf-8")
    promote.apply(client, str(path))
    assert storage.load(scopes(None))[0].front_matter()["applies"]["review: note"] == "<email>"


def test_quoted_applies_key_keeps_its_multiline_value(scopes):
    client = scopes()
    item = intake.add(client, do="Check the count", source="consultant").lesson
    text = item.path.read_text(encoding="utf-8")
    item.path.write_text(text.replace("applies:\n", 'applies:\n  "review: note": |\n    one\n    two\n'),
                         encoding="utf-8")
    feedback.verify(client, item.id)
    data = lesson.load_yaml(lesson.split_front_matter(item.path.read_text(encoding="utf-8"))[0])
    assert data["applies"]["review: note"] == "one\ntwo\n"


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
