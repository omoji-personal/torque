"""Offline checks for browser steps, coverage and private evidence files."""
import asyncio
import json
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from jsc_browser_tests import auth, cli, manifest, runner, suite, vision
from jsc_browser_tests.assertions.soql import soql_assert
from jsc_browser_tests.assertions.vision_checks import vision_step
from jsc_browser_tests.cell_runner import run_cell, steps_status
from jsc_browser_tests.flow_spec import FlowSpec
from jsc_browser_tests.library.lightning_page import LightningPage
from jsc_browser_tests.library.smoke_login import FLOW
from jsc_browser_tests.provisioning import object_registry
from jsc_browser_tests.sf_client import FakeSfClient, SfClient, SfError
from .test_browser_login_playwright import world


def test_blocked_review_does_not_pass(monkeypatch):
    monkeypatch.setenv("JSC_VISION_PROD_OK", "1")
    assert vision_step("image", "PRODUCTION-BLOCKED").status == "SKIP"


@pytest.mark.parametrize("fail", [True, False])
def test_attached_run_leaves_open_drafts_alone(monkeypatch, fail):
    from torque import browser_guard
    monkeypatch.setattr(browser_guard, "connected_guard", lambda alias: None)
    draft = SimpleNamespace(goto=AsyncMock(), close=AsyncMock(), title=AsyncMock(return_value="Home"))
    page = SimpleNamespace(goto=AsyncMock(side_effect=TimeoutError if fail else None), close=AsyncMock(),
                           title=AsyncMock(return_value="Home"))
    ctx = SimpleNamespace(pages=[draft], new_page=AsyncMock(return_value=page), close=AsyncMock())
    browser = SimpleNamespace(contexts=[ctx], close=AsyncMock())
    pw = SimpleNamespace(chromium=SimpleNamespace(connect_over_cdp=AsyncMock(return_value=browser)))
    admin = auth.AdminAuth("acme", "00D000000000001AAA", "https://acme.example.com", "")
    if fail:
        with pytest.raises(auth.AuthError):
            asyncio.run(auth.open_session(pw, admin, cdp_endpoint="fake"))
    else:
        session = asyncio.run(auth.open_session(pw, admin, cdp_endpoint="fake"))
        asyncio.run(auth.close_session(session))
    page.close.assert_awaited_once()
    for method in (draft.goto, draft.close, ctx.close, browser.close):
        method.assert_not_awaited()


def step():
    return runner.StepResult("read", "PASS", "USER_FIDELITY")


def flow_and_context(steps, checks):
    flow = SimpleNamespace(spec=FlowSpec("acme", "E1"), provision=AsyncMock(), run=AsyncMock(return_value=steps),
                           verify_side_effects=AsyncMock(return_value=checks), teardown=AsyncMock())
    ctx = SimpleNamespace(profile="admin", target_org="acme", variation=runner.Variation("read"),
                          page=None, sf=FakeSfClient())
    return flow, ctx


@pytest.mark.parametrize("steps", [[None], [step(), {}], "error", 1])
def test_unusable_steps_still_allow_teardown_and_reporting(steps):
    flow, ctx = flow_and_context(steps, {})
    result = asyncio.run(run_cell(flow, ctx))
    assert result.overall_status == "FAIL"
    flow.teardown.assert_awaited_once()
    assert all(isinstance(s, runner.StepResult) for s in result.steps)


def test_unknown_evidence_does_not_borrow_the_other_steps_pass():
    state, _ = steps_status([step(), runner.StepResult("other", "PASS", "unknown")])
    assert state in ("FAIL", "INCOMPLETE")


@pytest.mark.parametrize("checks", [{"save_check": None}, {"save_check": "unknown"}, {"save_check": False}, []])
def test_unreadable_check_is_not_a_pass(checks):
    flow, ctx = flow_and_context([step()], checks)
    result = asyncio.run(run_cell(flow, ctx))
    assert result.overall_status in ("FAIL", "INCOMPLETE")
    flow.teardown.assert_awaited_once()


class Element:
    def __init__(self):
        self.first = self
        self.main_frame, self.frames = self, []
        self.click = AsyncMock()
        self.wait_for = AsyncMock()
        self.scroll_into_view_if_needed = AsyncMock()
        self.fill = AsyncMock()
        self.input_value = AsyncMock(return_value="acme private")
        self.count = AsyncMock(return_value=1)
        self.choices = []

    def locator(self, selector):
        return self

    def get_by_role(self, role, *, name, exact=False):
        self.choices.append(name if exact else name + " and New")
        return self


@pytest.mark.parametrize("control", ["option", "fallback", "button"])
def test_controls_select_the_requested_name_only(tmp_path, control):
    page = Element()
    lp = LightningPage(page, "https://acme.example.com", tmp_path)
    if control == "option":
        result = asyncio.run(lp.combobox(label="Status").select_option("Open"))
        assert page.choices == ["Open"]
    elif control == "fallback":
        result = asyncio.run(lp.click_button("Save"))
        assert page.choices == ["Save"]
    else:
        page.count.return_value = 0
        result = asyncio.run(lp.button(label="Save").click())
        assert page.choices == ["Save"]
    assert result.status == "PASS"


