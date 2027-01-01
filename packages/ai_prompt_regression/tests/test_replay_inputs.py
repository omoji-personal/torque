"""Offline response and fixture handling with a stand-in model."""
import json
from pathlib import PureWindowsPath
from types import SimpleNamespace

import pytest

from jsc_ai_prompt_regression import contracts, harness


def fixture(path, specs):
    path.mkdir()
    (path / "spec.json").write_text(json.dumps({"specs": specs}), encoding="utf-8")
    (path / "prompt.txt").write_text("Check {{INPUT}}", encoding="utf-8")
    (path / "input.txt").write_text("Acme", encoding="utf-8")
    return path


SPEC = {"target_name": "Example", "mode": "Fields", "field_paths": ["a"]}


def test_replay_order_matches_unix_on_windows(monkeypatch):
    folders = [PureWindowsPath("D:/fixtures", name) for name in ("acme", "Beta")]
    root = SimpleNamespace(exists=lambda: True, iterdir=lambda: iter(folders))
    monkeypatch.setattr(harness, "Path", lambda path: root)
    monkeypatch.setattr(harness, "_linked", lambda path: path in folders)

    def unavailable(path):
        raise ValueError("Fixture is a link")

    monkeypatch.setattr(harness, "load_fixture", unavailable)
    results = harness.replay_directory("D:/fixtures")
    assert [r.fixture_name for r in results] == ["Beta", "acme"]


def test_windows_editor_signature_is_not_part_of_the_prompt(tmp_path):
    path = fixture(tmp_path / "acme", [SPEC])
    (path / "input.txt").write_bytes("Acmé\r\nBeta".encode("utf-8-sig"))
    item = harness.load_fixture(path)
    assert harness._build_prompt(item.prompt_template, item.input_text) == "Check Acmé\nBeta"


@pytest.mark.parametrize("text", ['[{"a":1},{"a":2}]', '~~~json\n[{"a":1}]\n~~~',
                                   '{"a":1,"a":2}', '{"a":NaN}', '{"a":1e999}',
                                   'Response: [[], {"a":2}]', '[ "notes ]", {"a":2}]'])
def test_not_a_single_valid_object(text):
    parsed, err = contracts.safe_parse_json(text.replace("~~~", chr(96) * 3))
    assert err or not contracts.validate_against_spec(parsed, [contracts.parse_target_spec_yaml(SPEC)]).is_ok()


def test_brackets_in_a_banner_are_not_an_array():
    assert contracts.safe_parse_json('[notice] response\n{"a":"ok"}') == ({"a": "ok"}, "")


def test_markdown_in_a_string_stays_in_the_object():
    text = {"a": "Example: " + chr(96) * 3 + "text" + chr(96) * 3}
    assert contracts.safe_parse_json(json.dumps(text)) == (text, "")


def test_strict_keys_apply_inside_objects_and_records():
    specs = [contracts.parse_target_spec_yaml(dict(strict_keys=True, **spec)) for spec in [
        {"target_name": "Contact", "mode": "Fields", "base_path": "contact", "field_paths": ["person.name"]},
        {"target_name": "Items", "mode": "Records", "base_path": "rows", "sobject_type": "Item__c",
         "field_mappings": {"amount": "Amount__c"}}]]
    payload = {"contact": {"person": {"name": "Acme", "extra": 1}}, "rows": [{"amount": 2, "extra": 3}]}
    result = contracts.validate_against_spec(payload, specs)
    assert result.status == "FAIL"
    assert sorted(f.path for f in result.findings if f.severity == "P1") == ["person.extra", "rows[0].extra"]


@pytest.mark.parametrize("specs", [[], [dict(SPEC, active=False)], None, [None]])
def test_bad_fixture_never_runs_or_blocks_the_next(tmp_path, monkeypatch, specs):
    fixture(tmp_path / "a", specs)
    fixture(tmp_path / "b", [SPEC])
    calls = []

    def answer(case, **kwargs):
        calls.append(case.name)
        return SimpleNamespace(status="PASS")

    monkeypatch.setattr(harness, "replay_fixture", answer)
    results = harness.replay_directory(tmp_path)
    assert [r.status for r in results] == ["FIXTURE_INVALID", "PASS"]
    assert calls == ["b"]


