"""Reconcile fictional component identities and distinguish retrieval from comparison."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from check_fixtures import Tree
from torque.checks import deployed, deploy_result, scope
from torque.checks.components import Component


def local(name="Alpha", state="Changed"):
    return {"fullName": name, "type": "PermissionSet", "state": state, "filePath": "same.xml"}


def server(name="Alpha", **flags):
    return {"fullName": name, "componentType": "PermissionSet", **flags}


def save(tmp_path, files, success, total=1):
    path = tmp_path / "report.json"
    path.write_text(json.dumps({"status": 0, "result": {
        "status": "Succeeded", "success": True, "done": True, "checkOnly": False, "id": "0Af000000000005AAA",
        "numberComponentsTotal": total, "numberComponentsDeployed": total, "numberComponentErrors": 0,
        "files": files, "details": {"componentSuccesses": success}}}), encoding="utf-8")
    return str(path)


@pytest.mark.parametrize("files,rows", [
    ([local("Beta")], [server(changed=True)]),
    ([local(), local("Beta")], [server(changed=True)]),
    ([local(state="Unchanged")], [server(changed=True)]),
    ([local()], [server(changed="false")]),
    ([local(state="Created")], [server(changed=True)]),
    ([local(), local(state="Unchanged")], []),
    ([local(state="Unchanged"), local()], []),
    ([], [server(changed=True), server(changed=False)]),
    ([], [server(changed=False), server(changed=True)]),
    ([], [server(changed="unknown")]),
    ([], [server(created=0, changed=True)]),
    ([], [server(deleted="?", changed=False)]),
    ([], [server()]),
])
def test_conflicting_or_unknown_change_evidence(tmp_path, files, rows):
    path = save(tmp_path, files, rows)
    result = deploy_result.read(path)
    assert result.assessment() != "reported_success"
    assert result.counts()["changed"] is None
    with pytest.raises(scope.ScopeError):
        scope.changed_from([str(tmp_path)], path)


@pytest.mark.parametrize("files,rows", [
    ([local(), local()], [server(changed=True)]),
    ([local(), local("Parent", "Unchanged")], [server(changed=True)]),
    ([local()], [server()]),
    ([], [server(), server(changed=True)]),
    ([], [server(changed=True), server()]),
    ([], [server("ALPHA", changed=True), server("alpha", changed="true")]),
])
def test_one_unambiguous_change(tmp_path, files, rows):
    result = deploy_result.read(save(tmp_path, files, rows))
    assert result.assessment() == "reported_success"
    assert result.counts()["changed"] == 1


def test_count_conflict_stops_automatic_scope(tmp_path):
    path = save(tmp_path, [local()], [server(changed=True)], total=2)
    assert deploy_result.read(path).assessment() == "conflicting_counts"
    with pytest.raises(scope.ScopeError):
        scope.changed_from([str(tmp_path)], path)


def test_matching_path_never_substitutes_another_name(tmp_path, monkeypatch):
    path = save(tmp_path, [local()], [server(changed=True)])
    monkeypatch.setattr(scope, "read_tree", lambda _: [Component("PermissionSet", "Beta", "same.xml")])
    selected = scope.changed_from([str(tmp_path)], path)
    assert not selected.in_scope
    assert selected.not_found == [{"type": "PermissionSet", "name": "Alpha", "state": "Changed"}]


def test_two_local_copies_do_not_both_enter_scope(tmp_path, monkeypatch):
    path = save(tmp_path, [local()], [server(changed=True)])
    monkeypatch.setattr(scope, "read_tree", lambda _: [
        Component("PermissionSet", "Alpha", "a/same.xml"), Component("PermissionSet", "Alpha", "b/same.xml")])
    with pytest.raises(scope.ScopeError):
        scope.changed_from([str(tmp_path)], path)


@pytest.mark.parametrize("case", ["empty", "unmatched", "deleted", "unsupported", "unchanged"])
def test_no_read_is_neither_contact_nor_an_authentication_error(tmp_path, monkeypatch, case):
    import io

    def forbidden(*a, **kw):
        pytest.fail("the input requires no external call")

    monkeypatch.setattr(deployed, "run_tool", forbidden)
    monkeypatch.setattr("jsc_advisory.sf.run_tool", forbidden)
    monkeypatch.setattr("subprocess.Popen", forbidden)
    files = {"unmatched": [local()], "deleted": [local(state="Deleted")],
             "unsupported": [{**local(), "type": "OtherType"}], "unchanged": [local(state="Unchanged")]}
    changed_from = None if case == "empty" else save(tmp_path, files[case], [])
    out, err = io.StringIO(), io.StringIO()
    args = SimpleNamespace(target_org="fictional", source_dir=str(tmp_path), changed_from=changed_from, only=None,
                           as_permission_sets=[], json=True)
    code = deployed.run(args, out, err)
    result = json.loads(out.getvalue())
    assert code == 2 and result["read_attempted"] is False and result["org_reached"] is None
    assert "no comparable" in err.getvalue().lower()
    assert "login" not in err.getvalue().lower()
    rendered = deployed.text(result)
    assert "No org read attempted" in rendered and "Retrieved 0" not in rendered
    if case == "unmatched":
        assert "Alpha" in rendered and len(result["scope"]["not_found_locally"]) == 1
    if case == "deleted":
        assert len(result["scope"]["deleted"]) == 1
    if case == "unsupported":
        assert result["scope"]["unsupported"] == {"OtherType": 1}


def response(body, exit_code=0, status=0):
    return SimpleNamespace(returncode=exit_code, stdout=json.dumps({"status": status, "result": body}), stderr="")


@pytest.mark.parametrize("bad", ["process", "envelope", "failed", "pending", "empty", "invalid"])
def test_a_file_from_a_failed_retrieve_cannot_establish_a_match(tmp_path, monkeypatch, bad):
    tree = Tree(tmp_path / "submitted")
    tree.permset("Example", fields=["Sample__c.Amount__c"])

    def tool(argv, **kw):
        assert argv[1:4] == ["project", "retrieve", "start"]
        data = Tree(Path(argv[argv.index("--target-metadata-dir") + 1]) / "returned")
        data.permset("Example", fields=["Sample__c.Amount__c"])
        body = {"done": True, "success": True, "status": "Succeeded"}
        if bad == "failed":
            body["success"] = False
        if bad == "pending":
            body["done"] = False
        if bad == "invalid":
            body["status"] = "Failed"
        return response({} if bad == "empty" else body, int(bad == "process"), int(bad == "envelope"))

    monkeypatch.setattr(deployed, "run_tool", tool)
    result = deployed.check("fictional", source_dir=str(tree.root))
    assert result["retrieve"]["calls_succeeded"] == 0
    assert result["components"][0]["comparison"] == "could-not-compare"
    assert result["read_attempted"] and not result["org_reached"]


@pytest.mark.parametrize("limit,fail_second", [(1, False), (1, True), (2, False)])
def test_profile_coverage_requires_the_same_successful_request(tmp_path, monkeypatch, limit, fail_second):
    tree = Tree(tmp_path / "submitted")
    tree.profile("Example", fields=["Sample__c.Amount__c"])
    calls = []

    def tool(argv, **kw):
        assert argv[1:4] == ["project", "retrieve", "start"]
        members = [argv[i + 1] for i, a in enumerate(argv) if a == "--metadata"]
        calls.append(members)
        if "Profile:Example" in members:
            data = Tree(Path(argv[argv.index("--target-metadata-dir") + 1]) / "returned")
            fields = ["Sample__c.Amount__c"] if "CustomField:Sample__c.Amount__c" in members else []
            data.profile("Example", fields=fields)
        return response({"done": True, "success": True, "status": "Succeeded"},
                        int(fail_second and len(calls) == 2))

    monkeypatch.setattr(deployed, "run_tool", tool)
    monkeypatch.setattr(deployed, "CHUNK", limit)
    result = deployed.check("fictional", source_dir=str(tree.root))
    assert result["org_reached"]
    assert len(calls) == (2 if limit == 1 else 1)
    assert result["retrieve"]["calls_succeeded"] == len(calls) - int(fail_second)
    [row] = result["components"]
    assert row["comparison"] == ("same" if limit == 2 else "partly-compared")
    assert row["not_compared_entries"] == (1 if limit == 1 else 0)


@pytest.mark.parametrize("fail_second", [False, True])
def test_one_profile_with_the_default_batch_size_of_references(tmp_path, monkeypatch, fail_second):
    tree = Tree(tmp_path / "submitted")
    names = [f"Sample__c.F{i:03}__c" for i in range(deployed.CHUNK)]
    tree.profile("Example", fields=names)
    calls = []

    def tool(argv, **kw):
        assert argv[1:4] == ["project", "retrieve", "start"]
        members = [argv[i + 1] for i, a in enumerate(argv) if a == "--metadata"]
        calls.append(members)
        if "Profile:Example" in members:
            data = Tree(Path(argv[argv.index("--target-metadata-dir") + 1]) / "returned")
            data.profile("Example", fields=[name for name in names if f"CustomField:{name}" in members])
        return response({"done": True, "success": True, "status": "Succeeded"},
                        int(fail_second and len(calls) == 2))

    monkeypatch.setattr(deployed, "run_tool", tool)
    result = deployed.check("fictional", source_dir=str(tree.root))
    assert [len(call) for call in calls] == [deployed.CHUNK, 1]
    [row] = result["components"]
    assert (row["comparison"], row["not_compared_entries"]) == ("partly-compared", 1)


def test_multiple_batches_keep_only_requested_files_from_the_right_batch(tmp_path, monkeypatch):
    tree = Tree(tmp_path / "submitted")
    tree.permset("First", fields=["Sample__c.Amount__c"])
    tree.permset("Next", fields=["Sample__c.Amount__c"])
    calls = []

    def tool(argv, **kw):
        assert argv[1:4] == ["project", "retrieve", "start"]
        members = [argv[i + 1] for i, a in enumerate(argv) if a == "--metadata"]
        calls.append(members)
        data = Tree(Path(argv[argv.index("--target-metadata-dir") + 1]) / "returned")
        data.permset("First", fields=["Sample__c.Amount__c"] if len(calls) == 1 else [])
        data.permset("Next", fields=["Sample__c.Amount__c"])
        return response({"done": True, "success": True, "status": "Succeeded"}, int(len(calls) == 2))

    monkeypatch.setattr(deployed, "run_tool", tool)
    monkeypatch.setattr(deployed, "CHUNK", 1)
    result = deployed.check("fictional", source_dir=str(tree.root))
    assert len(calls) == 2
    assert result["retrieve"]["calls_succeeded"] == 1
    assert {r["name"]: r["comparison"] for r in result["components"]} == {
        "First": "same", "Next": "could-not-compare",
    }


def test_two_returned_definitions_require_review(tmp_path, monkeypatch):
    tree = Tree(tmp_path / "submitted")
    tree.permset("First", fields=["Sample__c.Amount__c"])

    def tool(argv, **kw):
        dest = Path(argv[argv.index("--target-metadata-dir") + 1])
        for label in ("one", "two"):
            Tree(dest / label).permset("First", fields=["Sample__c.Amount__c"])
        return response({"done": True, "success": True, "status": "Succeeded"})

    monkeypatch.setattr(deployed, "run_tool", tool)
    result = deployed.check("fictional", source_dir=str(tree.root))
    assert result["components"][0]["comparison"] == "could-not-compare"
    assert result["retrieve"]["errors"]
