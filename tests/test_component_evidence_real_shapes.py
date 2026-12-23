"""Valid shapes the CLI returns, with fictional names."""
import itertools

import pytest

from test_component_evidence import save
from torque.checks import deploy_result, scope
from torque.checks.components import Component


def flow(name="Alpha", **on):
    return {"fullName": name, "componentType": "Flow", **{k: on.get(k, False) for k in ("created", "changed", "deleted")}}


def local_flow(state):
    return {"fullName": "Alpha", "type": "Flow", "state": state, "filePath": "Alpha.flow-meta.xml"}


@pytest.mark.parametrize("state,flags", [("Created", {"created": True, "changed": True}), ("Changed", {"changed": True})])
def test_flow_versions_in_any_order_are_one_change(tmp_path, state, flags):
    rows = [flow(), flow(), flow(**flags)]
    for order in set(itertools.permutations(range(3))):
        result = deploy_result.read(save(tmp_path, [local_flow(state)], [rows[i] for i in order]))
        assert result.assessment() == "reported_success"
        assert [(c.name, c.state) for c in result.components] == [("Alpha", state)]


@pytest.mark.parametrize("files,rows", [
    ([local_flow("Changed")], [flow()]),
    ([], [flow(created=True), flow(changed=True)]),
    ([], [flow(), flow(deleted=True)]),
    ([], [flow("Beta"), flow("Beta", deleted=True), flow(changed=True)]),
])
def test_real_flow_contradictions_still_stop(tmp_path, files, rows):
    path = save(tmp_path, files, rows, total=len({r["fullName"] for r in rows}))
    assert deploy_result.read(path).assessment() == "conflicting_components"


@pytest.mark.parametrize("local_name,found", [("Account-A/B Layout", 1), ("Account-A B Layout", 0)])
def test_escaped_result_name_matches_only_its_own_component(tmp_path, monkeypatch, local_name, found):
    name = "Account-A%2FB Layout"
    path = save(tmp_path, [{"fullName": name, "type": "Layout", "state": "Changed", "filePath": "same.xml"}],
                [{"fullName": name, "componentType": "Layout", "changed": True}])
    monkeypatch.setattr(scope, "read_tree", lambda _: [Component("Layout", local_name, "same.xml")])
    picked = scope.changed_from([str(tmp_path)], path)
    assert len(picked.in_scope) == found and len(picked.not_found) == 1 - found
