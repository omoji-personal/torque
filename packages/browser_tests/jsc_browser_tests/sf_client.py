"""sf_client.py — the single org-I/O seam.

Every `sf` CLI touch in the suite goes through SfClient (real) so --self-test
can inject FakeSfClient and run offline. No module under the suite may call
subprocess.run(['sf', ...]) directly.
"""
from __future__ import annotations

import json
import math
import os
import re
import subprocess
import tempfile
from .diagnostics import redact

try:  # the shared launcher finds sf where Windows installs it as a batch file
    from jsc_common.tools import run as run_tool
except ImportError:
    run_tool = subprocess.run

try:
    from jsc_common.soql import soql_literal
except ImportError:  # the same escapes, for a bare package checkout
    def soql_literal(value: str) -> str:
        escapes = {'\\': '\\\\', "'": "\\'", '\n': '\\n', '\r': '\\r', '\t': '\\t', '\b': '\\b', '\f': '\\f'}
        return ''.join(escapes.get(char, char) for char in value)


def read_evidence(text: str | bytes):
    """Ignore no part of a browser result or a saved ownership record."""
    def unique(pairs):
        record = dict(pairs)
        if len(record) != len(pairs):
            raise ValueError("Duplicate evidence field")
        return record

    def finite(value):
        number = float(value)
        if not math.isfinite(number):
            raise ValueError("Invalid evidence number")
        return number

    try:
        value = json.loads(text, object_pairs_hook=unique, parse_float=finite, parse_constant=finite)
    except (RecursionError, TypeError) as exc:
        raise ValueError("Unreadable browser evidence") from exc
    # Python 3.14 reads deeper JSON than older versions. Refuse it on all of them.
    level, depth = [value], 0
    while level := [child for item in level if isinstance(item, (dict, list))
                    for child in (item.values() if isinstance(item, dict) else item)]:
        depth += 1
        if depth > 512:
            raise ValueError("Unreadable browser evidence")
    return value


class SfError(Exception):
    """Raised when an sf CLI invocation fails. `kind` says why, so a caller can tell the
    user what to do next: "cli_missing", "not_authorized" (the alias has no authorization
    or it expired), "api_only" (the user cannot have a browser session), "not_there" (the
    org does not have the object or field, or does not show it to this user) or "other".
    The message is always redacted."""

    def __init__(self, message, kind: str = "other"):
        super().__init__(redact(message))
        self.kind = kind


# How the CLI names a missing or expired authorization, and an API-only user at the
# single-use sign-in endpoint. Matched on the error's name and message together.
_NOT_AUTHORIZED = re.compile(
    r"NamedOrgNotFound|NoOrgFound|No authorization information|AuthInfoCreation|RefreshTokenAuth|"
    r"expired access/refresh token|invalid_grant|INVALID_SESSION_ID|Session expired or invalid|"
    r"NoAuthInfoFound|not been authenticated|inactive user|INVALID_LOGIN", re.IGNORECASE)
_API_ONLY = re.compile(r"Bad_OAuth_Token|API[ _]?Only", re.IGNORECASE)


_NOT_THERE = re.compile(r"\bINVALID_(?:TYPE|FIELD)\b|sObject type '\w+' is not supported|No such column", re.IGNORECASE)


def _failure(label: str, returncode: int, stdout: str, stderr: str) -> SfError:
    """The error for a failed call, classified from the CLI's own JSON error when it
    printed one. Only the error's name and a short redacted message are kept."""
    name = message = ""
    try:
        data = SfClient._decode(stdout or "", label)
        name = str(data.get("name") or "")
        message = str(data.get("message") or "")
        extra = json.dumps(data.get("data"), default=str) if data.get("data") is not None else ""
    except SfError:
        extra = ""
    answer = " ".join((name, message, extra))
    seen = " ".join((answer, stderr or ""))
    kind = "api_only" if _API_ONLY.search(seen) else "not_authorized" if _NOT_AUTHORIZED.search(seen) else \
        "not_there" if _NOT_THERE.search(answer) else "other"
    return SfError(f"sf {label} failed (exit {returncode}). CLI response withheld.", kind)


