"""Round 2 contracts based on CLI 2.150.6, deploy plugin 4.1.2 and plugin-user.

All responses are synthetic. No test invokes a live org.
"""
import csv
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from uuid import uuid4
from jsc_revert import org_detect, post_deploy_polling, revert_capabilities, snapshot_pre, stale_detector, tool_launch
from jsc_revert.cli import build_parser
from jsc_revert.wrappers import _bulk_csv, _common as c, apex_run, deploy, deploy_quick
from jsc_revert.wrappers import data_bulk_update as update, data_bulk_upsert as upsert
from jsc_revert.wrappers import org_assign_permset, org_assign_permsetlicense

JOB = '0Af000000000001AAA'
QUEUED = {'status': 0, 'result': {'id': JOB, 'done': False, 'status': 'Queued', 'files': []}}
TIMEOUT = {'name': 'ClientTimeoutError', 'message': 'The deployment is still running.',
           'exitCode': 1, 'status': 1, 'data': {'id': JOB}}
SUCCESS = {'result': {'id': JOB, 'status': 'Succeeded', 'done': True, 'success': True}}
IN_PROGRESS = {'result': {'id': JOB, 'status': 'InProgress', 'done': False, 'success': False}}


@pytest.fixture
def context(tmp_path, monkeypatch):
    root = tmp_path.parent / ('r2-' + uuid4().hex[:6])
    monkeypatch.setenv('TORQUE_WORKSPACE', str(root))
    monkeypatch.setenv('TORQUE_ORG_LOCK_DIR', str(tmp_path / 'locks'))
    info = org_detect.OrgInfo('synthetic-org', '00D000000000001AAA', '00D000000000001', False,
                             'https://example.invalid', 'https://login.salesforce.com', 'production')
    monkeypatch.setattr(org_detect, 'resolve_org', lambda *a, **kw: info)
    monkeypatch.setattr(c.mf, 'get_sf_cli_version', lambda: 'synthetic')
    return root


def manifest(root):
    return json.loads(next(root.rglob('manifest.json')).read_text(encoding='utf-8'))


def saved_reply(snapshot):
    raw, = snapshot['phases']['underlying_command']['raw_artifact_paths']
    path = Path(raw)
    assert path.name == 'underlying-result.json'
    return path.read_text(encoding='utf-8')


def response(body, code=0):
    return code, json.dumps(body), ''


def before(monkeypatch):
    def retrieve(selectors, target, out, **kw):
        path = out / 'flows' / 'Synthetic.flow-meta.xml'
        path.parent.mkdir(parents=True)
        path.write_text('<Flow/>', encoding='utf-8')
        return snapshot_pre.RetrieveResult('Succeeded', [snapshot_pre.FileClassification(
            'Flow', 'Synthetic', 'present', 'a' * 64, str(path), None)], out / 'raw.json')
    monkeypatch.setattr(snapshot_pre, 'run_pre_snapshot_retrieve', retrieve)


