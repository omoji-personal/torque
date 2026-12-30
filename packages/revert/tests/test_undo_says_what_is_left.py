"""An undo that cannot restore every field says which one, before it runs and after."""
from argparse import Namespace

import pytest

from jsc_revert import org_detect, revert_capabilities as rc, revert_executor, revert_planner as rp

ORG = org_detect.OrgInfo("synthetic", org_detect._pad_to_18("00D000000000001"), "00D000000000001", True,
                         "https://example.org", "https://example.org", "sandbox")


def snapshot(before, after=None, **payload):
    record = {"Id": "001000000000001AAA"}
    return {"snapshot_id": "synthetic-snapshot", "operation_type": "data_record_update", "org": ORG._asdict(),
            "captured_at": "2026-01-02T03:04:05Z", "snapshot_status": "complete",
            "payload": {"object_api_name": "Account", "record_id": record["Id"], "before_row": {**record, **before},
                        "after_row": None if after is None else {**record, **after}, "fields_updated": list(before), **payload}}


@pytest.fixture
def world(tmp_path, monkeypatch):
    from jsc_revert.wrappers import _common as common
    state = Namespace(snap=None, commands=[], returncode=0, now={}, reads=0)

    def record(target, sobject, record_id):
        """The record in the org: as the update left it, plus what someone changed since (state.now)."""
        assert (target, sobject, record_id) == ("synthetic", "Account", "001000000000001AAA")
        state.reads += 1
        if state.now is None:
            return None
        return {**(state.snap["payload"]["after_row"] or {"Id": record_id}), **state.now}
    monkeypatch.setattr("jsc_revert.wrappers.data_update._query_record", record)
    monkeypatch.setattr(org_detect, "resolve_org", lambda alias: ORG)
    for module in (rp, revert_executor):
        monkeypatch.setattr(module.mf, "load_by_id", lambda *a: (tmp_path, state.snap))
    monkeypatch.setattr(common, "connected_approval", lambda *a: (0, None))
    monkeypatch.setattr(common.WrapperContext, "acquire_org_lock",
                        lambda self: setattr(self, "lock_state", {"owner_token": "t"}) or 0)
    monkeypatch.setattr(common.WrapperContext, "ensure_ownership", lambda self: None)
    monkeypatch.setattr(common.WrapperContext, "release_lock", lambda self: None)

    def run(command, **kwargs):
        state.commands.append(command)
        return Namespace(returncode=state.returncode, stdout="", stderr="")
    monkeypatch.setattr(revert_executor.subprocess, "run", run)
    state.undo = lambda snap, force=False: (setattr(state, "snap", snap),
                                            revert_executor.execute_revert("synthetic-snapshot", "synthetic", force, "test"))[1]
    state.preview = lambda snap: (setattr(state, "snap", snap), rp.preview("synthetic-snapshot", "synthetic"))[1]
    return state


@pytest.mark.parametrize("after", [None, {"Name": "New", "Note__c": "added"}])
def test_a_field_that_was_blank_is_named_as_not_restored(world, capsys, after):
    code = world.undo(snapshot({"Name": "Old", "Note__c": None}, after), force=after is None)
    said = capsys.readouterr().err
    assert len(world.commands) == 1 and code == 21
    assert "Note__c" in said.split("Undo written")[1] and "Name" not in said.split("Undo written")[1]


@pytest.mark.parametrize("before,after", [({"Name": "Old"}, {"Name": "New"}),
                                          ({"Name": "Old", "Note__c": None}, {"Name": "New", "Note__c": None}),
                                          ({"Name": "Old", "Note__c": None}, {"Name": "New", "Note__c": ""})])
def test_an_undo_with_nothing_left_over_succeeds(world, capsys, before, after):
    assert world.undo(snapshot(before, after)) == 0 and "Undo written" not in capsys.readouterr().err


def test_a_failed_undo_keeps_its_own_exit_code(world):
    world.returncode = 20
    assert world.undo(snapshot({"Name": "Old"}, {"Name": "New"})) == 20


