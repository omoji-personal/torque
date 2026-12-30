"""Only file fixtures and local stand-ins. No browser, provider or org."""
import asyncio
import json
import os
from pathlib import Path
import subprocess
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from jsc_browser_tests import cli, login, preconditions, runner, suite, vision
from jsc_browser_tests.assertions.soql import soql_assert
from jsc_browser_tests.flow_spec import FlowSpec
from jsc_browser_tests.library.lightning_components.button import LightningButton
from jsc_browser_tests.library.lightning_components.record_form import LightningRecordForm
from jsc_browser_tests.sf_client import SfClient
from .test_browser_login_playwright import logout, run, world


def test_logout_keeps_a_replacement_with_unrelated_data(world, tmp_path):
    path = tmp_path / "acme.json"
    assert run("--storage-state", str(path))[0] == 0
    other = '{"cookies":[],"origins":[],"purpose":"report"}'
    path.write_text(other, encoding="utf-8")
    assert logout("--storage-state", str(path))[0] == login.EXIT_USAGE
    assert path.read_text(encoding="utf-8") == other


def test_failed_marker_write_does_not_publish_a_session(world, tmp_path):
    path = tmp_path / "acme.json"
    marker = login.marker_path(path)
    marker.mkdir()
    assert run("--storage-state", str(path))[0] != 0
    assert not path.exists() and marker.is_dir()


def test_unverified_child_cleanup_cannot_pass(monkeypatch, tmp_path):
    registry = tmp_path / "registry.yml"
    registry.write_text("objects:\n  Hours__c:\n    test_record_carrier: true\n    parent_join_field: Shift__c\n",
                        encoding="utf-8")
    monkeypatch.setenv("TORQUE_BROWSER_REGISTRY", str(registry))
    monkeypatch.setattr(SfClient, "query", lambda self, q, **kw: [{"c": int("Shift__r.Name" in q)}])
    assert cli.cmd_suite_teardown(SimpleNamespace(target_org="acme", runid="TEST-one")) == 4


def test_suite_selftest_runs_pytest_bodies(tmp_path, monkeypatch):
    folder = tmp_path / "tests"
    folder.mkdir()
    (folder / "test_body.py").write_text("def test_body():\n    assert False\n", encoding="utf-8")
    monkeypatch.setattr(cli, "__file__", str(tmp_path / "pkg/cli.py"))

    def execute(argv, **kw):
        # A plain Python invocation defines the function but never runs it.
        return SimpleNamespace(returncode=int("pytest" in argv))

    monkeypatch.setattr(subprocess, "run", execute)
    assert cli.cmd_suite_selftest(SimpleNamespace()) == 1


def test_missing_is_not_an_observed_null():
    sf = SimpleNamespace(query=lambda *args, **kw: [{"Id": "001000000000001"}])
    assert soql_assert(sf, "row", "SELECT Id FROM Account", {"Description": None}).status == "FAIL"


class Locator:
    def __init__(self):
        self.first = self
        self.focus = AsyncMock()
        self.count = AsyncMock(return_value=0)
        self.wait_for = AsyncMock(side_effect=TimeoutError("not visible"))

    def locator(self, selector):
        return self


def test_absent_form_cannot_pass():
    assert asyncio.run(LightningRecordForm(Locator()).wait_until_ready()).status == "FAIL"


def test_satisfied_precondition_skips_unneeded_query():
    def unavailable(query):
        raise RuntimeError("query unavailable")

    sf = SimpleNamespace(package_namespaces=lambda: ["npsp"], query=unavailable)
    assert preconditions.evaluate("npsp_or_bucket_account", sf)[0]


def test_bucket_account_suffices_without_npsp():
    sf = SimpleNamespace(package_namespaces=lambda: [], query=lambda query: [{"Id": "001000000000001"}])
    assert preconditions.evaluate("npsp_or_bucket_account", sf)[0] is True


def test_explicit_button_waits_for_its_own_inner_button():
    page = Locator()
    asyncio.run(LightningButton(page, root_selector="#save").focus())
    page.focus.assert_awaited_once()


def suite_config(tmp_path):
    class Read(runner.BaseFlow):
        name = "read"
        spec = FlowSpec(name=name, workflow="E1", writes=False, variations=[runner.Variation("happy")])

    return {"sf": SfClient("acme"), "flows": [Read()], "preflight": AsyncMock(return_value={}),
            "run_dir": str(tmp_path), "runid": "TEST-one"}


def test_disagreeing_targets_stop_before_cleanup(tmp_path, monkeypatch):
    config = suite_config(tmp_path)
    registry = tmp_path / "objects.yml"
    registry.write_text("objects:\n  Account:\n    test_record_carrier: true\n", encoding="utf-8")
    queried = []
    monkeypatch.setattr(config["sf"], "query", lambda *args, **kw: queried.append("acme") or [{"c": 0}])
    config.update(target_org="beta", registry_path=registry, cell_executor=AsyncMock(return_value=runner.FlowResult(
        flow_name="read", profile="admin", target_org="beta", overall_status="PASS")))
    with pytest.raises(ValueError, match="target"):
        asyncio.run(suite.run_suite(config))
    assert queried == []