@pytest.mark.parametrize('async_mode', [False, True])
def test_real_pending_shapes_queue_exact_job(context, monkeypatch, capsys, async_mode):
    before(monkeypatch)
    calls = []
    def run(cmd, **kw):
        calls.append((cmd, kw))
        if 'start' in cmd:
            return response(QUEUED)
        saved = manifest(context)
        assert saved['payload']['deploy_id'] == JOB  # durable before waiting
        assert saved['revert_capabilities']['automatic_revertible'] is False
        # report --wait catches polling expiry and returns current status (exit 0).
        return response(IN_PROGRESS)
    monkeypatch.setattr(c, 'run_sf_subprocess', run)
    args = build_parser().parse_args(['deploy', '-o', 'synthetic-org', '--metadata', 'Flow:Synthetic'] + (['--async'] if async_mode else []))
    assert deploy.run(args) == c.EXIT_IN_PROGRESS
    saved = manifest(context)
    assert saved['payload']['deploy_id'] == JOB
    assert saved['payload']['recovery_readiness'] == 'unknown'
    assert not revert_capabilities.effective_capabilities(saved)['automatic_revertible']
    assert '--async' in calls[0][0] and '--wait' not in calls[0][0]
    assert len(calls) == (1 if async_mode else 2)
    entries = post_deploy_polling._load_entries(next(context.rglob('queue.jsonl')))
    assert entries[0]['job_id'] == JOB and JOB in post_deploy_polling.report_command(entries[0])
    said = capsys.readouterr().err
    assert 'may still be running' in said
    # The line names the job and the command that asks about it, so nobody deploys a second time to find out.
    assert JOB in said and 'torque revert post-deploy poll --target-org synthetic-org' in said
    # Poll the real queued snapshot through report and preserve unknown readiness.
    monkeypatch.setattr(post_deploy_polling, '_iso_now', lambda **kw: '2099-01-01T00:00:00Z')
    monkeypatch.setattr(tool_launch, 'run', lambda *a, **kw: SimpleNamespace(returncode=0, stdout=json.dumps(SUCCESS), stderr=''))
    assert post_deploy_polling.poll_once()['completed'] == 1
    saved = manifest(context)
    assert saved['snapshot_status'] == 'complete'
    assert saved['payload']['recovery_readiness'] == 'unknown'
    assert not saved['revert_capabilities']['automatic_revertible']


@pytest.mark.parametrize('wait', [33, 60])
def test_start_async_then_wait_under_lease_and_capture(context, monkeypatch, wait):
    before(monkeypatch)
    calls = []
    def run(cmd, **kw):
        calls.append((cmd, kw))
        if 'start' in cmd:
            assert '--async' in cmd
            return response(QUEUED)
        assert manifest(context)['payload']['deploy_id'] == JOB
        assert '--job-id' in cmd and JOB in cmd
        assert cmd[cmd.index('--wait') + 1] == str(wait)
        assert kw['timeout_seconds'] >= wait * 60 + 600
        return response(SUCCESS)
    def capture(path, saved, target):
        saved['payload']['after_state'] = {'captured': True}
    monkeypatch.setattr(c, 'run_sf_subprocess', run)
    monkeypatch.setattr(stale_detector, 'capture_deployment_state', capture)
    flags = [] if wait == 33 else ['--wait', str(wait)]
    assert deploy.run(build_parser().parse_args(['deploy', '-o', 'synthetic-org', '--metadata', 'Flow:Synthetic'] + flags)) == 0
    saved = manifest(context)
    assert saved['payload']['after_state']
    assert saved['payload']['recovery_readiness'] != 'unknown'
    assert saved['revert_capabilities']['automatic_revertible']
    assert len(calls) == 2


def test_capture_failure_downgrades_label(context, monkeypatch):
    before(monkeypatch)
    monkeypatch.setattr(c, 'run_sf_subprocess', lambda *a, **k: response(SUCCESS))
    def fail(*a):
        raise ValueError('synthetic retrieve failure')
    monkeypatch.setattr(stale_detector, 'capture_deployment_state', fail)
    assert deploy.run(build_parser().parse_args(['deploy', '-o', 'synthetic-org', '--metadata', 'Flow:Synthetic'])) == c.EXIT_POST_FINALIZE_FAILED
    assert not revert_capabilities.effective_capabilities(manifest(context))['automatic_revertible']


def test_quick_timeout_retains_job(context, monkeypatch):
    promoted = '0Af000000000002AAA'
    monkeypatch.setattr(c, 'run_sf_subprocess', lambda *a, **kw: response({**TIMEOUT, 'data': {'id': promoted}}, 1))
    assert deploy_quick.run(build_parser().parse_args(['deploy-quick', '-o', 'synthetic-org', '--job-id', JOB])) == c.EXIT_IN_PROGRESS
    assert manifest(context)['payload']['deploy_id'] == promoted
    entries = post_deploy_polling._load_entries(next(context.rglob('queue.jsonl')))
    assert entries[0]['job_id'] == promoted and promoted in post_deploy_polling.report_command(entries[0])
    assert manifest(context)['payload']['report_cwd'] == str(Path.cwd())
    monkeypatch.setattr(post_deploy_polling, '_iso_now', lambda **kw: '2099-01-01T00:00:00Z')
    def report(cmd, **kw):
        assert Path(kw['cwd']) == Path.cwd()
        return SimpleNamespace(returncode=0, stdout=json.dumps({'result': {**SUCCESS['result'], 'id': promoted}}), stderr='')
    monkeypatch.setattr(tool_launch, 'run', report)
    assert post_deploy_polling.poll_once()['completed'] == 1