def test_changed_snapshot_stops_undo(world, tmp_path, monkeypatch, capsys):
    original = snapshot({"Name": "Old"}, {"Name": "New"})
    revised = snapshot({"Name": "Other"}, {"Name": "New"})
    versions = iter([original, revised])
    monkeypatch.setattr(revert_executor.mf, "load_by_id", lambda *args: (tmp_path, next(versions)))
    assert world.undo(original) == revert_executor.EXIT_STALE_BLOCKED
    assert "snapshot changed" in capsys.readouterr().err
    assert not world.commands


@pytest.mark.parametrize("status", [-2, -15, 130, 143, 0xC000013A, -1073741510, None])
def test_interrupted_recovery_needs_inspection(world, capsys, monkeypatch, status):
    if status is None:
        def interrupted(*args, **kwargs):
            raise KeyboardInterrupt
        monkeypatch.setattr(revert_executor.subprocess, "run", interrupted)
    world.returncode = status
    try:
        result = world.undo(snapshot({"Name": "Old"}, {"Name": "New"}))
    except KeyboardInterrupt:
        pytest.fail("the recovery command did not explain the interrupted write")
    assert result == revert_executor.EXIT_POST_FINALIZE_FAILED
    assert "inspect the target before retrying" in capsys.readouterr().err.lower()


UNWRITABLE = [{"Opt_In__c": "True", "Phone": "1"}, {"Opt_In__c": '{"a":1}', "Phone": "1"}, {"Opt_In__c": "O'Brien", "Phone": "1"}]


@pytest.mark.parametrize("before", UNWRITABLE)
def test_a_value_the_cli_cannot_write_is_a_manual_undo_from_the_start(before):
    snap = snapshot(before)
    capabilities = rc.effective_capabilities(snap)
    assert rp.build_revert_command(snap, None) is None and capabilities["automatic_revertible"] is False
    assert "Opt_In__c" in capabilities["manual_recovery_path"] and "Phone" not in capabilities["manual_recovery_path"]
    assert before["Opt_In__c"] not in capabilities["manual_recovery_path"].replace("true, false", "")


@pytest.mark.parametrize("before", UNWRITABLE)
@pytest.mark.parametrize("force", [False, True])
def test_the_refusal_names_the_field(world, capsys, before, force):
    assert world.undo(snapshot(before), force) == 51 and world.commands == []
    assert "Opt_In__c" in capsys.readouterr().err
    world.preview(snapshot(before))
    out = capsys.readouterr().out
    assert "Opt_In__c" in out and "NOT automatically revertible" in out


def test_a_checkbox_is_still_restored_automatically():
    snap = snapshot({"Active__c": True, "Phone": "1"})
    assert rc.effective_capabilities(snap)["automatic_revertible"] is True and rp.build_revert_command(snap, None)


def test_the_preview_points_to_the_command_that_checks_first(world, capsys, monkeypatch):
    """The restore line alone overrides the CLI's own conflict stop; only `torque recover run` looks for later changes."""
    snap = {**snapshot({"Name": "Old"}), "operation_type": "deploy_metadata"}
    monkeypatch.setattr(rc, "effective_capabilities", lambda m: {"automatic_revertible": True})
    monkeypatch.setattr(rp, "build_revert_command", lambda m, d: ["jsc", "deploy", "--ignore-conflicts"])
    monkeypatch.setattr(rp.stale_detector, "classify_metadata_drift", lambda *a: [])
    world.preview(snap)
    out = capsys.readouterr().out
    from jsc_revert.cli import build_parser
    # The guides teach `torque`; `jsc` is the older name of this part.
    shown = next(line for line in out.splitlines() if "To undo: torque recover run " in line).split("recover run ", 1)[1]
    assert "--workspace" in shown and "--client" in shown and "jsc revert" not in out
    args = build_parser().parse_args(["revert", "exec", *shown.split("  ")[0].split()])
    assert (args.snapshot_id, args.org, args.func.__name__) == ("synthetic-snapshot", "synthetic", "cmd_revert")
    assert "Do not run" in out


UPDATED = ({"Name": "Old", "Phone": "1", "Note__c": None}, {"Name": "New", "Phone": "2", "Note__c": "n", "Fax": "3"})


