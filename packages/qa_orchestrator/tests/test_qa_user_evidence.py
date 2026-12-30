"""Only complete, consistent user evidence can confirm a test role."""
import json
from types import SimpleNamespace

import pytest

from jsc_qa import seed_validator as sv

ORG = "00D000000000001AAA"
USER = "005000000000001AAA"
USERNAME = "acme@example.com"
NOTE = "private Acme note"


def seed():
    return {"schema_version": 1, "org_id_18": ORG, "alias": "acme", "users": {
        "standard": {"username": USERNAME, "user_id": USER, "expected_profile": "Standard",
                     "license": "Full", "expected_permission_sets": [], "allowed_in_prod": False}}}


def user():
    return {"Id": USER, "IsActive": True, "Username": USERNAME,
            "Profile": {"Name": "Standard", "UserLicense": {"Name": "Full"}}}


def permissions():
    return {"Permissions" + name: False for name in sv.FORBIDDEN_NON_ADMIN_PERMS}


def reply(rows, code=0, status=0, **extra):
    return SimpleNamespace(returncode=code, stderr=NOTE, stdout=json.dumps({
        "status": status, "result": {"records": rows, "done": True, "totalSize": len(rows), **extra}}))


def validate(monkeypatch, *responses):
    def query(*a, **kw):
        return next(steps)

    steps = iter(responses)
    monkeypatch.setattr(sv, "run_tool", query)
    return sv.validate_user_via_soql("acme", USER, "standard", "Standard", "Full", [], False, False)


@pytest.mark.parametrize("bad", [b"\xff", b"[]", b'{"users":{},"users":{"standard":{}}}'])
def test_seed_reader_rejects_ambiguous_or_unreadable_input(tmp_path, bad):
    path = tmp_path / "test-users.json"
    path.write_bytes(bad)
    path.chmod(0o600)
    with pytest.raises(sv.SeedValidationError):
        sv.load_seed(path)


@pytest.mark.parametrize("field,value", [
    ("root", []), ("schema_version", True), ("alias", 2), ("org_id_18", "00D"), ("users", {}),
    ("username", []), ("expected_profile", ""), ("license", False),
    ("user_id", "005"), ("user_id", USER + "\n"), ("user_id", ORG), ("expected_permission_sets", [{}]),
])
def test_seed_needs_typed_users(field, value):
    data = seed()
    if field == "root":
        data = value
    elif field in data:
        data[field] = value
    else:
        data["users"]["standard"][field] = value
    with pytest.raises(sv.SeedValidationError):
        sv.validate_seed_schema(data)


@pytest.mark.parametrize("note", [["password=example"], {"details": [["api_key: example"]]},
                                  "sid=example", " bearer example", "Cookie: example"])
def test_private_notes_in_seed_lists_are_detected(note):
    data = seed()
    data["users"]["standard"]["notes"] = note
    with pytest.raises(sv.SeedValidationError, match="secret-shaped"):
        sv.validate_seed_schema(data)


@pytest.mark.parametrize("first", [
    reply([{**user(), "Id": "005000000000002AAA"}]), reply([user(), user()]), reply([user()], status=1),
    reply([user()], done=False), reply([{**user(), "IsActive": "false"}]), reply([None]),
    reply([{**user(), "Profile": None}]), reply([user()], code=1),
])
def test_unconfirmed_identity_is_not_a_match(monkeypatch, first):
    ok, detail = validate(monkeypatch, first, reply([]), reply([permissions()]))
    assert not ok and NOTE not in detail


@pytest.mark.parametrize("bad,position", [
    (reply([], code=1), 1), (reply([], status=1), 1), (reply([None]), 1),
    (reply([], done=False), 1), (reply([{"PermissionSet": {"Name": None}}]), 1),
    (reply([], code=1), 2), (reply([permissions()], status=1), 2),
    (reply([{}]), 2), (reply([None]), 2), (reply([permissions()], totalSize=2), 2),
    (reply([{**permissions(), "PermissionsManageUsers": None}]), 2),
])
def test_incomplete_permission_evidence_cannot_validate(monkeypatch, bad, position):
    replies = [reply([user()]), reply([]), reply([permissions()])]
    replies[position] = bad
    ok, detail = validate(monkeypatch, *replies)
    assert not ok and NOTE not in detail


def test_complete_test_user_is_accepted(monkeypatch):
    assert validate(monkeypatch, reply([user()]), reply([]), reply([permissions()]))[0]


@pytest.mark.parametrize("problem", ["org", "username", "none"])
def test_full_check_verifies_the_chosen_org_and_username(monkeypatch, tmp_path, problem):
    path = tmp_path / "config" / "test-users.json"
    path.parent.mkdir()
    path.write_text(json.dumps(seed()), encoding="utf-8")
    path.chmod(0o600)

    def run(cmd, **kwargs):
        query = cmd[cmd.index("--query") + 1]
        if "FROM Organization" in query:
            return reply([{"Id": "00D000000000002AAA" if problem == "org" else ORG}])
        if "FROM User" in query:
            return reply([{**user(), "Username": "beta@example.com" if problem == "username" else USERNAME}])
        if "FROM PermissionSetAssignment" in query and "FROM PermissionSet WHERE" not in query:
            return reply([])
        return reply([permissions()])

    monkeypatch.setattr(sv, "run_tool", run)
    try:
        valid, _, _ = sv.validate_seed_for_run("acme", "acme", False, tmp_path)
    except sv.SeedValidationError:
        valid = False
    assert valid is (problem == "none")


def test_seed_check_denied_is_a_validation_error():
    def denied():
        raise PermissionError(NOTE)

    with pytest.raises(sv.SeedValidationError, match="Could not check the test-user file"):
        sv.load_seed(SimpleNamespace(lstat=denied))


def test_seed_cannot_redirect_to_a_different_file(tmp_path):
    beta = tmp_path / "beta.json"
    beta.write_text(json.dumps(seed()), encoding="utf-8")
    beta.chmod(0o600)
    path = tmp_path / "test-users.json"
    try:
        path.symlink_to(beta)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable")
    with pytest.raises(sv.SeedValidationError):
        sv.load_seed(path)


@pytest.mark.parametrize("step", [0, 1, 2])
def test_permission_query_cannot_stop_the_report(monkeypatch, step):
    def run(*a, **kw):
        item = next(calls)
        if item is None:
            raise PermissionError(NOTE)
        return item

    replies = [reply([user()]), reply([]), reply([permissions()])]
    replies[step] = None
    calls = iter(replies)
    monkeypatch.setattr(sv, "run_tool", run)
    ok, detail = sv.validate_user_via_soql("acme", USER, "standard", "Standard", "Full", [], False, False)
    assert not ok and NOTE not in detail
