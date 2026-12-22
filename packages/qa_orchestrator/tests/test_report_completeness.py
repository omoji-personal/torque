import pytest
from jsc_qa.dispatcher import DispatchResult
from jsc_qa.report import format_report, result_exit_code

@pytest.mark.parametrize('statuses,expected', [([],3),(['DEFERRED'],3),(['PASS','DEFERRED'],3),(['MANUAL_REQUIRED'],3),(['SKIP_VIA_TOKEN'],3),(['UNKNOWN'],3),(['PASS'],0),(['PASS','PASS'],0),(['FAIL'],1),(['PASS','ERROR'],2)])
def test_only_actual_full_coverage_reports_pass(statuses, expected):
    results = [DispatchResult('Example', status, 'Synthetic fixture') for status in statuses]
    assert result_exit_code(results) == expected
    text = format_report([], 'synthetic-dev', False, results)
    assert ('VERDICT: All requested verification surfaces PASSED.' in text) is (expected == 0)
    assert ('VERDICT: INCOMPLETE.' in text) is (expected in (2, 3))

def test_explicit_skips_do_not_disappear_from_aggregate():
    results = [DispatchResult('Example', 'PASS', 'Synthetic fixture')]
    assert result_exit_code(results, skipped=True) == 3
    assert 'INCOMPLETE' in format_report([], 'synthetic-dev', False, results, [('Other', 'explicit skip')])

def test_a_pass_names_the_checks_it_did_not_run():
    results = [DispatchResult('Example', 'PASS', 'Synthetic fixture')]
    text = format_report([], 'synthetic-dev', False, results, left_out={'optional': ['Vision', 'TAA'], 'deferred': ['Load']})
    assert 'VERDICT: All requested verification surfaces PASSED.' in text
    assert ('Coverage: 4 checks for this change, 1 ran. Not run: TAA, Vision (optional for this change); Load (not '
            'available yet).') in text
    assert 'Coverage: 1 check for this change, ran.' in format_report([], 'synthetic-dev', False, results)

def test_the_closing_line_names_every_check_without_a_result():
    results = [DispatchResult('Apex', 'FAIL', 'x'), DispatchResult('Browser', 'MANUAL_REQUIRED', 'x'),
               DispatchResult('Logs', 'ERROR', 'x'), DispatchResult('Load', 'DEFERRED', 'x')]
    lines = format_report([], 'synthetic-dev', False, results, [('Vision', 'explicit skip')]).splitlines()
    assert lines[-3] == ('Coverage: 5 checks for this change, 1 ran. Not run: Browser (needs a person); Logs (could not '
                         'run); Load (not available yet); Vision (skipped on request).')

def test_a_run_reports_its_skipped_optional_checks(capsys, monkeypatch):
    from jsc_qa import cli, router
    monkeypatch.setattr(cli, '_is_production_alias', lambda alias: False)
    monkeypatch.setattr(cli.dispatcher, 'dispatch_surface',
                        lambda name, *a, **k: DispatchResult(name, 'PASS', 'Synthetic fixture'))
    rt = router.load_router()
    ct = next(c for c in rt['change_types'] if router.required_surfaces(c, False, rt)['optional']
              and router.required_surfaces(c, False, rt)['required_automated'])
    cli.main(['run', '--org', 'synthetic-dev', '--change-type', ct['id'], ct['name']])
    out = capsys.readouterr().out
    line = next(row for row in out.splitlines() if row.startswith('Coverage: '))
    ran = {row.split()[2] for row in out.splitlines() if row.startswith('✓')}
    for surface in router.required_surfaces(ct, False, rt)['optional']:
        assert (surface in line) is (surface not in ran)


def test_a_check_is_counted_once_when_two_change_types_leave_it_out_for_different_reasons():
    results = [DispatchResult('Example', 'PASS', 'Synthetic fixture')]
    text = format_report([], 'synthetic-dev', False, results, left_out={'optional': ['Vision'], 'deferred': ['Load', 'Vision']})
    assert ('Coverage: 3 checks for this change, 1 ran. Not run: Vision (optional for this change); Load (not '
            'available yet).') in text