def test_capture_private_writer_and_portable_replay(tmp_path, monkeypatch):
    writes = []
    original = c.bundle.atomic_write_bytes
    def write(path, data):
        writes.append(path.name)
        return original(path, data)
    monkeypatch.setattr(c.bundle, 'atomic_write_bytes', write)
    assert _bulk_csv.write_capture(tmp_path / 'before.csv', ['Id', 'Description'], [{'Id': '001000000000001AAA', 'Description': None}])
    assert set(writes) == {'before.json', 'before.csv', 'replay.csv'}
    assert b'\r\n' not in (tmp_path / 'replay.csv').read_bytes()
    for op in ('data_bulk_update', 'data_bulk_upsert'):
        caps = revert_capabilities.compute_revertibility(op, {})
        assert '--line-ending LF' in caps['manual_recovery_path']
        warnings = ' '.join(caps['side_effects_warning']).lower()
        for term in ('automation', 'children', 'outside', 'later edits'):
            assert term in warnings


@pytest.mark.parametrize('kind', ['update', 'upsert'])
def test_relationship_capture_and_mixed_insert_load(context, tmp_path, monkeypatch, kind):
    path = tmp_path / 'input.csv'
    path.write_text('\ufeffiD,description,Account.Ext__c\n003000000000001,changed,A1\n' + (',new,A2\n' if kind == 'upsert' else ''), encoding='utf-8')
    calls = []
    submitted = response({'result': {'id': '750000000000001AAA', 'state': 'InProgress'}})
    def run(cmd, **kw):
        calls.append(cmd)
        if 'query' in cmd:
            assert 'Account.Id' in cmd[cmd.index('--query') + 1]
            return response({'result': {'records': [{'Id': '003000000000001AAA', 'Description': None, 'Account': {'Id': '001000000000001AAA', 'Ext__c': 'A0'}}]}})
        return submitted
    monkeypatch.setattr(c, 'run_sf_subprocess', run)
    flags = ['--external-id', 'Id'] if kind == 'upsert' else []
    args = build_parser().parse_args(['data', 'bulk', kind, '-o', 'synthetic-org', '--sobject', 'Contact', '--file', str(path)] + flags)
    assert (upsert if kind == 'upsert' else update).run(args) == c.EXIT_IN_PROGRESS
    snapshot = manifest(context)
    assert saved_reply(snapshot) == submitted[1]
    saved = snapshot['payload']
    rows = list(csv.DictReader(Path(saved['replay_csv']).open(encoding='utf-8')))
    assert rows[0]['Account.Ext__c'] == 'A0' and rows[0]['Description'] == '#N/A'
    assert rows[0]['Id'] == '003000000000001AAA'
    if kind == 'upsert':
        assert saved['input_row_count'] == 2 and saved['blank_key_insert_count'] == 1
    assert any('bulk' in cmd for cmd in calls)


def test_null_relationship_and_missing_column(tmp_path, capsys):
    assert _bulk_csv.write_capture(tmp_path / 'before.csv', ['Account.Ext__c'], [{'Id': '003000000000001AAA', 'Account': None}])
    data = json.loads((tmp_path / 'before.json').read_text(encoding='utf-8'))
    assert data['records'][0]['Account.Ext__c'] is None
    warnings = ' '.join(revert_capabilities.compute_revertibility('data_bulk_update', {})['side_effects_warning'])
    assert 'lookup' in warnings and 'external ID' in warnings
    assert not _bulk_csv.write_capture(tmp_path / 'missing.csv', ['Missing__c'], [{'Id': '003000000000001AAA'}])
    assert 'Missing__c' in capsys.readouterr().err


