from collections import namedtuple
import hashlib
import json
import os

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


def test_reviewer_time_stays_valid_across_python_versions():
    assert consent._signed_off({"name": "Acme", "signed_off_at": "2026-11-01T05:30:00.1Z"})
    assert not consent._signed_off({"name": "Acme", "signed_off_at": "2026-11-01T05:30:00.1"})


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


def test_captured_agreement_leaves_no_trailing_dot(firm):
    root, letter = firm
    item = record(root, letter.rename(letter.with_suffix(".é")))
    name = item["evidence"]["path"]
    assert not name.endswith(".")
    assert (root / "clients/acme" / name).read_bytes() == b"%PDF synthetic agreement"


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


@pytest.mark.parametrize("location", ["clients", "initiatives", "link"])
def test_agreement_cannot_come_from_another_engagement(firm, location):
    root, letter = firm
    other = root / ("initiatives" if location == "initiatives" else "clients") / "beta"
    other.mkdir(parents=True)
    source = other / "agreement.pdf"
    source.write_bytes(b"beta")
    if location == "link":
        link = letter.with_name("link.pdf")
        try:
            link.symlink_to(source)
        except OSError:
            pytest.skip("cannot create a file link")
        source = link
    with pytest.raises(ws.WorkspaceError, match="client or initiative"):
        record(root, source)
    assert not (root / "clients/acme/consent-evidence").exists()
    assert consent.load_consent(root, "Acme") is None


@pytest.mark.skipif(not hasattr(os, "getuid") or os.getuid() == 0, reason="needs POSIX modes of an ordinary account")
def test_suspend_waits_for_no_file_of_another_account(firm):
    root, letter = firm
    record(root, letter)
    consent.sign_off(root, "Acme", "Second reviewer", presence=YES)
    lock = root / "clients/acme/.consent.lock"
    assert not lock.exists()
    lock.touch(0o000)                   # as another account's private file looks from here
    consent.suspend(root, "Acme", presence=YES)
    assert "consent is suspended" in consent.consent_problems(consent.load_consent(root, "Acme"))


@pytest.mark.parametrize("action", ["sign-off", "suspend"])
def test_updates_leave_a_foreign_agreement_intact(firm, action):
    root, letter = firm
    data = {**record(root, letter), "client": "beta"}
    path = root / "clients/acme/consent.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ws.WorkspaceError, match="another client"):
        if action == "suspend":
            consent.suspend(root, "Acme", presence=YES)
        else:
            consent.sign_off(root, "Acme", "Reviewer", presence=YES)
    assert consent.load_consent(root, "Acme") == data


def test_empty_agreement_cannot_displace_a_signed_record(firm, signed):
    root, letter = firm
    letter.write_bytes(b"")
    with pytest.raises(ws.WorkspaceError, match="empty"):
        record(root, letter)
    assert consent.load_consent(root, "Acme") == signed


def test_consent_directory_is_not_a_missing_record(firm):
    root, _ = firm
    (root / "clients/acme/consent.json").mkdir()
    with pytest.raises(ws.WorkspaceError, match="regular file"):
        consent.load_consent(root, "Acme")


@pytest.mark.parametrize("report", ["log", "doctor"])
def test_client_report_omits_other_clients_consent_steps(firm, report, monkeypatch, tmp_path):
    from torque import approval, doctor_connected, delegation
    root, letter = firm
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    ws.add_client(root, "Beta")
    for slug in ("acme", "beta"):
        item = consent.record_consent(root, slug, "2026-09-30", letter, ["metadata"], ["acme-sbx"], [],
                                      presence=YES, resolve=RESOLVE)
        item["recorded_by_actor"] = {"account": slug}
        (root / "clients" / slug / "consent.json").write_text(json.dumps(item), encoding="utf-8")
    assert len(delegation.setup_steps(root)) == 2
    if report == "log":
        steps = [r["command"] for r in approval.approval_log(root, "Acme") if r["kind"] == "setup"]
    else:
        result = doctor_connected.report(root, "Acme", probe=lambda event: (2, ""))
        steps = [r["step"] for r in result["setup_steps"]]
    assert steps == ["consent-record:acme"]


@pytest.mark.parametrize("damage", ["folder", "actor", "client"])
def test_setup_steps_do_not_reattribute_a_record(firm, damage):
    from torque import delegation
    root, letter = firm
    data = record(root, letter)
    actor = {"account": "acme"}
    if damage == "folder":
        (root / "clients/Acme!").mkdir()
    if damage == "actor":
        actor.update(step="consent-sign-off:beta", at="unknown")
    if damage == "client":
        data["client"] = "beta"
    data["recorded_by_actor"] = actor
    (root / "clients/acme/consent.json").write_text(json.dumps(data), encoding="utf-8")
    rows = delegation.setup_steps(root)
    expected = [] if damage == "client" else [("consent-record:acme", data["recorded_at"])]
    assert [(row["step"], row["at"]) for row in rows] == expected