# Suppress the sf CLI "update available" notice so it doesn't pollute --json stdout.
def _sf_env():
    return {**os.environ, "SF_AUTOUPDATE_DISABLE": "true"}


class SfClient:
    """Real sf-CLI-backed client. Methods shell out to `sf`."""

    def __init__(self, target_org: str, timeout_s: int = 60):
        if not target_org or not isinstance(target_org, str):
            raise ValueError("An explicit target org is required")
        self.target_org = target_org
        self.timeout_s = timeout_s

    @staticmethod
    def _decode(stdout: str, label: str) -> dict:
        """Parse sf --json output, tolerating a leading CLI banner (some sf
        versions print an 'update available' notice to stdout before the JSON)."""
        try:
            start = next((i for i, ch in enumerate(stdout) if ch in "{["), 0)
            data = read_evidence(stdout[start:])
        except (ValueError, TypeError):
            data = None
        if not isinstance(data, dict):
            raise SfError(f"sf {label} returned invalid structured output")
        return data

    def _run(self, args: list[str], timeout_s: int | None = None) -> dict:
        return self._run_raw([*args, "--target-org", self.target_org, "--json"], timeout_s)

    def _run_raw(self, args: list[str], timeout_s: int | None = None, env: dict | None = None) -> dict:
        """Run an explicit `sf` arg list (no auto target-org/json appended) with
        the same return-code + JSON-decode guards as _run. The arguments go to the
        CLI as a list through the shared launcher, never through a shell."""
        label = " ".join(args[:3])
        seconds = timeout_s or self.timeout_s
        try:
            proc = run_tool(
                ["sf", *args], capture_output=True, text=True, encoding="utf-8", errors="strict",
                timeout=seconds, env=env or _sf_env())
        except UnicodeDecodeError:
            raise SfError("sf output was not valid UTF-8; operation incomplete. Inspect the target before retrying a write.") from None
        except FileNotFoundError:
            raise SfError("the Salesforce CLI (sf) was not found on PATH", "cli_missing") from None
        except subprocess.TimeoutExpired:
            raise SfError(f"sf {label} did not answer within {seconds} seconds") from None
        except OSError as exc:
            # The exception's text can repeat the command line, so only its type is kept.
            raise SfError(f"sf {label} could not be started ({type(exc).__name__})") from None
        if proc.returncode != 0:
            raise _failure(label, proc.returncode, getattr(proc, "stdout", "") or "", getattr(proc, "stderr", "") or "")
        data = self._decode(proc.stdout, label)
        if "status" in data and (type(data["status"]) is not int or data["status"] != 0):
            raise _failure(label, proc.returncode, proc.stdout, getattr(proc, "stderr", ""))
        return data

    def query(self, soql: str, all_rows: bool = False) -> list[dict]:
        args = ["data", "query", "--query", soql]
        if all_rows:
            args.append("--all-rows")  # surfaces recycle-bin rows for leak checks
        result = self._run(args).get("result")
        rows = result.get("records") if isinstance(result, dict) else None
        if (not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows)
                or result.get("done", True) is not True or result.get("nextRecordsUrl")
                or ("totalSize" in result and (
                    type(result["totalSize"]) is not int or result["totalSize"] != len(rows)))):
            raise SfError("The browser query returned incomplete or invalid records")
        return rows

    def apex_run(self, apex: str) -> dict:
        # sf apex run reads from --file; write to a temp file
        fd, path = tempfile.mkstemp(suffix=".apex")
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(apex.encode("utf-8"))
            return self._run(["apex", "run", "--file", path])
        finally:
            os.unlink(path)

    def data_delete(self, sobject: str, record_id: str) -> dict:
        return self._run(["data", "delete", "record", "--sobject", sobject,
                          "--record-id", record_id])

    def org_frontdoor(self, target_org: str | None = None, *, path: str | None = None,
                      api_version: str | None = None) -> dict:
        """Ask the CLI for a single-use sign-in address: {"url", "org_id", "username"}.

        The address signs a browser in as the alias's user. It is valid once and for
        about a minute, so ask at the moment of navigation and never keep, print or log
        it. The same answer names the org and the user it is for, which is why no
        `sf org display` call is needed (older CLIs print the access token there)."""
        org = target_org or self.target_org
        args = ["org", "open", "--target-org", org, "--url-only", "--json"]
        env = _sf_env()
        # The CLI reads this variable as --path; only an explicit path is used here.
        env.pop("FORCE_OPEN_URL", None)
        if path:
            args += ["--path", path]
        if api_version:
            # After a sandbox refresh the CLI's cached API version can be wrong; the
            # variable covers the connection it builds before it reads the option.
            args += ["--api-version", api_version]
            env["SF_ORG_API_VERSION"] = api_version
        result = self._run_raw(args, env=env).get("result")
        result = result if isinstance(result, dict) else {}
        return {"url": result.get("url") or "", "org_id": result.get("orgId") or "",
                "username": result.get("username") or ""}

    def org_frontdoor_url(self, target_org: str | None = None) -> str:
        return self.org_frontdoor(target_org)["url"]

    def org_identity(self) -> dict:
        """Which org the alias points to, by the query that prints no credential:
        {"org_id", "is_sandbox", "organization_type"}. is_sandbox is None when the org
        did not say."""
        rows = self.query("SELECT Id, IsSandbox, OrganizationType FROM Organization")
        row = rows[0] if rows and isinstance(rows[0], dict) else {}
        org_id = row.get("Id") if isinstance(row.get("Id"), str) else ""
        if not re.fullmatch(r"00D[A-Za-z0-9]{12}(?:[A-Za-z0-9]{3})?", org_id):
            raise SfError(f"the Organization query for {self.target_org} returned no org ID")
        sandbox = row.get("IsSandbox")
        return {"org_id": org_id, "is_sandbox": sandbox if isinstance(sandbox, bool) else None,
                "organization_type": row.get("OrganizationType") if isinstance(row.get("OrganizationType"), str) else ""}

    def find_user(self, username_or_id: str) -> dict | None:
        """{"user_id", "username", "is_active", "user_type"} for a username or a User Id in
        this org, or None when there is no such user."""
        field = "Id" if re.fullmatch(r"005[A-Za-z0-9]{12}(?:[A-Za-z0-9]{3})?", username_or_id) else "Username"
        rows = self.query(f"SELECT Id, Username, IsActive, UserType FROM User "
                          f"WHERE {field} = '{soql_literal(username_or_id)}'")
        if not rows:
            return None
        row = rows[0]
        if (len(rows) != 1 or not isinstance(row, dict)
                or not isinstance(row.get("Id"), str) or not re.fullmatch(r"005[A-Za-z0-9]{12}(?:[A-Za-z0-9]{3})?", row["Id"])
                or not isinstance(row.get("Username"), str) or not isinstance(row.get("IsActive"), bool)
                or (field == "Id" and row["Id"][:15] != username_or_id[:15])
                or (field == "Username" and row["Username"].casefold() != username_or_id.casefold())):
            raise SfError("User lookup returned incomplete or mismatched information")
        return {"user_id": row["Id"], "username": row.get("Username") if isinstance(row.get("Username"), str) else "",
                "is_active": row["IsActive"],
                "user_type": row.get("UserType") if isinstance(row.get("UserType"), str) else ""}

    def login_as_facts(self, user_id: str) -> dict:
        """What keeps an admin from logging in as this user, as far as the org answers:
        {"frozen": bool or None, "api_only": bool or None} (None: not answered). API only
        counts from the profile or any permission set (a profile's own permission set is
        among the assignments)."""
        facts: dict = {"frozen": None, "api_only": None}
        literal = soql_literal(user_id)
        try:
            rows = self.query(f"SELECT IsFrozen FROM UserLogin WHERE UserId = '{literal}'")
            if rows and isinstance(rows[0], dict) and isinstance(rows[0].get("IsFrozen"), bool):
                facts["frozen"] = rows[0]["IsFrozen"]
        except SfError:
            pass
        try:
            facts["api_only"] = bool(self.query(
                f"SELECT Id FROM PermissionSetAssignment WHERE AssigneeId = '{literal}' "
                "AND PermissionSet.PermissionsApiUserOnly = true LIMIT 1"))
        except SfError:
            pass
        return facts

    def user_by_username(self, username: str) -> dict | None:
        """{"user_id", "username", "is_active"} for a username in this org, or None."""
        return self.find_user(username) if "@" in username else None

    def package_namespaces(self, target_org: str | None = None) -> list[str]:
        """Installed package namespaces via the sanctioned `sf package installed list`.

        The `InstalledSubscriberPackage` SOQL is rejected on real orgs ("sObject type
        ... is not supported"), so npsp/managed-package detection MUST go through this.
        """
        org = target_org or self.target_org
        data = self._run_raw(["package", "installed", "list", "--target-org", org, "--json"])
        rows = data.get("result")
        if not isinstance(rows, list) or any(
                not isinstance(r, dict) or "SubscriberPackageNamespace" not in r
                or not isinstance(r["SubscriberPackageNamespace"], (str, type(None))) for r in rows):
            raise SfError("Installed package namespaces were not reported")
        return [r.get("SubscriberPackageNamespace") for r in rows
                if r.get("SubscriberPackageNamespace")]