@pytest.mark.parametrize('production', [True, False])
@pytest.mark.parametrize('value,problem', [('not-an-id', 'an invalid Id'), ('   ', 'no Id')])
def test_bad_update_id_names_row_before_query(context, tmp_path, monkeypatch, capsys, production, value, problem):
    if not production:
        info = org_detect.resolve_org('synthetic-org')._replace(detected_org_type='developer')
        monkeypatch.setattr(org_detect, 'resolve_org', lambda *a: info)
    path = tmp_path / 'bad.csv'
    path.write_text(f'Id,Name\n001000000000001,Valid\n{value},Bad\n', encoding='utf-8')
    monkeypatch.setattr(c, 'run_sf_subprocess', lambda *a, **kw: pytest.fail('invalid row must not query or submit'))
    args = build_parser().parse_args(['data', 'bulk', 'update', '-o', 'synthetic-org', '--sobject', 'Account', '--file', str(path)])
    assert update.run(args) == (c.EXIT_PRESNAP_FAILED_PROD if production else c.EXIT_PRESNAP_FAILED_SANDBOX)
    assert f'row 3 has {problem}' in capsys.readouterr().err


@pytest.mark.parametrize('kind,wrapper,key,prefix', [('permset', org_assign_permset, 'psa', '0Pa'), ('permsetlicense', org_assign_permsetlicense, 'psl', '2LA')])
def test_assignment_names_capture_only_new_ids(context, monkeypatch, kind, wrapper, key, prefix):
    queries = []
    old, new = prefix + '000000000001AAA', prefix + '000000000002AAA'
    def run(cmd, **kw):
        if 'query' in cmd:
            queries.append(cmd[cmd.index('--query') + 1])
            ids = [old] if len(queries) == 1 else [old, new]
            return response({'result': {'done': True, 'totalSize': len(ids), 'records': [{'Id': i} for i in ids]}})
        return response({'result': {'successes': [{'name': 'user@example.invalid', 'value': 'Synthetic_A'}], 'failures': []}})
    monkeypatch.setattr(c, 'run_sf_subprocess', run)
    args = build_parser().parse_args(['org', 'assign', kind, '-o', 'synthetic-org', '--name', 'Synthetic_A', '--on-behalf-of', 'user@example.invalid'])
    assert wrapper.run(args) == 0
    saved = manifest(context)
    assert saved['phases']['pre_snapshot']['status'] == 'complete'
    assert saved['payload'][f'created_{key}_ids'] == [new]
    assert len(queries) == 2 and all('user@example.invalid' in q and 'Synthetic_A' in q for q in queries)


@pytest.mark.parametrize('body', [{'result': {'id': JOB, 'status': 'Failed', 'done': True, 'success': False, 'details': {'componentFailures': [{'problem': 'Synthetic compile failure'}], 'runTestResult': {'failures': [{'message': 'Synthetic test failure'}]}}}}, {'message': 'Synthetic invalid flag'}])
def test_deploy_prints_reason(context, monkeypatch, capsys, body):
    monkeypatch.setattr(c, 'run_sf_subprocess', lambda *a, **k: response(body, 1))
    assert deploy.run(build_parser().parse_args(['deploy', '-o', 'synthetic-org'])) != 0
    err = capsys.readouterr().err
    assert 'Synthetic' in err
    assert 'may still be running' not in err


def test_apex_error_data_and_nonproduction_steering(context, tmp_path, monkeypatch, capsys):
    info = org_detect.resolve_org('synthetic-org')._replace(detected_org_type='developer')
    monkeypatch.setattr(org_detect, 'resolve_org', lambda *a: info)
    path = tmp_path / 'run.apex'
    path.write_text('throw new IllegalArgumentException();', encoding='utf-8')
    monkeypatch.setattr(c, 'run_sf_subprocess', lambda *a, **k: response({'message': 'Execution failed', 'data': {'exceptionMessage': 'Synthetic exception', 'logs': 'Synthetic log', 'success': False}}, 1))
    assert apex_run.run(build_parser().parse_args(['apex', 'run', '-o', 'synthetic-org', '-f', str(path)])) == c.EXIT_UNDERLYING_FAILED
    err = capsys.readouterr().err
    assert 'Synthetic exception' in err and 'torque data' in err and 'NOT automatically revertible' in err
    assert manifest(context)['payload']['exception_message'] == 'Synthetic exception'


