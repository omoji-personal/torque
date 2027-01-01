"""An interrupted audit write can be repaired without authorizing a second call, and one
damaged or missing file never stops an approval it says nothing about."""
from concurrent.futures import ThreadPoolExecutor
import json

import pytest

from test_approval import CONFIG, ORGS, grant, granted, setup, use
from torque import approval, changes, execution, workspace as ws


def _events(root, change):
    return [e for e in changes.get_change(root, "Acme", change)["events"] if e["kind"] == "approval_consume"]


def _activity(root):
    path = approval._dirs(root, "Acme")["base"] / "activity.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def _rows(root):
    path = approval._dirs(root, "Acme")["base"] / "activity.jsonl"
    return [row["action"] for row in _activity(root)] if path.exists() else []


def _full(*args, **kwargs):
    raise OSError("activity unavailable")


@pytest.mark.parametrize("stop", ["before_event", "after_event", "before_activity", "after_activity"])
def test_retry_only_repairs_a_saved_use(setup, monkeypatch, stop):
    root, change, *_ = setup
    req, item = granted(*setup)
    where = "_log_use" if stop.endswith("event") else "_activity"
    original = getattr(approval, where)

    def interrupted(*args, **kw):
        if stop.startswith("after"):
            original(*args, **kw)
        raise OSError("interrupted")

    with monkeypatch.context() as patch:
        patch.setattr(approval, where, interrupted)
        assert not use(root, req, session_id="original", tool_use_id="first")[0]
    ok, why = use(root, req, session_id="retry", tool_use_id="second")
    assert not ok and "used" in why
    assert approval.list_approvals(root, "Acme")[0]["used"] is True
    assert approval.decision(root, "Acme", req["id"], config=CONFIG)[1]["used"] is True
    assert not use(root, req)[0]
    if stop == "before_event":
        assert not _events(root, change)
        assert not (approval._dirs(root, "Acme")["base"] / "activity.jsonl").exists()
        return
    [event], [row] = _events(root, change), _activity(root)
    assert row["approval_id"] == event["approval_id"] == item["id"]
    assert row["session_id"] == event["session_id"] == "original"
    assert row["tool_use_id"] == event["tool_use_id"] == "first"
    assert row["action"] == "approved write"


def test_repair_survives_expiry_and_keeps_the_original_time(setup, monkeypatch):
    root, change, *_ = setup
    req, item = granted(*setup)
    started = approval._epoch(item["granted_at"]) + 3
    with monkeypatch.context() as patch:
        patch.setattr(approval, "_activity", _full)
        assert not use(root, req, now=started)[0]
    ok, why = use(root, req, now=approval._epoch(item["expires_at"]) + 10)
    assert not ok and "used" in why
    assert len(_events(root, change)) == 1
    assert _activity(root)[0]["at"] == approval._iso(started)


def test_concurrent_retries_finish_one_activity_and_start_no_action(setup, monkeypatch):
    root, change, *_ = setup
    req, _ = granted(*setup)
    with monkeypatch.context() as patch:
        patch.setattr(approval, "_activity", _full)
        assert not use(root, req)[0]
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda i: use(root, req, tool_use_id=str(i)), range(4)))
    assert all(not ok and "used" in why for ok, why in results)
    assert len(_events(root, change)) == len(_activity(root)) == 1


def _wrapper(setup):
    root, change, _, project = setup
    words = ["deploy", "-o", "acme-sbx", "--metadata", "Flow:Case_Escalation",
             "--workspace", str(root), "--client", "acme"]
    req = approval.create_request(root, "Acme", change, "acme-sbx", argv=["torque", *words],
                                  resolve=ORGS.get, cwd=project)
    item = grant(root, req)
    return req, item, (root, "Acme", ("torque", words), "acme-sbx")


@pytest.mark.parametrize("stop", ["before_event", "after_event", "after_activity"])
def test_stopped_claim_is_never_a_wrapper_or_release_ticket(setup, monkeypatch, stop):
    root, change, _, project = setup
    req, _, args = _wrapper(setup)
    original = approval._activity

    def stopped(*args, **kwargs):
        if stop == "after_activity":
            original(*args, **kwargs)
        raise SystemExit

    with monkeypatch.context() as patch:
        patch.setattr(approval, "_log_use" if stop == "before_event" else "_activity", stopped)
        with pytest.raises(SystemExit):
            use(root, req, org="acme-sbx", session_id="s", tool_use_id="t")
    for _ in range(2):
        assert approval.consumed_for_wrapper(*args, cwd=project) is None
        assert not approval.release_for_retry(*args, cwd=project)
        assert not use(root, req, org="acme-sbx")[0]
    assert execution._marker_approval(approval._dirs(root, "Acme"), "t", "s") is None
    if stop != "before_event":
        assert len(_events(root, change)) == len(_activity(root)) == 1


