"""seed_validator.py — test-user seed file validation (select with TORQUE_TEST_USERS).

Closes Codex-R1-P1-1 (auth + test-user security contract).

Hard rules:
- Seed file MUST NOT contain: passwords, session_id, access_token, cookies,
  frontdoor URLs, refresh tokens
- File mode MUST be 0o600
- File MUST be owned by current uid
- For each user entry: validate via SOQL that User is Active, Profile matches
  expected_profile, License matches, expected_permission_sets are assigned,
  + refuse System Administrator profile / ModifyAllData / ViewAllData /
  ManageUsers / BulkApiHardDelete for non-admin users
- For production target: allowed_in_prod=true required
"""

from __future__ import annotations
from jsc_common.workspace import private_config

from . import evidence
import stat
import os
import re
import subprocess
from pathlib import Path

try:  # the shared launcher finds sf where Windows installs it as a batch file
    from jsc_common.tools import run as run_tool
except ImportError:
    run_tool = subprocess.run
from typing import Any


# Forbidden field names (case-insensitive substring match) — (select with TORQUE_TEST_USERS)
FORBIDDEN_FIELD_PATTERNS = re.compile(
    r"password|session_id|sessionid|access_token|accesstoken|"
    r"cookie|frontdoor|refresh_token|refreshtoken|oauth_token|"
    r"bearer|authorization",
    re.IGNORECASE,
)
# `sid` names the session cookie, and is also three letters inside ordinary words
# (inside, president, resident, outside). As a field name it counts only as a whole
# word: sid, user_sid, SID, sessionSid.
_SID_FIELD = re.compile(r"(?i:(?:^|[^A-Za-z0-9])sid(?:$|[^A-Za-z0-9]))|[a-z0-9]Sid(?:$|[^a-z])|[a-z0-9]SID(?:$|[^A-Za-z])")
# An alias the Salesforce CLI is authorized for: one word the CLI cannot read as an option.
_ALIAS_RE = re.compile(r"[^\s-]\S*")


def forbidden_field(name: str) -> bool:
    """A field name that says the value is a credential."""
    return bool(FORBIDDEN_FIELD_PATTERNS.search(name) or _SID_FIELD.search(name))

# Secret-VALUE detection. Audit 2026-05-30 P2: must NOT reuse
# FORBIDDEN_FIELD_PATTERNS on values — its bare tokens (`sid`, etc.) would
# false-positive on legitimate seed values ("Cassidy" contains "ssid",
# "president" contains "sid"). Instead match an embedded credential LABEL
# immediately followed by an assignment (`name=...` / `name: ...`) using word
# boundaries + distinctive multi-char labels only. Bare high-entropy values
# under innocent keys are intentionally NOT flagged (indistinguishable from
# data); the access-token / org-id SHAPE check covers the common tokens.
FORBIDDEN_VALUE_PATTERNS = re.compile(
    r"\b(password|secret|access[_-]?token|refresh[_-]?token|session[_-]?id|"
    r"oauth[_-]?token|frontdoor|api[_-]?key|private[_-]?key|sid|cookie|authorization)\b\s*[:=]",
    re.IGNORECASE,
)

# Forbidden permissions for non-admin test users (refuse if assigned)
FORBIDDEN_NON_ADMIN_PERMS = (
    "ModifyAllData",
    "ViewAllData",
    "ManageUsers",
    "BulkApiHardDelete",
    "AuthorApex",
    "ManageProfilesPermissionsets",
)


class SeedValidationError(Exception):
    """Raised when seed file fails validation."""


# Salesforce Id shape: 15- or 18-char alphanumeric. Used to validate
# caller-supplied user_id BEFORE interpolating into SOQL (SEED-SOQL-INJECTION,
# full-repo TAA 2026-05-31). Seed files are operator-authored (low risk), but a
# user_id containing a quote would corrupt or inject the verification query.
_SF_ID_RE = re.compile(r"005[A-Za-z0-9]{12}(?:[A-Za-z0-9]{3})?")


def _assert_valid_sf_id(user_id: str) -> None:
    if not isinstance(user_id, str) or not _SF_ID_RE.fullmatch(user_id):
        raise SeedValidationError(
            "user_id is not a valid 15-/18-char Salesforce User Id "
            f"(refusing to interpolate into SOQL)"
        )


