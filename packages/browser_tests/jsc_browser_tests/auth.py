"""auth.py — Salesforce authentication for browser tests.

Per design-v4 Closure 3: sf CLI frontdoor URL for admin context + Login As for
non-admin profiles. NEVER stores passwords/tokens in test-user seed.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import NamedTuple
from urllib.parse import unquote, urlsplit
from .diagnostics import exception_detail


class AuthError(Exception):
    """Raised when sf CLI auth/frontdoor URL retrieval fails."""


class AdminAuth(NamedTuple):
    target_org: str
    org_id_18: str
    instance_url: str
    frontdoor_url: str  # CONTAINS access token; do NOT log or commit
    username: str = ""  # the username sf resolves for the alias
    api_version: str = ""

    def __repr__(self) -> str:
        # The sign-in address is kept out, so that an accidental print, log line or
        # traceback of this object cannot show it (as relay.Minted does).
        return (f"AdminAuth(target_org={self.target_org!r}, org_id_18={self.org_id_18!r}, "
                f"instance_url={self.instance_url!r}, frontdoor_url='[hidden]', username={self.username!r}, "
                f"api_version={self.api_version!r})")

    __str__ = __repr__


def get_admin_auth(sf_client, target_org: str, *, path: str | None = None,
                   api_version: str | None = None) -> AdminAuth:
    """Authenticate as the alias's user via the injected SfClient; return frontdoor URL.

    One CLI call answers everything: the single-use address, the org ID and the
    username it is for. The instance address is the address's own origin. No
    `sf org display` call is made (older CLIs print the access token there).
    The frontdoor URL signs a browser in: never log/commit it, and navigate to it
    at once (it is valid once, for about a minute).
    """
    minted = sf_client.org_frontdoor(target_org, path=path, api_version=api_version)
    frontdoor = minted.get("url") or ""
    origin = urlsplit(frontdoor)
    if origin.scheme != "https" or not origin.hostname:
        raise AuthError(f"sf org open returned no url for {target_org}")
    return AdminAuth(
        target_org=target_org,
        org_id_18=minted.get("org_id") or "",
        instance_url=f"https://{origin.netloc}",
        frontdoor_url=frontdoor,
        username=minted.get("username") or "",
        api_version=api_version or "",
    )


@dataclass
class BrowserSession:
    """A page ready to drive, plus how to tear it down.

    Two channels, chosen by whether a CDP endpoint is configured:

    * **frontdoor** (default) — launch our own browser and establish the session from the sf CLI
      access token. Works only where the org does NOT enforce passkey/MFA; where it does, the
      token cannot carry the second factor and Salesforce serves the login form instead.
    * **cdp** — attach to a browser the OPERATOR already launched and authenticated. Required for
      passkey orgs: automation-launched Chrome disables extensions, so a password manager holding
      the passkey is unreachable by construction. See docs/browser-sign-in.md.
    """
    # Playwright's objects name the page's address in their repr, which can be the sign-in
    # address while it loads: kept out of this object's repr.
    page: object = field(repr=False)
    channel: str          # "frontdoor" | "cdp"
    browser: object = field(repr=False)
    context: object = field(repr=False)
    owns_browser: bool    # False when attached — never close the operator's browser
    guarded: bool = False  # connected mode: the page's username must match the alias's


async def open_session(pw, admin_auth, *, cdp_endpoint: str | None = None,
                       headed: bool = False, timeout: int = 30000) -> BrowserSession:
    """Return a BrowserSession with an authenticated page, via CDP or frontdoor.

    In a connected Torque workspace, the org is checked against the client's consent
    and a granted browser window first, and every request of the browser context is
    checked against that org before it is sent (torque.browser_guard)."""
    browser = context = None
    guard = None
    try:
        from torque.browser_guard import GuardRefused, connected_guard
    except ImportError:
        connected_guard = None
    if connected_guard is not None:
        try:
            guard = connected_guard(admin_auth.target_org)
        except GuardRefused as exc:
            raise AuthError(f"connected mode: {exc}") from None
    # The last check before a navigation to the sign-in address, in every mode (an attached
    # browser is sent to the org's own address instead, and is refused in connected mode).
    problem = debug_env_problem()
    if problem and (guard is not None or not cdp_endpoint):
        raise AuthError(("connected mode: " if guard is not None else "") + problem)
    if guard is not None and getattr(guard, "delegated", True) and headed:
        raise AuthError("connected mode: a browser window granted by a delegated approver runs headless "
                        "only; run without --headed")
    if guard is not None and cdp_endpoint:
        raise AuthError("connected mode: an attached (CDP) browser cannot be guarded; Torque launches its own "
                        "browser, whose requests it checks before they are sent")
    if cdp_endpoint:
        page = None
        try:
            browser = await pw.chromium.connect_over_cdp(cdp_endpoint)
            if not browser.contexts:
                raise AuthError("Configured CDP browser has no context")
            context = browser.contexts[0]
            if guard is not None:
                from torque.browser_guard import install
                await install(context, guard)
            page = await context.new_page()  # never navigate away from an operator's draft
            await page.goto(admin_auth.instance_url, wait_until="domcontentloaded", timeout=timeout)
            title = await page.title()
            if "login" in (title or "").lower():
                raise AuthError("Configured CDP browser is not logged into the selected org")
            return BrowserSession(page=page, channel="cdp", browser=browser,
                                  context=context, owns_browser=False)
        except Exception as exc:
            if page is not None:
                try: await page.close()
                except Exception: pass
            # Connection URLs can also carry credentials. Never echo an attachment URL.
            raise AuthError(f"CDP session setup failed ({type(exc).__name__}); check the selected browser's authentication") from None

    try:
        launch_options, context_options = {}, {}
        if guard is not None:
            from torque.browser_guard import launch_options as guarded_options
            launch_options, context_options = guarded_options(guard)
        browser = await pw.chromium.launch(headless=not headed, **launch_options)
        context = await browser.new_context(**context_options)
        if guard is not None:
            from torque.browser_guard import install
            await install(context, guard)
        page = await context.new_page()
        await page.goto(admin_auth.frontdoor_url, wait_until="domcontentloaded", timeout=timeout)
        title = await page.title()
        if "login" in (title or "").lower():
            raise AuthError("Frontdoor did not establish a session")
        return BrowserSession(page=page, channel="frontdoor", browser=browser,
                              context=context, owns_browser=True, guarded=guard is not None)
    except Exception as exc:
        # Playwright includes the full navigated frontdoor URL in many exceptions.
        # Close only our resources and retain the exception type, never its URL/message.
        if context is not None:
            try: await context.close()
            except Exception: pass
        if browser is not None:
            try: await browser.close()
            except Exception: pass
        raise AuthError(f"Frontdoor session setup failed ({type(exc).__name__}); check authentication or use an authenticated TORQUE_BROWSER_CDP session") from None


async def close_session(sess) -> None:
    """Tear down only what we created. Never closes an attached operator browser."""
    if sess is None:
        return
    if sess.owns_browser:
        try: await sess.context.close()
        except Exception: pass
        try: await sess.browser.close()
        except Exception: pass
    elif sess.channel == "cdp":
        try: await sess.page.close()
        except Exception: pass


def debug_env_problem(env=None) -> str | None:
    """Playwright settings that would print the navigated frontdoor URL (DEBUG, DEBUG_FILE)
    or show it in a visible inspector (PWDEBUG), else None. Any non-empty DEBUG counts:
    Node's debug module turns Playwright's pw:* logs on for *, pw*, p* and other patterns."""
    import os
    env = os.environ if env is None else env
    found = [name for name in ("DEBUG", "PWDEBUG", "DEBUG_FILE") if env.get(name)]
    if not found:
        return None
    return (f"{', '.join(found)} is set; Playwright debugging prints the sign-in address the browser is sent "
            "to, or shows it in a visible inspector, so a browser run that signs in does not start with it. "
            "Unset it and run again. To debug a journey, sign in with `torque browser login --storage-state "
            "PATH` first and debug a script that loads that file")


def refuse_debug_env_before_sign_in(cdp_endpoint: str | None = None) -> None:
    """Call before Playwright starts (its driver reads these variables when it starts), in
    every mode. Refused whenever the run will navigate to a sign-in address: always in
    connected mode, and otherwise unless the run attaches to a browser (cdp_endpoint) that
    is sent to the org's own address instead."""
    problem = debug_env_problem()
    if not problem:
        return
    if in_connected_mode():
        raise AuthError("connected mode: " + problem)
    if not cdp_endpoint:
        raise AuthError(problem)


