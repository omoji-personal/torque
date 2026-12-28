from collections import namedtuple
import hashlib
import json

import pytest

from torque import consent, workspace as ws
from torque.presence import Presence

Org = namedtuple("Org", "org_id_18 detected_org_type")
YES = lambda: Presence(True, "")
NO = lambda: Presence(False, "needs a real terminal")
RESOLVE = {"acme-sbx": Org("00D000000000001AAA", "sandbox"), "acme-prod": Org("00D000000000002AAA", "production")}.get


@pytest.fixture
def firm(tmp_path):
    root = ws.init_workspace(tmp_path / "firm", "Synthetic consultants")
    ws.add_client(root, "Acme")
    letter = tmp_path / "agreement.pdf"
    letter.write_bytes(b"%PDF synthetic agreement")
    return root, letter


def record(root, letter, **kw):
    args = dict(agreed_on="2026-09-30", evidence=letter, data_allowed=["metadata", "records"],
                orgs=["acme-sbx", "acme-prod"], suspend_contacts=["Named contact"], presence=YES, resolve=RESOLVE)
    args.update(kw)
    return consent.record_consent(root, "Acme", **args)


def test_record_is_pending_until_sign_off(firm):
    root, letter = firm
    item = record(root, letter)
    assert item["status"] == "pending"
    assert consent.consent_problems(consent.load_consent(root, "Acme")) == ["no second-reviewer sign-off"]
    consent.sign_off(root, "Acme", "Second reviewer", presence=YES)
    assert consent.consent_problems(consent.load_consent(root, "Acme")) == []


def test_orgs_are_resolved_live_and_unknown_org_refused(firm):
    root, letter = firm
    item = record(root, letter)
    assert consent.approved_org(item, "acme-prod") == {"alias": "acme-prod", "org_id_18": "00D000000000002AAA",
                                                        "kind": "production"}
    assert consent.approved_org(item, "other") is None
    with pytest.raises(ws.WorkspaceError, match="could not resolve"):
        record(root, letter, orgs=["missing"])


def test_evidence_is_captured_with_hash(firm):
    root, letter = firm
    item = record(root, letter)
    client = root / "clients" / "acme"
    assert (client / item["evidence"]["path"]).read_bytes() == letter.read_bytes()
    assert item["evidence"]["sha256"] == hashlib.sha256(letter.read_bytes()).hexdigest()


def test_requires_operator(firm):
    root, letter = firm
    with pytest.raises(ws.WorkspaceError, match="terminal"):
        record(root, letter, presence=NO)
    assert consent.load_consent(root, "Acme") is None
    record(root, letter)
    with pytest.raises(ws.WorkspaceError, match="terminal"):
        consent.sign_off(root, "Acme", "Second reviewer", presence=NO)
    with pytest.raises(ws.WorkspaceError, match="terminal"):
        consent.suspend(root, "Acme", presence=NO)


def test_suspend_and_missing(firm):
    root, letter = firm
    assert consent.consent_problems(None) == ["no consent record"]
    record(root, letter)
    consent.sign_off(root, "Acme", "Second reviewer", presence=YES)
    consent.suspend(root, "Acme", presence=YES)
    assert "consent is suspended" in consent.consent_problems(consent.load_consent(root, "Acme"))
    consent.sign_off(root, "Acme", "Second reviewer", presence=YES)
    assert "consent is suspended" in consent.consent_problems(consent.load_consent(root, "Acme"))


def test_rerecording_replaces_and_needs_a_new_sign_off(firm):
    root, letter = firm
    record(root, letter)
    consent.sign_off(root, "Acme", "Second reviewer", presence=YES)
    record(root, letter, orgs=["acme-sbx"])
    item = consent.load_consent(root, "Acme")
    assert [o["alias"] for o in item["approved_orgs"]] == ["acme-sbx"]
    assert consent.consent_problems(item) == ["no second-reviewer sign-off"]


def test_unknown_data_class_refused(firm):
    root, letter = firm
    with pytest.raises(ws.WorkspaceError, match="data class"):
        record(root, letter, data_allowed=["everything"])


def test_bad_date_and_no_orgs_refused(firm):
    root, letter = firm
    with pytest.raises(ws.WorkspaceError, match="YYYY-MM-DD"):
        record(root, letter, agreed_on="30/09/2026")
    with pytest.raises(ws.WorkspaceError, match="org"):
        record(root, letter, orgs=[])


def test_hand_edited_record_is_not_usable(firm):
    root, letter = firm
    record(root, letter)
    consent.sign_off(root, "Acme", "Second reviewer", presence=YES)
    path = root / "clients" / "acme" / "consent.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["approved_orgs"] = "everything"
    path.write_text(json.dumps(data), encoding="utf-8")
    assert consent.consent_problems(consent.load_consent(root, "Acme"))
    assert consent.approved_org(consent.load_consent(root, "Acme"), "everything") is None


