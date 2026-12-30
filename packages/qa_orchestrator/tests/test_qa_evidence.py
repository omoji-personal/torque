"""Do not turn unavailable evidence into a pass, or include client text in a status."""
import json
from types import SimpleNamespace

import pytest

from jsc_qa import dispatcher, evidence

NOTE = "private Acme note"
ORG = "00D000000000001AAA"
ADMIN = "005000000000001AAA"
USER = "005000000000002AAA"


def reply(value, code=0):
    return SimpleNamespace(stdout=json.dumps(value), stderr="", returncode=code)


def test_query_keeps_fractional_values():
    rows = [{"Hours__c": 1.25}]
    assert evidence.query_rows(reply({"result": {"records": rows}})) == rows


def test_missing_output_is_unreadable_evidence():
    with pytest.raises(ValueError, match="Unreadable evidence"):
        evidence.loads(None)


@pytest.mark.parametrize("inconsistent", [
    {"analysis_scope": "no_logs_found"}, {"logs_unread": 1}, {"logs_cut_off": []},
    {"coverage": {"logs": 2, "checked": 1}}, {"coverage": {"logs": 1, "checked": 0}},
])
def test_log_coverage_has_to_agree(monkeypatch, inconsistent):
    evidence = {"logs_analyzed": 1, "analysis_scope": "latest_available_log", "findings": [],
                "summary": {"total": 0, "p0_count": 0, "p1_count": 0, "p2_count": 0}, **inconsistent}
    monkeypatch.setattr(dispatcher.subprocess, "run", lambda *a, **kw: reply(evidence))
    assert dispatcher.dispatch_side_eff("acme", "C5").status != "PASS"


def test_log_error_is_not_quoted_verbatim(monkeypatch):
    monkeypatch.setattr(dispatcher.subprocess, "run", lambda *a, **kw: reply({"error": NOTE}, 1))
    result = dispatcher.dispatch_side_eff("acme", "C5")
    assert result.status == "ERROR" and NOTE not in result.detail


@pytest.mark.parametrize("broken", [False, True])
def test_parity_handles_private_adapter_output(monkeypatch, tmp_path, broken):
    path = tmp_path / "config" / "parity.py"
    path.parent.mkdir()
    path.touch()
    monkeypatch.setenv("TORQUE_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("TORQUE_PARITY_SCRIPT", str(path))
    monkeypatch.setenv("TORQUE_BASELINE_ORG", "beta")

    def adapter(*a, **kw):
        if broken:
            raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, NOTE)
        return reply(NOTE)

    monkeypatch.setattr(dispatcher.subprocess, "run", adapter)
    result = dispatcher.dispatch_parity("acme", "C5")
    assert result.status == ("ERROR" if broken else "PASS")
    assert NOTE not in result.detail + result.raw_output


@pytest.fixture(params=["Funct-Pl", "Multi-Prof"])
def browser(tmp_path, monkeypatch, request):
    monkeypatch.setenv("TORQUE_WORKSPACE", str(tmp_path))
    monkeypatch.setattr(dispatcher, "_discover_available_flows", lambda *a: ["smoke_login"])
    return dispatcher.DISPATCHERS[request.param]


def cell(profile="admin", **change):
    identity = {"org_id_18": ORG, "org_verified_by": "username", "admin_before": ADMIN,
                "admin_username": "acme@example.com", "status": "OBSERVED"}
    if profile != "admin":
        identity.update(user_after_login_as=USER, admin_restored=ADMIN, restored=True, status="MATCHED")
    return {"flow": "smoke_login", "profile": profile, "target_org": "acme", "status": "PASS",
            "identity": identity, "steps": [{"status": "PASS", "detail": NOTE}], **change}


def test_longer_name_cannot_select_a_different_flow(browser, monkeypatch):
    calls = []
    monkeypatch.setattr(dispatcher.subprocess, "run", lambda *a, **kw: calls.append(a) or reply([]))
    assert browser("acme", "acme_smoke_login_beta").status == "MANUAL_REQUIRED"
    assert not calls


@pytest.mark.parametrize("cells", [
    [], {}, [None], [cell(), None], [cell(flow="beta")], [cell(status="FAIL")],
    [cell(status="INCOMPLETE")], [cell(status="SKIP")], [cell(target_org="beta")],
    [cell(identity={"status": "MISMATCH"})], [cell(), cell("standard", identity={"restored": False})],
])
def test_browser_exit_zero_is_not_sufficient(browser, monkeypatch, cells):
    monkeypatch.setattr(dispatcher.subprocess, "run", lambda *a, **kw: reply(cells))
    assert browser("acme", "smoke_login").status != "PASS"