def seed_path_for(client_alias: str, repo_root: Path | None = None) -> Path:
    """Load exact selected-client configuration; never infer clients from org aliases."""
    if repo_root is not None:
        return Path(repo_root) / "config" / "test-users.json"
    if os.environ.get("TORQUE_TEST_USERS"):
        return Path(os.environ["TORQUE_TEST_USERS"]).expanduser()
    return private_config("test-users.json")


def load_seed(path: Path) -> dict:
    """Load seed file with file-mode + ownership validation. Raises on violation."""
    try:
        st = path.lstat()
    except FileNotFoundError:
        raise SeedValidationError(
            f"seed file not found: {path}\n"
            f"  Its format, with an example, is in docs/browser-sign-in.md (\"Test users: the seed file\")."
        )
    except OSError as exc:
        raise SeedValidationError("Could not check the test-user file.") from exc
    if not stat.S_ISREG(st.st_mode):
        raise SeedValidationError("Expected a regular test-user file.")
    # Windows has no POSIX mode bits or getuid(); this hardening is POSIX-only.
    if os.name != "nt":
        if (st.st_mode & 0o777) != 0o600:
            raise SeedValidationError(
                f"seed file mode is {oct(st.st_mode & 0o777)}, required 0o600. "
                f"Run: chmod 600 {path}"
            )
        if st.st_uid != os.getuid():
            raise SeedValidationError(
                f"seed file owned by uid {st.st_uid}, current uid is {os.getuid()}. "
                f"Refusing to read another user's seed."
            )
    try:
        data = evidence.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise SeedValidationError("Cannot read valid test-user JSON.") from exc
    if not isinstance(data, dict):
        raise SeedValidationError("Expected an object in the test-user file.")
    return data


def validate_seed_schema(data: dict) -> None:
    """Static schema validation. Refuses forbidden fields. Raises on violation."""
    if not isinstance(data, dict) or type(data.get("schema_version")) is not int or data["schema_version"] != 1:
        raise SeedValidationError("Unsupported test-user schema.")
    for k in ("org_id_18", "alias", "users"):
        if k not in data:
            raise SeedValidationError(f"missing required top-level key: {k}")
    if (not isinstance(data["alias"], str) or not data["alias"].strip()
            or not isinstance(data["org_id_18"], str) or not re.fullmatch(r"00D[A-Za-z0-9]{15}", data["org_id_18"])):
        raise SeedValidationError("Expected an org alias and an 18-character org ID.")
    if not isinstance(data["users"], dict) or not data["users"]:
        raise SeedValidationError("users must be a dict mapping profile_role → user_entry")

    # Recursive scan for forbidden field names
    try:
        _scan_forbidden(data, path="")
    except RecursionError as exc:
        raise SeedValidationError("Test-user data nested too deeply.") from exc

    # Per-user schema
    for role, user in data["users"].items():
        if not isinstance(user, dict):
            raise SeedValidationError(f"users.{role} must be a dict")
        required_user_fields = (
            "username", "user_id", "expected_profile", "license",
            "expected_permission_sets", "allowed_in_prod",
        )
        for k in required_user_fields:
            if k not in user:
                raise SeedValidationError(
                    f"users.{role} missing required field: {k}"
                )
        _assert_valid_sf_id(user["user_id"])
        if not all(isinstance(value, str) and value.strip()
                   for value in (role, user["username"], user["expected_profile"], user["license"])):
            raise SeedValidationError("Expected a role, username, profile and license.")
        if (not isinstance(user["expected_permission_sets"], list) or not all(
                isinstance(name, str) and name.strip() for name in user["expected_permission_sets"])):
            raise SeedValidationError(
                f"users.{role}.expected_permission_sets must be a list"
            )
        if not isinstance(user["allowed_in_prod"], bool):
            raise SeedValidationError(
                f"users.{role}.allowed_in_prod must be bool"
            )
        # Optional: an alias the Salesforce CLI is separately authorized for as this
        # user, so `torque browser login --as-alias ROLE` can sign in as the user directly.
        if "cli_alias" in user and not (isinstance(user["cli_alias"], str)
                                        and _ALIAS_RE.fullmatch(user["cli_alias"])):
            raise SeedValidationError(
                f"users.{role}.cli_alias must be one org alias, without spaces"
            )


