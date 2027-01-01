"""V2-5: `approval.delegated_path_patterns`, the expansion the trace test in
tests/test_delegated_reads.py checks a delegated grant against. That trace test
skips inside an AI session; this one does not, so the expansion itself (and in
particular that `{cwd_parent}` names only the folders on the way to the working
folder, never a sibling or anything below another folder) is proven everywhere."""
import fnmatch
import os
from pathlib import Path

from torque import approval


def matches(path, patterns):
    return any(fnmatch.fnmatch(path, p) for p in patterns)


def test_cwd_parent_expands_to_each_folder_on_the_way_to_the_working_folder():
    reads, writes = approval.delegated_path_patterns("acme", "clients/acme/cases/ax-01")
    for folder in ("clients", "clients/acme", "clients/acme/cases", "clients/acme/cases/ax-01"):
        assert folder in reads
    assert "{cwd_parent}" in approval.DELEGATED_READS
    assert not any("{" in p for p in reads + writes)
    assert writes == ["clients/acme/approvals/granted/*", "clients/acme/approvals/denied/*"]


def test_cwd_parent_names_no_sibling_and_nothing_inside_a_parent():
    reads, _ = approval.delegated_path_patterns("acme", "clients/acme/cases/ax-01")
    assert matches("clients/acme/cases", reads)
    assert not matches("clients/acme/cases/ax-02", reads)
    assert not matches("clients/acme/cases/notes.txt", reads)
    assert not matches("clients/acme/cases/ax-01-other", reads)
    assert matches("clients/acme/cases/ax-01/force-app/main/default/flows/x.flow-meta.xml", reads)


def test_above_the_working_folder_two_names_are_looked_up_and_nothing_is_opened(tmp_path, monkeypatch):
    """The nearest sfdx-project.json and .forceignore at or above the working folder decide what the CLI sends."""
    cwd = tmp_path / "clients/acme/cases/ax-01"
    cwd.mkdir(parents=True)
    (cwd / "flow.xml").write_text("x", encoding="utf-8")
    looked, opened = set(), set()
    # On Windows os.path.lexists asks the system itself, not through os.lstat.
    for module, name in ((os, "lstat"), (os.path, "lexists")):
        monkeypatch.setattr(module, name, lambda path, *a, f=getattr(module, name), **k: (looked.add(str(path)),
                                                                                         f(path, *a, **k))[1])
    for name in ("listdir", "scandir"):
        monkeypatch.setattr(os, name, lambda path=".", f=getattr(os, name): (opened.add(str(path)), f(path))[1])
    argv = ["sf", "project", "deploy", "start", "-d", "flow.xml", "--target-org", "acme-dev"]
    assert approval.payload_root_problems(argv, cwd) == [] and approval.payload_digest(argv, cwd)[1] == 1
    reads, _ = approval.delegated_path_patterns("acme", "clients/acme/cases/ax-01")
    inside = {Path(p).relative_to(tmp_path).as_posix() for p in looked if p.startswith(str(tmp_path) + os.sep)}
    assert "clients/acme/cases/sfdx-project.json" in inside and "clients/acme/cases/.forceignore" in inside
    assert [p for p in inside if not matches(p, reads) and p not in approval.LOOKED_UP_ABOVE] == []
    above = {p for p in looked if not p.startswith(str(tmp_path))}
    assert {os.path.basename(p) for p in above if not str(tmp_path).startswith(p)} <= set(approval.LOOKED_UP_ABOVE)
    assert [p for p in opened if not p.startswith(str(cwd))] == []


def test_the_check_for_other_engagements_stats_only_documented_paths(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    cwd = root / "clients/acme/cases/ax-01"
    cwd.mkdir(parents=True)
    (root / "workspace.json").write_text("{}", encoding="utf-8")
    (cwd / "flow.xml").write_text("x", encoding="utf-8")
    seen, opened = set(), set()
    monkeypatch.setattr(os.path, "samefile", lambda a, b, f=os.path.samefile: (seen.update((str(a), str(b))), f(a, b))[1])
    for name in ("listdir", "scandir"):
        monkeypatch.setattr(os, name, lambda path=".", f=getattr(os, name): (opened.add(str(path)), f(path))[1])
    argv = ["sf", "project", "deploy", "start", "-d", "flow.xml", "--target-org", "acme-dev"]
    assert approval.payload_root_problems(argv, cwd, owner=root / "clients/acme") == []
    reads, _ = approval.delegated_path_patterns("acme", "clients/acme/cases/ax-01")
    inside = {Path(p).relative_to(root).as_posix() for p in seen if p.startswith(str(root) + os.sep)}
    assert "initiatives" in inside and [p for p in inside if not matches(p, reads)] == []
    assert [p for p in opened if not p.startswith(str(cwd))] == []


def test_a_working_folder_at_the_workspace_root_has_no_parents():
    reads, _ = approval.delegated_path_patterns("acme", "project")
    assert reads.count("project") == 1 and "." not in reads and "" not in reads


def test_an_absolute_working_folder_lists_its_absolute_parents():
    reads, _ = approval.delegated_path_patterns("acme", "/work/acme/project")
    assert "/work" in reads and "/work/acme" in reads and "/" not in reads
