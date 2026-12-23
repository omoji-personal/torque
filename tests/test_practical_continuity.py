"""Practical onboarding/handoff/customization regressions; all data is synthetic."""
from concurrent.futures import ThreadPoolExecutor
import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import threading

import pytest

from torque import changes, cli, template_updates as updates, workspace as ws


def invoke(*args):
    stdout, stderr = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        code = cli.main(list(args))
    return code, stdout.getvalue(), stderr.getvalue()


@pytest.fixture
def firm(tmp_path, monkeypatch):
    monkeypatch.delenv('TORQUE_WORKSPACE', raising=False)
    root = ws.init_workspace(tmp_path / 'firm', 'Synthetic firm')
    alpha = ws.add_client(root, 'Alpha')
    beta = ws.add_client(root, 'Beta')
    return root, alpha, beta


@pytest.mark.parametrize('failure_point', ['config', 'context', 'publication'])
def test_failed_new_client_leaves_no_occupied_slug_and_retry_works(firm, monkeypatch, failure_point):
    root, alpha, beta = firm
    existing = {path: path.read_bytes() for client in (alpha, beta) for path in client.rglob('*') if path.is_file()}
    original_write, original_atomic, original_rename = ws._write_json, ws.atomic_write_new, Path.rename
    def fail_config(path, value, **options):  # options: the writers' private= (owner-only on Windows)
        if path.name == 'client.json': raise OSError('Synthetic configuration write failure')
        return original_write(path, value, **options)
    def fail_context(path, text, **options):
        if path.name == 'context.md': raise OSError('Synthetic context write failure')
        return original_atomic(path, text, **options)
    def fail_publish(path, target):
        if Path(target).name == 'new-client': raise OSError('Synthetic publication failure')
        return original_rename(path, target)
    with monkeypatch.context() as patcher:
        if failure_point == 'config': patcher.setattr(ws, '_write_json', fail_config)
        elif failure_point == 'context': patcher.setattr(ws, 'atomic_write_new', fail_context)
        else: patcher.setattr(Path, 'rename', fail_publish)
        assert invoke('client', 'add', 'New Client', '--workspace', str(root))[0] == 2
    assert not (root / 'clients/new-client').exists()
    assert {c['slug'] for c in ws.list_clients(root)} == {'alpha', 'beta'}
    assert list((root / '.torque/client-staging').iterdir()) == []
    for path, contents in existing.items(): assert path.read_bytes() == contents
    assert invoke('client', 'add', 'New Client', '--workspace', str(root))[0] == 0
    created, _, config = ws.load_client(root, 'New Client')
    assert config['slug'] == 'new-client' and (created / 'context.md').is_file()


_EXIT_DURING_CLIENT_CREATION_SCRIPT = """
import os, sys
sys.path.insert(0, {src!r})
from torque import workspace as ws
original = ws._write_json
def crash(path, data, **options):
    if path.name == 'client.json':
        os._exit(86)
    return original(path, data, **options)
ws._write_json = crash
ws.add_client({root!r}, 'Interrupted')
"""


def test_process_termination_leaves_only_staging_and_releases_creation_lock(firm):
    root, _, _ = firm
    # A real child process, not multiprocessing.Process: 'fork' does not exist
    # on Windows, and 'spawn' there re-imports this test module by pickled
    # reference, which is fragile under pytest's own sys.path/import setup.
    # A plain interpreter subprocess with an inline script sidesteps that
    # entirely and behaves identically on every platform.
    src = str(Path(__file__).resolve().parents[1] / "src")
    script = _EXIT_DURING_CLIENT_CREATION_SCRIPT.format(src=src, root=str(root))
    try:
        result = subprocess.run([sys.executable, "-c", script], timeout=10)
    except subprocess.TimeoutExpired:
        pytest.fail('Synthetic child did not finish')
    assert result.returncode == 86
    assert not (root / 'clients/interrupted').exists()
    abandoned = set((root / '.torque/client-staging').iterdir())
    assert len(abandoned) == 1
    assert ws.add_client(root, 'Interrupted').is_dir()
    assert set((root / '.torque/client-staging').iterdir()) == abandoned