@pytest.mark.parametrize("wrapped", [True, False])
def test_the_first_of_two_buttons_with_one_name_is_clicked(tmp_path, wrapped):
    """Save stands above and below an edit form. Playwright refuses a click on both at once."""
    page, one = Element(), Element()
    page.first = one
    page.click.side_effect = RuntimeError("strict mode violation")
    one.count.return_value = 1 if wrapped else 0
    lp = LightningPage(page, "https://acme.example.com", tmp_path)
    result = asyncio.run(lp.click_button("Save") if wrapped else lp.button(label="Save").click())
    assert result.status == "PASS" and one.click.await_count == 1 and not page.click.await_count


def test_uncertain_click_cannot_trigger_another(tmp_path):
    page = Element()
    page.click.side_effect = [TimeoutError(), None]
    result = asyncio.run(LightningPage(page, "https://acme.example.com", tmp_path).click_button("Save"))
    assert result.status == "FAIL" and page.click.await_count == 1


@pytest.mark.parametrize("landed", ["acme private", "beta private"])
def test_input_value_kept_out_of_step(tmp_path, landed):
    page = Element()
    page.input_value.return_value = landed
    field = LightningPage(page, "https://acme.example.com", tmp_path).input_field(api_name="Name")
    result = asyncio.run(field.set_value("acme private"))
    assert "private" not in str(result)
    assert result.status == ("PASS" if landed == "acme private" else "FAIL")


@pytest.mark.parametrize("control", ["modal", "spinner"])
def test_ignored_close_and_unreadable_spinner_cannot_pass(tmp_path, control):
    page = Element()
    lp = LightningPage(page, "https://acme.example.com", tmp_path)
    if control == "modal":
        page.wait_for.side_effect = TimeoutError()
        result = asyncio.run(lp.modal().close())
    else:
        page.wait_for.side_effect = [None, RuntimeError("page closed")]
        result = asyncio.run(lp.record_form().wait_until_ready())
    assert result.status == "FAIL"


@pytest.mark.parametrize("kind", ["record", "setup"])
def test_redirect_to_home_is_not_the_requested_page(tmp_path, kind):
    page = SimpleNamespace(goto=AsyncMock(), wait_for_selector=AsyncMock(),
                           url="https://acme.example.com/lightning/page/home")
    lp = LightningPage(page, "https://acme.example.com", tmp_path)
    result = asyncio.run(lp.goto_record("Account", "001000000000001") if kind == "record"
                         else lp.goto_setup("ManageUsers/home"))
    assert result.status == "FAIL"


@pytest.mark.parametrize("expected,actual", [(False, 0), (1, True)])
def test_boolean_is_not_a_numeric_observation(expected, actual):
    sf = FakeSfClient(query_results={"rows": [{"Flag": actual}]})
    assert soql_assert(sf, "check", "rows", {"Flag": expected}).status == "FAIL"


@pytest.mark.parametrize("rows", [[], [{"Name": "beta private"}]])
def test_failed_assertion_does_not_print_values(rows):
    query = "SELECT Name FROM Account WHERE Name='acme private'"
    sf = FakeSfClient(query_results={query: rows})
    assert "private" not in soql_assert(sf, "check", query, {"Name": "acme private"}).detail


@pytest.mark.parametrize("landed", ["acme private", "beta private"])
def test_visualforce_checks_the_value_without_repeating_it(landed):
    page = Element()
    page.evaluate = AsyncMock(return_value="INPUT")
    page.input_value.return_value = landed
    result = asyncio.run(runner.vf_input_with_fallback(page, "#name", "acme private"))
    assert result.status == ("PASS" if landed == "acme private" else "FAIL")
    assert "private" not in result.detail


def link(source, target):
    try:
        source.symlink_to(target, target_is_directory=target.is_dir())
    except (OSError, NotImplementedError):
        pytest.skip("links unavailable")


class Camera:
    async def screenshot(self, path=None, **kwargs):
        data = vision.PNG_MAGIC + b"acme"
        if path is not None:
            Path(path).write_bytes(data)
        return data

    async def wait_for_url(self, *args, **kwargs):
        pass

    url = "https://acme.example.com/lightning/page/home"


@pytest.mark.parametrize("linked", [True, False])
def test_screenshot_preserves_prior_images_and_links(tmp_path, linked):
    lp = LightningPage(Camera(), "https://acme.example.com", tmp_path)
    target = tmp_path / "acme_a.png"
    if linked:
        other = tmp_path / "beta"
        other.write_bytes(b"previous")
        link(target, other)
    else:
        target.write_bytes(b"previous")
    result = asyncio.run(lp.screenshot("acme/a"))
    assert target.read_bytes() == b"previous"
    assert result.status == "PASS"
    assert Path(result.screenshot_path).read_bytes().startswith(vision.PNG_MAGIC)
    assert os.name == "nt" or Path(result.screenshot_path).stat().st_mode & 0o077 == 0


