"""What `torque approval request` and `grant` print and do for the consultant (audit item
N15): the grant command a request prints names the workspace by its full path, so it runs
from the consultant's own terminal in any folder; a request resolves its org once; and a
tier 2 grant from the wrong account stops before the live org read, the review screen and
the typed code."""
from collections import namedtuple
import io
import os
from pathlib import Path
import re

import pytest

from torque import approval, changes, cli, consent, workspace as ws
from torque.presence import Presence

YES = lambda: Presence(True, "")
Org = namedtuple("Org", "org_id_18 detected_org_type is_production instance_url")
ORG = Org("00D000000000001AAA", "sandbox", False, "https://acme--sbx.sandbox.my.salesforce.com")
WINDOW = ["--browser", "--minutes", "20", "--purpose", "Add Tier to the Case layout"]


@pytest.fixture
def connected(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    root = ws.init_workspace(tmp_path / "firm", "Firm")
    ws.add_client(root, "Acme")
    ws.set_ai_access(root, "connected", approval="required", presence=YES)
    letter = tmp_path / "a.pdf"
    letter.write_bytes(b"agreement")
    consent.record_consent(root, "Acme", "2026-09-30", letter, ["metadata"], ["acme-sbx"], ["Contact"],
                           presence=YES, resolve={"acme-sbx": ORG}.get)
    consent.sign_off(root, "Acme", "Reviewer", presence=YES)
    return Path(os.path.realpath(root))


def test_a_request_prints_a_grant_command_that_works_from_another_folder(connected, tmp_path, monkeypatch, capsys):
    calls = []
    monkeypatch.setattr("jsc_revert.org_detect.resolve_org", lambda alias, **k: calls.append(alias) or ORG)
    cid = changes.create_change(connected, "Acme", "Layout", "Cases show Tier", [], "acme-sbx")["id"]
    monkeypatch.chdir(connected)
    assert cli.main(["approval", "request", "--workspace", ".", "--client", "Acme", "--change", cid,
                     "--org", "acme-sbx", *WINDOW]) == 0
    # One live resolve: the request reuses the answer the CLI layer checked first.
    assert calls == ["acme-sbx"]
    out = capsys.readouterr().out
    request_id = re.search(r"Request (req-[0-9a-f]{12}) recorded", out).group(1)
    argv = ["torque", "approval", "grant", request_id, "--workspace", str(connected), "--client", "Acme"]
    assert "  " + ws.command_text(argv) + "\n" in out and "--workspace ." not in out
    cli.build_parser().parse_args(argv[1:])
    # The consultant's terminal is elsewhere; the printed workspace still names this one.
    monkeypatch.chdir(tmp_path)
    granted = approval.grant(argv[5], "Acme", request_id, presence=YES, confirm=lambda: True, out=io.StringIO(),
                             resolve={"acme-sbx": ORG}.get)
    assert granted["request_id"] == request_id


def test_a_tier_2_grant_from_another_account_stops_before_the_review(connected, monkeypatch):
    cid = changes.create_change(connected, "Acme", "Layout", "Cases show Tier", [], "acme-sbx")["id"]
    req = approval.create_request(connected, "Acme", cid, "acme-sbx", browser_minutes=20,
                                  purpose="Add Tier to the Case layout", resolve={"acme-sbx": ORG}.get)
    # Tier 2 exists on macOS and Linux only; here only the account check matters.
    monkeypatch.setattr(ws, "_owner_uid_supported", lambda: True)
    other = os.getuid() + 1 if hasattr(os, "getuid") else 4242
    ws.set_ai_access(connected, "connected", approval="required", verify="owner-uid", approver_uid=other,
                     presence=YES)
    screen, asked, resolved = io.StringIO(), [], []
    with pytest.raises(ws.WorkspaceError, match="grant from that account"):
        approval.grant(connected, "Acme", req["id"], presence=YES, confirm=lambda: asked.append(1) or True,
                       out=screen, resolve=lambda alias: resolved.append(alias) or ORG)
    assert screen.getvalue() == "" and asked == [] and resolved == []


@pytest.mark.parametrize("options", [
    [], ["--browser", "--purpose", "short"], [*WINDOW, "--minutes", "31"],
    ["--browser", "--purpose", "Acme update", "--mcp", "mcp__acme__update"],
    [*WINDOW, "--input", "{}"], [*WINDOW, "--validated-job", "--bad=value"],
    [*WINDOW, "--validated-job", "bad job"], ["--", "sf", "apex", "run", "-f", "missing.apex", "-o", "acme-sbx"],
    ["--mcp", "mcp__acme__update", "--input", "{not a JSON object"],
    ["--mcp", "mcp__acme__update", "--input", "[]"],
    ["--mcp", "mcp__acme__update", "--input", '{"org":"beta","org":"acme-sbx"}'],
    ["--mcp", "mcp__acme__update", "--input", "[" * 1500 + "]" * 1500],
    [*WINDOW, "--", "sf", "apex", "run", "-o", "acme-sbx"],
])
def test_incomplete_request_cannot_save_a_before_state(connected, tmp_path, monkeypatch, options):
    cid = changes.create_change(connected, "Acme", "Layout", "Cases show Tier", [], "acme-sbx")["id"]
    source = tmp_path / "before"
    source.mkdir()
    (source / "acme.cls").write_text("class Acme {}", encoding="utf-8")
    lookups = []
    monkeypatch.setattr("jsc_revert.org_detect.resolve_org", lambda alias, **kw: lookups.append(alias) or ORG)
    code = cli.main(["approval", "request", "--workspace", str(connected), "--client", "Acme", "--change", cid,
                     "--org", "acme-sbx", "--before-state", str(source), *options])
    assert code == 2
    assert not changes.get_change(connected, "Acme", cid)["events"]
    assert not lookups


def test_capture_metadata_uses_the_data_classes_for_this_org(connected, monkeypatch):
    import json
    from torque import before_state
    path = connected / "clients/acme/consent.json"
    item = json.loads(path.read_text(encoding="utf-8"))
    item["data_allowed"] = ["records"]
    path.write_text(json.dumps(item), encoding="utf-8")
    cid = changes.create_change(connected, "Acme", "Layout", "Cases show Tier", [], "acme-sbx")["id"]
    resolved = []
    monkeypatch.setattr("jsc_revert.org_detect.resolve_org", lambda alias, **kw: resolved.append(alias) or ORG)
    captures = []
    monkeypatch.setattr(before_state, "capture_metadata", lambda *a, **kw: captures.append(a))
    code = cli.main(["approval", "request", "--workspace", str(connected), "--client", "Acme", "--change", cid,
                     "--org", "acme-sbx", "--capture-before-metadata", "Flow:Acme", *WINDOW])
    assert not captures and code == 2
    assert not resolved


def test_status_reports_a_denial_without_wait(connected, capsys):
    cid = changes.create_change(connected, "Acme", "Layout", "Cases show Tier", [], "acme-sbx")["id"]
    req = approval.create_request(connected, "Acme", cid, "acme-sbx", browser_minutes=20,
                                  purpose="Change the case layout", resolve=lambda _: ORG)
    approval.deny(connected, "Acme", req["id"], "Acme change postponed", presence=YES, confirm=lambda: True)
    base = ["approval", "status", req["id"], "--workspace", str(connected), "--client", "Acme"]
    assert cli.main(base) == 0
    out = capsys.readouterr().out
    assert "denied" in out.lower() and "Not granted yet" not in out


@pytest.mark.parametrize("action", ["list", "status", "log"])
def test_approval_text_keeps_each_record_on_its_own_line(connected, capsys, action):
    cid = changes.create_change(connected, "Acme", "Layout", "Cases show Tier", [], "acme-sbx")["id"]
    req = approval.create_request(connected, "Acme", cid, "acme-sbx", browser_minutes=20,
                                  purpose="Change the case layout\nAcme\tupdate", resolve=lambda _: ORG)
    extra = [req["id"]] if action == "status" else []
    assert cli.main(["approval", action, *extra, "--workspace", str(connected), "--client", "Acme"]) == 0
    out = capsys.readouterr().out
    assert r"layout\nAcme\tupdate" in out


def test_valid_before_import_still_records_the_request(connected, monkeypatch, tmp_path):
    cid = changes.create_change(connected, "Acme", "Layout", "Cases show Tier", [], "acme-sbx")["id"]
    source = tmp_path / "before"
    source.mkdir()
    (source / "acme.cls").write_text("class Acme {}", encoding="utf-8")
    lookups = []
    monkeypatch.setattr("jsc_revert.org_detect.resolve_org", lambda alias, **kw: lookups.append(alias) or ORG)
    assert cli.main(["approval", "request", "--workspace", str(connected), "--client", "Acme", "--change", cid,
                     "--org", "acme-sbx", "--before-state", str(source), *WINDOW]) == 0
    before, req = changes.get_change(connected, "Acme", cid)["events"]
    assert before["kind"] == "before_state" and req["before_state_event"] == before["id"]
    assert lookups == ["acme-sbx"]


@pytest.mark.parametrize("options", [
    ["--before-state-object", "Acme__c"],
    ["--before-state", ""], ["--before-state", " "],
    ["--mcp", ""],
])
def test_request_does_not_discard_explicit_input(connected, monkeypatch, options):
    cid = changes.create_change(connected, "Acme", "Acme", "Beta")["id"]
    lookups = []
    monkeypatch.setattr("jsc_revert.org_detect.resolve_org", lambda alias, **kw: lookups.append(alias) or ORG)
    code = cli.main(["approval", "request", "--workspace", str(connected), "--client", "Acme", "--change", cid,
                     "--org", "acme-sbx", *WINDOW, *options])
    assert code == 2 and not lookups
    assert not changes.get_change(connected, "Acme", cid)["events"]