def test_existing_client_content_is_never_replaced(firm):
    root, alpha, _ = firm
    sentinel = alpha / 'artifacts/working.txt'; sentinel.write_text('SYNTHETIC_EXISTING_WORK', encoding="utf-8")
    before = {p: p.read_bytes() for p in alpha.rglob('*') if p.is_file()}
    assert invoke('client', 'add', 'ALPHA', '--workspace', str(root))[0] == 2
    assert all(p.read_bytes() == value for p, value in before.items())


def test_concurrent_same_slug_publishes_exactly_one_complete_client(firm):
    root, _, _ = firm
    ready = threading.Barrier(2)
    def add():
        ready.wait(timeout=5)
        try: return str(ws.add_client(root, 'Concurrent'))
        except ws.WorkspaceError: return 'collision'
    with ThreadPoolExecutor(max_workers=2) as executor: results = list(executor.map(lambda _: add(), range(2)))
    assert results.count('collision') == 1
    client, _, config = ws.load_client(root, 'Concurrent')
    assert config['name'] == 'Concurrent' and (client / 'context.md').is_file()
    assert len(ws.list_clients(root)) == 3
    assert list((root / '.torque/client-staging').iterdir()) == []


def test_client_discovery_never_sees_staging_with_published_config(firm, monkeypatch):
    root, _, _ = firm
    waiting, release = threading.Event(), threading.Event()
    original = ws.atomic_write_new
    def pause(path, text, **options):
        if path.name == 'context.md' and path.parent.name.startswith('discoverable-'):
            waiting.set()
            assert release.wait(timeout=5)
        return original(path, text, **options)
    monkeypatch.setattr(ws, 'atomic_write_new', pause)
    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(ws.add_client, root, 'Discoverable')
        try:
            assert waiting.wait(timeout=5)
            assert {c['slug'] for c in ws.list_clients(root)} == {'alpha', 'beta'}
        finally: release.set()
        future.result(timeout=5)
    assert {c['slug'] for c in ws.list_clients(root)} == {'alpha', 'beta', 'discoverable'}


def test_handoff_includes_same_bounded_notes_as_context_without_sibling_data(firm):
    root, alpha, beta = firm
    (root / 'profile.md').write_text('SYNTHETIC_FIRM_CONVENTION', encoding="utf-8")
    (alpha / 'context.md').write_text('SYNTHETIC_ALPHA_SCOPE', encoding="utf-8")
    (alpha / 'context/decision.md').write_text('SYNTHETIC_ALPHA_DECISION', encoding="utf-8")
    (alpha / 'context/long.md').write_text('A' * 65536 + 'SYNTHETIC_TRUNCATED_TAIL', encoding="utf-8")
    (beta / 'context.md').write_text('SYNTHETIC_BETA_PRIVATE', encoding="utf-8")
    ws.add_session(root, 'Alpha', 'SYNTHETIC_JOURNAL', 'incomplete')
    item = changes.create_change(root, 'Alpha', 'Synthetic change', 'SYNTHETIC_CHANGE_OUTCOME', ['Save'])
    changes.add_check(root, 'Alpha', item['id'], 'AC1', 'fail', 'SYNTHETIC_REPORTED_FAILURE')
    target = alpha / 'artifacts/handoff.md'
    assert invoke('handoff', '--workspace', str(root), '--client', 'Alpha', '--output', str(target))[0] == 0
    body = target.read_text(encoding="utf-8")
    for text in ws.get_context(root, 'Alpha', max_chars=ws.NOTES_BUDGET)['notes'].values(): assert text.rstrip() in body
    assert 'read the rest in clients/alpha/context/long.md]' in body and 'SYNTHETIC_TRUNCATED_TAIL' not in body
    full = ws.render_handoff(root, 'Alpha', everything=True)
    assert '[truncated at 65,536 characters]' in full and 'SYNTHETIC_TRUNCATED_TAIL' not in full
    assert 'SYNTHETIC_BETA_PRIVATE' not in body
    assert all(x in body for x in ('SYNTHETIC_JOURNAL', 'SYNTHETIC_CHANGE_OUTCOME', 'SYNTHETIC_REPORTED_FAILURE', 'user-reported', 'operator-reported'))