def test_a_released_attempt_and_retry_with_identical_call_fields_are_distinct(setup, monkeypatch):
    root, change, _, project = setup
    req, item, args = _wrapper(setup)
    now = approval._epoch(item["granted_at"]) + 1
    assert use(root, req, org="acme-sbx", now=now)[0]
    assert approval.release_for_retry(*args, cwd=project, now=now)
    assert not approval.list_approvals(root, "Acme")[0]["used"]
    with monkeypatch.context() as patch:
        patch.setattr(approval, "_activity", _full)
        assert not use(root, req, org="acme-sbx", now=now)[0]
    assert not use(root, req, org="acme-sbx", now=now)[0]
    assert not approval.release_for_retry(*args, cwd=project, now=now)
    assert approval.consumed_for_wrapper(*args, cwd=project, now=now) is None
    assert len(_events(root, change)) == 2
    assert [row["action"] for row in _activity(root)].count("approved write") == 2


def test_old_consume_event_without_its_marker_can_only_repair(setup):
    root, change, *_ = setup
    req, item = granted(*setup)
    fields = {key: item.get(key) for key in changes.APPROVAL_EVENT_FIELDS["approval_consume"]}
    fields.update(approval_id=item["id"], session_id="first", tool_use_id="old")
    changes.append_approval_event(root, "Acme", change, "approval_consume", fields)
    assert approval.list_approvals(root, "Acme")[0]["used"] is True
    assert approval.decision(root, "Acme", req["id"], config=CONFIG)[1]["used"] is True
    assert not use(root, req)[0]
    assert not use(root, req)[0]
    assert len(_events(root, change)) == len(_activity(root)) == 1
    assert _activity(root)[0]["tool_use_id"] == "old"


@pytest.mark.parametrize("logged", [True, False])
def test_a_marker_from_an_earlier_version_is_used_and_serves_its_wrapper_once(setup, logged):
    root, change, _, project = setup
    req, item, args = _wrapper(setup)
    fields = {key: item.get(key) for key in changes.APPROVAL_EVENT_FIELDS["approval_consume"]}
    fields.update(approval_id=item["id"], session_id="first", tool_use_id="old")
    event = changes.append_approval_event(root, "Acme", change, "approval_consume", fields)
    marker = {"at": event["created_at"], "session_id": "first", "tool_use_id": "old"}
    ws._write_json(approval._dirs(root, "Acme")["consumed"] / item["id"], marker, private=True)
    if logged:
        approval.log_activity(root, "Acme", {**marker, "action": "approved write", "org_alias": "acme-sbx",
                                             "command": item["command"], "approval_id": item["id"]})
    ok, why = use(root, req, org="acme-sbx")
    assert not ok and "already used" in why
    assert len(_events(root, change)) == 1 and _rows(root) == (["approved write"] if logged else [])
    assert approval.consumed_for_wrapper(*args, cwd=project)
    assert approval.consumed_for_wrapper(*args, cwd=project) is None


def test_retry_interrupted_while_repairing_an_old_event(setup, monkeypatch):
    root, change, *_ = setup
    req, item = granted(*setup)
    fields = {key: item.get(key) for key in changes.APPROVAL_EVENT_FIELDS["approval_consume"]}
    fields.update(approval_id=item["id"], session_id="first", tool_use_id="old")
    event = changes.append_approval_event(root, "Acme", change, "approval_consume", fields)
    with monkeypatch.context() as patch:
        patch.setattr(approval, "_activity", _full)
        ok, why = use(root, req)
        assert not ok and "cannot be ruled out" in why
    ok, why = use(root, req)
    assert not ok and "used" in why
    assert len(_events(root, change)) == len(_activity(root)) == 1
    assert _activity(root)[0]["at"] == event["created_at"]