def test_smoke_uses_private_screenshots(tmp_path):
    old = os.umask(0o022)
    try:
        result = asyncio.run(FLOW.run(Camera(), SimpleNamespace(run_dir=tmp_path), runner.Variation("happy")))
    finally:
        os.umask(old)
    path = Path(result[-1].screenshot_path)
    assert path.name == "smoke_admin_home.png"
    assert os.name == "nt" or path.stat().st_mode & 0o077 == 0


def test_manifest_never_follows_output_link(tmp_path):
    target = tmp_path / "acme"
    target.write_text("before", encoding="utf-8")
    path = tmp_path / "manifest.json"
    link(path, target)
    with pytest.raises((OSError, ValueError)):
        manifest.write(path, [], {}, [], audit_log=tmp_path / "audit.log")
    assert target.read_text(encoding="utf-8") == "before"


def test_manifest_keeps_old_copy_if_publication_fails(tmp_path, monkeypatch):
    path = tmp_path / "report"
    path.write_bytes(b"old")
    monkeypatch.setattr(os, "replace", Mock(side_effect=OSError()))
    with pytest.raises(OSError):
        manifest.write(path, [], {}, [], audit_log=tmp_path / "audit.log")
    assert path.read_bytes() == b"old"


def test_audit_short_write_and_partial_tail(tmp_path, monkeypatch):
    path = tmp_path / "audit.log"
    path.write_bytes(b'{"flow":')
    original = os.write
    monkeypatch.setattr(os, "write", lambda fd, data: original(fd, data[:3]))
    manifest._append_audit([{"flow": "acme"}, {"flow": "beta"}], path)
    lines = path.read_bytes().splitlines()
    assert lines[0] == b'{"flow":'
    assert [json.loads(line)["flow"] for line in lines[1:]] == ["acme", "beta"]


def config_for(tmp_path):
    async def execute(cell, config):
        return runner.FlowResult(cell.flow.spec.name, cell.profile, "acme", "PASS", steps=[step()])

    return {"sf": FakeSfClient(), "target_org": "acme", "flows": [FLOW], "cell_executor": AsyncMock(side_effect=execute),
            "preflight": AsyncMock(return_value={}), "manifest_path": tmp_path / "manifest.json",
            "audit_log": tmp_path / "audit.log", "run_dir": str(tmp_path), "runid": "TEST-one"}


def test_omitted_variation_is_still_in_the_report(tmp_path):
    cfg = config_for(tmp_path)
    cfg["flows"].append(SimpleNamespace(spec=FlowSpec("acme", "E1", variations=[], writes=False)))
    assert asyncio.run(suite.run_suite(cfg)) == 2
    cells = json.loads(cfg["manifest_path"].read_bytes())["cells"]
    assert [cell["status"] for cell in cells] == ["PASS", "INCOMPLETE"]
    cfg["cell_executor"].assert_awaited_once()


@pytest.mark.parametrize("body", ["objects:\n  Account:\n    test_record_carrier: 'false'",
                                  "objects:\n  Account: null", "objects: [Account]", "objects: {bad name: {}}",
                                  "objects:\n  Account: {}\n  Account: {}"])
def test_invalid_registry_is_not_a_cleanup_plan(tmp_path, body):
    path = tmp_path / "registry.yml"
    path.write_text(body, encoding="utf-8")
    with pytest.raises(ValueError):
        object_registry.load_registry(path)


def test_replay_unreadable(tmp_path, capsys):
    bad = tmp_path / "acme.txt"
    bad.write_bytes(b"acme private\xff")
    for path in (bad, tmp_path):
        assert cli.main(["sanitize-replay", str(path)]) == 1
        output = capsys.readouterr()
        assert "CLEAN" not in output.out and "private" not in output.err


def test_duplicate_profiles_are_run_once(monkeypatch, tmp_path):
    called = []
    async def run_suite(cfg):
        called.extend(cfg["profiles"])
        return 0
    monkeypatch.setattr(cli, "run_suite", run_suite)
    monkeypatch.setattr(cli, "_load_seed", lambda alias: {})
    assert cli.main(["suite-run", "--target-org", "acme", "--run-dir", str(tmp_path),
                     "--profiles", "admin, admin,admin"]) == 0
    assert called == ["admin"]


def test_repeated_run_cannot_reuse_or_overwrite_a_cell(tmp_path):
    cfg = config_for(tmp_path)
    assert asyncio.run(suite.run_suite(cfg)) == 0
    cfg["cell_executor"].reset_mock()
    before = cfg["manifest_path"].read_bytes()
    assert asyncio.run(suite.run_suite(cfg)) != 0
    cfg["cell_executor"].assert_not_awaited()
    assert before == cfg["manifest_path"].read_bytes()