def test_multibyte_context_and_handoff_use_character_limit_without_sibling_data(firm):
    root, alpha, beta = firm
    contents = '界' * 65536
    marker = '[truncated at 65,536 characters]'
    (alpha / 'context/multibyte.md').write_text(contents + 'SYNTHETIC_MULTIBYTE_TAIL', encoding="utf-8")
    (beta / 'context.md').write_text('SYNTHETIC_BETA_PRIVATE', encoding="utf-8")
    notes = ws.get_context(root, 'Alpha', max_chars=None)['notes']
    assert notes['Client context: multibyte.md'] == contents + '\n' + marker
    assert len(contents.encode('utf-8')) > 65536
    body = ws.render_handoff(root, 'Alpha', everything=True)
    assert contents + '\n' + marker in body
    assert 'SYNTHETIC_MULTIBYTE_TAIL' not in body and 'SYNTHETIC_BETA_PRIVATE' not in body
    assert '64 KiB' not in body


@pytest.mark.parametrize('content', ['Caf\u00e9 notes'.encode('cp1252'), 'Notes'.encode('utf-16')])
def test_a_note_in_another_encoding_is_named_and_the_rest_is_shown(firm, content):
    """One firm file saved by an older Windows editor stopped every client's context and handoff."""
    root, alpha, _ = firm
    (root / 'profile.md').write_bytes(content)
    (alpha / 'context.md').write_text('SYNTHETIC_ALPHA_SCOPE', encoding="utf-8")
    target = alpha / 'artifacts/handoff.md'
    for command in (('context',), ('handoff', '--output', str(target))):
        code, output, error = invoke(*command, '--workspace', str(root), '--client', 'Alpha')
        assert code == 0, error
        shown = output if command == ('context',) else target.read_text(encoding="utf-8")
        assert 'SYNTHETIC_ALPHA_SCOPE' in shown and 'profile.md' in shown and 'save it as UTF-8' in shown


def test_handoff_rejects_notes_symlink_before_export(firm):
    root, alpha, beta = firm
    (beta / 'context.md').write_text('SYNTHETIC_BETA_SECRET', encoding="utf-8")
    (alpha / 'context.md').unlink()
    (alpha / 'context.md').symlink_to(beta / 'context.md')
    target = alpha / 'artifacts/handoff.md'
    code, output, error = invoke('handoff', '--workspace', str(root), '--client', 'Alpha', '--output', str(target))
    assert code == 2 and 'symlink' in error and not target.exists()
    assert 'SYNTHETIC_BETA_SECRET' not in output + error


def test_handoff_allows_missing_optional_notes(firm):
    root, alpha, _ = firm
    (root / 'profile.md').unlink(); (alpha / 'context.md').unlink(); (alpha / 'context').rmdir()
    body = ws.render_handoff(root, 'Alpha')
    assert 'No session entries' in body and 'Working context' not in body


def test_workflow_show_prefers_preserved_customization_in_selected_workspace(firm):
    root, _, _ = firm
    local = root / '.claude/commands/qa.md'; local.write_text('SYNTHETIC_FIRM_QA_CUSTOMIZATION', encoding="utf-8")
    report = updates.update_templates(root)
    # The packaged recipe has not changed since it was recorded: the edit is kept, not a conflict.
    assert next(a for a in report['actions'] if a['path'] == '.claude/commands/qa.md')['action'] == 'customized'
    code, output, error = invoke('workflows', 'show', 'qa', '--workspace', str(root))
    assert code == 0 and error == '' and output.strip() == local.read_text(encoding="utf-8")
    assert 'torque workflows show NAME --workspace .' in (root / 'AGENTS.md').read_text(encoding="utf-8")


def test_workflow_show_missing_local_recipe_uses_packaged_fallback(firm):
    root, _, _ = firm
    (root / '.claude/commands/qa.md').unlink()
    unselected = invoke('workflows', 'show', 'qa')
    selected = invoke('workflows', 'show', 'qa', '--workspace', str(root))
    assert selected == unselected and selected[0] == 0


def test_unselected_workflow_show_does_not_infer_workspace_from_cwd(firm, monkeypatch):
    root, _, _ = firm
    local = root / '.claude/commands/qa.md'; local.write_text('SYNTHETIC_CUSTOM_LOCAL', encoding="utf-8")
    monkeypatch.chdir(root)
    code, output, _ = invoke('workflows', 'show', 'qa')
    assert code == 0 and 'SYNTHETIC_CUSTOM_LOCAL' not in output


