"""Restore existing versions only, checking the complete deployment before writing."""
import json
import subprocess
import sys

import pytest

from jsc_revert import manifest, revert_executor, revert_planner
from packages.revert.tests.test_metadata_capture import NEW, OLD, field, sf


FLOW = "Flow:Review"
PRIOR = {OLD: field("First__c", "Original"), FLOW: ("flows/Review.flow-meta.xml", "<Flow/>")}
ERROR = "Cannot restore First__c because Tier__c depends on it."


@pytest.fixture
def mixed(sf, monkeypatch, capsys):
    # A retrieve can include the parent and another field as context.
    sf.before = {**PRIOR, NEW: None, "CustomField:Acme__c.Other__c": field("Other__c", "Other"),
                 "CustomObject:Acme__c": ("objects/Acme__c/Acme__c.object-meta.xml", "<CustomObject/>")}
    sf.after = {OLD: field("First__c", "Deployed"),
                FLOW: (PRIOR[FLOW][0], "<Flow><reference>Acme__c.Tier__c</reference></Flow>"),
                NEW: (field("Tier__c", "")[0], "<CustomField><formula>First__c</formula></CustomField>")}
    assert sf.deploy(OLD, FLOW, NEW) == 0
    capsys.readouterr()
    sf.commands = []
    sf.refusal = ""
    run = subprocess.run

    def child(command, **kwargs):
        args = command[len(revert_planner._jsc_command()):]
        sf.commands.append(args)
        assert args[0] == "deploy"
        assert not {"--metadata", "--manifest", "--pre-destructive-changes", "--post-destructive-changes"} & set(args)
        files = [args[i+1] for i, arg in enumerate(args) if arg == "--source-dir"]
        before = sf.folder / "metadata-before"
        assert sorted(files) == sorted(str(before / path) for path, _ in PRIOR.values())
        # Run the real child wrapper, including staging and error handling. Only sf is a stand-in.
        script = """
import json, sys
from pathlib import Path
from jsc_revert import cli, manifest, org_detect
from jsc_revert.wrappers import _common
org_detect.resolve_org = lambda *a, **kw: org_detect.OrgInfo(**json.loads(sys.argv[1]))
manifest.get_sf_cli_version = lambda: "offline"
def submit(command, *, cwd, **kwargs):
    assert command[1:4] == ["project", "deploy", "start"]
    assert command[command.index("--source-dir") + 1] == "force-app"
    root = Path(cwd) / "force-app"
    files = {p.relative_to(root).as_posix(): p.read_text(encoding="utf-8") for p in root.rglob("*") if p.is_file()}
    assert files == json.loads(sys.argv[2])
    print("Submitted only the prior versions")
    result = {"id": "0Af000000000002AAA", "done": True, "success": True, "status": "Succeeded"}
    if sys.argv[3]:
        result.update(status="Failed", success=False, details={"componentFailures": [{"problem": sys.argv[3]}]})
    return int(bool(sys.argv[3])), json.dumps({"result": result}), ""
_common.run_sf_subprocess = submit
sys.exit(cli.main(sys.argv[4:]))
"""
        argv = [sys.executable, "-B", "-c", script, json.dumps(sf.org._asdict()),
                json.dumps(dict(PRIOR.values())), sf.refusal, *args]
        return run(revert_executor._direct_interpreter(argv, kwargs["env"]), **kwargs)

    monkeypatch.setattr(subprocess, "run", child)
    return sf


def check_notice(text):
    assert NEW in text and "stay" in text.lower() and "by hand" in text.lower()


@pytest.mark.parametrize("refused", [False, True])
def test_mixed_undo_sends_only_the_two_prior_versions_and_reports_what_stays(mixed, capsys, refused):
    if refused:
        mixed.refusal = ERROR
    code = mixed.recover("run")
    output = capsys.readouterr()
    assert code == (20 if refused else 21), output.err
    assert len(mixed.commands) == 1 and "Submitted only the prior versions" in output.out
    assert set(mixed.reads[-1]) == {OLD, FLOW, NEW}
    before, after = output.err.split("Executing revert:", 1)
    check_notice(before)
    check_notice(after)
    if refused:
        assert ERROR in after and "Undo written" not in after
    else:
        assert NEW in after.split("Undo written, except for ")[1]


def test_preview_and_listing_explain_partial_recovery(mixed, capsys):
    assert mixed.snap["revert_capabilities"]["automatic_revertible"] == "best-effort"
    assert mixed.recover("show") == 0
    listing = capsys.readouterr().out
    check_notice(listing)
    assert "auto-revert=?" in listing and "metadata-before" in listing
    assert mixed.recover("preview") == 0
    preview = capsys.readouterr().out
    check_notice(preview)
    assert "best-effort" in preview and "present_same: 3" in preview and "Not undone: " + NEW in preview
    command = next(line for line in preview.splitlines() if "It runs:" in line)
    assert command.count("--source-dir") == 2 and "Tier__c" not in command and "Other__c" not in command
    assert not mixed.commands


