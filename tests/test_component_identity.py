"""One component under two spellings, a deleted flow, and totals that disagree: the order of the rows and a missing
field must not turn a failure or a contradiction into a clean result. Fictional names throughout."""
import itertools
import json

import pytest

from check_fixtures import DEFAULT, Tree, xml
from test_check_deployed import CopyOrg, run
from test_component_evidence import save
from torque.checks import deploy_result, deployed, scope

ESCAPED, PLAIN = "Account-A%2FB Layout", "Account-A/B Layout"
STATES = ("Created", "Changed", "Unchanged", "Deleted", "Failed")


def local(name, state, type_="Layout"):
    return {"fullName": name, "type": type_, "state": state, "filePath": ""}


def server(name, type_="Layout", **on):
    return {"fullName": name, "componentType": type_, **{k: on.get(k, False) for k in ("created", "changed", "deleted")}}


def report(tmp_path, files, rows=(), failures=(), **over):
    path = tmp_path / "deploy.json"
    result = {"status": "Succeeded", "success": True, "done": True, "checkOnly": False, "id": "0Af000000000005AAA",
              "files": list(files), "details": {"componentSuccesses": list(rows), "componentFailures": list(failures)}, **over}
    path.write_text(json.dumps({"status": 0, "result": {k: v for k, v in result.items() if v is not None}}), encoding="utf-8")
    return str(path)


@pytest.fixture
def layouts(tmp_path, monkeypatch):
    """A project with the layout, and an org that holds the same file."""
    text = xml("Layout", "    <showEmailCheckbox>false</showEmailCheckbox>")
    tree = Tree(tmp_path / "p")
    tree.add(f"{DEFAULT}/layouts/{ESCAPED}.layout-meta.xml", text)
    (tmp_path / "org/layouts").mkdir(parents=True)
    (tmp_path / f"org/layouts/{ESCAPED}.layout").write_text(text, encoding="utf-8")
    org = CopyOrg(tmp_path / "org")
    monkeypatch.setattr(deployed, "run_tool", org)
    monkeypatch.setattr("jsc_advisory.sf.run_tool", org)
    return tree, org


def outcome(path, tree):
    result = deploy_result.read(path)
    try:
        picked = scope.changed_from([str(tree.root)], path)
    except scope.ScopeError:
        return result.assessment(), "stopped"
    return result.assessment(), [(c.name, c.state) for c in picked.in_scope], picked.unchanged, len(picked.deleted)


@pytest.mark.parametrize("a,b", list(itertools.combinations(STATES, 2)))
def test_two_spellings_of_one_name_give_one_answer_in_either_order(tmp_path, layouts, a, b):
    tree, _org = layouts
    answers = []
    for first, second in itertools.product([(a, b), (b, a)], [(ESCAPED, PLAIN), (PLAIN, ESCAPED)]):
        rows = [local(name, state) for name, state in zip(second, first)]
        answers.append(outcome(report(tmp_path, rows, status="SucceededPartial" if "Failed" in (a, b) else "Succeeded"), tree))
    assert all(x == answers[0] for x in answers), answers
    if "Failed" in (a, b):
        assert answers[0] == ("failed", [(PLAIN, "Failed")], 0, 0)
    else:
        assert answers[0] == ("conflicting_components", "stopped")


@pytest.mark.parametrize("order", [0, 1])
def test_a_failed_layout_is_never_compared_as_landed(tmp_path, layouts, order):
    tree, org = layouts
    rows = [local(ESCAPED, "Failed"), local(PLAIN, "Changed")]
    path = report(tmp_path, rows[::-1] if order else rows, status="SucceededPartial")
    code, out, err = run("check", "deployed", "--target-org", "practice", "--source-dir", str(tree.root), "--changed-from", path)
    assert code == 2 and org.calls == [] and "same" not in out.split("Totals")[0].split("failed")[0], out + err


@pytest.mark.parametrize("ours,theirs", list(itertools.product([ESCAPED, PLAIN], repeat=2)))
def test_the_two_lists_may_spell_a_name_differently(tmp_path, layouts, ours, theirs):
    tree, _org = layouts
    path = report(tmp_path, [local(ours, "Changed")], [server(theirs, changed=True)],
                  numberComponentsTotal=1, numberComponentsDeployed=1)
    assert outcome(path, tree) == ("reported_success", [(PLAIN, "Changed")], 0, 0)


