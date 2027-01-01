"""Real private-file continuity and bounded metadata observations, never live calls."""
import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import pytest

from torque import changes, workspace as ws
from jsc_qa.dispatcher import DispatchResult


@pytest.fixture
def firm(tmp_path):
    root = ws.init_workspace(tmp_path / 'firm', 'Synthetic consultants')
    ws.add_client(root, 'Alpha')
    ws.add_client(root, 'Beta')
    return root


def create(firm, client='Alpha'):
    return changes.create_change(firm, client, 'Contact preference', 'Staff can find the preference',
                                 ['Save a preference', 'Unassigned user cannot edit'], 'explicit-dev')


def test_handoff_continues_selected_business_context_and_retains_failed_history(firm, tmp_path):
    alpha, beta = create(firm), create(firm, 'Beta')
    changes.add_note(firm, 'Beta', beta['id'], 'BETA_PRIVATE_SENTINEL')
    changes.add_note(firm, 'Alpha', alpha['id'], 'Keep field optional', 'decision')
    proof = tmp_path / 'observed.txt'; proof.write_text('Alpha-only observation', encoding="utf-8")
    changes.add_check(firm, 'Alpha', alpha['id'], 'AC1', 'fail', 'Value did not persist', proof)
    changes.add_check(firm, 'Alpha', alpha['id'], 'AC1', 'pass', 'Reported recheck persisted value', proof)
    changes.add_note(firm, 'Alpha', alpha['id'], 'Run negative permission case', 'next_step')
    data = changes.get_change(firm, 'Alpha', alpha['id'])
    assert data['assessment']['reported_pass'] == 1
    assert data['assessment']['not_yet_reported_pass'] == ['AC2']
    assert data['assessment']['business_acceptance_independently_verified'] is False
    text = changes.render_change(firm, 'Alpha', alpha['id'])
    assert all(s in text for s in ['Value did not persist', 'Reported recheck', 'Keep field optional', 'Run negative'])
    assert 'BETA_PRIVATE_SENTINEL' not in text
    assert 'BETA_PRIVATE_SENTINEL' not in json.dumps(ws.get_context(firm, 'Alpha'))
    assert alpha['id'] in ws.render_handoff(firm, 'Alpha')


def test_captured_extension_leaves_no_trailing_dot(firm, tmp_path):
    change = create(firm, "Beta")
    source = tmp_path / "acme.é"
    source.write_bytes(b"Acme")
    event = changes.add_check(firm, "Beta", change["id"], "AC1", "pass", "Acme", source)
    evidence = event["evidence"]
    assert evidence["name"] == source.name
    assert not evidence["path"].endswith(".")
    root, _ = changes.load_change(firm, "Beta", change["id"])
    assert (root / evidence["path"]).read_bytes() == b"Acme"


def test_evidence_is_captured_then_changed_or_missing_copy_is_visible(firm, tmp_path):
    item = create(firm)
    original = tmp_path / 'proof.txt'; original.write_text('Captured once', encoding="utf-8")
    event = changes.add_check(firm, 'Alpha', item['id'], 'AC1', 'pass', 'Human reports success', original)
    root, _ = changes.load_change(firm, 'Alpha', item['id'])
    copied = root / event['evidence']['path']
    assert copied.read_text(encoding="utf-8") == 'Captured once'
    original.write_text('Changed at original source', encoding="utf-8")
    assert changes.get_change(firm, 'Alpha', item['id'])['events'][0]['evidence_integrity'] == 'matches_capture'
    copied.write_text('Captured ONCE', encoding="utf-8")
    assert changes.get_change(firm, 'Alpha', item['id'])['events'][0]['evidence_integrity'] == 'changed'
    copied.write_text('Tampered copied evidence', encoding="utf-8")
    data = changes.get_change(firm, 'Alpha', item['id'])
    assert data['events'][0]['evidence_integrity'] == 'changed'
    assert data['assessment']['evidence_problems'] == 1
    copied.unlink()
    assert changes.get_change(firm, 'Alpha', item['id'])['events'][0]['evidence_integrity'] == 'missing'


