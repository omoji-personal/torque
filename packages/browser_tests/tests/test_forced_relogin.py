"""Synthetic coverage for orgs that require fresh login after Logout As."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from jsc_browser_tests import auth, matrix

ADMIN = "005000000000001AAA"
STAFF = "005000000000002AAA"
ORG = "00D000000000001AAA"
INSTANCE = "https://example.my.salesforce.com"


def test_forced_relogin_reauthenticates_once_and_observes_original_user(monkeypatch):
    monkeypatch.setattr(auth, "observe_user_id", AsyncMock(side_effect=[STAFF, auth.AuthError("unknown"), ADMIN]))
    monkeypatch.setattr(auth, "logout_as_user", AsyncMock())
    fresh = AsyncMock()
    result = asyncio.run(auth.restore_original_user(object(), INSTANCE, ADMIN, reauthenticate=fresh))
    fresh.assert_awaited_once()
    assert result["action"] == "REAUTHENTICATED" and result["user_id"] == ADMIN
    assert result["logout_observation_error"] == "AuthError: unknown"


@pytest.mark.parametrize("observed", [STAFF, auth.AuthError("still unknown")])
def test_relogin_without_original_identity_still_fails(monkeypatch, observed):
    monkeypatch.setattr(auth, "observe_user_id", AsyncMock(side_effect=[STAFF, auth.AuthError("unknown"), observed]))
    monkeypatch.setattr(auth, "logout_as_user", AsyncMock())
    with pytest.raises(auth.AuthError):
        asyncio.run(auth.restore_original_user(object(), INSTANCE, ADMIN, reauthenticate=AsyncMock()))


@pytest.mark.parametrize("logout_error,observed", [(None, STAFF), (auth.AuthError("logout failed"), auth.AuthError("unknown"))])
def test_reauthentication_does_not_mask_wrong_user_or_failed_logout(monkeypatch, logout_error, observed):
    monkeypatch.setattr(auth, "observe_user_id", AsyncMock(side_effect=[STAFF, observed]))
    monkeypatch.setattr(auth, "logout_as_user", AsyncMock(side_effect=logout_error))
    fresh = AsyncMock()
    with pytest.raises(auth.AuthError):
        asyncio.run(auth.restore_original_user(object(), INSTANCE, ADMIN, reauthenticate=fresh))
    fresh.assert_not_awaited()


def signed_in(org_id=ORG, instance=INSTANCE):
    return auth.AdminAuth("sf-x", org_id, instance, instance + "/secur/frontdoor.jsp?otp=already-used")


def cli(org_id=ORG, instance=INSTANCE):
    """The one CLI call that answers with a new single-use address and the org it is for."""
    return SimpleNamespace(org_frontdoor=Mock(return_value={
        "url": instance + "/secur/frontdoor.jsp?otp=synthetic-secret", "org_id": org_id, "username": "a@b.example"}))


def test_a_new_sign_in_address_is_used_once_and_never_shown():
    sf, page = cli(), SimpleNamespace(goto=AsyncMock())
    asyncio.run(auth.reauthenticate_admin(page, sf, signed_in()))
    sf.org_frontdoor.assert_called_once()
    assert [c.args[0] for c in page.goto.call_args_list] == [
        INSTANCE + "/secur/frontdoor.jsp?otp=synthetic-secret", INSTANCE + "/lightning/page/home"]
    page.goto.side_effect = RuntimeError(INSTANCE + "/secur/frontdoor.jsp?otp=synthetic-secret")
    with pytest.raises(auth.AuthError) as failure:
        asyncio.run(auth.reauthenticate_admin(page, sf, signed_in()))
    assert "synthetic-secret" not in str(failure.value) and failure.value.__cause__ is None


@pytest.mark.parametrize("sf,before", [
    (cli(org_id="00D000000000002AAA"), signed_in()),
    (cli(instance="https://other.my.salesforce.com"), signed_in()),
    (cli(org_id=""), signed_in()), (cli(), signed_in(org_id="")), (cli(org_id=""), signed_in(org_id=""))])
def test_an_alias_that_answers_for_another_or_an_unknown_org_is_not_opened(sf, before):
    page = SimpleNamespace(goto=AsyncMock())
    with pytest.raises(auth.AuthError, match="org changed"):
        asyncio.run(auth.reauthenticate_admin(page, sf, before))
    page.goto.assert_not_awaited()


def preflight(monkeypatch, sf):
    monkeypatch.setattr(matrix, "login_as_user", AsyncMock())
    monkeypatch.setattr(matrix, "observe_user_id", AsyncMock(side_effect=[ADMIN, STAFF]))
    monkeypatch.setattr(auth, "logout_as_user", AsyncMock())
    monkeypatch.setattr(auth, "observe_user_id", AsyncMock(side_effect=[STAFF, auth.AuthError("unknown"), ADMIN]))
    page = SimpleNamespace(goto=AsyncMock())
    return page, asyncio.run(matrix.login_as_preflight(page, {"users": {"staff": {"user_id": STAFF}}}, signed_in(), sf))


def test_the_preflight_passes_on_an_org_that_ends_the_admin_session(monkeypatch):
    page, result = preflight(monkeypatch, cli())
    assert result == {"staff": "PASS"} and page.goto.await_count == 2


def test_the_consultants_own_attached_browser_is_never_signed_in_again(monkeypatch):
    """An attached browser is only ever sent to the org's own address, never to a sign-in address."""
    page, result = preflight(monkeypatch, None)
    assert result["staff"] == "FAIL" and page.goto.await_count == 0


@pytest.mark.parametrize("channel,expected", [("frontdoor", True), ("cdp", False)])
def test_only_a_browser_torque_started_gets_a_client_to_sign_in_with(channel, expected):
    sf = object()
    assert auth.sign_in_client(SimpleNamespace(channel=channel), sf) is (sf if expected else None)