def test_a_name_that_fits_two_local_files_is_not_guessed(tmp_path, layouts):
    tree, _org = layouts
    tree.add(f"{DEFAULT}/layouts/Account-A%252FB Layout.layout-meta.xml", xml("Layout", ""))   # really named A%2FB
    for name in (ESCAPED, PLAIN):
        picked = outcome(report(tmp_path, [local(name, "Changed")]), tree)
        assert picked[1] == ("stopped" if name == ESCAPED else [(PLAIN, "Changed")])


@pytest.mark.parametrize("name", [ESCAPED, PLAIN])
def test_a_layout_the_org_reports_missing_is_not_the_same(tmp_path, layouts, monkeypatch, name):
    tree, org = layouts

    def answer(argv, **kw):
        done = org(argv, **kw)
        body = json.loads(done.stdout)
        if "retrieve" in argv:
            body["result"]["messages"] = [{"fileName": "unpackaged/package.xml",
                                           "problem": f"Entity of type 'Layout' named '{name}' cannot be found"}]
        done.stdout = json.dumps(body)
        return done
    monkeypatch.setattr(deployed, "run_tool", answer)
    _code, out, _err = run("check", "deployed", "--target-org", "practice", "--source-dir", str(tree.root), "--json")
    assert [c["comparison"] for c in json.loads(out)["components"]] == ["not-in-org"]


def deleted_flow(tmp_path, order, files):
    rows = [server("Alpha", "Flow"), server("Alpha", "Flow", changed=True, deleted=True)]
    return deploy_result.read(save(tmp_path, files, rows[::-1] if order else rows))


@pytest.mark.parametrize("order", [0, 1])
@pytest.mark.parametrize("files", [[], [local("Alpha", "Deleted", "Flow")], [local("Alpha", "Changed", "Flow")]])
def test_a_deleted_flow_beside_an_unchanged_one_is_a_contradiction(tmp_path, order, files):
    result = deleted_flow(tmp_path, order, files)
    assert result.assessment() == "conflicting_components" and result.counts()["deleted"] is None


@pytest.mark.parametrize("missing", ["id", "checkOnly", None])
@pytest.mark.parametrize("totals", [{"numberComponentsTotal": 2, "numberComponentsDeployed": 2},
                                    {"numberComponentsTotal": 1, "numberComponentsDeployed": 2}])
def test_totals_that_disagree_stop_the_scope_even_without_an_id(tmp_path, layouts, missing, totals):
    tree, _org = layouts
    over = {**totals, **({missing: None} if missing else {})}
    path = report(tmp_path, [local(PLAIN, "Changed")], [server(PLAIN, changed=True)], **over)
    assert outcome(path, tree)[1] == "stopped"


@pytest.mark.parametrize("missing", ["id", "checkOnly"])
def test_totals_that_agree_still_select_the_scope(tmp_path, layouts, missing):
    tree, _org = layouts
    path = report(tmp_path, [local(PLAIN, "Changed")], [server(PLAIN, changed=True)],
                  **{"numberComponentsTotal": 1, "numberComponentsDeployed": 1, missing: None})
    assert outcome(path, tree) == ("incomplete", [(PLAIN, "Changed")], 0, 0)


def test_a_failed_job_keeps_its_partial_list_and_a_running_one_gives_no_scope(tmp_path, layouts):
    """The list of a running job can still grow, so a check of it would leave out what comes later (found in 2.0.0a30)."""
    tree, _org = layouts
    failure = {"fullName": PLAIN, "componentType": "Layout", "problem": "Made-up problem"}
    path = report(tmp_path, [], [], [failure], numberComponentsTotal=5, status="Failed", success=False,
                  numberComponentsDeployed=3, numberComponentErrors=1)
    assert outcome(path, tree)[1] == [(PLAIN, "Failed")]
    path = report(tmp_path, [local(PLAIN, "Changed")], [], [], numberComponentsTotal=5, status="InProgress",
                  success=False, done=False, numberComponentsDeployed=1)
    assert outcome(path, tree) == ("pending", "stopped")


@pytest.mark.parametrize("rows,comparable", [
    ([local(PLAIN, "Unchanged")], False), ([local(PLAIN, "Deleted")], False),
    ([local(PLAIN, "Unchanged"), local("Other", "Deleted")], False),
    ([local(PLAIN, "Unchanged"), local("Other", "Created")], True), ([local(PLAIN, "Changed")], True)])
def test_the_next_step_is_one_that_can_work(tmp_path, rows, comparable):
    path = report(tmp_path, rows)
    _code, out, _err = run("check", "result", path)
    advice = out[out.index("Next: "):]
    assert ("check deployed --changed-from" in advice) == comparable, advice
    if not comparable:
        assert "unchanged or deleted" in advice