def in_build_only_mode() -> bool:
    """This run is in a build-only Torque workspace, read as the gate reads it
    (torque.gate._workspace_mode: the strictest workspace wins, and one whose
    configuration cannot be read is build-only): the workspace TORQUE_WORKSPACE selects,
    or one at or above the working folder. Without Torque installed there is no
    workspace mode to read."""
    import os
    from pathlib import Path
    try:
        from torque import gate
    except ImportError:
        return False
    folders = []
    selected = os.environ.get("TORQUE_WORKSPACE")
    if selected:
        path = Path(selected).expanduser()
        folders.append(path.parent.parent if (path / "client.json").is_file() else path)
    folders.append(Path(os.getcwd()))
    for folder in folders:
        try:
            if gate._workspace_mode(Path(os.path.realpath(folder)))[1] == "build-only":
                return True
        except OSError:
            return True
    return False


def in_connected_mode() -> bool:
    """This run is in a connected Torque workspace (or that cannot be ruled out)."""
    try:
        from jsc_revert.wrappers import _common
    except ImportError:
        return False
    try:
        return _common._connected_scope() is not None
    except _common.IndeterminateScope:
        return True


def cdp_endpoint_from_env() -> str | None:
    """JSC_BROWSER_CDP, e.g. http://127.0.0.1:9222. Unset -> frontdoor channel."""
    import os
    v = (os.environ.get("TORQUE_BROWSER_CDP") or os.environ.get("JSC_BROWSER_CDP") or "").strip()
    return v or None