@pytest.mark.parametrize("now,named", [({"Name": "Their name"}, "Name"), ({"Phone": None}, "Phone"), ({"Phone": "02"}, "Phone")])
def test_a_later_edit_of_the_same_field_stops_the_undo(world, capsys, now, named):
    world.now = now
    assert world.undo(snapshot(*UPDATED)) == 50 and world.commands == []
    said = capsys.readouterr().err
    assert named in said and "--force" in said and "Their name" not in said
    assert world.undo(snapshot(*UPDATED), force=True) == 21 and len(world.commands) == 1


@pytest.mark.parametrize("now", [{}, {"Fax": "changed"}, {"LastModifiedDate": "2026-02-02"}, {"Note__c": "their note"}])
def test_an_edit_the_undo_does_not_touch_does_not_stop_it(world, now):
    world.now = now
    assert world.undo(snapshot(*UPDATED)) == 21 and len(world.commands) == 1


@pytest.mark.parametrize("force", [False, True])
def test_a_record_that_cannot_be_read_now_is_not_overwritten(world, capsys, force):
    world.now = None
    assert world.undo(snapshot(*UPDATED), force) == 50 and world.commands == []
    assert "could not be read" in capsys.readouterr().err


def test_without_a_reading_after_the_update_only_force_goes_on(world, capsys):
    assert world.undo(snapshot({"Name": "Old"})) == 50 and world.commands == []
    assert "--force" in capsys.readouterr().err
    assert world.undo(snapshot({"Name": "Old"}), force=True) == 0 and len(world.commands) == 1


@pytest.mark.parametrize("status", ["failed", "abandoned"])
def test_a_failed_or_discarded_change_is_not_undone(world, capsys, status):
    snap = {**snapshot(*UPDATED), "snapshot_status": status}
    assert world.undo(snap) == 51 and world.commands == [] and world.reads == 0
    assert status in capsys.readouterr().err
    world.preview(snap)
    assert f"will refuse" in capsys.readouterr().out
    assert world.undo(snap, force=True) == 21 and len(world.commands) == 1


def test_the_preview_says_that_a_later_edit_is_in_the_way(world, capsys):
    world.now = {"Name": "Their name"}
    world.preview(snapshot(*UPDATED))
    out = capsys.readouterr().out
    assert "Name" in out.split("Changed since")[1] and "will refuse" in out and "Their name" not in out


@pytest.mark.parametrize("code", [21, 30])
def test_a_blank_field_is_named_also_when_the_undo_ends_another_way(world, capsys, code):
    """21: the record did not keep a value; 30: it could not be read after the undo."""
    world.returncode = code
    assert world.undo(snapshot(*UPDATED)) == code
    said = capsys.readouterr().err.split("Undo written, except for" if code == 21 else "Undo sent, except for")[1]
    assert "Note__c" in said and "Name" not in said


def test_the_preview_names_the_blank_field_too(world, capsys):
    world.preview(snapshot(*UPDATED))
    line = next(row for row in capsys.readouterr().out.splitlines() if "Note__c" in row)
    assert "blank before" in line and "by hand" in line


@pytest.mark.parametrize("now", [{"Name": "Old"}, {"Name": "Old", "Phone": "1"}])
def test_a_field_that_already_holds_its_old_value_is_not_in_the_way(world, now):
    """Put back by hand, or by an undo whose answer was lost."""
    world.now = now
    assert world.undo(snapshot(*UPDATED)) == 21 and len(world.commands) == 1


def test_missing_after_field_is_named_in_preview_and_undo(world, capsys):
    snap = snapshot({"Phone": "123", "Name": "Acme"}, {"Name": "Beta"})
    world.now = {"Phone": None, "Name": "Later"}
    world.preview(snap)
    text = capsys.readouterr().out
    assert "Phone" in text and "after" in text.lower() and "Changed since" in text
    assert world.undo(snap) == 50 and not world.commands
    warning = capsys.readouterr().err
    assert "Phone" in warning and "Name" in warning and "123" not in warning
    assert world.undo(snap, force=True) == 0 and len(world.commands) == 1