@pytest.mark.parametrize("writes, code", [(False, 0), (True, 4)])
def test_child_cleanup_matters_only_to_a_suite_that_writes(tmp_path, monkeypatch, writes, code):
    config = suite_config(tmp_path)
    config["flows"][0].spec.writes = writes
    registry = tmp_path / "objects.yml"
    registry.write_text("objects:\n  Hours__c:\n    test_record_carrier: true\n    parent_join_field: Shift__c\n",
                        encoding="utf-8")
    monkeypatch.setattr(config["sf"], "query", lambda *args, **kw: [{"c": 0}])
    monkeypatch.setattr(suite, "resolve_write_gate", lambda *args, **kw: True)
    config.update(registry_path=registry, org_info={}, cell_executor=AsyncMock(return_value=runner.FlowResult(
        flow_name="read", profile="admin", target_org="acme", overall_status="PASS")))
    assert asyncio.run(suite.run_suite(config)) == code


def cleanup_run(tmp_path, monkeypatch, rows, *, child=False, stop=False, writes=True):
    config = suite_config(tmp_path)
    config["flows"][0].spec.writes = writes
    registry = tmp_path / "objects.yml"
    registry.write_text("objects:\n  Acme__c:\n    test_record_carrier: true\n" +
                        ("    parent_join_field: Parent__c\n" if child else ""), encoding="utf-8")
    monkeypatch.setattr(config["sf"], "_run", lambda args: {"result": {"records": rows}})
    if child:
        profile = "admin" if stop else "manager"
        config["flows"].append(SimpleNamespace(spec=FlowSpec(
            "beta", "E1", writes=True, profiles=[profile], variations=[runner.Variation("happy", profile)])))
    execute = AsyncMock(return_value=runner.FlowResult(flow_name="read", profile="admin", target_org="acme",
                        overall_status="PASS", side_effects={"stop_suite": stop}))
    manifest = tmp_path / "manifest.json"
    config.update(org_info=SimpleNamespace(detected_org_type="sandbox"), registry_path=registry,
                  cell_executor=execute, profiles=["admin"], manifest_path=manifest, audit_log=tmp_path / "audit.log")
    code = asyncio.run(suite.run_suite(config))
    execute.assert_awaited_once()
    return code, json.loads(manifest.read_text(encoding="utf-8"))


@pytest.mark.parametrize("rows", [[], [{}], [{"c": None}], [{"c": False}], [{"c": -1}], [{"c": "0"}]])
def test_missing_cleanup_count_is_not_checked(tmp_path, monkeypatch, rows):
    code, report = cleanup_run(tmp_path, monkeypatch, rows)
    assert code == 4 and report["cleanup_status"] == "NOT_CHECKED"
    assert report["leak_survivors"] == {}
    assert "Acme__c" in report["cleanup_detail"] and "count" in report["cleanup_detail"].lower()


def test_teardown_reports_a_missing_count(tmp_path, monkeypatch, capsys):
    registry = tmp_path / "objects.yml"
    registry.write_text("objects:\n  Acme__c:\n    test_record_carrier: true\n", encoding="utf-8")
    monkeypatch.setenv("TORQUE_BROWSER_REGISTRY", str(registry))
    monkeypatch.setattr(SfClient, "query", lambda *args, **kw: [{}])
    assert cli.cmd_suite_teardown(SimpleNamespace(target_org="acme", runid="TEST-one")) == 4
    assert "NOT_CHECKED" in capsys.readouterr().err


def test_a_missing_count_keeps_other_observed_survivors(tmp_path, monkeypatch, capsys):
    registry = tmp_path / "objects.yml"
    registry.write_text("objects:\n  Acme__c:\n    test_record_carrier: true\n"
                        "  Beta__c:\n    test_record_carrier: true\n", encoding="utf-8")
    monkeypatch.setenv("TORQUE_BROWSER_REGISTRY", str(registry))
    monkeypatch.setattr(SfClient, "query", lambda self, q, **kw: [] if "Acme__c" in q else [{"c": 2}])
    assert cli.cmd_suite_teardown(SimpleNamespace(target_org="acme", runid="TEST-one")) == 4
    output = capsys.readouterr()
    assert "Acme__c" in output.err and "NOT_CHECKED" in output.err
    assert "Beta__c" in output.out and "2" in output.out