@pytest.mark.parametrize("first", ["sign-off", "suspend"])
def test_parallel_sign_off_and_suspend_keep_both_updates(firm, monkeypatch, first):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    root, letter = firm
    record(root, letter)
    waiting, started, finished = Event(), Event(), Event()
    save = consent._save

    def pause_before_save(*args, **kwargs):
        if not waiting.is_set():
            waiting.set()
            assert started.wait(5)
            finished.wait(0.5)
        save(*args, **kwargs)

    def update(which):
        if which != first:
            started.set()
        if which == "sign-off":
            consent.sign_off(root, "Acme", "Reviewer", presence=YES)
        else:
            consent.suspend(root, "Acme", presence=YES)
        if which != first:
            finished.set()

    monkeypatch.setattr(consent, "_save", pause_before_save)
    with ThreadPoolExecutor(max_workers=2) as pool:
        one = pool.submit(update, first)
        assert waiting.wait(5)
        two = pool.submit(update, "suspend" if first == "sign-off" else "sign-off")
        one.result(timeout=10)
        two.result(timeout=10)
    item = consent.load_consent(root, "Acme")
    assert item["status"] == "suspended" and item["suspended_at"]
    assert item["reviewer"]["name"] == "Reviewer"


@pytest.mark.parametrize("damage,diagnosis", [
    ("changed", "hash"), ("missing", "missing"), ("bad-hash", "hash"),
    ("no-reference", "agreement"), ("bad-time", "recorded_at"), ("no-time", "recorded_at"),
    ("outside", "agreement"), ("directory", "agreement"),
])
def test_agreement_problems_visible_without_changing_access(firm, damage, diagnosis, capsys):
    from torque import approval, cli, doctor_connected

    root, letter = firm
    item = record(root, letter)
    folder = root / "clients/acme"
    copy = folder / item["evidence"]["path"]
    if damage == "changed":
        copy.write_bytes(b"replacement text")
    elif damage == "missing":
        copy.rename(copy.with_suffix(".moved"))
    elif damage == "bad-hash":
        item["evidence"]["sha256"] = 123
    elif damage == "no-reference":
        item["evidence"] = None
    elif damage == "no-time":
        item.pop("recorded_at")
    elif damage == "bad-time":
        item["recorded_at"] = "bad"
    elif damage == "outside":
        item["evidence"]["path"] = str(letter)
    elif damage == "directory":
        item["evidence"]["path"] = consent.EVIDENCE_DIR
    (folder / "consent.json").write_text(json.dumps(item), encoding="utf-8")

    signed = consent.sign_off(root, "Acme", "Reviewer", presence=YES)
    assert signed["status"] == "active"
    assert diagnosis in " ".join(signed["problems"]).lower()
    stored = consent.load_consent(root, "Acme")
    assert "problems" not in stored and stored["evidence"] == item["evidence"]
    assert approval._usable_consent(root, "Acme") == stored
    args = ["client", "consent", "show", "--workspace", str(root), "--client", "Acme"]
    assert cli.main([*args, "--json"]) == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["problems"] == signed["problems"]
    assert cli.main(args) == 0
    text = capsys.readouterr().out
    assert diagnosis in text.lower() and "replacement text" not in text and "Not usable" not in text
    report = doctor_connected.report(root, "Acme", probe=lambda event: (2, ""))
    # Only a changed copy speaks against the consent: an agent's account may not read the copy.
    own = {kind: [text for text in report[kind] if text.startswith("Acme: ")] for kind in ("problems", "advice")}
    where, other = ("problems", "advice") if damage == "changed" else ("advice", "problems")
    assert any(diagnosis in text.lower() for text in own[where]) and not own[other]
    assert consent.load_consent(root, "Acme") == stored


def test_sign_off_reports_changed_copy_in_text_and_json(firm, monkeypatch, capsys):
    from torque import cli

    root, letter = firm
    item = record(root, letter)
    (root / "clients/acme" / item["evidence"]["path"]).write_bytes(b"changed")
    monkeypatch.setattr("torque.presence.operator_present", YES)
    monkeypatch.setattr("torque.presence.confirm_code", lambda: True)
    args = ["client", "consent", "sign-off", "--workspace", str(root), "--client", "Acme",
            "--reviewer", "Reviewer"]
    assert cli.main(args) == 0
    text = capsys.readouterr().out
    assert "hash" in text and "Not usable" not in text
    assert cli.main([*args, "--json"]) == 0
    assert "hash" in " ".join(json.loads(capsys.readouterr().out)["problems"])


def test_local_doctor_reports_a_changed_agreement_in_full_mode(firm, signed, capsys):
    from torque import cli

    root, _ = firm
    (root / "clients/acme" / signed["evidence"]["path"]).write_bytes(b"changed")
    cli.main(["doctor", "--workspace", str(root), "--client", "Acme", "--json"])
    report = json.loads(capsys.readouterr().out)
    assert any("agreement" in action and "hash" in action for action in report["next_actions"])
    assert not report["org_calls"]


def test_agreement_inspection_does_not_follow_a_link_to_a_matching_copy(firm, signed):
    root, letter = firm
    folder = root / "clients/acme"
    copy = folder / signed["evidence"]["path"]
    copy.rename(copy.with_suffix(".moved"))
    try:
        copy.symlink_to(letter)
    except OSError as exc:
        if getattr(exc, "winerror", None) != 1314:
            raise
        pytest.skip("Windows does not allow this account to create symlinks")
    assert consent.agreement_problems(folder, signed)


def test_a_restored_agreement_clears_the_warning_without_another_sign_off(firm, capsys):
    from torque import cli

    root, letter = firm
    item = record(root, letter)
    copy = root / "clients/acme" / item["evidence"]["path"]
    copy.write_bytes(b"different")
    assert consent.sign_off(root, "Acme", "Reviewer", presence=YES)["problems"]
    copy.write_bytes(letter.read_bytes())
    assert cli.main(["client", "consent", "show", "--workspace", str(root), "--client", "Acme", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["problems"] == []