def test_a_claim_interrupted_before_the_event_leaves_a_separate_fresh_grant_usable(setup, monkeypatch):
    root, change, *_ = setup
    req, item = granted(*setup)
    with monkeypatch.context() as patch:
        patch.setattr(approval, "_log_use", _full)
        assert not use(root, req)[0]
    assert not use(root, req)[0]
    _, fresh = granted(*setup)
    assert use(root, req) == (True, fresh["id"])
    assert [e["approval_id"] for e in _events(root, change)] == [fresh["id"]]
    assert all(r["used"] for r in approval.list_approvals(root, "Acme"))


def test_damaged_release_is_not_evidence_of_a_no_op(setup):
    root, change, _, project = setup
    req, item, args = _wrapper(setup)
    assert use(root, req, org="acme-sbx")[0]
    assert approval.release_for_retry(*args, cwd=project)
    released = approval._dirs(root, "Acme")["consumed"] / (item["id"] + ".released-1")
    row = ws._read_json(released)
    released.write_text(json.dumps({**row, "at": None}), encoding="utf-8")
    assert not use(root, req, org="acme-sbx")[0]
    assert len(_events(root, change)) == 1
    assert approval.list_approvals(root, "Acme")[0]["used"]


@pytest.mark.parametrize("missing", [1, 6])
def test_retry_finishes_a_line_or_keeps_the_torn_bytes_separately(setup, monkeypatch, missing):
    root, change, *_ = setup
    req, _ = granted(*setup)
    path = approval._dirs(root, "Acme")["base"] / "activity.jsonl"
    approval.log_activity(root, "Acme", {"action": "earlier"})
    before = path.read_bytes()
    original = approval._activity

    def torn(*args, **kwargs):
        original(*args, **kwargs)
        path.write_bytes(path.read_bytes()[:-missing])
        raise OSError("interrupted")

    with monkeypatch.context() as patch:
        patch.setattr(approval, "_activity", torn)
        assert not use(root, req)[0]
    tail = path.read_bytes()[len(before):]
    assert not use(root, req)[0]
    approval.log_activity(root, "Acme", {"action": "later"})
    assert path.read_bytes().startswith(before) and path.read_bytes().endswith(b"\n")
    assert _rows(root) == ["earlier", "approved write", "later"]
    assert len(_events(root, change)) == 1
    assert [p.read_bytes() for p in path.parent.glob("activity.partial-*")] == ([] if missing == 1 else [tail])


@pytest.mark.parametrize("earlier", [1, 3])
def test_a_repaired_use_never_serves_again_but_a_fresh_grant_does_at_once(setup, monkeypatch, earlier):
    root, change, *_ = setup
    spent = []
    for _ in range(earlier):
        req, item = granted(*setup)
        spent.append(item["id"])
        with monkeypatch.context() as patch:
            patch.setattr(approval, "_activity", _full)
            assert not use(root, req)[0]
    assert not use(root, req)[0]
    _, fresh = granted(*setup)
    assert use(root, req) == (True, fresh["id"])
    assert not use(root, req)[0]
    assert sorted(e["approval_id"] for e in _events(root, change)) == sorted([*spent, fresh["id"]])
    assert _rows(root) == ["approved write"] * (earlier + 1)


def test_a_log_that_was_moved_away_reopens_no_call_and_stops_no_fresh_grant(setup):
    root, change, _, project = setup
    req, _, args = _wrapper(setup)
    assert use(root, req, org="acme-sbx", session_id="first", tool_use_id="tool")[0]
    path = approval._dirs(root, "Acme")["base"] / "activity.jsonl"
    path.rename(path.with_suffix(".saved"))
    ok, why = use(root, req, org="acme-sbx", session_id="retry")
    assert not ok and "already used" in why
    assert approval.consumed_for_wrapper(*args, cwd=project)            # the call the gate let through
    assert approval.consumed_for_wrapper(*args, cwd=project) is None
    fresh = grant(root, req)
    assert use(root, req, org="acme-sbx") == (True, fresh["id"])
    assert len(_events(root, change)) == 2


def test_retry_never_duplicates_a_use_id_when_a_line_disagrees(setup, monkeypatch):
    root, change, *_ = setup
    req, _ = granted(*setup)
    original = approval._activity

    def interrupted(dirs, entry):
        original(dirs, {**entry, "session_id": "other"})
        raise OSError("interrupted")

    with monkeypatch.context() as patch:
        patch.setattr(approval, "_activity", interrupted)
        assert not use(root, req, session_id="first")[0]
    ok, why = use(root, req, session_id="retry")
    assert not ok and "used" in why
    assert len(_events(root, change)) == len(_activity(root)) == 1