def test_the_folder_above_can_be_replayed(tmp_path, monkeypatch):
    (tmp_path / "cases").mkdir()
    fixture(tmp_path / "cases" / "a", [SPEC])
    monkeypatch.chdir(tmp_path / "cases" / "a")
    monkeypatch.setattr(harness, "replay_fixture", lambda case, **kw: SimpleNamespace(status="PASS"))
    assert [r.status for r in harness.replay_directory("..")] == ["PASS"]


def test_missing_executable_stops_after_one_attempt(tmp_path, monkeypatch):
    monkeypatch.setenv("TORQUE_WORKSPACE", str(tmp_path))
    monkeypatch.setattr(harness, "external_ai_disabled", lambda: False)
    monkeypatch.setattr(harness, "gemini_available", lambda: True)
    calls = []

    def missing(*args, **kw):
        calls.append(1)
        raise FileNotFoundError("missing")

    monkeypatch.setattr(harness, "run_tool", missing)
    case = harness.load_fixture(fixture(tmp_path / "one", [SPEC]))
    assert harness.replay_fixture(case, models=("first", "second")).status == "GEMINI_UNAVAILABLE"
    assert calls == [1]



@pytest.mark.parametrize("response", [
    '{"wrapper":{"a":1}', '{"a":1} {"a":2}', '{"a":1}\n{"b":2}', '{"a":1}}',
    '~~~json\n{"a":1}\n~~~\n~~~json\n{"a":2}\n~~~',
])
def test_partial_or_ambiguous_answer_never_passes(response):
    parsed, error = contracts.safe_parse_json(response.replace("~~~", chr(96) * 3))
    assert parsed is None and error


@pytest.mark.parametrize("option", [
    {"allow_null_required": 2}, {"strict_keys": -1}, {"active": 0.5},
    {"active": False, "Active__c": True}, {"field_paths": ["a"], "Field_Paths__c": "b"},
    {"base_path": False}, {"base_path": []}, {"mode": " Fields ", "field_paths": {"a": 1}},
    {"field_paths": ["a\n"]},
])
def test_invalid_or_conflicting_target_options(option):
    with pytest.raises(ValueError):
        contracts.parse_targets([dict(SPEC, **option), dict(SPEC, target_name="Beta")])


@pytest.mark.parametrize("mapping", [
    {"": "Amount__c"}, {"a": None}, {"a": ["Amount__c"]},
    "a=>Amount__c\na=>Beta__c", "JSON Field: a | Salesforce Field: ",
    "JSON Field: a Salesforce Field: b | invalid",
])
def test_invalid_record_mappings(mapping):
    with pytest.raises(ValueError):
        contracts.parse_targets([{"target_name": "Acme", "mode": "Records", "base_path": "rows",
                                  "sobject_type": "Acme__c", "field_mappings": mapping}])


def make_link(path, target, directory=False):
    try:
        path.symlink_to(target, target_is_directory=directory)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable")


@pytest.mark.parametrize("linked", ["input.txt", "prompt.txt", "spec.json", "folder", "broken"])
def test_discovery_reports_and_skips_linked_fixtures(tmp_path, monkeypatch, linked):
    beta = fixture(tmp_path / "beta", [SPEC])
    acme = tmp_path / "acme"
    acme.mkdir()
    fixture(acme / "good", [SPEC])
    if linked in ("folder", "broken"):
        make_link(acme / "bad", beta if linked == "folder" else tmp_path / "missing", True)
    else:
        case = fixture(acme / "bad", [SPEC])
        (case / linked).rename(case / "original")
        make_link(case / linked, beta / linked)
    called = []

    def answer(case, **kw):
        called.append(case.name)
        return SimpleNamespace(status="PASS")

    monkeypatch.setattr(harness, "replay_fixture", answer)
    results = harness.replay_directory(acme)
    assert called == ["good"]
    assert [r.status for r in results] == ["FIXTURE_INVALID", "PASS"]


@pytest.mark.parametrize("name,content", [
    ("prompt.txt", "  \n"), ("prompt.txt", "Hello\x00"), ("input.txt", "Acme\x00"),
])
def test_broken_fixture_text_stops_before_replay(tmp_path, name, content):
    case = fixture(tmp_path / "a", [SPEC])
    (case / name).write_text(content, encoding="utf-8")
    with pytest.raises(ValueError):
        harness.load_fixture(case)


def test_private_spec_text_stays_out_of_fixture_errors(tmp_path, monkeypatch, capsys):
    from jsc_ai_prompt_regression import cli

    monkeypatch.setenv("TORQUE_EXTERNAL_AI", "on")
    case = fixture(tmp_path / "a", [dict(SPEC, mode="private Acme note")])
    for command, path in [("replay", case), ("replay-all", tmp_path)]:
        assert cli.main([command, str(path)]) != 0
        shown = capsys.readouterr()
        assert "private Acme note" not in shown.out + shown.err