@pytest.mark.parametrize("via_link", [False, True])
def test_cross_client_and_symlink_evidence_cannot_leak(firm, tmp_path, via_link):
    item = create(firm)
    beta = firm / 'clients/beta/context.md'
    source = beta
    if via_link:
        source = tmp_path / 'link'
        source.symlink_to(beta)
    with pytest.raises(ws.WorkspaceError):
        changes.add_check(firm, 'Alpha', item['id'], 'AC1', 'pass', 'Bad reference', source)
    with pytest.raises(ws.WorkspaceError):
        changes.get_change(firm, 'Beta', item['id'])
    assert changes.get_change(firm, 'Alpha', item['id'])['events'] == []


def test_no_criteria_never_implies_acceptance_and_invalid_input_writes_nothing(firm):
    for title, outcome, criteria in [('', 'outcome', []), ('title', '', []), ('title', 'outcome', [''])]:
        with pytest.raises(ws.WorkspaceError):
            changes.create_change(firm, 'Alpha', title, outcome, criteria)
    assert changes.list_changes(firm, 'Alpha') == []
    item = changes.create_change(firm, 'Alpha', 'Draft', 'Unspecified approach')
    data = changes.get_change(firm, 'Alpha', item['id'])
    assert data['assessment']['criteria'] == 0
    assert data['assessment']['business_acceptance_independently_verified'] is False
    with pytest.raises(ws.WorkspaceError):
        changes.add_check(firm, 'Alpha', item['id'], 'AC1', 'pass', 'invented criterion')


def test_concurrent_event_writers_preserve_every_decision(firm):
    item = create(firm)
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda n: changes.add_note(firm, 'Alpha', item['id'], f'Decision {n}', 'decision'), range(16)))
    data = changes.get_change(firm, 'Alpha', item['id'])
    assert len(data['events']) == len({e['id'] for e in data['events']}) == 16
    root, _ = changes.load_change(firm, 'Alpha', item['id'])
    # POSIX only; Windows has no equivalent mode bits.
    assert os.name == "nt" or all(p.stat().st_mode & 0o777 == 0o600 for p in (root / 'events').glob('*.json'))


def test_live_deploy_observation_keeps_exact_scope_and_cannot_pass_business_criteria(firm):
    item = create(firm)
    job = '0Af000000000001AAA'
    response = DispatchResult('MetaAPI', 'PASS', 'Exact validation succeeded', raw_output='{"checkOnly":true}',
                              metadata={'operation': 'validation', 'job_id': job})
    with patch('jsc_qa.dispatcher.dispatch_meta_api', return_value=response) as dispatch:
        event = changes.verify_deploy(firm, 'Alpha', item['id'], 'explicit-dev', job, ['CustomField:Account.X__c'])
    assert dispatch.call_args.kwargs['deploy_job_id'] == job
    assert dispatch.call_args.args[0] == 'explicit-dev'
    assert event['kind'] == 'metadata_observation' and event['business_acceptance_proven'] is False
    assert event['observation']['metadata']['operation'] == 'validation'
    assert 'raw_output' not in event['observation']
    data = changes.get_change(firm, 'Alpha', item['id'])
    assert data['assessment']['reported_pass'] == 0
    assert data['assessment']['not_yet_reported_pass'] == ['AC1', 'AC2']
    assert data['events'][0]['evidence_integrity'] == 'matches_capture'


def test_failed_metadata_observation_is_retained_as_failure(firm):
    item = create(firm)
    with patch('jsc_qa.dispatcher.dispatch_meta_api', return_value=DispatchResult('MetaAPI', 'FAIL', 'Component missing')):
        event = changes.verify_deploy(firm, 'Alpha', item['id'], 'dev', '0Af000000000001AAA', ['CustomField:Account.X__c'])
    assert event['result'] == 'fail'
    assert 'Component missing' in changes.render_change(firm, 'Alpha', item['id'])


def test_tampered_event_or_evidence_path_is_rejected(firm):
    item = create(firm)
    event = changes.add_check(firm, 'Alpha', item['id'], 'AC1', 'pass', 'Reported')
    root, _ = changes.load_change(firm, 'Alpha', item['id'])
    path = root / 'events' / (event['id'] + '.json')
    event['evidence'] = {'path': '../../beta/context.md', 'sha256': 'made-up'}
    path.write_text(json.dumps(event), encoding="utf-8")
    with pytest.raises(ws.WorkspaceError):
        changes.get_change(firm, 'Alpha', item['id'])
    event['evidence'] = None; event['basis'] = 'independently_verified'
    path.write_text(json.dumps(event), encoding="utf-8")
    with pytest.raises(ws.WorkspaceError):
        changes.get_change(firm, 'Alpha', item['id'])