def test_concurrent_first_uses_have_one_winner(setup):
    root, change, *_ = setup
    req, _ = granted(*setup)
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda i: use(root, req, tool_use_id=str(i)), range(4)))
    assert sum(ok for ok, why in results) == 1
    assert len(_events(root, change)) == len(_activity(root)) == 1


@pytest.mark.parametrize("damage", ["unreadable", "other_use", "other_time"])
def test_uncertain_marker_stays_reserved_and_untouched(setup, monkeypatch, damage):
    root, change, *_ = setup
    req, item = granted(*setup)
    with monkeypatch.context() as patch:
        patch.setattr(approval, "_activity", _full)
        assert not use(root, req)[0]
    marker = approval._dirs(root, "Acme")["consumed"] / item["id"]
    bad = ws._read_json(marker)
    if damage == "other_use":
        bad["use_id"] = "other"
    if damage == "other_time":
        bad["claimed_at"] = None
    marker.write_text("{" if damage == "unreadable" else json.dumps(bad), encoding="utf-8")
    saved = marker.read_bytes()
    ok, why = use(root, req)
    assert not ok and "cannot be ruled out" in why
    assert approval.list_approvals(root, "Acme")[0]["used"]
    assert len(_events(root, change)) == 1 and marker.read_bytes() == saved
    assert not (marker.parent.parent / "activity.jsonl").exists()


def _window(setup):
    root, change, *_ = setup
    req = approval.create_request(root, "Acme", change, "acme-sbx", browser_minutes=10,
                                  purpose="Review the layout for Acme", resolve=ORGS.get)
    return root, change, grant(root, req)


def test_the_browser_window_granted_last_is_used_first(setup, monkeypatch):
    windows = []
    for minute in range(4):
        moment = approval.time.time() + minute
        with monkeypatch.context() as patch:
            patch.setattr(approval.time, "time", lambda: moment)
            windows.append(_window(setup)[2]["id"])
    assert approval.find_browser_approval(setup[0], "Acme", "acme-sbx", config=CONFIG)["id"] == windows[-1]


@pytest.mark.parametrize("where", ["_log_use", "_activity"])
def test_a_browser_window_goes_on_after_an_interrupted_first_use(setup, monkeypatch, where):
    root, change, item = _window(setup)
    with monkeypatch.context() as patch:
        patch.setattr(approval, where, _full)
        with pytest.raises(ws.WorkspaceError, match="nothing ran"):
            approval.note_browser_use(root, "Acme", item, tool_name="first")
    approval.note_browser_use(root, "Acme", item, tool_name="second")
    approval.note_browser_use(root, "Acme", item, tool_name="third")
    assert [(r["action"], r["tool"]) for r in _activity(root)] == [
        ("browser window first use", "first"), ("browser", "second"), ("browser", "third")]
    assert len(_events(root, change)) == 1


def test_previous_legacy_activity_cannot_complete_a_later_attempt(setup):
    root, change, _, project = setup
    req, item, args = _wrapper(setup)
    fields = {key: item.get(key) for key in changes.APPROVAL_EVENT_FIELDS["approval_consume"]}
    fields.update(approval_id=item["id"], session_id=None, tool_use_id=None)
    marker = {"at": item["granted_at"], "session_id": None, "tool_use_id": None}
    path = approval._dirs(root, "Acme")["consumed"] / item["id"]
    changes.append_approval_event(root, "Acme", change, "approval_consume", fields)
    ws._write_json(path, marker, private=True)
    approval.log_activity(root, "Acme", {**marker, "action": "approved write", "org_alias": "acme-sbx",
                                         "command": item["command"], "approval_id": item["id"]})
    assert approval.release_for_retry(*args, cwd=project)
    # Its next attempt stopped at the log: that version took the marker away and left the event.
    changes.append_approval_event(root, "Acme", change, "approval_consume", fields)
    assert approval.consumed_for_wrapper(*args, cwd=project) is None
    assert not use(root, req, org="acme-sbx")[0]
    assert approval.consumed_for_wrapper(*args, cwd=project) is None
    assert len(_events(root, change)) == 2
    assert [row["action"] for row in _activity(root)].count("approved write") == 2