def test_replay_report_does_not_repeat_provider_keys(tmp_path, monkeypatch):
    case = harness.load_fixture(fixture(tmp_path / "a", [dict(SPEC, strict_keys=True)]))
    monkeypatch.setattr(harness, "external_ai_disabled", lambda: False)
    monkeypatch.setattr(harness, "gemini_available", lambda: True)
    monkeypatch.setattr(harness, "_invoke_gemini", lambda *a, **kw: (0, '{"a":1,"private Acme note":2}', "", ""))
    result = harness.replay_fixture(case)
    assert result.status == "FAIL" and result.validation.findings
    assert "private Acme note" not in json.dumps(result.to_dict())


@pytest.mark.parametrize("problem", ["disk", "workspace", "bytes"])
def test_local_replay_errors_do_not_abort_the_batch(tmp_path, monkeypatch, problem):
    cases = tmp_path / "cases"
    cases.mkdir()
    fixture(cases / "a", [SPEC])
    fixture(cases / "b", [SPEC])
    monkeypatch.setenv("TORQUE_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("JSC_AI_PROMPT_ARGV_THRESHOLD_CHARS", "1")
    monkeypatch.setattr(harness, "external_ai_disabled", lambda: False)
    monkeypatch.setattr(harness, "gemini_available", lambda: True)

    def fail(*args, **kwargs):
        if problem == "bytes":
            raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid")
        if problem == "workspace":
            raise RuntimeError("workspace unavailable")
        raise OSError("private Acme note")

    monkeypatch.setattr(harness, "run_tool", fail)
    if problem == "disk":
        monkeypatch.setattr(harness, "_stage_prompt_to_workspace", fail)
    if problem == "workspace":
        monkeypatch.setattr(harness, "workspace_root", fail)
    results = harness.replay_directory(cases, models=("acme",))
    assert len(results) == 2
    assert all(r.status not in ("PASS", "MODELS_EXHAUSTED") for r in results)
    assert all("private Acme note" not in r.detail for r in results)
    assert not list(tmp_path.rglob("prompt-*.txt"))


def test_unreadable_fixtures_are_reported(tmp_path, monkeypatch):
    from pathlib import Path

    def deny(path):
        raise PermissionError("cannot list fixtures")

    monkeypatch.setattr(Path, "iterdir", deny)
    results = harness.replay_directory(tmp_path)
    assert results and results[0].status == "FIXTURE_INVALID"



@pytest.mark.parametrize("model_names,timeout,expected", [
    ("acme, beta", "10", ("acme", "beta")), ("acme, ,beta", "10", ("acme", "beta")),
    (",", "10", None), ("bad name", "10", None), ("acme", "0", None),
])
def test_explicit_replay_options(tmp_path, monkeypatch, model_names, timeout, expected):
    from jsc_ai_prompt_regression import cli

    monkeypatch.setenv("TORQUE_EXTERNAL_AI", "on")
    case = fixture(tmp_path / "a", [SPEC])
    called = []

    def answer(case, **kwargs):
        called.append(kwargs["models"])
        return harness.ReplayResult(case.name, "PASS")

    monkeypatch.setattr(cli, "replay_fixture", answer)
    status = cli.main(["replay", str(case), "--models", model_names, "--timeout", timeout])
    assert called == ([expected] if expected else [])
    assert status == (0 if expected else 2)


def test_large_utf8_prompt_uses_the_existing_file_transport(tmp_path, monkeypatch):
    from pathlib import Path

    monkeypatch.setenv("TORQUE_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("TORQUE_EXTERNAL_AI", "on")
    monkeypatch.delenv("JSC_AI_PROMPT_ARGV_THRESHOLD_CHARS", raising=False)
    prompt = "例" * 60000

    def answer(command, **options):
        arg = command[-1]
        assert arg.startswith("@") and len(arg) < 100
        assert (Path(options["cwd"]) / arg[1:]).read_text(encoding="utf-8") == prompt
        return SimpleNamespace(stdout="{}", stderr="", returncode=0)

    monkeypatch.setattr(harness, "run_tool", answer)
    assert harness._invoke_gemini(prompt, model="acme", timeout_s=5)[0] == 0
    assert not list(tmp_path.rglob("prompt-*.txt"))
