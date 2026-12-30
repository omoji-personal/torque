# Browser sign-in

`torque browser login` sends a browser to an org the Salesforce CLI is already authorized for,
through the Salesforce front door. No password is typed. Torque keeps the Salesforce sign-in
address out of its output, files and error messages. Check what your host and browser record.
The command is unavailable in connected or build-only workspaces (exit 6).

**What the redirect proves.** Exit 0 in host-tab mode means the browser tab was sent to the
org's single-use sign-in address for the alias's user. It does not prove that the page loaded,
that Lightning is usable, or what another user can see. Wait for the org's page and confirm
the signed-in user in it before testing.

**When the consultant is needed.** The command cannot fix these; it stops or the tab shows
them, and the consultant acts outside the agent:

- an expired password: the tab shows "Change Your Password" (the CLI and API keep working);
- a revoked or expired CLI authorization: exit 3, `sf org login web --alias ALIAS`;
- a user with no login access for `--as-user`: the org's Log in as policy, or the user's grant;
- device verification or a second factor that the front door does not satisfy.

Status: one live host-tab run (Claude Code with the Chrome extension, Windows) sent a tab into
a practice org without printing an address; everything else is offline tests. The
[checklist](#what-a-live-run-still-has-to-prove) at the end says what a live run must still show.

## Why a command for this

The Salesforce CLI can produce a sign-in address for an org it is authorized for
(`sf org open --url-only`). That address signs in whoever opens it, once, for about a minute.
Whatever a command prints reaches the AI session, so the rules tell an agent never to run that
command. An agent that drives a browser tab therefore had no way to sign the tab in, and asked
the consultant to do it by hand.

`torque browser login` closes that gap. The session only ever sees a local address.

## Two modes

| Mode | For | Needs | Check |
| --- | --- | --- | --- |
| Host tab (default) | An agent driving a browser tab with its host's browser tool | The Salesforce CLI | `torque doctor --for browser-login` |
| Session file (`--storage-state PATH`) | A scripted Playwright browser | The Salesforce CLI, the `browser` extra and Playwright Chromium | `torque doctor --for browser` |

## Host tab

```sh
torque browser login --target-org ALIAS --workspace W --client NAME
```

1. The command checks the alias with the Organization query, compares the org with the
   client's own records, starts a listener on `127.0.0.1` and prints one line: a local
   address such as `http://127.0.0.1:52344/Zk3v...`. It then waits. Run it in the background.
2. Navigate the browser tab to that address with the host's browser tool. Do not fetch it
   with curl or a web fetch tool. The default check requires a browser navigation.
3. At that moment the command asks the CLI for the single-use address and answers the tab
   with a redirect to it. The command prints that the tab was sent (event `sent`,
   `session_verified: false`), the org ID and the kind from `IsSandbox` (`sandbox`,
   `production` or `unknown`). It reports the edition, username and User Id when known.
   It exits 0 without seeing the tab.
4. In Lightning, compare `$A.get('$SObjectType.CurrentUser.Id')` with `user_id` when known.
   With `--as-user`, confirm the banner and compare with `login_as.user_id`. The main ID
   belongs to the admin. Retry a login page once, then stop. Password changes and device
   verification need the consultant.

Use `--path /lightning/...` for a landing page. `--timeout` accepts 1 to 900 seconds
(default 180). For `--api-version`, use two or three digits and `.0`, as in `62.0`.
`--json` prints one object per line. Keep the default browser navigation check.
`--any-client` drops that check, including for clients without fetch metadata.

With `--json`, an early failure can make `failed` the only event. Otherwise expect
`{"event": "waiting", "address": "...", "timeout_seconds": 180, "expires_at": "..."}` then
`{"event": "sent", "session_verified": false, "org_id": "...", "org_kind": "sandbox",
"org_edition": "...", "username": "...", "user_id": "...", "org_check": "...", "check_in_page": "..."}`
(`check_in_page` is the next step above), or `{"event": "failed", "exit_code": N, "reason": "..."}`.
A missing User Id is `null`. A returned CLI value that does not look like what it
should be (an Id of 15 or 18 characters, a username, an edition name) is printed as
`(unreadable)`, in the JSON and in the text. Everything printed also passes the package's
redaction; the local address comes through unchanged.

A login page after the redirect means the sign-in failed. Retry once, then stop and report.
Never type or ask for a password.

A sign-in replaces that browser profile's session for the org: every tab on that org becomes
that user. Say so before signing in as a test user in a browser the consultant also works in.

## The org check

Before anything is printed, the org the alias points to is read with
`SELECT Id, IsSandbox, OrganizationType FROM Organization` (the query the rules prescribe;
`sf org display` is never run). It is compared with what the selected client already records
for that alias:

- the consent record (`consent.json`), when it lists the alias;
- the test-user seed (`config/test-users.json`), when it is written for the alias.

Torque compares 15- or 18-character alphanumeric IDs starting with `00D` and ignores malformed
IDs. A mismatch stops sign-in (exit 5). With no valid ID it continues and says
`org not checked against the client record`. It checks the alias again at redirect time.

## As another user

**An alias for the test user (preferred).** Authorize the Salesforce CLI as the test user
once, by hand, outside the agent: `sf org login web --alias ALIAS-OF-USER` against the same
org. Then:

```sh
torque browser login --target-org ALIAS --as-alias ALIAS-OF-USER --workspace W --client NAME
```

The command checks that both aliases are the same org (org ID) and reports the username it
signs in as. This is the user's own session: no banner, no org-wide setting.
For `--as-alias ROLE`, Torque uses the role's `cli_alias` and checks the name only when
the seed gives a username.

**Log in as (fallback).** For a user who cannot be authorized in the CLI:

```sh
torque browser login --target-org ALIAS --as-user USERNAME_OR_ID --workspace W --client NAME
```

With `--as-user`, omit `--storage-state`, `--as-alias` and `--path`. On the user's Setup
page click Login and confirm the "Logged in as" banner. Close the tab when done.
"Log out as" can end the whole session. This needs the org's
"Administrators Can Log in as Any User" policy (Setup, Login Access Policies), or login access
granted by the user, and Modify All Data for the admin. `--direct` sends the tab straight to
Salesforce's Login As address instead of the Setup page; that route is unproven until a live
run confirms it, and its output says so.

**Who cannot be signed in.** A user with the API Only User permission cannot have a browser
session: Salesforce refuses the sign-in address for such a user. Use a separate user for
browser tests. Experience Cloud site users are outside both routes.

Before anything is sent, `--as-user` refuses (exit 9), saying what is wrong and what to do, a
user who is inactive, frozen (`UserLogin.IsFrozen`), API only (from the profile or a permission
set), an Experience Cloud or portal user (by `UserType`: an admin reaches them from their
contact, "Log in to Experience as User"), or the site guest user. A fact the org does not
answer is not a refusal. The org's Log in as policy cannot be read by the command: no Login
button on the user's page means it is off.

## Session file for a scripted browser

```sh
torque browser login --target-org ALIAS --storage-state PATH --workspace W --client NAME
```

Choose an unused path. A later run replaces a valid session file without asking if
`PATH.torque-session` names the file and the file matches a recorded checksum, with
an exception for older markers without a checksum. For any other file at that path
it stops with exit 2. If the browser returns incomplete session data, Torque writes
no session file and exits 9.
`--timeout` sets the host-tab wait only. In this mode Lightning must appear within
30 seconds. Torque checks the page user against the alias before saving Playwright state.
Use `browser.new_context(storage_state=PATH)`.

- The file signs a browser in as that user until the session ends. On macOS and Linux
  it is created with mode 600. Windows grants access to the user, SYSTEM and Administrators.
- A path inside a git work tree is refused unless git ignores it. A Torque workspace ignores
  `clients/`, so `clients/NAME/state/browser-auth/ALIAS.json` works.
- A path in another client's folder (`clients/OTHER/...`) or an initiative's folder
  (`initiatives/NAME/...`) of the workspace is refused, and so is any client folder when no
  client is selected. A path outside any workspace and repository is allowed.
- The command prints the path, org, edition when known and user. It leaves out the file contents.
- Beside the file the command writes a small marker, `PATH.torque-session`, with the same
  private permissions; it holds no session value, and the session file stays exactly
  Playwright's format. `logout` removes a local session file only if it has a matching marker
  and still looks like session data. It removes that marker even if the file is already gone.
  The session can last until the org's own timeout.
- `--as-alias` works here too. `--as-user` does not: use an alias for the test user.
- Playwright's debug settings `DEBUG`, `DEBUG_FILE` and `PWDEBUG` print the address the browser
  is sent to, or show it in a visible inspector. While any of them is set, this mode and every
  Torque browser run that signs in through the front door (`torque browser browser`,
  `multiprofile`) refuse to start, in every workspace mode, and name the variable to unset.
  Only a run attached to a browser you signed in yourself (`TORQUE_BROWSER_CDP`, outside
  connected mode) keeps them: it is sent to the org's own address, never to a sign-in address.
  To debug a journey, write a session file first and debug a script that loads it.
- Without Playwright or its browser the mode stops with exit 8 and says what to install.
  Host-tab mode needs neither.

After the script finishes, remove the local file.

```sh
torque browser logout --storage-state PATH
```

## Workspace modes

| Mode | Behaviour |
| --- | --- |
| `full` (default) | Works. The gate does not block it. |
| build-only | The gate blocks `torque browser`. The command also checks the workspace mode itself and stops with exit 6, even on a host without a hook. Sign in to the org yourself in your own browser. |
| connected | Refused (exit 6). Connected mode allows one browser, Torque's own guarded one, and refuses host browser tabs because their org cannot be checked. A sign-in for a host tab, or a session file for another browser, would step outside that guard. Use `torque browser browser FLOW --target-org ALIAS --workspace W --client NAME` under a granted browser window. |

## Exit codes

| Code | Meaning | What to do |
| --- | --- | --- |
| 0 | Host tab: the tab was sent to the org's sign-in address, not yet confirmed. Session file: written after the page's user was checked | Check the page and its user |
| 1 | No browser navigation reached the local address before its expiry, or the CLI answered after it | Run it again and navigate the tab sooner |
| 2 | Options that cannot be used | Read the message |
| 3 | The alias has no CLI authorization, or it expired | The consultant runs `sf org login web --alias ALIAS` in their own terminal |
| 4 | The Salesforce CLI is not installed | Install it |
| 5 | The alias, or the one given with `--as-alias`, points to a different org, or the alias user differs from the seed role | Check the alias with the Organization query, or correct the record |
| 6 | Refused by the workspace's mode | See the table above |
| 7 | No local port could be opened | Free local ports, run again |
| 8 | Playwright or its browser is missing (`--storage-state`) | Install the extra and `python -m playwright install chromium` |
| 9 | Sign-in failed, the page user differed from the alias user or Torque could not confirm the session file was saved | Check the message and the selected path before trying again |

## What protects the local address

- The listener binds `127.0.0.1` only, on a port the system picks, exclusively (on Windows a
  second process cannot bind the same port).
- The path is a 32-character random code made by the command. A wrong path gets a 404 and
  nothing else. Twenty requests for wrong paths close the listener.
- By default the listener checks for a top-level browser navigation. It rejects prefetches.
  A normal fetch or image request fails the default check.
- The `Host` header must be the loopback address (`127.0.0.1:PORT`, or `localhost:PORT`,
  which browsers resolve to the loopback themselves), so a rebound name is refused. Open the
  address as printed: the listener is on `127.0.0.1` only, and a browser that tries the IPv6
  loopback first for `localhost` has to fall back to it.
- Every answer, the redirect and each refusal, carries `Cache-Control: no-store`,
  `Referrer-Policy: no-referrer` and `X-Content-Type-Options: nosniff`.
- One valid request, then the listener closes.
- The printed expiry (`expires_at`, `--timeout` seconds after the address is printed) is one
  absolute deadline. After it no Salesforce address is asked for and none is sent, also for a
  request that began before it. A connection is read for at most five seconds in all and never
  past the deadline, however slowly its bytes arrive, so a client that connects and waits cannot
  hold the listener. When the CLI answers only after the deadline, its address is dropped unsent
  (it is single-use and expires by itself) and the command exits 1 saying so.
- Nothing about a request is logged.
- Error text the package shows passes its redaction, which removes a sign-in address whole in
  every form the CLI and its endpoint return: `frontdoor.jsp` with `otp`, `cshc` or `sid`,
  `services/oauth2/singleaccess`, each also percent-encoded, and the `otp`, `cshc` and
  `frontdoor_uri` fields by name.
- Torque's scripted runners (`torque browser browser`, `multiprofile`) ask for the address only
  once Playwright runs, just before the browser is launched and sent to it.

Any process on the machine can reach a loopback port, whoever runs it, so the code is the
secret. A process of the same account can read it from the session's output, but such a
process can already ask the Salesforce CLI for an address itself: the relay adds no new
power. It keeps the address out of the session in normal use.

The browser and the command must run on the same machine. For a browser on another machine,
forward the port; never bind another interface.

## Replay scripts

`torque browser sanitize-replay SCRIPT` rejects a recorded replay that holds a sign-in
address or a session value (`frontdoor.jsp?otp=`, `frontdoor.jsp?sid=`,
`services/oauth2/singleaccess`, tokens, cookies, authorization headers). It scans the text as
written and after each of up to four rounds of percent-decoding; text still encoded after that
is rejected too. It never prints the matched value.

It is a scan of the script's text for known shapes. It cannot prove that code which builds or
decodes an address at run time (another encoding, a computed string, a value read from a file)
holds none, so a CLEAN result is not a full secret audit. Sign in at run time with
`torque browser login --target-org ALIAS --storage-state PATH --workspace W --client NAME`,
then use `browser.new_context(storage_state=PATH)`.

## Test users: the seed file

`clients/NAME/config/test-users.json` names the users for browser tests. Keep passwords,
tokens and session values out. `multiprofile` checks the schema and looks for credential
fields and values. On macOS and Linux it requires mode 600 and your ownership.
`browser login` reads matching entries directly and refuses a linked or unreadable file.
The required fields below are for `multiprofile`.

```json
{
  "schema_version": 1,
  "alias": "acme-sbx",
  "org_id_18": "00D000000000001AAA",
  "users": {
    "inside_sales": {
      "username": "inside.sales@acme.example",
      "user_id": "005000000000002AAA",
      "cli_alias": "acme-sbx-inside-sales",
      "expected_profile": "Standard User",
      "license": "Salesforce",
      "expected_permission_sets": ["Sales_Console"],
      "allowed_in_prod": false
    }
  }
}
```

| Field | Required | Used today |
| --- | --- | --- |
| `schema_version` | yes, `1` | Checked |
| `alias` | yes | Must equal `--target-org`; one seed file serves one org alias |
| `org_id_18` | yes | Compared with the org by `torque browser login` |
| `users` | yes | Use the role names the flow supports. `admin` means the alias user. |
| `username` | yes | `--as-alias ROLE` compares it only if supplied and nonempty |
| `user_id` | yes | The user `torque browser multiprofile` checks in the page for an applicable non-admin role |
| `cli_alias` | no | The alias `torque browser login --as-alias ROLE` signs in with |
| `expected_profile`, `license`, `expected_permission_sets`, `allowed_in_prod` | yes | Torque checks the first two for presence and the others for a list and a boolean. A run does not call the live check (`validate_user_via_soql`). |

`torque browser multiprofile` uses Log in as for applicable non-admin roles.
It does not use `cli_alias`. The built-in `smoke_login` flow runs only as `admin`.
Other roles, including `inside_sales` above, are `NOT_APPLICABLE` for that flow.

## What a live run still has to prove

Once on a sandbox, and the host-tab part once per host (Claude Code, Codex, Antigravity):

1. `torque browser login --target-org ALIAS ...` prints one local address; navigating the
   host's browser tab to it lands in the org; the command names the right org, kind, username
   and User Id.
2. The session transcript contains no `frontdoor.jsp`, no `otp=` and no org sign-in address.
3. The host's browser sends fetch metadata to `http://127.0.0.1` (the sign-in works without
   `--any-client`), and the host's tab listing does not show the address during the redirect.
4. A second navigation to the same local address fails; curl to a fresh address gets a
   refusal and the tab can still use it.
5. `--path /lightning/setup/SetupOneHome/home` lands there; note any "Invalid Page
   Redirection" with the path that caused it.
6. `--as-alias` with a test user's alias signs in as that user; with an alias of another org
   it stops with exit 5.
7. `--as-user USERNAME` lands on the user's Setup page; Login works there; the banner shows.
   Then `--as-user USERNAME --direct`: does the tab arrive logged in as the user?
8. An alias with an expired authorization stops with exit 3 and the login instruction.
9. `--storage-state` with Playwright installed writes the file; a script that loads it is
   signed in; `logout` deletes it. On Windows, check the file's access list.
10. In an org that requires MFA or a passkey for the UI: does the tab still land signed in?