def test_valid_browser_evidence_keeps_identities_without_step_notes(browser, monkeypatch):
    cells = [cell()] if browser is dispatcher.dispatch_funct_pl else [cell(), cell("standard")]
    monkeypatch.setattr(dispatcher.subprocess, "run", lambda *a, **kw: reply(cells))
    result = browser("acme", "smoke_login")
    assert result.status == "PASS" and result.metadata["identity"][0]["admin_before"] == ADMIN
    assert NOTE not in result.raw_output + result.detail + json.dumps(result.metadata)


@pytest.mark.parametrize("problem", ["start", "incomplete", "decode"])
def test_browser_unavailable_is_not_a_failed_change(browser, monkeypatch, problem):
    def run(*a, **kw):
        if problem == "start":
            raise PermissionError(NOTE)
        if problem == "decode":
            raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, NOTE)
        return reply([cell(status="INCOMPLETE")], 2)

    monkeypatch.setattr(dispatcher.subprocess, "run", run)
    result = browser("acme", "smoke_login")
    assert result.status in ("ERROR", "MANUAL_REQUIRED") and NOTE not in result.detail


@pytest.fixture
def prompt_root(tmp_path, monkeypatch):
    from jsc_ai_prompt_regression import harness

    root = tmp_path / "clients" / "acme"
    folder = root / "config" / "ai-fixtures"
    folder.mkdir(parents=True)
    monkeypatch.setenv("TORQUE_WORKSPACE", str(root))
    monkeypatch.setenv("TORQUE_EXTERNAL_AI", "on")
    monkeypatch.setenv("TORQUE_AI_FIXTURES", str(folder))
    monkeypatch.setattr(harness, "gemini_available", lambda: True)
    return folder, harness


@pytest.mark.parametrize("problem", ["link", "file", "unreadable"])
def test_prompt_dispatch_rechecks_the_configured_root(prompt_root, tmp_path, monkeypatch, problem):
    folder, harness = prompt_root
    called = []
    monkeypatch.setattr(harness, "replay_directory", lambda *a: called.append(a) or [])
    if problem == "unreadable":
        def deny(*a):
            raise PermissionError(NOTE)
        monkeypatch.setattr(harness, "gemini_available", lambda: False)
        monkeypatch.setattr(type(folder), "iterdir", deny)
    else:
        folder.rename(folder.with_name("original"))
        if problem == "link":
            beta = tmp_path / "clients" / "beta"
            beta.mkdir()
            try:
                folder.symlink_to(beta, target_is_directory=True)
            except (OSError, NotImplementedError):
                pytest.skip("symlinks unavailable")
        else:
            folder.touch()
    result = dispatcher.dispatch_ai_prompt("acme", "D1")
    assert result.status == "ERROR" and not called and NOTE not in result.detail


@pytest.mark.parametrize("status", ["GEMINI_UNAVAILABLE", "FIXTURE_INVALID", "NOT_TRUSTED", "MODELS_EXHAUSTED"])
def test_unavailable_prompt_is_not_a_failed_contract(prompt_root, monkeypatch, status):
    _, harness = prompt_root
    result = harness.ReplayResult("acme", status)
    monkeypatch.setattr(harness, "replay_directory", lambda *a: [result])
    answer = dispatcher.dispatch_ai_prompt("acme", "D1")
    assert answer.status in ("ERROR", "MANUAL_REQUIRED")
    assert "Replayed 1" not in answer.detail and answer.metadata["failed"] == 0


def test_browser_child_keeps_shared_packages(browser, tmp_path, monkeypatch):
    folder = str(tmp_path / "shared packages")
    monkeypatch.setenv("PYTHONPATH", folder)

    def run(*a, **kw):
        assert folder in kw["env"]["PYTHONPATH"].split(dispatcher.os.pathsep)
        return reply([])

    monkeypatch.setattr(dispatcher.subprocess, "run", run)
    browser("acme", "smoke_login")


@pytest.mark.parametrize("problem", ["org", "same", "admin", "profile", "empty", "step", "only_admin"])
def test_typing_pass_is_not_enough_to_confirm_multiple_users(tmp_path, monkeypatch, problem):
    monkeypatch.setenv("TORQUE_WORKSPACE", str(tmp_path))
    monkeypatch.setattr(dispatcher, "_discover_available_flows", lambda *a: ["smoke_login"])
    rows = [cell(), cell("standard")]
    if problem == "org":
        rows[1]["identity"]["org_id_18"] = "00D000000000002AAA"
    elif problem == "same":
        rows[1]["identity"]["user_after_login_as"] = ADMIN
    elif problem == "admin":
        rows[1]["identity"]["admin_restored"] = USER
    elif problem == "profile":
        rows[1]["profile"] = []
    elif problem == "empty":
        rows[1]["steps"] = []
    elif problem == "step":
        rows[0]["steps"][0]["status"] = "FAIL"
    else:
        rows = rows[:1]
    monkeypatch.setattr(dispatcher.subprocess, "run", lambda *a, **kw: reply(rows))
    assert dispatcher.dispatch_multi_prof("acme", "smoke_login").status == "ERROR"