def test_a_repaired_use_stays_used_when_the_log_is_moved_away(setup, monkeypatch):
    root, change, _, project = setup
    req, _, args = _wrapper(setup)
    with monkeypatch.context() as patch:
        patch.setattr(approval, "_activity", _full)
        assert not use(root, req, org="acme-sbx")[0]
    assert not use(root, req, org="acme-sbx")[0]
    path = approval._dirs(root, "Acme")["base"] / "activity.jsonl"
    path.rename(path.with_suffix(".saved"))
    ok, why = use(root, req, org="acme-sbx")
    assert not ok and "already used" in why
    assert approval.consumed_for_wrapper(*args, cwd=project) is None
    assert not approval.release_for_retry(*args, cwd=project)
    assert len(_events(root, change)) == 1


DAMAGED = b'{"at": "2026-12-01T10:00:00+00:00", "action": "browser", "tool{"at": "2026-12-01T10:00:09+00:00"}\n'


@pytest.mark.parametrize("interrupted", [False, True])
def test_a_damaged_line_about_another_call_stops_no_approval(setup, monkeypatch, interrupted):
    root, change, *_ = setup
    path = approval._dirs(root, "Acme")["base"] / "activity.jsonl"
    path.write_bytes(DAMAGED)
    req, first = granted(*setup)
    if interrupted:
        with monkeypatch.context() as patch:
            patch.setattr(approval, "_activity", _full)
            assert not use(root, req)[0]
    else:
        assert use(root, req) == (True, first["id"])
    _, second = granted(*setup)
    assert use(root, req) == (True, second["id"])
    assert len(_events(root, change)) == 2 and path.read_bytes().startswith(DAMAGED)


def test_a_damaged_line_about_this_approval_leaves_its_use_open(setup, monkeypatch):
    root, change, *_ = setup
    req, item = granted(*setup)
    with monkeypatch.context() as patch:
        patch.setattr(approval, "_activity", _full)
        assert not use(root, req)[0]
    path = approval._dirs(root, "Acme")["base"] / "activity.jsonl"
    path.write_bytes(b'{"approval_id": "' + item["id"].encode() + b'", {"action": "x"}\n')
    ok, why = use(root, req)
    assert not ok and "line 1 of activity.jsonl" in why
    assert use(root, req)[0] is False and len(_events(root, change)) == 1


def test_earlier_uses_do_not_read_the_log(setup, monkeypatch):
    root, *_ = setup
    for _ in range(3):
        req, _ = granted(*setup)
        assert use(root, req)[0]
    _, fresh = granted(*setup)
    monkeypatch.setattr(approval, "_logged", lambda *a: pytest.fail("the log was read for a finished use"))
    assert use(root, req) == (True, fresh["id"])


@pytest.mark.parametrize("claimed", [True, False])
def test_the_message_says_whether_the_approval_counts_as_used(setup, monkeypatch, claimed):
    root, *_ = setup
    req, item = granted(*setup)
    with monkeypatch.context() as patch:
        patch.setattr(*((approval, "_log_use", _full) if claimed else (ws, "_write_json", _full)))
        ok, why = use(root, req)
    assert not ok and "nothing ran" in why and ("counts as used now" if claimed else "was not used") in why
    assert approval.list_approvals(root, "Acme")[0]["used"] is claimed
    assert use(root, req)[0] is not claimed


def test_a_backup_made_with_hard_links_stops_no_approval(setup, tmp_path):
    root, *_ = setup
    approval.log_activity(root, "Acme", {"action": "earlier"})
    try:
        (tmp_path / "backup.jsonl").hardlink_to(approval._dirs(root, "Acme")["base"] / "activity.jsonl")
    except (NotImplementedError, OSError):
        pytest.skip("links unavailable")
    req, item = granted(*setup)
    assert use(root, req) == (True, item["id"])


def test_the_files_of_a_wrapper_run_are_read_before_the_lock(setup, monkeypatch):
    from contextlib import contextmanager
    root, _, _, project = setup
    req, _, args = _wrapper(setup)
    assert use(root, req, org="acme-sbx")[0]
    lock, digest, held = approval._use_lock, approval.payload_digest, []

    @contextmanager
    def watched(*a):
        with lock(*a):
            held.append(True)
            yield
            held.pop()

    def read(*a, **kw):
        assert not held
        return digest(*a, **kw)

    monkeypatch.setattr(approval, "_use_lock", watched)
    monkeypatch.setattr(approval, "payload_digest", read)
    assert approval.consumed_for_wrapper(*args, cwd=project)
    assert approval.consumed_for_wrapper(*args, cwd=project) is None