@pytest.mark.parametrize("linked", [False, True])
def test_report_conflict_stops_before_flow(tmp_path, linked):
    cfg = config_for(tmp_path)
    target = cfg["manifest_path"]
    target.write_bytes(b"previous")
    if linked:
        link(tmp_path / "report", target)
        cfg["report_md_path"] = tmp_path / "report"
    else:
        cfg["report_md_path"] = target
    assert asyncio.run(suite.run_suite(cfg)) != 0
    cfg["cell_executor"].assert_not_awaited()
    assert target.read_bytes() == b"previous"


@pytest.mark.parametrize("bad", [None, {"status": "PASS"}, runner.FlowResult("other", "beta", "acme", "PASS")])
def test_unknown_executor_answer_is_reported(tmp_path, bad):
    cfg = config_for(tmp_path)
    cfg["cell_executor"] = AsyncMock(return_value=bad)
    assert asyncio.run(suite.run_suite(cfg)) != 0
    cell, = json.loads(cfg["manifest_path"].read_bytes())["cells"]
    assert cell["status"] in ("INCOMPLETE", "FAIL")
    assert cell["flow"] == "smoke_login" and cell["profile"] == "admin"


def test_invalid_flow_file_is_reported_without_source(tmp_path, monkeypatch, capsys):
    broken = tmp_path / "acme.py"
    broken.write_text("invalid acme private", encoding="utf-8")
    monkeypatch.setenv("TORQUE_BROWSER_FLOWS", str(broken))
    assert cli.main(["browser", "acme", "--target-org", "acme"]) == 2
    output = capsys.readouterr()
    assert "private" not in output.err and "SyntaxError" in output.err


@pytest.mark.parametrize("path_kind", ["document", "marker", "during capture", "linked"])
def test_browser_state_never_overwrites_other_work(world, tmp_path, monkeypatch, path_kind):
    path = tmp_path / "acme.json"
    from jsc_browser_tests import login
    from .test_browser_login_playwright import run

    protected = login.marker_path(path) if path_kind == "marker" else path
    if path_kind == "during capture":
        original = login.capture_state
        async def edit(*args, **kwargs):
            protected.write_bytes(b"acme draft")
            return await original(*args, **kwargs)
        monkeypatch.setattr(login, "capture_state", edit)
    else:
        if path_kind == "linked":
            protected = tmp_path / "beta.json"
            link(path, protected)
        protected.write_bytes(b"acme draft")
    assert run("--storage-state", str(path))[0] != 0
    assert protected.read_bytes() == b"acme draft"


def test_logout_preserves_foreign_replacement_with_playwright_shape(world, tmp_path):
    from .test_browser_login_playwright import run, logout
    path = tmp_path / "acme.json"
    assert run("--storage-state", str(path))[0] == 0
    path.write_text('{"cookies":[],"origins":[]}', encoding="utf-8")
    assert logout("--storage-state", str(path))[0] != 0
    assert path.is_file()
    assert run("--storage-state", str(path))[0] != 0


@pytest.mark.parametrize("kind", ["other", "link"])
def test_logout_only_removes_the_selected_file(world, tmp_path, monkeypatch, kind):
    from jsc_browser_tests import login
    from .test_browser_login_playwright import run, logout

    (tmp_path / "workspace.json").write_text("{}", encoding="utf-8")
    beta = tmp_path / "clients" / "beta"
    beta.mkdir(parents=True)
    monkeypatch.setenv("TORQUE_WORKSPACE", str(beta))
    path = beta / "state.json"
    assert run("--storage-state", str(path))[0] == 0
    if kind == "other":
        monkeypatch.setenv("TORQUE_WORKSPACE", str(tmp_path / "clients" / "acme"))
        requested = path
    else:
        requested = tmp_path / "link"
        link(requested, path)
    code, _, err = logout("--storage-state", str(requested))
    assert code == login.EXIT_USAGE
    assert ("another client's folder" if kind == "other" else "not a link") in err
    assert path.is_file()


def test_legacy_marker_and_regular_refresh_still_work(world, tmp_path):
    from jsc_browser_tests import login
    from .test_browser_login_playwright import run, logout
    path = tmp_path / "acme.json"
    path.write_text('{"cookies":[],"origins":[]}', encoding="utf-8")
    login.marker_path(path).write_text(json.dumps({"written_by": login.MARKER_TEXT, "file": path.name}), encoding="utf-8")
    assert run("--storage-state", str(path))[0] == 0
    assert run("--storage-state", str(path))[0] == 0
    assert logout("--storage-state", str(path))[0] == 0


def test_numeric_row_count_does_not_discard_the_manifest(tmp_path):
    cell = runner.FlowResult("acme", "admin", "acme", "PASS", side_effects={"rows": 3})
    report = manifest.write(tmp_path / "manifest.json", [cell], {}, [], audit_log=tmp_path / "audit.log")
    assert report["cells"][0]["test_record_ids"] == []