@pytest.mark.parametrize("change", [
    {"approved_orgs": "everything"}, {"approved_orgs": [1, {"alias": "acme-sbx"}]}, {"data_allowed": 5},
    {"approved_orgs": None, "data_allowed": None}, {"reviewer": "Jane"},
])
def test_a_damaged_record_is_shown_with_its_problems(firm, capsys, change):
    """`client consent show` and the history of the setup go on, and say what is wrong."""
    from torque import cli, delegation
    root, letter = firm
    record(root, letter)
    path = root / "clients" / "acme" / "consent.json"
    path.write_text(json.dumps({**json.loads(path.read_text(encoding="utf-8")),
                                "recorded_by_actor": {"account": "setup"}, **change}), encoding="utf-8")
    assert cli.main(["client", "consent", "show", "--workspace", str(root), "--client", "Acme"]) == 0
    assert "Not usable: " in capsys.readouterr().out
    assert any(step["step"] == "consent-record:acme" for step in delegation.setup_steps(root))


@pytest.mark.parametrize("day", ["2026-02-30", "2026-13-01", "2025-02-29", "0000-01-01"])
def test_a_day_that_does_not_exist_is_refused(firm, day):
    root, letter = firm
    with pytest.raises(ws.WorkspaceError, match="real date"):
        record(root, letter, agreed_on=day)


@pytest.fixture
def signed(firm):
    root, letter = firm
    record(root, letter, agreed_on="2024-02-29")
    return consent.sign_off(root, "Acme", "Reviewer", presence=YES)


@pytest.mark.parametrize("change", [{}, {"agreed_on": None}, {"agreed_on": "2026-02-29"},
                                    {"agreed_on": "20260228"}])
def test_stored_agreement_day(signed, change):
    signed.pop("agreed_on")
    assert "agreed_on" in " ".join(consent.consent_problems({**signed, **change}))


def test_stored_day_accepts_the_decimal_digits_used_by_earlier_writers(firm, signed):
    # Earlier versions accepted any decimal digits in the four, two and two positions.
    signed["agreed_on"] = "۲۰۲۴-۰۲-۲۹"
    assert consent.consent_problems(signed) == []
    signed["agreed_on"] = "۲۰۲۳-۰۲-۲۹"
    assert "agreed_on" in " ".join(consent.consent_problems(signed))
    with pytest.raises(ws.WorkspaceError, match="agreed_on"):
        record(*firm, agreed_on="۲۰۲۴-۰۲-۲۹")


@pytest.mark.parametrize("key,value", [
    ("alias", "  "), ("kind", ""), ("org_id_18", "00D00000000000!"),
    ("org_id_18", "00D000000000001A"), ("org_id_18", "00D000000000001AA_"),
])
def test_stored_org_fields(signed, key, value):
    signed["approved_orgs"][1][key] = value
    assert "org" in " ".join(consent.consent_problems(signed))


def test_stored_org_alias_must_be_unambiguous(signed):
    first, second = signed["approved_orgs"]
    first["org_id_18"] = first["org_id_18"][:15]
    signed["approved_orgs"].append(dict(first))
    assert consent.consent_problems(signed) == []
    second["alias"] = first["alias"]
    assert first["alias"] in " ".join(consent.consent_problems(signed))


def test_stored_data_can_be_agreed_for_just_one_org(signed):
    signed["data_allowed"] = []
    org = signed["approved_orgs"][1]
    org["extra_data"] = []
    assert "data class" in " ".join(consent.consent_problems(signed))
    org["extra_data"] = ["records"]
    assert consent.consent_problems(signed) == []


@pytest.mark.parametrize("client", ["acme", "beta"])
def test_show_checks_the_selected_client_in_text_and_json(firm, signed, client, capsys):
    from torque import cli
    root, _ = firm
    signed["client"] = client
    path = root / "clients" / "acme" / "consent.json"
    path.write_text(json.dumps(signed), encoding="utf-8")
    args = ["client", "consent", "show", "--workspace", str(root), "--client", "Acme"]
    assert cli.main(args) == 0
    text = capsys.readouterr().out
    assert ("another client" if client == "beta" else "Usable for connected work") in text
    assert cli.main([*args, "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == {**signed, "problems": consent.consent_problems(signed, "acme")}
    assert json.loads(path.read_text(encoding="utf-8")) == signed


def test_show_json_without_a_record(firm, capsys):
    from torque import cli
    root, _ = firm
    assert cli.main(["client", "consent", "show", "--workspace", str(root), "--client", "Acme", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["problems"] == ["no consent record"]


def test_doctor_checks_the_selected_client(firm, signed, monkeypatch, tmp_path):
    from torque import doctor_connected
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    root, _ = firm
    path = root / "clients" / "acme" / "consent.json"
    path.write_text(json.dumps({**signed, "client": "beta"}), encoding="utf-8")
    report = doctor_connected.report(root, "Acme", probe=lambda event: (2, ""))
    assert any("another client" in problem for problem in report["problems"])


def test_file_is_private(firm):
    import os
    root, letter = firm
    record(root, letter)
    if os.name != "nt":
        assert (root / "clients" / "acme" / "consent.json").stat().st_mode & 0o077 == 0
