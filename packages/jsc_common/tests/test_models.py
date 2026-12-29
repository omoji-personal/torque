"""The Gemini model list: one default, overridden by TORQUE_GEMINI_MODELS; no model is called."""
import pytest

from jsc_common import models


def test_the_default_applies_without_the_variable():
    assert models.gemini_models({}) == models.DEFAULT_GEMINI_MODELS
    assert models.DEFAULT_GEMINI_MODELS == ("gemini-4-hydrogen", "gemini-4-neon")


def test_the_variable_replaces_the_default_in_its_order():
    env = {models.GEMINI_MODELS_ENV: " gemini-x-pro , gemini-y-flash,,"}
    assert models.gemini_models(env) == ("gemini-x-pro", "gemini-y-flash")
    assert models.gemini_models({models.GEMINI_MODELS_ENV: "bad name,acme"}) == ("acme",)


@pytest.mark.parametrize("value", ["", " , ", "-p", "--yolo,", "a b", "x;rm"])
def test_names_that_are_not_model_ids_are_left_out(value):
    assert models.gemini_models({models.GEMINI_MODELS_ENV: value}) == models.DEFAULT_GEMINI_MODELS


def test_both_tools_take_the_list_from_here(monkeypatch, tmp_path):
    from jsc_ai_prompt_regression import harness
    from jsc_browser_tests import vision
    assert harness.DEFAULT_MODEL_CHAIN == vision.DEFAULT_MODEL_CHAIN == models.DEFAULT_GEMINI_MODELS
    # Both ask the models of the variable, in its order, when the caller names none.
    monkeypatch.setenv(models.GEMINI_MODELS_ENV, "gemini-x-pro,gemini-y-flash")
    asked = []
    def no_answer(prompt, *, model, timeout_s):
        asked.append(model)
        return 1, "", "", "CAPACITY"
    for module in (vision, harness):
        monkeypatch.setattr(module, "_invoke_gemini", no_answer)
        monkeypatch.setattr(module, "external_ai_disabled", lambda: False)
        monkeypatch.setattr(module, "gemini_available", lambda: True)
    monkeypatch.setattr(vision, "workspace_root", lambda: tmp_path)
    shot = tmp_path / "shot.png"
    shot.write_bytes(vision.PNG_MAGIC + b"made up")
    monkeypatch.setattr(vision, "_stage_screenshot", lambda *a, **k: shot)
    monkeypatch.setattr(vision, "_build_prompt", lambda **_: "prompt")
    assert vision.analyze_screenshot(shot).status == "MODELS_EXHAUSTED"
    assert asked == ["gemini-x-pro", "gemini-y-flash"]
    asked.clear()
    fixture = harness.Fixture(name="x", fixture_dir=tmp_path, specs=[], prompt_template="p {{INPUT}}", input_text="i")
    assert harness.replay_fixture(fixture).status == "MODELS_EXHAUSTED"
    assert asked == ["gemini-x-pro", "gemini-y-flash"]


def test_a_result_from_a_later_model_says_which_ones_gave_no_answer(monkeypatch, tmp_path):
    # A retired first model went unnoticed: the next one answered and nothing said so.
    from jsc_ai_prompt_regression import harness
    from jsc_browser_tests import vision
    assert models.after_others(1, ("m1", "m2", "m3")) == "Answered by m2; no answer from m1."
    assert models.after_others(0, ("m1", "m2")) == ""
    replies = {"m1": (1, "", "", "CAPACITY"), "m2": (0, '{"findings": []}', "", "")}
    for module in (vision, harness):
        monkeypatch.setattr(module, "_invoke_gemini", lambda prompt, *, model, timeout_s: replies[model])
    monkeypatch.setattr(vision, "_build_prompt", lambda **_: "prompt")
    monkeypatch.setattr(vision, "workspace_root", lambda: tmp_path)
    for names, note in ((("m1", "m2"), "no answer from m1"), (("m2",), "")):
        result = vision._analyze_staged(tmp_path / "a.png", tmp_path / "a.png", "flow", "admin", "step", names, 5, 0.0)
        assert result.model == "m2" and ("no answer from" in result.detail) is bool(note) and note in result.detail
    monkeypatch.setattr(harness, "external_ai_disabled", lambda: False)
    monkeypatch.setattr(harness, "gemini_available", lambda: True)
    fixture = harness.Fixture(name="x", fixture_dir=tmp_path, specs=[], prompt_template="p {{INPUT}}", input_text="i")
    result = harness.replay_fixture(fixture, models=("m1", "m2"))
    assert result.model == "m2" and "no answer from m1" in result.detail, result


@pytest.mark.parametrize("tool", ["vision", "replay"])
@pytest.mark.parametrize("reply", ['{"findings": []}', "invalid JSON"])
def test_repeated_model_reports_every_earlier_attempt(monkeypatch, tmp_path, tool, reply):
    from jsc_ai_prompt_regression import harness
    from jsc_browser_tests import vision

    names = ("acme", "beta", "acme")
    asked = []

    def invoke(prompt, *, model, timeout_s):
        asked.append(model)
        if len(asked) < len(names):
            return 1, "", "", "CAPACITY"
        return 0, reply, "", ""

    if tool == "vision":
        monkeypatch.setattr(vision, "_invoke_gemini", invoke)
        monkeypatch.setattr(vision, "workspace_root", lambda: tmp_path)
        shot = tmp_path / "acme.png"
        result = vision._analyze_staged(shot, shot, "flow", "admin", "step", names, 5, 0.0)
    else:
        monkeypatch.setattr(harness, "_invoke_gemini", invoke)
        monkeypatch.setattr(harness, "external_ai_disabled", lambda: False)
        monkeypatch.setattr(harness, "gemini_available", lambda: True)
        fixture = harness.Fixture("acme", tmp_path, [], "p {{INPUT}}", "input")
        result = harness.replay_fixture(fixture, models=names)
    assert tuple(asked) == names
    assert result.model == "acme"
    assert "Answered by acme; no answer from acme, beta" in result.detail