async def observe_user_id(page) -> str:
    """Read the active page's user, never the independently authenticated CLI user.

    Salesforce documents this Aura value provider in its Embedded Messaging setup
    examples. It is not available in every UI; absence is unknown identity, never
    proof that Login As succeeded. Live browser acceptance is still required.
    """
    try:
        await page.wait_for_function("""() => {
            try { return Boolean(window.$A && window.$A.get('$SObjectType.CurrentUser.Id')); }
            catch (_) { return false; }
        }""", timeout=10000)
        value = await page.evaluate("""() => {
            try { return window.$A && window.$A.get('$SObjectType.CurrentUser.Id'); }
            catch (_) { return null; }
        }""")
    except Exception as exc:
        raise AuthError(f"Current browser user could not be observed ({type(exc).__name__})") from None
    if not isinstance(value, str) or not re.fullmatch(r"005[A-Za-z0-9]{12}(?:[A-Za-z0-9]{3})?", value):
        raise AuthError("Current browser User Id is unavailable; named-user coverage is unverified")
    return value


UI_API_VERSION = "62.0"  # fallback when sf org display names no apiVersion
_USER_ID = r"005[A-Za-z0-9]{12}(?:[A-Za-z0-9]{3})?"
_USERNAME = r"[^\s@]{1,80}@[^\s@]{1,80}"
# Runs in the page: a same-origin UI API read of the page user's own Username (the
# Lightning domain serves it on the session; the REST root does not). Only the HTTP
# status and the Username string come back; the response body stays in the page.
_PAGE_USERNAME_JS = r"""async ([version, userId]) => {
    try {
        const response = await fetch('/services/data/v' + version + '/ui-api/records/' + userId
                                     + '?fields=User.Username',
                                     {credentials: 'same-origin', headers: {Accept: 'application/json'}});
        if (!response.ok) return {status: response.status, username: null};
        const body = await response.json();
        const field = body && body.apiName === 'User' && body.fields && body.fields.Username;
        return {status: response.status, username: field && typeof field.value === 'string' ? field.value : null};
    } catch (_) { return {status: 0, username: null}; }
}"""