@pytest.mark.parametrize("which", [OLD, FLOW, NEW])
def test_a_later_change_stops_the_restore(mixed, which):
    path, text = mixed.after[which]
    mixed.after[which] = path, text + "<!--later-->"
    assert mixed.recover("run") == 50
    assert set(mixed.reads[-1]) == {OLD, FLOW, NEW}
    assert not mixed.commands


@pytest.mark.parametrize("which", [OLD, NEW])
@pytest.mark.parametrize("damage", ["legacy", "missing", "unknown", "checksum", "duplicate", "unreadable", "omitted"])
def test_incomplete_mixed_evidence_never_runs_even_with_force(mixed, which, damage):
    payload = mixed.snap["payload"]
    rows = payload["after_state"]
    row = next(r for r in rows if r["fullName"] == which.split(":")[1])
    if damage == "legacy":
        del payload["after_state"]
    elif damage == "missing":
        rows.remove(row)
    elif damage == "unknown":
        row["state"] = "unknown"
    elif damage == "checksum":
        row["checksum"] = None
    elif damage == "duplicate":
        rows.append(dict(row, type="customfield"))
    elif damage == "unreadable":
        mixed.after[which] = ("unknown.xml", "<Unknown/>")
    else:
        del mixed.after[which]
    manifest.save(mixed.folder, mixed.snap)
    assert mixed.recover("run", "--force") in (50, 51)
    assert not mixed.commands


def test_saved_retrieve_must_agree_that_the_new_component_was_absent(mixed):
    path = mixed.folder / "metadata-before" / ".retrieve-result.json"
    raw = json.loads(path.read_bytes())
    raw["result"]["files"] = [r for r in raw["result"]["files"] if r["state"] != "Failed"]
    path.write_text(json.dumps(raw), encoding="utf-8")
    assert mixed.recover("run", "--force") == 51
    assert not mixed.commands


@pytest.mark.parametrize("which", [OLD, NEW])
@pytest.mark.parametrize("when", ["after", "now"])
def test_a_missing_component_cannot_be_forced_into_a_mixed_restore(mixed, capsys, which, when):
    if when == "after":
        row = next(row for row in mixed.snap["payload"]["after_state"] if row["fullName"] == which.split(":")[1])
        row.update(state="absent", checksum=None)
        manifest.save(mixed.folder, mixed.snap)
    else:
        mixed.after[which] = None
        assert mixed.recover("preview") == 0
        assert "even with --force" in capsys.readouterr().out
    assert mixed.recover("run", "--force") in (50, 51)
    assert not mixed.commands


@pytest.mark.parametrize("readiness", ["unknown", "in_flight", "damaged"])
def test_mixed_undo_cannot_override_uncertain_capture(mixed, readiness):
    mixed.snap["payload"]["recovery_readiness"] = readiness
    manifest.save(mixed.folder, mixed.snap)
    assert mixed.recover("run", "--force") in (50, 51)
    assert not mixed.commands


def test_mixed_undo_checks_saved_bytes_again_after_the_org_read(mixed, monkeypatch):
    from jsc_revert import snapshot_pre

    retrieve = snapshot_pre.run_pre_snapshot_retrieve

    def read(*args, **kwargs):
        result = retrieve(*args, **kwargs)
        path = mixed.folder / "metadata-before" / PRIOR[FLOW][0]
        path.write_text("<Flow><label>Other</label></Flow>", encoding="utf-8")
        return result

    monkeypatch.setattr(snapshot_pre, "run_pre_snapshot_retrieve", read)
    assert mixed.recover("run", "--force") == 50
    assert not mixed.commands


@pytest.mark.parametrize("code,verb", [(21, "written"), (30, "sent")])
def test_mixed_undo_preserves_a_partial_child_result(mixed, monkeypatch, capsys, code, verb):
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: subprocess.CompletedProcess([], code, "", ""))
    assert mixed.recover("run") == code
    message = capsys.readouterr().err.split(f"Undo {verb}, except for ")[1]
    check_notice(message)
    assert OLD not in message and FLOW not in message


def test_legacy_mixed_snapshot_points_to_the_backup_without_promising_a_forced_restore(mixed, capsys):
    del mixed.snap["payload"]["after_state"]
    manifest.save(mixed.folder, mixed.snap)
    assert mixed.recover("run") == 51
    message = capsys.readouterr().err
    assert all(value in message for value in (OLD, FLOW, NEW, "metadata-before", "by hand"))
    assert "re-run with --force" not in message
    assert not mixed.commands
