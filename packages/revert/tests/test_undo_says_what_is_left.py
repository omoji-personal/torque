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