def test_dry_run_value_does_not_skip_approval(context, monkeypatch):
    seen = []
    monkeypatch.setattr(c, 'connected_approval', lambda *a, **kw: (seen.append(kw['dry_run']) or c.EXIT_NOT_APPROVED, None))
    args = build_parser().parse_args(['deploy', '-o', 'synthetic-org', '--tests=--dry-run'])
    assert deploy.run(args) == c.EXIT_NOT_APPROVED
    assert seen == [False]


def test_relevant_tests_and_working_retrieve_advice():
    assert build_parser().parse_args(['deploy', '-o', 'synthetic-org', '--test-level', 'RunRelevantTests']).test_level == 'RunRelevantTests'
    advice = revert_capabilities.compute_revertibility('deploy_quick_promote', {})['manual_recovery_path']
    assert '--target-metadata-dir' in advice and '--output-dir' not in advice


def test_subprocess_timeout_without_id_warns(context, monkeypatch, capsys):
    monkeypatch.setattr(c, 'run_sf_subprocess', lambda *a, **kw: (-1, '', 'TIMEOUT after 1800s'))
    assert deploy.run(build_parser().parse_args(['deploy', '-o', 'synthetic-org'])) == c.EXIT_POST_FINALIZE_FAILED
    assert 'may still be running' in capsys.readouterr().err
    assert manifest(context)['payload']['recovery_readiness'] == 'unknown'


def test_missing_cli_does_not_claim_running_deploy(context, monkeypatch, capsys):
    monkeypatch.setattr(c, 'run_sf_subprocess', lambda *a, **kw: (-2, '', 'sf CLI not found in PATH'))
    assert deploy.run(build_parser().parse_args(['deploy', '-o', 'synthetic-org'])) != 0
    err = capsys.readouterr().err
    assert 'sf CLI not found' in err and 'may still be running' not in err


def test_soql_callers_share_control_character_encoding():
    from jsc_common.soql import soql_literal
    from jsc_advisory import sf
    from jsc_revert.wrappers import data_upsert
    assert sf.soql_literal is soql_literal
    assert data_upsert.soql_literal is soql_literal
    assert soql_literal("a\nb\tc\\d'e") == "a\\nb\\tc\\\\d\\'e"


def test_nonproduction_short_capture_warns(context, tmp_path, monkeypatch, capsys):
    info = org_detect.resolve_org('synthetic-org')._replace(detected_org_type='developer')
    monkeypatch.setattr(org_detect, 'resolve_org', lambda *a: info)
    path = tmp_path / 'input.csv'
    path.write_text('Id,Name\n001000000000001,Synthetic\n', encoding='utf-8')
    def run(cmd, **kw):
        if 'query' in cmd:
            return response({'message': 'Synthetic read failure'}, 1)
        return response({'result': {'id': '750000000000001AAA', 'state': 'InProgress'}})
    monkeypatch.setattr(c, 'run_sf_subprocess', run)
    args = build_parser().parse_args(['data', 'bulk', 'update', '-o', 'synthetic-org', '--sobject', 'Account', '--file', str(path)])
    assert update.run(args) == c.EXIT_IN_PROGRESS
    assert 'before-state capture short (0/1 rows)' in capsys.readouterr().err