@pytest.mark.parametrize("state", [None, {}, {"cookies": [], "origins": []}, {"cookies": [None], "origins": []}])
def test_empty_browser_state_is_never_saved(tmp_path, monkeypatch, world, state):
    from jsc_browser_tests import login
    from .test_browser_login_playwright import run
    monkeypatch.setattr(login, "capture_state", AsyncMock(return_value=(state, "005000000000001", "acme@example.com")))
    path = tmp_path / "acme"
    assert run("--storage-state", str(path))[0] != 0
    assert not path.exists() and not login.marker_path(path).exists()


def test_different_browser_user_never_provisions(tmp_path, monkeypatch):
    from . import test_identity_report as identity
    identity.stub(monkeypatch, username="beta@example.com")
    ran = identity.fake_cell(monkeypatch)
    result = identity.run(tmp_path)
    assert not ran and result.overall_status == "INCOMPLETE"
    assert runner.identity_report(result)["status"] == "ORG_MISMATCH"


@pytest.mark.parametrize("source", ["seed", "org"])
def test_suite_keeps_the_original_org(tmp_path, monkeypatch, source):
    from . import test_identity_report as identity
    opened, _ = identity.stub(monkeypatch)
    ran = identity.fake_cell(monkeypatch)
    cfg = config_for(tmp_path)
    cfg.pop("cell_executor")
    cfg["target_org"] = "acme-dev"
    if source == "seed":
        cfg["seed"] = {"org_id_18": "00D000000000004AAA"}
    else:
        cfg["org_info"] = SimpleNamespace(org_id_18="00D000000000004AAA", detected_org_type="sandbox")
    assert asyncio.run(suite.run_suite(cfg)) != 0
    assert not ran
    opened.assert_not_awaited()


def test_spec_only_name_identifies_the_cell():
    class Acme(runner.BaseFlow):
        spec = FlowSpec("acme", "E1", writes=False)
        async def run(self, page, ctx, variation):
            return [step()]

    _, ctx = flow_and_context([], {})
    assert asyncio.run(run_cell(Acme(), ctx)).flow_name == "acme"


@pytest.mark.parametrize("token", ["experience_cloud_enabled", "state_country_picklist",
                                   "bucket_account_present", "test_record_overlay",
                                   "npsp_installed", "npsp_or_bucket_account", "portal_community_user_present"])
def test_failed_check_does_not_prove_a_feature_absent(monkeypatch, token):
    flow, ctx = flow_and_context([step()], {})
    flow.spec.requires = [token]
    monkeypatch.setenv("TORQUE_TEST_RECORD_OBJECT", "Account")
    ctx.sf.query = ctx.sf.package_namespaces = Mock(side_effect=SfError("acme private"))
    result = asyncio.run(run_cell(flow, ctx))
    assert result.overall_status == "INCOMPLETE" and "private" not in str(result)
    flow.provision.assert_not_awaited()


@pytest.mark.parametrize("token,name,message", [
    ("experience_cloud_enabled", "INVALID_TYPE", "sObject type 'Network' is not supported."),
    ("test_record_overlay", "INVALID_FIELD", "No such column 'Test_Record__c' on entity 'Account'."),
])
def test_an_object_or_field_the_org_does_not_have_skips_the_cell(monkeypatch, token, name, message):
    from jsc_browser_tests import sf_client
    flow, ctx = flow_and_context([step()], {})
    flow.spec.requires = [token]
    monkeypatch.setenv("TORQUE_TEST_RECORD_OBJECT", "Account")
    answer = json.dumps({"status": 1, "name": name, "message": "SELECT Id FROM X\n" + message})
    ctx.sf.query = Mock(side_effect=sf_client._failure("data query", 1, answer, ""))
    result = asyncio.run(run_cell(flow, ctx))
    assert result.overall_status == "SKIP"
    flow.provision.assert_not_awaited()


@pytest.mark.parametrize("code", [0, 1])
@pytest.mark.parametrize("name,stderr,expected", [
    ("INVALID_TYPE", "", "SKIP"),
    ("INVALID_FIELD", "", "SKIP"),
    ("REQUEST_LIMIT_EXCEEDED", "Warning: previous command returned INVALID_TYPE", "INCOMPLETE"),
    ("MALFORMED_QUERY", "No such column in a different query", "INCOMPLETE"),
    (None, "INVALID_FIELD", "INCOMPLETE"),
])
def test_query_failure_depends_on_the_cli_answer_not_the_exit_or_stderr(monkeypatch, code, name, stderr, expected):
    flow, ctx = flow_and_context([step()], {})
    flow.spec.requires = ["experience_cloud_enabled"]
    ctx.sf = SfClient("acme")
    stdout = json.dumps({"status": 1, "name": name, "message": "private example"}) if name else "not JSON"
    tool = Mock(return_value=SimpleNamespace(stdout=stdout, stderr=stderr, returncode=code))
    monkeypatch.setattr("jsc_browser_tests.sf_client.run_tool", tool)
    result = asyncio.run(run_cell(flow, ctx))
    assert tool.call_count == 1
    assert tool.call_args.args[0] == ["sf", "data", "query", "--query", "SELECT Id FROM Network LIMIT 1",
                                     "--target-org", "acme", "--json"]
    assert result.overall_status == expected and "private example" not in str(result)
    flow.provision.assert_not_awaited()


