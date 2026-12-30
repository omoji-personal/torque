"""Demo creation and examples when the user's files change."""
import os
from pathlib import Path

import pytest

from torque import demo, engagements, namespaces, workspace as ws


@pytest.mark.skipif(os.name == "nt", reason="POSIX directory permissions")
def test_demo_creates_no_group_writable_directories_under_shared_umask(tmp_path):
    previous = os.umask(0o002)
    try:
        root = Path(demo.create_demo(tmp_path / "practice")["workspace"])
    finally:
        os.umask(previous)
    assert not [p.relative_to(root) for p in root.rglob("*") if p.is_dir() and p.stat().st_mode & 0o022]


def test_failed_demo_leaves_a_replacement_directory_alone(tmp_path, monkeypatch):
    folders = []

    def interrupted(root, *args):
        folders.append(root)
        root.rename(tmp_path / "moved")
        root.mkdir()
        (root / "report.txt").write_text("Acme", encoding="utf-8")
        raise OSError("interrupted")

    monkeypatch.setattr(ws, "init_workspace", interrupted)
    with pytest.raises(OSError, match="interrupted"):
        demo.create_demo(tmp_path / "practice")
    assert (folders[0] / "report.txt").read_text(encoding="utf-8") == "Acme"
    assert not (tmp_path / "practice").exists()


def test_adding_rule_keeps_concurrent_ignore_edits(tmp_path, monkeypatch):
    ignore = tmp_path / ".gitignore"
    ignore.write_bytes(b"/clients/\r\n")
    read = Path.read_text

    def read_then_edit(path, *args, **kw):
        result = read(path, *args, **kw)
        if path == ignore:
            with path.open("ab") as out:
                out.write(b"/reports/\r\n")
        return result

    monkeypatch.setattr(Path, "read_text", read_then_edit)
    engagements.ensure_private_rule(tmp_path)
    assert ignore.read_bytes().startswith(b"/clients/\r\n/reports/\r\n")
    assert engagements.PRIVATE_RULE in read(ignore, encoding="utf-8").splitlines()


def test_unknown_manifest_encoding(tmp_path):
    path = tmp_path / "package.xml"
    path.write_bytes(b'<?xml version="1.0" encoding="utf8x"?><Package/>')
    assert namespaces._manifest_members(path) == []


def test_missing_parent_before_dotdot(tmp_path):
    target = tmp_path / "missing" / ".." / "demo"
    if target.parent.is_dir():
        pytest.skip("platform normalizes the parent on lookup")
    with pytest.raises(ws.WorkspaceError, match="parent"):
        demo.create_demo(target)


def test_demo_distinguishes_payment_criteria_from_batch_origin():
    guide = demo._SCENARIOS["gift-payments"]["walkthrough.md"]
    assert "npe01__Paid__c equals True AND npe01__Payment_Date__c is null" in guide
    assert "fires only on a payment the batch" not in guide
    assert "manual" in guide.lower()


def test_demo_uses_savable_sign_up_statuses():
    guide = demo._SCENARIOS["requirements-to-build"]["walkthrough.md"]
    assert "required, defaults to" in guide
    row = next(line for line in guide.splitlines() if line.startswith("| 4 |"))
    assert "Signed Up" in row and "No-Show" in row


def test_demo_counts_faults_without_assuming_distinct_payments():
    example = demo._SCENARIOS["alert-triage"]
    assert "3 faults" in example["input.md"]
    assert "3 faults" in example["walkthrough.md"] and "3 payments" not in example["walkthrough.md"]