def test_unknown_after_field_does_not_count_as_a_known_blank(world, capsys):
    world.now = {"Phone": None}
    assert world.undo(snapshot({"Phone": "123"}, {})) == 50 and not world.commands
    assert "Phone" in capsys.readouterr().err
    assert world.undo(snapshot({"Phone": "123"}, {"phone": None})) == 0


@pytest.mark.parametrize("current", [{}, None])
def test_missing_after_field_is_named_even_when_the_current_read_fails(world, capsys, current):
    world.now = current
    assert world.undo(snapshot({"Phone": "123"}, {}), force=True) == 50 and not world.commands
    message = capsys.readouterr().err
    assert "Phone" in message and "after" in message and "123" not in message


def test_undo_keeps_private_values_in_the_child_command(world, capsys):
    snap = snapshot({"Name": "Acme confidential"}, {"Name": "Beta"})
    snap["invoking_intent"] = {"reason": "Acme confidential reason"}
    world.preview(snap)
    world.snap = snap
    assert revert_executor.execute_revert(snap["snapshot_id"], "synthetic", reason="Acme confidential reason") == 0
    output = capsys.readouterr()
    assert "Acme confidential" not in output.out + output.err
    command, = world.commands
    assert command[command.index("--values") + 1] == "Name='Acme confidential'"
    assert command[command.index("--invoking-intent") + 1] == "Acme confidential reason"


def test_undo_timeout_keeps_partial_output_private(world, monkeypatch, capsys):
    import subprocess

    def interrupted(cmd, **kwargs):
        raise subprocess.TimeoutExpired(cmd, 1, output=b"acme private", stderr=b"beta private")

    monkeypatch.setattr(revert_executor.subprocess, "run", interrupted)
    assert world.undo(snapshot({"Name": "Old"}, {"Name": "New"})) != 0
    message = capsys.readouterr().err
    assert "acme private" not in message and "beta private" not in message
    assert "partial stdout" not in message and "partial stderr" not in message and "before retrying" in message


def test_corrupt_after_row_cannot_start_an_undo(world):
    snap = snapshot({"Name": "Acme", "Phone": None})
    snap["payload"]["after_row"] = ["unreadable"]
    assert world.undo(snap, force=True) != 0
    assert world.commands == []


def test_undo_cannot_overtake_a_discard_before_it_gets_the_lease(world, monkeypatch, tmp_path):
    snap = snapshot({"Name": "Acme"}, {"Name": "Beta"})
    reads = iter([snap, dict(snap, snapshot_status="abandoned")])
    monkeypatch.setattr(rp.mf, "load_by_id", lambda *_: (tmp_path, next(reads)))
    assert world.undo(snap) != 0
    assert not world.commands


def test_a_relabelled_update_cannot_be_undone_with_delete(world):
    snap = dict(snapshot({"Name": "Acme"}, {"Name": "Beta"}), operation_type="data_record_create")
    assert world.undo(snap, force=True) != 0
    assert not world.commands


def test_a_boolean_in_a_damaged_after_row_does_not_hide_a_later_number(world):
    world.now = {"Count__c": 1}
    assert world.undo(snapshot({"Count__c": 2}, {"Count__c": True})) == 50
    assert not world.commands


@pytest.mark.parametrize("side", ["after", "live"])
def test_ambiguous_field_case_blocks_a_write(world, side):
    state = snapshot({"Name": "before"}, {"Name": "acme"})
    if side == "after":
        state["payload"]["after_row"]["name"] = "beta"
    else:
        world.now = {"Name": "beta", "name": "acme"}
    assert world.undo(state, force=True) in (50, 51)
    assert not world.commands


STAMP = {"SystemModstamp": "2026-01-02T03:04:06.000+0000"}     # every record an org returns has one


def created_snapshot(after):
    snap = dict(snapshot({}, after), operation_type="data_record_create")
    snap["payload"]["before_row"] = None
    return snap


def test_undo_of_creation_checks_for_later_edits_before_deleting(world, capsys):
    snap = created_snapshot({"Name": "Acme", "Note__c": None, **STAMP})
    world.now = {"Note__c": "private beta"}
    assert world.preview(snap) == 0
    preview = capsys.readouterr().out
    assert world.undo(snap) == 50
    assert "--force" in preview and "changed since creation" in preview and "private beta" not in preview
    error = capsys.readouterr().err
    assert not world.commands and "changed since creation" in error and "private beta" not in error
    assert world.undo(snap, force=True) == 0
    assert len(world.commands) == 1 and "delete" in world.commands[0]


