"""The reporting step must keep the command result on a redirected Windows console."""
import io
from contextlib import redirect_stdout
from types import SimpleNamespace

import pytest


@pytest.fixture(params=["cp1252", "utf-8"])
def output(request):
    with io.TextIOWrapper(io.BytesIO(), encoding=request.param, write_through=True) as stream:
        yield stream


@pytest.mark.parametrize("status,code", [("PASS", 0), ("FAIL", 1), ("MANUAL_REQUIRED", 3)])
def test_qa_verdict_reaches_the_console(output, monkeypatch, status, code):
    from jsc_qa import cli, dispatcher

    row = {"id": "A3", "name": "Acmé 東京", "surfaces": {"MetaAPI": "required_automated"}}
    monkeypatch.setattr(cli.router, "load_router", lambda: {"change_types": [row]})
    monkeypatch.setattr(cli, "_is_production_alias", lambda _: False)
    result = dispatcher.DispatchResult("MetaAPI", status, "Acme", invocation_command="example")
    monkeypatch.setattr(dispatcher, "dispatch_surface", lambda *a, **kw: result)
    with redirect_stdout(output):
        assert cli.main(["run", "A3", "--org", "acme"]) == code
    shown = output.buffer.getvalue().decode(output.encoding)
    assert "Acmé" in shown and "VERDICT:" in shown and status in shown
    if output.encoding == "utf-8":
        assert "→ example" in shown


def test_meeting_summary_does_not_interrupt_publication(tmp_path, output, monkeypatch):
    from meeting_processor import cli
    from meeting_processor.extract_frames import ExtractionResult

    video = tmp_path / "東京.mp4"
    video.touch()
    monkeypatch.setattr(cli.shutil, "which", lambda name: name)
    monkeypatch.setattr(cli, "extract_frames", lambda **kw: ExtractionResult())
    monkeypatch.setattr(cli.subprocess, "run", lambda *a, **kw: SimpleNamespace(stdout=""))
    destination = tmp_path / "東京"
    with redirect_stdout(output):
        assert cli.main(["--video", str(video), "--output", str(destination)]) == 0
    assert b"kept 0" in output.buffer.getvalue() and (destination / "timeline.json").is_file()


@pytest.mark.parametrize("nested", [False, True])
def test_draft_path_cannot_interrupt_generation(tmp_path, output, nested):
    from jsc_probes import cli

    source = tmp_path / "Acme.cls"
    source.write_text("public class Acme { public static void run() {} }", encoding="utf-8")
    target = tmp_path / "東京"
    args = ["--target-class", str(source)]
    if nested:
        (tmp_path / "東京").mkdir()
        (tmp_path / "東京/Old.cls").touch()
        args = ["--target-dir", str(tmp_path)]
        target = tmp_path / "out"
    with redirect_stdout(output):
        assert cli.main([*args, "--output", str(target)]) == 0
    assert (target / "AcmeAdversarialTest.cls").is_file()
    assert b"AcmeAdversarialTest.cls" in output.buffer.getvalue() and b"Coverage:" in output.buffer.getvalue()


def test_browser_step_report_is_complete(output):
    from jsc_browser_tests import cli, runner

    step = runner.StepResult("Save", "FAIL", "USER_FIDELITY", detail="Acmé 東京")
    with redirect_stdout(output):
        cli._print_flow_result(runner.FlowResult("acme", "admin", "acme", "FAIL", steps=[step]))
    shown = output.buffer.getvalue().decode(output.encoding)
    assert "Save: FAIL" in shown and "Acmé" in shown
    if output.encoding == "utf-8":
        assert "✗" in shown and "東京" in shown
    else:
        assert "[-]" in shown and r"\u6771\u4eac" in shown


@pytest.mark.parametrize("ready", [True, False, None])
def test_recovery_listing_and_manual_warning(output, monkeypatch, tmp_path, ready):
    from jsc_revert import cli, manifest, revert_capabilities, revert_planner

    org = SimpleNamespace(alias="acme-東京", org_id_short="00D000000000001", org_id_18="00D000000000001EAA",
                          detected_org_type="sandbox", is_sandbox=True)
    snap = {"snapshot_id": "acme", "operation_type": "data_record_update", "org": vars(org), "payload": {}}
    monkeypatch.setattr(cli.org_detect, "resolve_org", lambda _: org)
    monkeypatch.setattr(manifest, "list_snapshots", lambda *a, **kw: [] if ready is None else [(tmp_path, snap)])
    monkeypatch.setattr(manifest, "load_by_id", lambda *a: (tmp_path, snap))
    monkeypatch.setattr(revert_capabilities, "effective_capabilities", lambda _: {
        "automatic_revertible": ready, "manual_recovery_path": "Check 東京", "side_effects_warning": ["Review 東京"]})
    with redirect_stdout(output):
        if ready is None:
            assert cli.cmd_revert_show(SimpleNamespace(org=org.alias, limit=1)) == 0
            assert b"No snapshots" in output.buffer.getvalue()
        elif ready:
            assert cli.cmd_revert_show(SimpleNamespace(org=org.alias, limit=1)) == 0
            assert b"auto-revert=" in output.buffer.getvalue() and b"auto-revert=?" not in output.buffer.getvalue()
            monkeypatch.setattr(revert_planner, "build_revert_command", lambda *a: ["example", org.alias])
            monkeypatch.setattr(revert_planner.stale_detector, "record_changes", lambda *a: (False, ""))
            assert revert_planner.preview("acme", org.alias) == 0
            assert b"It runs: example acme-" in output.buffer.getvalue()
        else:
            assert revert_planner.preview("acme", org.alias) == 0
            assert b"Check" in output.buffer.getvalue() and b"Review" in output.buffer.getvalue()
            assert b"NOT automatically revertible" in output.buffer.getvalue()