@pytest.mark.parametrize('field,value', [('created_at', None), ('created_at', 'not-a-date'),
    ('created_at', '2026-09-07T12:00:00'), ('title', ' '), ('outcome', ''), ('planned_org', ['wrong-type'])])
def test_malformed_record_is_an_actionable_error_instead_of_a_traceback(firm, field, value):
    item = create(firm)
    root, _ = changes.load_change(firm, 'Alpha', item['id'])
    item[field] = value
    (root / 'change.json').write_text(json.dumps(item), encoding="utf-8")
    with pytest.raises(ws.WorkspaceError, match='invalid change'):
        changes.list_changes(firm, 'Alpha')


def test_handoff_reports_manifest_drift_and_exact_component_scope(firm, tmp_path):
    item = create(firm)
    manifest = tmp_path / 'package.xml'; manifest.write_text('<Package/>', encoding="utf-8")
    component = 'CustomField:Account.Contact_Preference__c'
    with patch('jsc_qa.dispatcher.dispatch_meta_api', return_value=DispatchResult('MetaAPI', 'PASS', 'Exact job succeeded')):
        event = changes.verify_deploy(firm, 'Alpha', item['id'], 'dev', '0Af000000000001AAA', [component], manifest)
    root, _ = changes.load_change(firm, 'Alpha', item['id'])
    (root / event['manifest']['path']).write_text('changed after observation', encoding="utf-8")
    data = changes.get_change(firm, 'Alpha', item['id'])
    assert data['assessment']['evidence_problems'] == 1
    report = changes.render_change(firm, 'Alpha', item['id'])
    assert component in report and 'Deployment manifest: changed' in report


def test_existing_evidence_survives_a_capture_name_collision(firm, tmp_path, monkeypatch):
    item = create(firm)
    folder, _ = changes.load_change(firm, "Alpha", item["id"])
    source = tmp_path / "acme.txt"
    source.write_text("new", encoding="utf-8")
    name = changes.uuid4()
    earlier = folder / "evidence" / (name.hex + ".txt")
    earlier.write_text("earlier check", encoding="utf-8")
    monkeypatch.setattr(changes, "uuid4", lambda: name)
    with pytest.raises((FileExistsError, ws.WorkspaceError)):
        changes.add_check(firm, "Alpha", item["id"], "AC1", "pass", "Acme", source)
    assert earlier.read_text(encoding="utf-8") == "earlier check"
    assert not changes.get_change(firm, "Alpha", item["id"])["events"]


def test_a_blank_job_id_cannot_leave_an_unreadable_change(firm):
    item = create(firm)
    answer = DispatchResult("MetaAPI", "ERROR", "Invalid job")
    with patch("jsc_qa.dispatcher.dispatch_meta_api", return_value=answer) as dispatch:
        with pytest.raises(ws.WorkspaceError, match="job"):
            changes.verify_deploy(firm, "Alpha", item["id"], "acme", " ", ["Flow:Acme"])
    dispatch.assert_not_called()
    assert not changes.get_change(firm, "Alpha", item["id"])["events"]


def test_an_observation_cannot_disagree_with_its_own_result(firm):
    item = create(firm)
    with patch("jsc_qa.dispatcher.dispatch_meta_api", return_value=DispatchResult("MetaAPI", "FAIL", "Missing")):
        event = changes.verify_deploy(firm, "Alpha", item["id"], "acme", "acme-job", ["Flow:Acme"])
    folder, _ = changes.load_change(firm, "Alpha", item["id"])
    event["result"] = "pass"
    (folder / "events" / (event["id"] + ".json")).write_text(json.dumps(event), encoding="utf-8")
    problems = []
    assert not changes.get_change(firm, "Alpha", item["id"], problems=problems)["events"]
    assert problems and "metadata" in problems[0]["reason"]
    with pytest.raises(ws.WorkspaceError):
        changes.get_change(firm, "Alpha", item["id"])