def test_undo_of_creation_accepts_an_unchanged_record(world):
    snap = created_snapshot({"Name": "Acme", **STAMP, "attributes": {"type": "Account"}})
    world.now = {"attributes": {"type": "Account", "url": "https://example.com"}}
    assert world.undo(snap) == 0
    assert len(world.commands) == 1 and world.reads == 1


@pytest.mark.parametrize("after", [None, {}])
def test_creation_saved_with_just_an_id_requires_review_before_deletion(world, after):
    snap = created_snapshot(after)
    assert world.undo(snap) == 50
    assert not world.commands
    assert world.undo(snap, force=True) == 0
    assert len(world.commands) == 1


@pytest.mark.parametrize("after", [None, {"Name": "Acme"}])
def test_undo_of_creation_stops_if_the_live_record_is_unknown(world, after):
    world.now = None
    assert world.undo(created_snapshot(after), force=True) == 50
    assert not world.commands


def test_creation_recovery_names_the_saved_id():
    advice = rc.effective_capabilities(created_snapshot({"Name": "Acme"}))["manual_recovery_path"]
    assert "payload.record_id" in advice and "payload.records.created" not in advice


@pytest.mark.parametrize("operation,key", [("org_assign_permset", "created_psa_ids"),
                                           ("org_assign_permsetlicense", "created_psl_ids")])
def test_manual_assignment_recovery_targets_the_original_org(operation, key):
    advice = rc.compute_revertibility(operation, {key: ["0Pa000000000001"]})["manual_recovery_path"]
    assert "--target-org" in advice and key in advice


@pytest.mark.parametrize("mode,before,command", [
    ("soft", None, ""), ("soft", {}, ""), ("unknown", {"Name": "Acme"}, ""),
    (None, {"Name": "Acme"}, ""), ("soft", {"Name": "Acme"}, "data delete --use-tooling-api"),
])
def test_loaded_delete_without_an_undelete_plan_does_not_promise_one(mode, before, command, tmp_path):
    snap = dict(snapshot({}, delete_mode=mode), operation_type="data_record_delete", wrapper_command=command)
    snap["payload"]["before_row"] = before
    assert rp.build_revert_command(snap, tmp_path) is None
    caps = rc.effective_capabilities(snap)
    assert caps["automatic_revertible"] is False
    assert "created records" not in caps["manual_recovery_path"]


@pytest.mark.parametrize("stamp", [STAMP, {}])
def test_incomplete_create_readback_cannot_rule_out_later_edits(world, capsys, stamp):
    snap = created_snapshot({"Name": "Acme", **stamp})
    snap["payload"]["after_row_capture_status"] = "not_captured"
    assert world.undo(snap) == 50
    assert "saved row after creation has no reliable modification reference" in capsys.readouterr().err
    assert not world.commands


def test_creation_undo_checks_newly_populated_fields(world, capsys):
    world.now = {"Note__c": "private beta"}
    assert world.undo(created_snapshot({"Name": "Acme", **STAMP})) == 50
    error = capsys.readouterr().err
    assert not world.commands and "changed since creation" in error and "private beta" not in error


@pytest.mark.parametrize("broken", [False, True])
def test_preview_keeps_a_damaged_recovery_flag_private(world, capsys, broken):
    snap = snapshot({"Name": "Acme"}, {"Name": "Beta"})
    snap["revert_capabilities"] = {"automatic_revertible": "acme private note"}
    if broken:
        snap["operation_type"] = "deploy_metadata"
        snap["payload"] = {"files": [{"before_state": "absent", "fullName": None}]}
    assert world.preview(snap) == 0
    output = capsys.readouterr().out
    assert "acme private note" not in output
    assert "predates" not in output and "recomputed" in output
    assert "acme private note" not in str(rc.effective_capabilities(snap))