def test_a_failed_count_keeps_other_survivors(tmp_path, monkeypatch, capsys):
    registry = tmp_path / "objects.yml"
    registry.write_text("objects:\n" + "".join(f"  {obj}:\n    test_record_carrier: true\n"
                                               for obj in ("Account", "Contact", "Acme__c")), encoding="utf-8")
    monkeypatch.setenv("TORQUE_BROWSER_REGISTRY", str(registry))
    monkeypatch.setattr(SfClient, "query", Mock(side_effect=[[{"c": 2}], SfError("acme private"), [{"c": 1}]]))
    assert cli.main(["suite-teardown", "--target-org", "acme", "--runid", "TEST-one"]) == 4
    output = capsys.readouterr()
    assert "Account" in output.out and "Acme__c" in output.out
    assert "Contact" in output.err and "private" not in output.err


@pytest.mark.parametrize("body", [
    {"status": status, "result": {"records": []}} for status in (1, False, 0.0, None)
] + [{}, {"result": None}, {"result": {}}, {"result": {"records": [None]}},
     {"result": {"records": [], "done": False}}, {"result": {"records": [], "totalSize": 1}},
     {"result": {"records": [], "totalSize": False}}, {"result": {"records": [], "totalSize": 0.0}},
     {"result": {"records": [], "nextRecordsUrl": "acme"}}])
def test_incomplete_browser_query_is_not_empty(monkeypatch, body):
    reply = SimpleNamespace(stdout=json.dumps(body), stderr="", returncode=0)
    monkeypatch.setattr("jsc_browser_tests.sf_client.run_tool", Mock(return_value=reply))
    with pytest.raises(SfError):
        SfClient("acme").query("SELECT Id FROM Account")


@pytest.mark.parametrize("code", [0, 1])
def test_browser_errors_do_not_repeat_records(monkeypatch, code):
    reply = SimpleNamespace(stdout="acme private", stderr="acme private", returncode=code)
    monkeypatch.setattr("jsc_browser_tests.sf_client.run_tool", Mock(return_value=reply))
    with pytest.raises(SfError) as err:
        SfClient("acme").query("SELECT Id FROM Account")
    assert "private" not in str(err.value)


@pytest.mark.parametrize("changes", [{"IsActive": None}, {"IsActive": "false"}, {"Username": "beta@example.com"}])
def test_user_lookup_only_uses_confirmed_fields(changes):
    sf = SfClient("acme")
    sf.query = Mock(return_value=[{"Id": "005000000000001", "Username": "acme@example.com",
                                   "IsActive": True, **changes}])
    with pytest.raises(SfError):
        sf.find_user("ACME@example.com")


@pytest.mark.parametrize("result", [{}, {"result": None}, {"result": [{}]}, {"result": ["acme"]}])
def test_package_list_cannot_invent_an_absence(result):
    sf = SfClient("acme")
    sf._run_raw = Mock(return_value=result)
    with pytest.raises(SfError):
        sf.package_namespaces()



def test_vision_staging_preserves_unrelated_old_png(tmp_path, monkeypatch):
    monkeypatch.setenv("TORQUE_WORKSPACE", str(tmp_path))
    folder = tmp_path / "state" / "vision-staging"
    folder.mkdir(parents=True)
    image = folder / "acme.png"
    image.write_bytes(vision.PNG_MAGIC + b"acme")
    os.utime(image, (1, 1))
    assert vision.staging_gc() == 0
    assert image.exists()


