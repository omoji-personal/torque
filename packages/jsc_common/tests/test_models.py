"""The Gemini model list: one default, overridden by TORQUE_GEMINI_MODELS; no model is called."""
import pytest

from jsc_common import models


def test_the_default_applies_without_the_variable():
    assert models.gemini_models({}) == models.DEFAULT_GEMINI_MODELS
    assert models.DEFAULT_GEMINI_MODELS and all(name.startswith("gemini-") for name in models.DEFAULT_GEMINI_MODELS)


def test_the_variable_replaces_the_default_in_its_order():
    env = {models.GEMINI_MODELS_ENV: " gemini-x-pro , gemini-y-flash,,"}
    assert models.gemini_models(env) == ("gemini-x-pro", "gemini-y-flash")


@pytest.mark.parametrize("value", ["", " , ", "-p", "--yolo,", "a b", "x;rm"])
def test_names_that_are_not_model_ids_are_left_out(value):
    assert models.gemini_models({models.GEMINI_MODELS_ENV: value}) == models.DEFAULT_GEMINI_MODELS


def test_both_tools_take_the_list_from_here(monkeypatch):
    from jsc_ai_prompt_regression import harness
    from jsc_browser_tests import vision
    assert harness.DEFAULT_MODEL_CHAIN == vision.DEFAULT_MODEL_CHAIN == models.DEFAULT_GEMINI_MODELS
    monkeypatch.setenv(models.GEMINI_MODELS_ENV, "gemini-x-pro")
    assert models.gemini_models() == ("gemini-x-pro",)