@pytest.mark.parametrize("flag", [True, False, "best-effort"])
def test_preview_can_still_show_recognized_old_capabilities(world, capsys, flag):
    snap = snapshot({"Name": "Acme"}, {"Name": "Beta"})
    snap["revert_capabilities"] = {"automatic_revertible": flag}
    assert world.preview(snap) == 0
    output = capsys.readouterr().out
    assert ("stored: " + str(flag) in output) is (flag is not True)


def test_recovery_advice_does_not_repeat_a_private_evaluation_error(monkeypatch):
    def unreadable(*args):
        raise ValueError("acme private note")

    monkeypatch.setattr(rc, "compute_revertibility", unreadable)
    advice = rc.effective_capabilities(snapshot({"Name": "Acme"}))
    assert advice["automatic_revertible"] is False
    assert "ValueError" in advice["manual_recovery_path"]
    assert "acme private note" not in str(advice)


@pytest.mark.parametrize("reply", [
    '{"result":{"success":true,"id":"001000000000002"}}',
    '{"result":{"success":false,"id":"001000000000001"}}',
    '{"result":{"success":"false","id":"001000000000001"}}',
    '{"status":1,"result":{"id":"001000000000001"}}',
    '{"result":{"id":"001000000000002","id":"001000000000001"}}',
    '{"result":{"id":"001000000000001","errors":["acme private"]}}',
    'acme private',
])
def test_undo_checks_the_creation_reply_even_after_an_interruption(tmp_path, world, capsys, reply):
    (tmp_path / "underlying-result.json").write_text(reply, encoding="utf-8")
    snap = created_snapshot(None)
    assert world.undo(snap, force=True) != 0
    assert not world.commands
    world.preview(snap)
    output = capsys.readouterr()
    assert "To undo:" not in output.out and "acme private" not in output.out + output.err
    assert "underlying-result.json" in output.out + output.err


@pytest.mark.parametrize("returned", ["001000000000001", "001000000000001AAA"])
def test_a_matching_old_creation_result_is_still_usable(tmp_path, world, returned):
    import json
    (tmp_path / "underlying-result.json").write_text(json.dumps({"result": {"id": returned}}), encoding="utf-8")
    assert world.undo(created_snapshot({"Name": "Acme", **STAMP})) == 0
    assert len(world.commands) == 1


def test_creation_result_is_checked_again_after_reading_the_record(tmp_path, world, monkeypatch, capsys):
    path = tmp_path / "underlying-result.json"
    path.write_text('{"result":{"id":"001000000000001"}}', encoding="utf-8")

    def another_window(target, sobject, record_id):
        assert (target, sobject, record_id) == ("synthetic", "Account", "001000000000001AAA")
        path.write_text('{"result":{"id":"001000000000002"}}', encoding="utf-8")
        return {"Id": "001000000000001AAA", "Name": "Acme", **STAMP}

    monkeypatch.setattr("jsc_revert.wrappers.data_update._query_record", another_window)
    assert world.undo(created_snapshot({"Name": "Acme", **STAMP})) == revert_executor.EXIT_STALE_BLOCKED
    assert "Check underlying-result.json again" in capsys.readouterr().err
    assert not world.commands


def test_undo_of_creation_respects_the_original_object(world):
    snap = created_snapshot(None)
    snap["wrapper_command"] = "jsc data create -o acme --sobject Contact --values 'Name=Acme'"
    assert world.undo(snap, force=True) != 0
    assert not world.commands


def test_creation_preview_does_not_promise_an_undo_with_an_unconfirmed_target(tmp_path, world, capsys):
    (tmp_path / "underlying-result.json").write_text('{"result":{"id":"001000000000002"}}', encoding="utf-8")
    assert world.preview(created_snapshot(None)) == 0
    output = capsys.readouterr().out
    assert "automatic_revertible:  False" in output and "underlying-result.json" in output


def test_missing_recorded_creation_reply_blocks_a_delete(tmp_path, world):
    snap = created_snapshot({"Name": "Acme"})
    snap["phases"] = {"underlying_command": {"raw_artifact_paths": ["acme/underlying-result.json"]}}
    assert world.undo(snap, force=True) != 0
    assert not world.commands