class FakeSfClient:
    """Offline test double. Returns canned results; records mutations."""

    def __init__(self, *, query_results: dict[str, list[dict]] | None = None,
                 frontdoor_url: str = "https://fake.my.salesforce.com/secur/frontdoor.jsp?sid=FAKE",
                 org_id: str = "00Dfake00000000AAA", username: str = "admin@fake.example",
                 is_sandbox: bool | None = True, packages: list[str] | None = None):
        self._query_results = query_results or {}
        self._frontdoor_url = frontdoor_url
        self._org_id, self._username, self._is_sandbox = org_id, username, is_sandbox
        self._packages = packages or []
        self.apex_calls: list[str] = []
        self.deleted: list[tuple[str, str]] = []
        self.target_org = "sf-fake"

    def query(self, soql: str, all_rows: bool = False) -> list[dict]:
        return self._query_results.get(soql, [])

    def package_namespaces(self, target_org: str | None = None) -> list[str]:
        return list(self._packages)

    def apex_run(self, apex: str) -> dict:
        self.apex_calls.append(apex)
        return {"result": {"success": True}}

    def data_delete(self, sobject: str, record_id: str) -> dict:
        self.deleted.append((sobject, record_id))
        return {"result": {"success": True}}

    def org_frontdoor(self, target_org: str | None = None, *, path: str | None = None,
                      api_version: str | None = None) -> dict:
        return {"url": self._frontdoor_url, "org_id": self._org_id, "username": self._username}

    def org_frontdoor_url(self, target_org: str | None = None) -> str:
        return self._frontdoor_url

    def org_identity(self) -> dict:
        return {"org_id": self._org_id, "is_sandbox": self._is_sandbox, "organization_type": "Developer Edition"}

    def find_user(self, username_or_id: str) -> dict | None:
        if username_or_id in (self._username, "005fake00000000AAA"):
            return {"user_id": "005fake00000000AAA", "username": self._username, "is_active": True,
                    "user_type": "Standard"}
        return None

    def login_as_facts(self, user_id: str) -> dict:
        return {"frozen": False, "api_only": False}

    def user_by_username(self, username: str) -> dict | None:
        return self.find_user(username) if "@" in username else None
