"""Offline response and fixture handling with a stand-in model."""
import json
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