@pytest.mark.parametrize('kind,wrapper,key', [('permset', org_assign_permset, 'psa'), ('permsetlicense', org_assign_permsetlicense, 'psl')])
@pytest.mark.parametrize('query_result', [None, {'done': False, 'totalSize': 2, 'records': []}, {'done': True, 'totalSize': 2, 'records': []}])
def test_assignment_incomplete_query_never_invents_new_ids(context, monkeypatch, kind, wrapper, key, query_result):
    def run(cmd, **kw):
        if 'query' in cmd:
            return response({'result': query_result})
        return response({'result': {'successes': [{'name': 'user@example.invalid', 'value': 'Synthetic_A'}], 'failures': []}})
    monkeypatch.setattr(c, 'run_sf_subprocess', run)
    args = build_parser().parse_args(['org', 'assign', kind, '-o', 'synthetic-org', '--name', 'Synthetic_A', '--on-behalf-of', 'user@example.invalid'])
    assert wrapper.run(args) == 0
    saved = manifest(context)
    assert saved['phases']['pre_snapshot']['status'] == 'partial'
    assert saved['payload'][f'created_{key}_ids'] == []
    assert saved['payload'][f'{key}_id_capture_status'] == 'not_returned'


def test_assignment_duplicate_does_not_become_recovery_id(context, monkeypatch):
    def run(cmd, **kw):
        if 'query' in cmd:
            return response({'result': {'done': True, 'totalSize': 1, 'records': [{'Id': '2LA000000000001AAA'}]}})
        return response({'result': {'successes': [{'name': 'user@example.invalid', 'value': 'Synthetic_A'}], 'failures': []}})
    monkeypatch.setattr(c, 'run_sf_subprocess', run)
    args = build_parser().parse_args(['org', 'assign', 'permsetlicense', '-o', 'synthetic-org', '--name', 'Synthetic_A', '--on-behalf-of', 'user@example.invalid'])
    assert org_assign_permsetlicense.run(args) == 0
    assert manifest(context)['payload']['created_psl_ids'] == []


@pytest.mark.parametrize('async_mode', [False, True])
def test_staged_project_remains_available_for_exact_job_report(context, tmp_path, monkeypatch, async_mode):
    source = tmp_path / 'source' / 'flows'
    source.mkdir(parents=True)
    (source / 'Synthetic.flow-meta.xml').write_text('<Flow/>', encoding='utf-8')
    monkeypatch.setattr(c, 'in_sfdx_project', lambda: False)
    started = []
    def run(cmd, **kw):
        if 'start' in cmd:
            started.append(Path(kw['cwd']))
            assert (started[0] / 'sfdx-project.json').exists()
            return response(QUEUED)
        assert kw.get('cwd') == str(started[0])
        assert (started[0] / 'sfdx-project.json').exists()
        return response(SUCCESS)
    monkeypatch.setattr(c, 'run_sf_subprocess', run)
    flags = ['--async'] if async_mode else []
    args = build_parser().parse_args(['deploy', '-o', 'synthetic-org', '--source-dir', str(source.parent)] + flags)
    assert deploy.run(args) == (c.EXIT_IN_PROGRESS if async_mode else 0)
    if async_mode:
        assert started[0].is_dir()
        assert manifest(context)['payload']['report_cwd'] == str(started[0])
        monkeypatch.setattr(post_deploy_polling, '_iso_now', lambda **kw: '2099-01-01T00:00:00Z')
        def report(cmd, **kw):
            assert Path(kw['cwd']) == started[0]
            assert (started[0] / 'sfdx-project.json').exists()
            return SimpleNamespace(returncode=0, stdout=json.dumps(SUCCESS), stderr='')
        monkeypatch.setattr(tool_launch, 'run', report)
        assert post_deploy_polling.poll_once()['completed'] == 1


@pytest.mark.parametrize("status,rows", [(1, []), (False, []), (0, ["0Pa000000000001AAA"] * 2)])
def test_uncertain_assignment_baseline_is_not_an_empty_set(monkeypatch, status, rows):
    from jsc_revert.wrappers import _assignment_capture as capture
    data = {"status": status, "result": {"done": True, "totalSize": len(rows),
                                         "records": [{"Id": key} for key in rows]}}
    monkeypatch.setattr(c, "run_sf_subprocess", lambda *a, **kw: response(data))
    assert capture.read_ids("acme", "query", "0Pa") is None