async def observe_username(page, user_id: str, api_version: str | None = None) -> str:
    """Read the Username of the page's user (its Aura User Id) from inside the page.

    A Salesforce username is globally unique, so matching it with the username sf
    resolves for the org alias proves both the org and the user. Unknown is an error,
    never a match; only the Username is kept, never the response."""
    version = api_version if isinstance(api_version, str) and re.fullmatch(r"\d{2,3}\.0", api_version) \
        else UI_API_VERSION
    if not isinstance(user_id, str) or not re.fullmatch(_USER_ID, user_id):
        raise AuthError("Browser username cannot be read without a valid User Id")
    try:
        found = await page.evaluate(_PAGE_USERNAME_JS, [version, user_id])
    except Exception as exc:
        raise AuthError(f"Browser username could not be read ({type(exc).__name__})") from None
    status = found.get("status") if isinstance(found, dict) else None
    username = found.get("username") if isinstance(found, dict) else None
    if status != 200:
        code = status if isinstance(status, int) else "no response"
        raise AuthError(f"Browser username could not be read (UI API HTTP {code})")
    if not isinstance(username, str) or not re.fullmatch(_USERNAME, username):
        raise AuthError("Browser username is unavailable in the UI API response")
    return username


def login_as_path(org_id: str, user_id: str) -> str:
    """The Login As servlet's path inside the org, for an admin's session. It holds no
    credential (an org ID and a User Id). The address is not a documented Salesforce
    interface; the user's Setup page (user_setup_path) is the documented way in."""
    return f"/servlet/servlet.su?oid={org_id}&suorgadminid={user_id[:15]}&retURL=%2F&targetURL=%2F"


def user_setup_path(user_id: str) -> str:
    """The user's page in Setup, where an admin finds the Login button."""
    return f"/lightning/setup/ManageUsers/page?address=%2F{user_id}%3Fnoredirect%3D1"


def same_user(observed: str, expected: str) -> bool:
    return bool(observed and expected and observed[:15] == expected[:15])


LOGIN_AS_CHECKS = ("Check in Setup that Login Access Policies has \"Administrators Can Log in as Any User\" on "
                   "(or that the user granted login access), that the signed-in admin has Modify All Data, and "
                   "that the test user is active and not an API-only user.")


async def login_as_user(page, instance_url: str, target_user_id: str,
                        org_id_18: str | None = None) -> None:
    """Switch the active session from admin to a target user (Login As / "su").

    Primary path is the direct Login-As servlet
    (`/servlet/servlet.su?oid=<org>&suorgadminid=<user15>`), which is far more
    reliable than the Setup UI "Login" link — that link is gated by the
    "Administrators Can Log in as Any User" preference, renders inside a classic
    iframe, and/or sits in Lightning shadow DOM, so role/text locators miss it
    (empirically not found on sample-sandbox 2026-06-02). The servlet drops into
    Classic; we then navigate to a Lightning URL so the impersonated session runs
    in LEX like a real end user.

    Args:
        page: Playwright Page (already authenticated as admin)
        instance_url: org's instance URL (https://x.my.salesforce.com)
        target_user_id: 15- or 18-char User Id (per test-users.json seed)
        org_id_18: org id (enables the servlet path; required for reliable Login As)
    """
    if not isinstance(target_user_id, str) or not re.fullmatch(r"005[A-Za-z0-9]{12}(?:[A-Za-z0-9]{3})?", target_user_id):
        raise AuthError("Login As requires a valid 15- or 18-character User Id")
    if org_id_18:
        uid15 = target_user_id[:15]
        su = instance_url + login_as_path(org_id_18, uid15)
        try:
            response = await page.goto(su, wait_until="domcontentloaded", timeout=30000)
        except Exception as exc:
            # The address holds no credential, but the error text is not needed: its type is.
            raise AuthError(f"Login As could not be opened ({type(exc).__name__}). " + LOGIN_AS_CHECKS) from None
        await page.wait_for_timeout(2500)  # impersonation handshake
        status = getattr(response, "status", None)
        if isinstance(status, int) and status >= 400:
            raise AuthError(f"Login As was refused by the org (HTTP {status}); the user was not switched. "
                            + LOGIN_AS_CHECKS)
        if "/servlet/servlet.su" in str(getattr(page, "url", "") or ""):
            # With the org's Log in as policy off the servlet answers nothing: the browser
            # simply stays there, still as the admin. Say so, instead of going on to a
            # Lightning page that would render as the admin.
            raise AuthError("Login As did not switch user: the browser stayed on the Login As address. "
                            + LOGIN_AS_CHECKS)
        await page.goto(f"{instance_url}/lightning/page/home",
                        wait_until="domcontentloaded", timeout=30000)
        await page.wait_for_load_state("domcontentloaded", timeout=30000)
        return

    # Legacy fallback: Setup UI "Login" link (only if org id wasn't provided).
    user_detail_url = f"{instance_url}/lightning/setup/ManageUsers/page?address=%2F{target_user_id}"
    await page.goto(user_detail_url, wait_until="domcontentloaded", timeout=30000)
    try:
        await page.get_by_role("link", name="Login").click(timeout=10000)
    except Exception:
        try:
            classic_frame = page.frame_locator("iframe[title*='Setup'], iframe.setupcomp")
            await classic_frame.get_by_role("link", name="Login").click(timeout=10000)
        except Exception as e:
            raise AuthError(
                f"Could not Login As user {target_user_id} (no org_id_18 for the "
                f"servlet path, and the UI Login link was not found): {exception_detail(e)}") from None
    await page.wait_for_load_state("domcontentloaded", timeout=30000)


