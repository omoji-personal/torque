"""Exercise platform-specific answers without changing the host of pathlib."""
from datetime import datetime, timezone
import ntpath
import os
from types import SimpleNamespace
from unittest.mock import patch
from uuid import UUID

import pytest

from jsc_qa.dispatcher import DispatchResult
from torque import changes, cli, workspace as ws
from torque.checks import analyzer
from torque.checks.components import Component


@pytest.mark.skipif(os.name == "nt", reason="POSIX directory permissions")
def test_workspace_parents_are_not_group_writable_under_shared_umask(tmp_path):
    existing = tmp_path / "existing"
    existing.mkdir()
    before = existing.stat().st_mode
    previous = os.umask(0o002)
    try:
        root = ws.init_workspace(existing / "new" / "firm", "Acme")
    finally:
        os.umask(previous)
    assert root.stat().st_mode & 0o777 == 0o700
    assert root.parent.stat().st_mode & 0o022 == 0
    assert existing.stat().st_mode == before


@pytest.fixture
def windows_analyzer(monkeypatch):
    monkeypatch.setattr(analyzer, "os", SimpleNamespace(path=ntpath, sep=ntpath.sep, environ={}))
    return analyzer


def test_analyzer_keeps_a_project_at_a_drive_root(windows_analyzer):
    assert windows_analyzer._workspace("D:\\", [r"D:\Classes\Acme.cls"]) == "D:\\"


def test_analyzer_preserves_windows_filenames_in_findings(windows_analyzer):
    root = r"D:\Acme"
    cls = Component("ApexClass", "Beta", root + r"\Classes\Beta.cls")
    bundle = Component("LightningComponentBundle", "BetaUI", root + r"\lwc\BetaUI")
    js = bundle.path + r"\BetaUI.js"

    def report(*args, **kwargs):
        return {"violations": [{"locations": [{"file": f}]} for f in ("classes/BETA.cls", js)]}

    result, findings = windows_analyzer.run("auto", [cls, bundle], root, [], set(), runner=report)
    assert result.violations == 2
    assert [f.path for f in findings] == [cls.path, js]


def test_workflows_list_keeps_the_description_of_a_bom_prefixed_skill(tmp_path, monkeypatch):
    skill = tmp_path / "data/skills/acme/SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_bytes("---\r\ndescription: Read Acmé notes.\r\n---\r\n".encode("utf-8-sig"))
    monkeypatch.setattr(cli, "resources", SimpleNamespace(files=lambda _: tmp_path))
    assert cli._packaged_skills() == {"acme": "Read Acmé notes."}


@pytest.fixture
def coarse_clock(tmp_path, monkeypatch):
    root = ws.init_workspace(tmp_path / "firm", "Acme")
    ws.add_client(root, "Beta")
    change = changes.create_change(root, "Beta", "Draft", "Save a draft")

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 1, 1, tzinfo=timezone.utc)

    monkeypatch.setattr(ws, "datetime", Clock)
    # Reverse lexical order so the random suffix cannot accidentally give the right order.
    for module in (ws, changes):
        ids = (UUID(int=i << 80) for i in range(100, 0, -1))
        monkeypatch.setattr(module, "uuid4", ids.__next__)
    return root, change["id"]


def test_independent_sessions_on_one_clock_tick_show_newest_first(coarse_clock):
    root, _ = coarse_clock
    for summary in ("First", "Second", "Third"):
        ws.add_session(root, "Beta", summary)
    assert [s["summary"] for s in ws.list_sessions(root, "Beta", limit=2)] == ["Third", "Second"]


def test_notes_and_observations_on_one_clock_tick_keep_write_order(coarse_clock):
    root, change = coarse_clock
    changes.add_note(root, "Beta", change, "First", "decision")
    response = DispatchResult("MetaAPI", "FAIL", "Second")
    with patch("jsc_qa.dispatcher.dispatch_meta_api", return_value=response):
        changes.verify_deploy(root, "Beta", change, "synthetic-dev", "0Af000000000001AAA")
    changes.add_note(root, "Beta", change, "Third", "next_step")
    events = changes.get_change(root, "Beta", change)["events"]
    assert [e["summary"] for e in events] == ["First", "Second", "Third"]