def _scan_forbidden(obj: Any, path: str) -> None:
    """Recursively scan for forbidden field names (passwords, tokens, etc.)."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            if not isinstance(k, str):
                raise SeedValidationError("Expected a text key in the seed.")
            sub_path = f"{path}.{k}" if path else k
            # The keys directly under `users` are role names the consultant chooses
            # (inside_sales, president), not field names; what is inside each is scanned.
            if path != "users" and forbidden_field(k):
                raise SeedValidationError(
                    f"forbidden field name '{k}' at {sub_path} — "
                    f"seed file MUST NOT contain credentials or tokens"
                )
            _scan_forbidden(v, sub_path)
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            _scan_forbidden(v, f"{path}[{i}]")
    elif isinstance(obj, str):
        if (FORBIDDEN_VALUE_PATTERNS.search(obj) or re.search(r"\bbearer\s+\S", obj, re.I)
                or (obj.startswith("00D") and ("!" in obj or len(obj) > 18))):
            raise SeedValidationError(f"forbidden secret-shaped value at {path}")


def _query(command):
    return evidence.query_rows(run_tool(command, capture_output=True, text=True, timeout=30))


def validate_user_via_soql(
    target_org: str,
    user_id: str,
    user_role: str,
    expected_profile: str,
    expected_license: str,
    expected_permission_sets: list[str],
    is_production: bool,
    allowed_in_prod: bool,
    expected_username: str | None = None,
) -> tuple[bool, str]:
    """Validate user via live SOQL queries against target org.

    Returns (is_valid, detail).
    """
    if is_production and not allowed_in_prod:
        return False, (
            f"user {user_role!r} is NOT marked allowed_in_prod=true; "
            f"refusing to use against production target {target_org}"
        )

    # SEED-SOQL-INJECTION (full-repo TAA 2026-05-31): user_id is interpolated
    # into every verification query below. Validate the Salesforce-Id shape
    # before any interpolation so a quote/paren in user_id cannot corrupt or
    # inject SOQL. (target_org is already alias-shape-validated upstream by the
    # dispatcher's _validate_target_org.)
    try:
        _assert_valid_sf_id(user_id)
    except SeedValidationError as e:
        return False, str(e)

    # Query 1: User profile + license + active status
    # NOTE: the license lives on the PROFILE relationship — User has no direct
    # UserLicense lookup. The prior `UserLicense.Name` form was INVALID_FIELD
    # SOQL, so live verification failed for every org (surfaced 2026-08-18
    # during the first real production seed validation, sample-prod).
    cmd = ["sf", "data", "query", "--target-org", target_org,
           "--query",
           f"SELECT Id, Username, IsActive, Profile.Name, UserType, "
           f"Profile.UserLicense.Name FROM User WHERE Id='{user_id}'",
           "--json"]
    try:
        records = _query(cmd)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return False, "Could not confirm the test user in this org."
    if len(records) != 1:
        return False, "Expected exactly one test user."
    user = records[0]
    actual_id = user.get("Id")
    if not isinstance(actual_id, str) or not _SF_ID_RE.fullmatch(actual_id) or actual_id[:15] != user_id[:15]:
        return False, "The query did not identify the requested test user."
    if expected_username is not None and (not isinstance(user.get("Username"), str)
                                          or user["Username"].casefold() != expected_username.casefold()):
        return False, "The returned username does not match the test-user file."
    if user.get("IsActive") is not True:
        return False, "No confirmation that the test user is active."
    profile = user.get("Profile")
    if not isinstance(profile, dict) or not isinstance(profile.get("UserLicense"), dict):
        return False, "The query did not confirm a profile and license."
    actual_profile = profile.get("Name")
    if actual_profile != expected_profile:
        return False, (
            f"user {user_id} profile is {actual_profile!r}, "
            f"expected {expected_profile!r}"
        )
    actual_license = profile["UserLicense"].get("Name")
    if actual_license != expected_license:
        return False, (
            f"user {user_id} license is {actual_license!r}, "
            f"expected {expected_license!r}"
        )

    # Query 2: For non-admin users, refuse if profile is System Administrator
    # OR if dangerous permissions are assigned via PSAs
    if user_role != "admin":
        if actual_profile == "System Administrator":
            return False, (
                f"non-admin user {user_role!r} has System Administrator profile — "
                f"refusing (defeats multi-profile UAT purpose)"
            )

    if user_role != "admin" or expected_permission_sets:
        cmd2 = ["sf", "data", "query", "--target-org", target_org,
                "--query",
                f"SELECT PermissionSet.Name FROM PermissionSetAssignment "
                f"WHERE AssigneeId='{user_id}'",
                "--json"]
        try:
            ps_names = [row["PermissionSet"]["Name"] for row in _query(cmd2)]
            if any(not isinstance(name, str) or not name.strip() for name in ps_names):
                return False, "Incomplete permission set assignment."
        except (subprocess.TimeoutExpired, OSError, ValueError, TypeError, KeyError):
            return False, "could not query PermissionSetAssignment"

        # Verify expected permission sets present
        missing = [ps for ps in expected_permission_sets if ps not in ps_names]
        if missing:
            return False, (
                f"user {user_role!r} missing expected permission sets: {missing}"
            )

    if user_role != "admin":
        # Check for dangerous permissions via aggregate user-effective query.
        # SEED-PROFILE-PERMS (full-repo TAA 2026-05-31): the PermissionSetAssignment
        # subquery INCLUDES the user's profile-owned PermissionSet (every Profile
        # is backed by a PermissionSet with IsOwnedByProfile=true since API 39), so
        # a dangerous perm granted by the PROFILE is already covered here — the
        # earlier worry that "only assigned PSes are checked, not the profile" does
        # NOT hold for this join. The real gap was field-list DRIFT: the perm fields
        # queried here must stay in lockstep with FORBIDDEN_NON_ADMIN_PERMS, which
        # listed ManageProfilesPermissionsets but cmd3 did not query it. Now derived
        # from the single source of truth so they cannot drift apart again.
        perm_fields = [f"Permissions{p}" for p in FORBIDDEN_NON_ADMIN_PERMS]
        cmd3 = ["sf", "data", "query", "--target-org", target_org,
                "--query",
                f"SELECT {', '.join(perm_fields)} "
                f"FROM PermissionSet WHERE Id IN ("
                f"SELECT PermissionSetId FROM PermissionSetAssignment "
                f"WHERE AssigneeId='{user_id}')",
                "--json"]
        try:
            permissions = _query(cmd3)
            if not permissions:
                return False, "No permission evidence was returned."
            for ps in permissions:
                for perm_field in perm_fields:
                    if type(ps.get(perm_field)) is not bool:
                        return False, "Incomplete permission evidence."
                    if ps[perm_field]:
                        perm_name = perm_field.replace("Permissions", "")
                        return False, (
                            f"non-admin user {user_role!r} has dangerous "
                            f"permission {perm_name} via assigned PS or profile — refusing"
                        )
        except (subprocess.TimeoutExpired, OSError, ValueError):
            # Permission check failed; conservatively REFUSE
            return False, "could not validate dangerous permissions; failing closed"

    return True, f"user {user_role!r} validated for {target_org}"


def validate_seed_for_run(
    client_alias: str,
    target_org: str,
    is_production: bool,
    repo_root: Path | None = None,
) -> tuple[bool, dict, list[tuple[str, str]]]:
    """Full validation: load + schema + per-user SOQL.

    Returns: (all_valid, seed_data, per_user_results)
      where per_user_results is a list of (role, detail_string).
    """
    path = seed_path_for(client_alias, repo_root)
    seed = load_seed(path)
    validate_seed_schema(seed)

    # Verify alias matches
    if seed["alias"] != client_alias:
        raise SeedValidationError(
            f"seed alias {seed['alias']!r} != requested {client_alias!r}"
        )

    try:
        rows = _query(["sf", "data", "query", "--target-org", target_org,
                       "--query", "SELECT Id FROM Organization", "--json"])
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        raise SeedValidationError("Cannot confirm the test-user org.") from exc
    if len(rows) != 1 or rows[0].get("Id") != seed["org_id_18"]:
        raise SeedValidationError("The test-user file does not identify the selected org.")

    per_user_results = []
    all_valid = True
    for role, user in seed["users"].items():
        ok, detail = validate_user_via_soql(
            target_org=target_org,
            user_id=user["user_id"],
            user_role=role,
            expected_profile=user["expected_profile"],
            expected_license=user["license"],
            expected_permission_sets=user["expected_permission_sets"],
            is_production=is_production,
            allowed_in_prod=user["allowed_in_prod"],
            expected_username=user["username"],
        )
        per_user_results.append((role, detail))
        if not ok:
            all_valid = False

    return all_valid, seed, per_user_results