async def logout_as_user(page, instance_url: str) -> None:
    """Return to admin context via Logout As link."""
    # Navigate home; Logout As link is typically in the global header
    await page.goto(f"{instance_url}/lightning/page/home",
                    wait_until="domcontentloaded", timeout=30000)
    # Three lookups, each waiting for its element (the banner renders later than the
    # Lightning shell): the banner's link by its accessible name; the banner's text, for a
    # Lightning page that does not expose it as a named link; and the Classic link by its
    # address, which Lightning pages do not have.
    lookups = (lambda: page.get_by_role("link", name="Log out as"),
               lambda: page.get_by_text("Log out as", exact=False).first,
               lambda: page.locator("a[href*='servlet.sulogout']"))
    for lookup in lookups:
        try:
            await lookup().click(timeout=10000)
            break
        except Exception:
            continue
    else:
        raise AuthError("Could not return from Login As; stop this browser run and restore the admin session.")
    await page.wait_for_load_state("domcontentloaded", timeout=15000)
    # Logout As can land on a Classic Setup page. The active-user observer reads
    # Lightning's Aura value provider, so return to Lightning before observing.
    # This navigation does not establish identity: restore_original_user still
    # requires a fresh match with the original browser user's ID.
    await page.goto(f"{instance_url}/lightning/page/home",
                    wait_until="domcontentloaded", timeout=30000)


def sign_in_client(sess, sf):
    """The CLI client a run may sign this browser in with again, or None for an attached one: the consultant's own
    browser is only ever sent to the org's own address, never to a sign-in address."""
    return sf if getattr(sess, "channel", "") == "frontdoor" else None


async def reauthenticate_admin(page, sf, admin_auth) -> None:
    """Sign the browser in again, for an org that ends the admin's session on Logout As ("Force relogin after
    Login-As-User").

    The first sign-in address was valid once, so a new one is asked for, and it must be for the same org. The caller
    still has to observe the original user. No navigation error is repeated: it can hold the address.
    """
    try:
        fresh = get_admin_auth(sf, admin_auth.target_org)
    except AuthError:
        raise
    except Exception as exc:
        raise AuthError(f"No new admin sign-in was available ({type(exc).__name__})") from None
    if (not admin_auth.org_id_18 or fresh.org_id_18[:15] != admin_auth.org_id_18[:15]
            or fresh.instance_url != admin_auth.instance_url):
        raise AuthError("The selected org changed before the admin could sign in again")
    try:
        await page.goto(fresh.frontdoor_url, wait_until="domcontentloaded", timeout=30000)
        await page.goto(f"{admin_auth.instance_url}/lightning/page/home",
                        wait_until="domcontentloaded", timeout=30000)
    except Exception as exc:
        raise AuthError(f"Signing the admin in again failed ({type(exc).__name__})") from None