@pytest.mark.parametrize("bad", ["file", "denied"])
def test_an_unreadable_event_folder_is_not_an_empty_history(firm, monkeypatch, bad):
    item = create(firm)
    changes.add_note(firm, "Alpha", item["id"], "Acme")
    folder, _ = changes.load_change(firm, "Alpha", item["id"])
    events = folder / "events"
    if bad == "file":
        events.rename(folder / "saved")
        events.write_text("Acme", encoding="utf-8")
    else:
        scan, listing = os.scandir, os.listdir

        def deny(func):
            def read(path):
                if str(path) == str(events):
                    raise PermissionError(13, "blocked", str(path))
                return func(path)
            return read
        monkeypatch.setattr(os, "scandir", deny(scan))
        monkeypatch.setattr(os, "listdir", deny(listing))
        # Python 3.10's Path.iterdir uses a cached reference to listdir.
        monkeypatch.setattr(Path, "iterdir", deny(Path.iterdir))
    problems = []
    changes.get_change(firm, "Alpha", item["id"], problems=problems)
    assert problems and problems[0]["path"].endswith("/events")
    with pytest.raises(ws.WorkspaceError, match="events"):
        changes.get_change(firm, "Alpha", item["id"])


@pytest.mark.parametrize("damage", ["json", "result", "evidence"])
def test_a_damaged_later_check_cannot_revive_an_old_pass(firm, damage):
    item = create(firm)
    changes.add_check(firm, "Alpha", item["id"], "AC1", "pass", "First")
    latest = changes.add_check(firm, "Alpha", item["id"], "AC1", "fail", "Later")
    folder, _ = changes.load_change(firm, "Alpha", item["id"])
    path = folder / "events" / (latest["id"] + ".json")
    path.write_text("{" if damage == "json" else json.dumps({**latest, damage: []}), encoding="utf-8")
    problems = []
    result = changes.get_change(firm, "Alpha", item["id"], problems=problems)
    assert problems and result["assessment"]["reported_pass"] == 0
    assert result["criteria"][0]["reported_result"] == "unknown"
    assert "AC1" in result["assessment"]["not_yet_reported_pass"]
    assert result["events"][0]["summary"] == "First"


def test_acceptance_criterion_ids_keep_working_above_four_digits(firm):
    item = changes.create_change(firm, "Alpha", "Acme", "Acme", ["Check"] * 9999)
    criterion = changes.add_criterion(firm, "Alpha", item["id"], "Beta")
    changes.add_check(firm, "Alpha", item["id"], criterion["criterion"], "pass", "Checked")
    assert changes.get_change(firm, "Alpha", item["id"])["criteria"][-1]["reported_result"] == "pass"


def test_a_damaged_check_does_not_hide_other_or_more_recent_results(firm):
    item = create(firm)
    changes.add_check(firm, "Alpha", item["id"], "AC2", "pass", "Other")
    earlier = changes.add_check(firm, "Alpha", item["id"], "AC1", "fail", "Earlier")
    changes.add_check(firm, "Alpha", item["id"], "AC1", "pass", "Recent")
    folder, _ = changes.load_change(firm, "Alpha", item["id"])
    path = folder / "events" / (earlier["id"] + ".json")
    path.write_text(json.dumps({**earlier, "result": []}), encoding="utf-8")
    problems = []
    result = changes.get_change(firm, "Alpha", item["id"], problems=problems)
    assert problems and result["assessment"]["reported_pass"] == 2


def test_damage_to_a_later_checks_kind_cannot_revive_an_old_pass(firm):
    item = create(firm)
    changes.add_check(firm, "Alpha", item["id"], "AC1", "pass", "First")
    last = changes.add_check(firm, "Alpha", item["id"], "AC1", "fail", "Later")
    root, _ = changes.load_change(firm, "Alpha", item["id"])
    path = root / "events" / (last["id"] + ".json")
    path.write_text(json.dumps({**last, "kind": []}), encoding="utf-8")
    problems = []
    result = changes.get_change(firm, "Alpha", item["id"], problems=problems)
    assert problems and result["criteria"][0]["reported_result"] == "unknown"
    assert result["assessment"]["reported_pass"] == 0


def test_an_unreadable_event_history_cannot_claim_checks_were_never_run(firm):
    item = create(firm)
    changes.add_check(firm, "Alpha", item["id"], "AC1", "fail", "Acme")
    root, _ = changes.load_change(firm, "Alpha", item["id"])
    (root / "events").rename(root / "saved")
    (root / "events").write_text("Acme", encoding="utf-8")
    problems = []
    result = changes.get_change(firm, "Alpha", item["id"], problems=problems)
    assert problems and result["criteria"][0]["reported_result"] == "unknown"