def test_vision_staging_unavailable(tmp_path, monkeypatch):
    monkeypatch.setenv("TORQUE_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("TORQUE_EXTERNAL_AI", "on")
    monkeypatch.setattr(vision, "gemini_available", lambda: True)
    monkeypatch.setattr(vision, "_invoke_gemini", Mock(side_effect=AssertionError))
    folder = tmp_path / "state" / "vision-staging"
    folder.parent.mkdir()
    folder.write_text("acme")
    image = tmp_path / "acme.png"
    image.write_bytes(vision.PNG_MAGIC + b"acme")
    assert vision.analyze_screenshot(image).status == "STAGING_FAIL"
    assert folder.read_text() == "acme"


@pytest.mark.parametrize("severity,expected", [("P0", "ERROR"), ("P1", "WARN"), ("P2", "WARN")])
def test_vision_finding_overrides_clean_label(severity, expected):
    finding = {"severity": severity, "category": "other", "description": "banner", "evidence": "error"}
    status, rows, _ = vision._parse_response(json.dumps({"status": "OK", "findings": [finding]}))
    assert status == expected and rows[0].severity == severity


@pytest.mark.parametrize("answer", ['[{"status":"OK","findings":[]}]', '{"status":"OK","findings":[]} ]'])
def test_vision_review_must_be_an_object(answer):
    assert vision._parse_response(answer)[0] == "PARSE_FAIL"


@pytest.mark.parametrize("name,expected", [("smoke_case_worker_home", "case_worker"), ("after_save_form", "admin")])
def test_vision_profile_name(name, expected):
    assert vision._profile_from_filename(name, "admin") == expected


@pytest.mark.parametrize("nested", [True, False])
def test_vision_run_uses_manifest_profile_and_folder(tmp_path, monkeypatch, nested):
    from jsc_browser_tests.diagnostics import artifact_child
    data = {"runid": "acme", "cells": [{"artifact_dir": "c0", "profile": "case_worker"}]}
    (tmp_path / "manifest.json").write_text(json.dumps(data))
    cell = (artifact_child(tmp_path, "acme") if nested else tmp_path) / "c0"
    cell.mkdir(parents=True)
    shot = cell / "after.png"
    shot.write_bytes(vision.PNG_MAGIC + b"acme")
    monkeypatch.setattr(vision, "analyze_screenshot", lambda path, **kw: (path, kw["profile"]))
    assert vision.analyze_run_screenshots(tmp_path, flow_name="read") == [(shot, "case_worker")]


@pytest.mark.parametrize("directory", [True, False])
def test_vision_skips_links(tmp_path, monkeypatch, directory):
    source, target = tmp_path / "acme", tmp_path / "beta"
    target.mkdir()
    (target / "acme.png").write_bytes(vision.PNG_MAGIC + b"acme")
    try:
        if directory:
            source.symlink_to(target, target_is_directory=True)
        else:
            source.mkdir()
            (source / "acme.png").symlink_to(target / "acme.png")
    except OSError:
        pytest.skip("File links unavailable")
    monkeypatch.setattr(vision, "analyze_screenshot", lambda path, **kw: path)
    assert vision.analyze_run_screenshots(source, flow_name="read") == []


def test_private_file_on_a_volume_without_hard_links(tmp_path, monkeypatch):
    import errno
    from jsc_browser_tests.login import write_private

    def unsupported(*args, **kwargs):
        raise OSError(getattr(errno, "EOPNOTSUPP", errno.EPERM), "links unavailable")

    monkeypatch.setattr(os, "link", unsupported)
    path = tmp_path / "acme.json"
    write_private(path, "acme", new_only=True)
    with pytest.raises(FileExistsError):
        write_private(path, "beta", new_only=True)
    assert path.read_bytes() == b"acme"


@pytest.mark.parametrize("folder", ["CLIENTS", "Initiatives"])
def test_client_folder_names_are_checked_in_any_case(tmp_path, monkeypatch, folder):
    from jsc_browser_tests import login

    (tmp_path / "workspace.json").write_text("{}", encoding="utf-8")
    monkeypatch.setenv("TORQUE_WORKSPACE", str(tmp_path / "clients" / "acme"))
    assert login.workspace_folder_problem(tmp_path / folder / "beta" / "acme.json")


@pytest.mark.parametrize("kind", ["file", "folder", "damaged", "duplicate", "nested"])
def test_browser_does_not_substitute_an_alias_for_an_unreadable_seed(tmp_path, monkeypatch, kind):
    from jsc_browser_tests import login

    monkeypatch.delenv("TORQUE_TEST_USERS", raising=False)
    monkeypatch.setenv("TORQUE_WORKSPACE", str(tmp_path))
    beta = tmp_path / "beta"
    beta.mkdir()
    beta_seed = beta / "test-users.json"
    beta_seed.write_text('{"alias":"acme","users":{"admin":{"cli_alias":"beta"}}}', encoding="utf-8")
    config = tmp_path / "config"
    if kind == "folder":
        link(config, beta)
    else:
        config.mkdir()
        target = config / "test-users.json"
        if kind == "file":
            link(target, beta_seed)
        else:
            target.write_text({"damaged": "[", "duplicate": '{"alias":"beta","alias":"acme"}',
                               "nested": "[]"}[kind], encoding="utf-8")
    with pytest.raises(login.LoginError):
        login.seed_role("acme", "admin")


@pytest.mark.parametrize("extra", ['"file":"beta.json",', '"notes":"acme",', '"previous_sha256":"acme",'])
def test_logout_keeps_damaged_or_annotated_markers(tmp_path, extra):
    from jsc_browser_tests import login
    from .test_browser_login_playwright import logout

    path = tmp_path / "acme.json"
    path.write_text('{"cookies":[],"origins":[]}', encoding="utf-8")
    marker = login.marker_path(path)
    value = "{" + extra + json.dumps({"written_by": login.MARKER_TEXT, "file": path.name})[1:]
    marker.write_text(value, encoding="utf-8")
    assert logout("--storage-state", str(path))[0] != 0
    assert path.exists() and marker.read_text(encoding="utf-8") == value


@pytest.mark.parametrize("body", [
    '{"status":1,"status":0,"result":{"records":[]}}',
    'banner\n{"result":{"records":[{"Id":"acme"}],"records":[]}}',
    '{"result":{"records":[{"amount":1e999}]}}',
    '{"result":{"records":[],"detail":' + "[" * 12000 + "]" * 12000 + '}}',
], ids=["status", "rows", "number", "depth"])
def test_browser_does_not_silently_drop_ambiguous_evidence(monkeypatch, body):
    reply = SimpleNamespace(stdout=body, stderr="", returncode=0)
    monkeypatch.setattr("jsc_browser_tests.sf_client.run_tool", Mock(return_value=reply))
    with pytest.raises(SfError):
        SfClient("acme").query("SELECT Id FROM Account")


@pytest.mark.parametrize("response", [
    '{"status":"ERROR","status":"OK","findings":[]}',
    '{"status":"OK","findings":[{"severity":"P0"}],"findings":[]}',
])
def test_vision_cannot_discard_a_contradictory_result(response):
    assert vision._parse_response(response)[0] == "PARSE_FAIL"


def test_explicit_broken_client_cannot_silently_drop_the_role_check(tmp_path, monkeypatch):
    from jsc_browser_tests import login
    monkeypatch.delenv("TORQUE_TEST_USERS", raising=False)
    monkeypatch.setenv("TORQUE_WORKSPACE", "")
    with pytest.raises(login.LoginError):
        login.seed_role("acme", "admin")


@pytest.mark.parametrize("refresh", [False, True])
@pytest.mark.parametrize("failure", [KeyboardInterrupt, PermissionError])
def test_interrupted_publication_does_not_orphan_the_new_state(world, tmp_path, monkeypatch, refresh, failure):
    import io
    from jsc_browser_tests import login
    from .test_browser_login_playwright import run, logout

    path = tmp_path / "acme.json"
    if refresh:
        assert run("--storage-state", str(path))[0] == 0
    args = cli.build_parser().parse_args(["login", "--target-org", "acme-sbx", "--storage-state", str(path)])
    fake = {"cookies": [{"name": "acme", "value": "beta"}], "origins": []}
    monkeypatch.setattr(login, "capture_state", AsyncMock(return_value=(fake, "005000000000001", "acme@example.com")))
    original = login.write_private

    def interrupted(file, data, **options):
        original(file, data, **options)
        if file == path.resolve():
            raise failure("acme private")

    monkeypatch.setattr(login, "write_private", interrupted)
    out, err = io.StringIO(), io.StringIO()
    if failure is KeyboardInterrupt:
        with pytest.raises(KeyboardInterrupt):
            login.cmd_login(args, out, err)
    else:
        assert login.cmd_login(args, out, err) != 0
        assert "nothing was signed in" not in err.getvalue()
        assert "acme private" not in err.getvalue()
    assert json.loads(path.read_bytes()) == fake
    assert login.written_by_torque(path)
    assert logout("--storage-state", str(path))[0] == 0


@pytest.mark.parametrize("changed", ["state", "marker"])
def test_an_edit_during_marker_publication_survives_a_refresh(world, tmp_path, monkeypatch, changed):
    from jsc_browser_tests import login
    from .test_browser_login_playwright import run

    path = tmp_path / "acme.json"
    marker = login.marker_path(path)
    assert run("--storage-state", str(path))[0] == 0
    original = login.write_private
    edited = marker if changed == "marker" else path

    def another_window(file, data, **options):
        original(file, data, **options)
        if file == marker.resolve():
            edited.write_bytes(b"acme notes")

    monkeypatch.setattr(login, "write_private", another_window)
    assert run("--storage-state", str(path))[0] != 0
    assert edited.read_bytes() == b"acme notes"


@pytest.mark.parametrize("refresh", [False, True])
def test_unpublished_state_preserves_the_previous_pair(world, tmp_path, monkeypatch, refresh):
    from jsc_browser_tests import login
    from .test_browser_login_playwright import run

    path = tmp_path / "acme.json"
    marker = login.marker_path(path)
    if refresh:
        assert run("--storage-state", str(path))[0] == 0
    previous = [p.read_bytes() if p.exists() else None for p in (path, marker)]
    original = login.write_private

    def unavailable(file, data, **options):
        if file == path.resolve():
            raise PermissionError("acme private")
        original(file, data, **options)

    monkeypatch.setattr(login, "write_private", unavailable)
    code, command = run("--storage-state", str(path))
    assert code != 0
    assert "nothing was signed in" not in command.everything() and "acme private" not in command.everything()
    assert [p.read_bytes() if p.exists() else None for p in (path, marker)] == previous