async def restore_original_user(page, instance_url: str, baseline_user: str, *, reauthenticate=None) -> dict:
    """Observe actual session state before deciding whether Logout As is needed.

    A failed Login As can leave the original user active. Conversely, an action
    timeout does not establish which user is now active. Only a fresh observation
    of the original User Id proves restoration; unknown identity remains failure.

    `reauthenticate` signs the browser in again, once, and only when Logout As completed
    and no user can be observed after it: some orgs end the admin's session there. After a
    failed Logout As, or with another user in the page, it is not called.
    """
    initial_error = None
    try:
        current = await observe_user_id(page)
    except Exception as exc:
        current = None
        initial_error = exception_detail(exc)
    if same_user(current, baseline_user):
        return {"status": "OBSERVED", "user_id": current, "action": "ALREADY_BASELINE"}

    action_error = None
    try:
        await logout_as_user(page, instance_url)
    except Exception as exc:
        action_error = exception_detail(exc)
    action, ended = "LOGOUT_AS", None
    try:
        restored = await observe_user_id(page)
    except Exception as exc:
        detail = exception_detail(exc)
        if action_error:
            detail = action_error + "; " + detail
        if action_error or reauthenticate is None:
            raise AuthError("Original browser user could not be observed after Logout As: " + detail) from None
        action, ended = "REAUTHENTICATED", detail
        try:
            await reauthenticate()
            restored = await observe_user_id(page)
        except Exception as again:
            raise AuthError("Original browser user could not be observed after Logout As and a new sign-in: "
                            + exception_detail(again)) from None
    if not same_user(restored, baseline_user):
        raise AuthError("Logout As did not restore the original browser user")
    evidence = {"status": "OBSERVED", "user_id": restored, "action": action}
    if ended:
        evidence["logout_observation_error"] = ended
    if initial_error:
        evidence["initial_observation_error"] = initial_error
    if action_error:
        # Keep the failed action evidence even when a later observation proves
        # that the identity actually returned to baseline.
        evidence["action_warning"] = action_error
    return evidence


# ── Forbidden patterns for replay-script sanitizer (per design-v4 Closure 4) ──
import re

FORBIDDEN_REPLAY_PATTERNS = [
    re.compile(r"frontdoor\.jsp\?sid="),
    re.compile(r"\bsid=[\w!.\-]+", re.IGNORECASE),
    # The single-use sign-in address the CLI issues today (frontdoor.jsp?otp=...), also
    # URL-encoded, and the endpoint that issues it.
    re.compile(r"frontdoor\.jsp(?:\?|%3f)[^\s\"'<>]*?otp(?:=|%3d)", re.IGNORECASE),
    re.compile(r"services(?:/|%2f)oauth2(?:/|%2f)singleaccess", re.IGNORECASE),
    re.compile(r"access_?token", re.IGNORECASE),
    re.compile(r"Bearer\s+[\w.\-]+"),
    re.compile(r"Authorization:\s*\w+"),
    re.compile(r"Cookie:\s*[\w=;]+"),
    re.compile(r"oauth_token"),
    re.compile(r"refresh_?token", re.IGNORECASE),
]


# A script can hold an address percent-encoded several times and decode it before it
# navigates. The text is decoded up to this many times and every round is scanned.
DECODE_ROUNDS = 4
SCAN_LIMIT = ("This is a scan of the script's text for known credential shapes: it cannot prove that code "
              "which builds or decodes an address at run time holds none.")


def _decoded_rounds(content: str) -> tuple[list[str], bool]:
    """The text, then each percent-decoding of it that changes something, up to
    DECODE_ROUNDS; and whether it would still change after the last round."""
    rounds = [content]
    for _ in range(DECODE_ROUNDS):
        decoded = unquote(rounds[-1])
        if decoded == rounds[-1]:
            return rounds, False
        rounds.append(decoded)
    return rounds, unquote(rounds[-1]) != rounds[-1]


def scan_replay_script(content: str) -> list[str]:
    """Scan replay-script content for forbidden credential patterns, in the text as it
    is and after each of up to DECODE_ROUNDS rounds of percent-decoding.

    Returns list of human-readable violation descriptions (empty if clean). A
    description never contains the matched value.
    """
    violations = []
    rounds, deeper = _decoded_rounds(content)
    for pattern in FORBIDDEN_REPLAY_PATTERNS:
        for depth, text in enumerate(rounds):
            matches = pattern.findall(text)
            if matches:
                found = "found" if depth == 0 else f"found after {depth} round(s) of percent-decoding"
                violations.append(f"forbidden pattern {pattern.pattern!r} {found} "
                                  f"({len(matches)} occurrence(s); matched values redacted)")
                break
    if deeper:
        violations.append(f"text is still percent-encoded after {DECODE_ROUNDS} rounds of decoding, so what it "
                          "holds cannot be scanned; decode it by hand and scan the result")
    return violations