@pytest.mark.parametrize("stop", [False, True])
def test_child_cleanup_ignores_writers_that_never_ran(tmp_path, monkeypatch, stop):
    code, report = cleanup_run(tmp_path, monkeypatch, [{"c": 0}], child=True, writes=False, stop=stop)
    assert report["cleanup_status"] == "OBSERVED_CLEAR"
    if not stop:
        assert code == 0


def test_child_cleanup_still_needs_a_count_after_a_read(tmp_path, monkeypatch):
    code, report = cleanup_run(tmp_path, monkeypatch, [], child=True, writes=False)
    assert code == 4 and report["cleanup_status"] == "NOT_CHECKED"
    assert "count" in report["cleanup_detail"].lower()


def test_client_target_is_passed_to_the_executor(tmp_path, monkeypatch):
    config = suite_config(tmp_path)
    calls = []

    async def execute(flow, variation, target_org, *args, **kw):
        calls.append(target_org)
        return runner.FlowResult(flow_name="read", profile="admin", target_org=target_org, overall_status="PASS")

    monkeypatch.setattr(runner, "run_flow_variation", execute)
    asyncio.run(suite.run_suite(config))
    assert calls == ["acme"]


def test_entire_apex_source_reaches_the_fake_runner(monkeypatch):
    client = SfClient("acme")
    short = os.write
    monkeypatch.setattr(client, "_run", lambda args: Path(args[-1]).read_bytes())
    monkeypatch.setattr(os, "write", lambda fd, data: short(fd, data[:12]))
    body = "Integer a=1;\nInteger b=2;"
    assert client.apex_run(body) == body.encode()


def test_missing_picklist_option_is_not_selected():
    class Select:
        value = "A"

        async def wait_for(self, **kw):
            pass

        async def evaluate(self, js, value):
            self.value = value if value == "A" else ""

        async def input_value(self, **kw):
            return self.value

        async def select_option(self, *, value, **kw):
            if value != "A":
                raise TimeoutError("option missing")
            self.value = value
            return [value]

    page = SimpleNamespace(locator=lambda name: Select())
    assert not asyncio.run(runner.set_cascading_picklist(page, "#one", "A", "#two", "B"))[0]
    assert asyncio.run(runner.set_cascading_picklist(page, "#one", "A", "#two", "A"))[0]


def test_unchanged_visualforce_input_cannot_pass():
    loc = SimpleNamespace(wait_for=AsyncMock(side_effect=TimeoutError()), input_value=AsyncMock(return_value="Pending"))
    page = SimpleNamespace(locator=lambda selector: loc, evaluate=AsyncMock(return_value=False))
    result = asyncio.run(runner.vf_input_with_fallback(page, "#status", "Approved", action_function_js="() => false"))
    assert result.status == "FAIL"


def test_analyze_suite_screenshots_in_each_cell(tmp_path, monkeypatch):
    for directory in ("c0", "c1"):
        (tmp_path / directory).mkdir()
        (tmp_path / directory / "saved.png").write_bytes(b"fixture")
    monkeypatch.setattr(vision, "analyze_screenshot", lambda path, **kw: path.parent.name)
    assert vision.analyze_run_screenshots(tmp_path, flow_name="read") == ["c0", "c1"]


def test_no_second_observation_after_failed_login_as(tmp_path, monkeypatch):
    from . import test_identity_report as identity

    identity.stub(monkeypatch, login_error=RuntimeError("navigation failed"))
    identity.fake_cell(monkeypatch)
    report = runner.identity_report(identity.run(tmp_path))
    assert report["admin_before"] and report["user_after_login_as"] is None


def test_null_evidence_is_not_an_observation():
    text = json.dumps({"status": "OK", "findings": [{"severity": "P0", "description": "Banner", "evidence": None}]})
    status, findings, detail = vision._parse_response(text)
    assert status == "PARSE_FAIL" and not findings


@pytest.mark.parametrize("marker_exists", [False, True])
def test_failed_state_write_leaves_old_file_and_marker(world, tmp_path, monkeypatch, marker_exists):
    path = tmp_path / "acme.json"
    path.write_bytes(b"old")
    marker = login.marker_path(path)
    if marker_exists:
        marker.write_bytes(b"notes")
    replace = os.replace

    def fail(src, dst):
        if dst == path.resolve():
            raise PermissionError("busy")
        replace(src, dst)

    monkeypatch.setattr(os, "replace", fail)
    assert run("--storage-state", str(path))[0] != 0
    assert path.read_bytes() == b"old"
    assert (marker.read_bytes() if marker.exists() else None) == (b"notes" if marker_exists else None)


def test_visible_form_without_a_spinner_is_ready():
    spinner = Locator()
    form = Locator()
    form.wait_for = AsyncMock()
    form.locator = lambda selector: spinner
    page = SimpleNamespace(locator=lambda selector: form)
    assert asyncio.run(LightningRecordForm(page).wait_until_ready()).status == "PASS"
    form.wait_for.assert_awaited_once()