@pytest.mark.parametrize("kind,wrapper", [("permset", org_assign_permset), ("permsetlicense", org_assign_permsetlicense)])
@pytest.mark.parametrize("data", [
    {"status": 0, "result": None},
    {"status": 0, "result": {"successes": [], "failures": []}},
    {"status": 0, "result": [None]},
    {"status": 0, "result": [{"success": "false"}]},
    {"status": 1, "result": [{"name": "acme", "value": "Acme"}]},
])
def test_assignment_needs_a_confirmed_outcome(context, monkeypatch, capsys, kind, wrapper, data):
    monkeypatch.setattr(c, "run_sf_subprocess", lambda *a, **kw: response(data))
    args = build_parser().parse_args(["org", "assign", kind, "-o", "acme", "--name", "Acme"])
    assert wrapper.run(args) != 0
    saved = manifest(context)
    assert saved["snapshot_status"] != "complete"
    assert saved["phases"]["pre_snapshot"]["status"] != "complete"
    assert "before retrying" in capsys.readouterr().err


def test_apex_submits_the_saved_bytes(context, tmp_path, monkeypatch):
    path = tmp_path / "Café acme.apex"
    original = b"System.debug(1);\r\n"
    path.write_bytes(original)
    submitted = []

    def run(command, **kwargs):
        if "query" in command:
            path.write_text("System.debug(2);", encoding="utf-8")
            return response({"result": {"done": True, "totalSize": 1, "records": [{"expr0": 0, "expr1": None}]}})
        submitted.append(Path(command[command.index("--file") + 1]).read_bytes())
        return response({"result": {"compiled": True, "success": True}})

    monkeypatch.setattr(c, "run_sf_subprocess", run)
    args = build_parser().parse_args(["apex", "run", "-o", "acme", "-f", str(path), "--touches", "Account"])
    assert apex_run.run(args) == 0
    assert submitted == [original]
    assert next(context.rglob("apex_input.apex")).read_bytes() == original


@pytest.mark.parametrize("data,code", [
    ({"status": 0, "result": {"success": False}}, 0),
    ({"status": 1, "result": {"success": True}}, 0),
    ({"result": {"success": True, "compiled": False}}, 0),
    ({"result": {"success": "false"}}, 0),
    (["acme"], 0), ({}, 0), ({}, -1),
])
def test_apex_needs_success_evidence(context, tmp_path, monkeypatch, data, code):
    path = tmp_path / "acme.apex"
    path.write_text("System.debug(1);", encoding="utf-8")
    monkeypatch.setattr(c, "run_sf_subprocess", lambda *a, **kw: response(data, code))
    args = build_parser().parse_args(["apex", "run", "-o", "acme", "-f", str(path)])
    assert apex_run.run(args) != 0
    saved = manifest(context)
    assert saved["snapshot_status"] != "complete"
    if code == -1:
        assert saved["snapshot_status"] == "partial"


@pytest.mark.parametrize("row", [{}, {"expr0": False}, {"expr0": -1}, {"expr0": 1.5}, None])
def test_unknown_apex_counts_are_not_complete(context, tmp_path, monkeypatch, row):
    path = tmp_path / "acme.apex"
    path.write_text("System.debug(1);", encoding="utf-8")

    def run(command, **kw):
        if "query" in command:
            return response({"result": {"done": True, "totalSize": 1, "records": [row]}})
        return response({"result": {"success": True}})

    monkeypatch.setattr(c, "run_sf_subprocess", run)
    args = build_parser().parse_args(["apex", "run", "-o", "acme", "-f", str(path), "--touches", "Account"])
    assert apex_run.run(args) == c.EXIT_POST_FINALIZE_FAILED
    saved = manifest(context)
    assert saved["mutation_succeeded"] is True
    assert saved["snapshot_status"] == "partial"
    assert saved["phases"]["pre_snapshot"]["status"] == "partial"
    assert saved["payload"]["before_state_per_object"]["Account"]["row_count"] == -1