@pytest.mark.parametrize('client_scope', [False, True])
def test_workflow_show_honors_existing_explicit_environment_scope(firm, monkeypatch, client_scope):
    root, alpha, _ = firm
    (root / '.claude/commands/qa.md').write_text('SYNTHETIC_SELECTED_ENV_RECIPE', encoding="utf-8")
    monkeypatch.setenv('TORQUE_WORKSPACE', str(alpha if client_scope else root))
    assert invoke('workflows', 'show', 'qa')[1].strip() == 'SYNTHETIC_SELECTED_ENV_RECIPE'


def test_explicit_workflow_workspace_wins_over_inherited_selection(firm, tmp_path, monkeypatch):
    root, _, _ = firm
    other = ws.init_workspace(tmp_path / 'other', 'Other synthetic firm')
    (other / '.claude/commands/qa.md').write_text('SYNTHETIC_OTHER_FIRM', encoding="utf-8")
    (root / '.claude/commands/qa.md').write_text('SYNTHETIC_SELECTED_FIRM', encoding="utf-8")
    monkeypatch.setenv('TORQUE_WORKSPACE', str(other))
    code, output, _ = invoke('workflows', 'show', 'qa', '--workspace', str(root))
    assert code == 0 and output.strip() == 'SYNTHETIC_SELECTED_FIRM'


def test_workflow_catalogue_json_shape_is_unchanged(firm):
    root, _, _ = firm
    baseline = invoke('workflows', 'show', 'qa', '--json')
    selected = invoke('workflows', 'show', 'qa', '--workspace', str(root), '--json')
    assert baseline == selected and isinstance(json.loads(selected[1]), dict)


def test_invalid_selected_workspace_does_not_silently_use_packaged_recipe(tmp_path):
    code, output, error = invoke('workflows', 'show', 'qa', '--workspace', str(tmp_path / 'absent'))
    assert code == 2 and output == '' and 'configuration' in error


def test_workflow_symlink_does_not_read_other_workspace(firm, tmp_path):
    root, _, _ = firm
    other = tmp_path / 'private.txt'; other.write_text('SYNTHETIC_OTHER_PRIVATE', encoding="utf-8")
    recipe = root / '.claude/commands/qa.md'; recipe.unlink(); recipe.symlink_to(other)
    code, output, error = invoke('workflows', 'show', 'qa', '--workspace', str(root))
    assert code == 2 and 'symlink' in error and 'SYNTHETIC_OTHER_PRIVATE' not in output + error


def test_empty_local_workflow_is_not_replaced_by_packaged_fallback(firm):
    root, _, _ = firm
    (root / '.claude/commands/qa.md').write_text('', encoding="utf-8")
    assert invoke('workflows', 'show', 'qa', '--workspace', str(root)) == (0, '\n', '')


def _legacy_module():
    import importlib.util
    path = Path(__file__).resolve().parents[1] / "scripts" / "legacy_commands.py"
    spec = importlib.util.spec_from_file_location("legacy_commands", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_catalogues_map_exactly_the_42_legacy_commands():
    legacy = _legacy_module()
    root = Path(__file__).resolve().parents[1]
    assert len(legacy.legacy_commands()) == 42
    for path in ("workflows/catalogue.json", "src/torque/data/catalogue.json"):
        rows = json.loads((root / path).read_text(encoding="utf-8"))
        assert legacy.check_source_commands(rows) == legacy.legacy_commands()
        for name in ("triage-alert", "gift-payments", "grants-outbound-funds", "requirements-to-build"):
            assert next(r for r in rows if r["name"] == name)["source_command"] is None, (path, name)


def test_legacy_mapping_check_fails_on_drop_or_invention():
    legacy = _legacy_module()
    rows = json.loads((Path(__file__).resolve().parents[1] / "workflows/catalogue.json").read_text(encoding="utf-8"))
    dropped = [dict(r, source_command=None) if r["name"] == "diagnose" else r for r in rows]
    with pytest.raises(SystemExit):
        legacy.check_source_commands(dropped)
    invented = [dict(r, source_command=r["name"]) if r["name"] == "discovery" else r for r in rows]
    with pytest.raises(SystemExit):
        legacy.check_source_commands(invented)
