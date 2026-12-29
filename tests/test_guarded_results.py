"""Ordinary edits and partial answers during guarded reads."""
import io
import json
from types import SimpleNamespace

import pytest

from torque import guarded, guarded_core as core
from test_guarded_commands import ACCOUNT, OK, ORGS, YES, Sf, kw, register, release, w


def extend_registry(w, entries):
    register(w)
    path = w / "clients/acme/approvals" / guarded.REGISTRY_FILE
    data = json.loads(path.read_text(encoding="utf-8"))
    data["records"].extend(dict(data["records"][0], **entry) for entry in entries)
    path.write_text(json.dumps(data), encoding="utf-8")


def test_removing_an_ambiguous_id_keeps_both_registrations(w):
    extend_registry(w, [{"alias": "acme-dev", "org_id_18": ORGS["acme-dev"].org_id_18}])
    with pytest.raises(core.GuardedError, match="--target-org: acme-dev, "):
        guarded.test_records_remove(w, "Acme", ACCOUNT, presence=YES, confirm=OK)
    assert len(guarded.test_records_list(w, "Acme")) == 2


def test_naming_the_org_removes_only_that_registration(w):
    extend_registry(w, [{"alias": "acme-dev", "org_id_18": ORGS["acme-dev"].org_id_18}])
    with pytest.raises(core.GuardedError, match="not registered for elsewhere"):
        guarded.test_records_remove(w, "Acme", ACCOUNT, "elsewhere", presence=YES, confirm=OK)
    guarded.test_records_remove(w, "Acme", ACCOUNT, "acme-dev", presence=YES, confirm=OK)
    left = guarded.test_records_list(w, "Acme")
    assert [e["alias"] for e in left] != ["acme-dev"] and len(left) == 1


def test_reused_alias_names_both_org_ids_and_keeps_both_records(w):
    extend_registry(w, [{"org_id_18": ORGS["acme-dev"].org_id_18}])
    path = w / "clients/acme/approvals" / guarded.REGISTRY_FILE
    before = path.read_bytes()
    for target in ("acme-prod", None):
        with pytest.raises(core.GuardedError) as error:
            guarded.test_records_remove(w, "Acme", ACCOUNT, target, presence=YES, confirm=OK)
        assert all(org.org_id_18 in str(error.value) for org in ORGS.values())
        assert path.read_bytes() == before


def test_remove_accepts_the_org_id_for_a_reused_alias(w, monkeypatch):
    from torque import cli, presence
    monkeypatch.setattr(presence, "operator_present", YES)
    monkeypatch.setattr(presence, "confirm_code", OK)
    extend_registry(w, [{"org_id_18": ORGS["acme-dev"].org_id_18}])
    assert cli.main(["guarded", "test-records", "remove", "--workspace", str(w), "--client", "Acme",
                     "--id", ACCOUNT, "--target-org", ORGS["acme-dev"].org_id_18]) == 0
    assert [e["org_id_18"] for e in guarded.test_records_list(w, "Acme")] == [ORGS["acme-prod"].org_id_18]


@pytest.mark.parametrize("value", [None, False, [], 0, "", {}, {"schema": "other", "records": []}])
def test_only_a_missing_registry_means_no_records(w, value):
    assert guarded.test_records_list(w, "Acme") == []
    path = w / "clients/acme/approvals" / guarded.REGISTRY_FILE
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")
    with pytest.raises(core.GuardedError, match="registry is malformed"):
        guarded.test_records_list(w, "Acme")


def test_add_after_another_window_removed_the_id(w):
    register(w)

    def confirm():
        guarded.test_records_remove(w, "Acme", ACCOUNT, presence=YES, confirm=OK)
        return True

    result = guarded.test_records_add(w, "Acme", "acme-prod", "Account", ACCOUNT, out=io.StringIO(),
                                      presence=YES, confirm=confirm, **kw(Sf(lambda q: [{"Id": ACCOUNT}])))
    assert result == {"registered": [ACCOUNT], "already": 0}
    assert [r["id"] for r in guarded.test_records_list(w, "Acme")] == [ACCOUNT]


@pytest.mark.parametrize("label,other", [("<blank>", None), ("<other>", "unlisted")])
def test_literal_picklist_labels_have_their_own_count(label, other):
    dim = core.Dimension("StageName", ("StageName",), "picklist", frozenset([label]))
    records = [{"d0": label, "n": 6}, {"d0": other, "n": 7}]
    rows = core.shape_counts([dim], [["d0"]], records, core.Policy())["rows"]
    assert [row["count"] for row in rows] == [7, 6]
    assert str(rows[0]["values"][0]) != str(rows[1]["values"][0])


def children(w, n, returned):
    ids = [{"Id": f"006{i:012d}AAA"} for i in range(n)]
    extend_registry(w, [{"object": "Opportunity", "id": item["Id"]} for item in ids])
    sf = Sf(lambda q: ids if "WHERE AccountId" in q else [dict(r, Name="Acme") for r in ids[:returned]])
    return guarded.related(w, "Acme", "acme-prod", ACCOUNT, "Opportunity.AccountId", ["Name"], limit=200, **kw(sf))


def test_child_disappeared_after_id_query(w):
    with pytest.raises(core.GuardedError, match="children"):
        children(w, 2, 1)


def test_capped_omissions_exclude_returned_rows(w):
    result = children(w, 201, 200)
    assert len(result["rows"]) == 200
    assert result["not_shown"] == "at least 1"


def test_suppressed_groups_are_not_reported_as_shown(w):
    release(w, "Opportunity.StageName")
    sf = Sf(lambda q: [{"d0": "Prospecting", "n": 4}])
    result = guarded.counts(w, "Acme", "acme-prod", "Opportunity", ["StageName"], **kw(sf))
    assert result["rows"] == []
    assert guarded.exposure(w, "Acme")["fields_shown"] == {}


def test_ascii_output_error_is_reported(monkeypatch):
    monkeypatch.setattr(guarded, "_dispatch", lambda parsed: {"Name": "Müller"})
    out = io.TextIOWrapper(io.BytesIO(), encoding="ascii")
    err = io.StringIO()
    assert guarded.run(SimpleNamespace(json=True), out, err) == 2
    assert "UnicodeEncodeError" in err.getvalue()