@pytest.mark.parametrize("directory", [True, False])
def test_apex_file_must_be_readable(tmp_path, monkeypatch, directory):
    path = tmp_path / "acme.apex"
    path.write_bytes(b"\xff")
    monkeypatch.setattr(org_detect, "resolve_org", lambda *a: pytest.fail("unreadable input"))
    args = build_parser().parse_args(["apex", "run", "-o", "acme", "-f", str(tmp_path if directory else path)])
    assert apex_run.run(args) == c.EXIT_PRESNAP_FAILED_PROD


@pytest.mark.parametrize("action", ["resume", "abort"])
@pytest.mark.parametrize("report", [{"result": None}, {"result": {"id": "0Af000000000002AAA", "status": "Succeeded"}}])
def test_deploy_followup_cannot_borrow_another_job(context, monkeypatch, action, report):
    other = {"result": {**SUCCESS["result"], "id": "0Af000000000002AAA"}}

    def run(cmd, **kw):
        return response(report if "report" in cmd else other)

    monkeypatch.setattr(c, "run_sf_subprocess", run)
    args = build_parser().parse_args([f"deploy-{action}", "-o", "acme", "--job-id", JOB])
    assert args.func(args) == c.EXIT_POST_FINALIZE_FAILED
    saved = manifest(context)
    assert saved["payload"]["before_status"] == "unknown"
    assert saved["phases"]["pre_snapshot"]["status"] != "complete"
    assert saved["snapshot_status"] == "partial"


@pytest.mark.parametrize("canceled", [True, False])
def test_cancel_reports_whether_the_job_was_canceled(context, monkeypatch, canceled, capsys):
    result = {**SUCCESS["result"], "status": "Canceled" if canceled else "Succeeded", "success": not canceled}
    cancel = response({"result": result})
    monkeypatch.setattr(c, "run_sf_subprocess", lambda cmd, **kw: response(IN_PROGRESS) if "report" in cmd else cancel)
    args = build_parser().parse_args(["deploy-abort", "-o", "acme", "--job-id", JOB])
    assert args.func(args) == (0 if canceled else c.EXIT_UNDERLYING_FAILED)
    saved = manifest(context)
    assert saved["snapshot_status"] == ("complete" if canceled else "failed")
    assert saved_reply(saved) == cancel[1]
    if not canceled:
        assert "not canceled" in capsys.readouterr().err


@pytest.mark.parametrize("report", [None, {}, {"details": None},
                                     {**SUCCESS["result"], "details": {"componentSuccesses": [{"componentType": "Flow"}]}},
                                     {"id": "0Af000000000002AAA", "details": {"componentSuccesses": []}}])
def test_quick_missing_components_are_unknown(context, monkeypatch, report):
    monkeypatch.setattr(c, "run_sf_subprocess",
                        lambda cmd, **kw: response({"result": report} if "report" in cmd else SUCCESS))
    args = build_parser().parse_args(["deploy-quick", "-o", "acme", "--job-id", JOB])
    assert args.func(args) == 0
    saved = manifest(context)
    assert saved_reply(saved) == json.dumps(SUCCESS)
    assert saved["payload"]["expected_component_count"] is None
    assert saved["phases"]["pre_snapshot"]["status"] == "partial"


def test_quick_saves_promoted_id_before_queueing(context, monkeypatch):
    promoted = "0Af000000000002AAA"
    monkeypatch.setattr(c, "run_sf_subprocess", lambda *a, **kw: response(
        {"result": {**QUEUED["result"], "id": promoted}}))

    def stop(*args):
        raise KeyboardInterrupt

    monkeypatch.setattr(c, "auto_enqueue_if_pending", stop)
    args = build_parser().parse_args(["deploy-quick", "-o", "acme", "--job-id", JOB])
    with pytest.raises(KeyboardInterrupt):
        args.func(args)
    saved = manifest(context)
    assert saved["payload"]["deploy_id"] == promoted
    assert saved["snapshot_status"] == "pending_finalize_required"
