"""When Gemini refuses a folder, the QA overview says so in words and never reports a pass."""
from types import SimpleNamespace

import pytest

from jsc_ai_prompt_regression import harness
from jsc_browser_tests import vision
from jsc_common.models import GEMINI_TRUST_MESSAGE
from jsc_qa import dispatcher


@pytest.fixture(autouse=True)
def gemini(monkeypatch, tmp_path):
    monkeypatch.setenv("TORQUE_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("TORQUE_EXTERNAL_AI", "on")
    monkeypatch.setenv("TORQUE_AI_FIXTURES", str(tmp_path))
    monkeypatch.setattr(dispatcher, "_is_production_alias", lambda target: False)
    monkeypatch.setattr(vision, "gemini_available", lambda: True)
    monkeypatch.setattr(harness, "gemini_available", lambda: True)


def test_the_screenshot_overview_says_it_once(monkeypatch, tmp_path):
    shot = {"path": tmp_path / "shot.png", "flow": "demo", "profile": "user", "step_name": "one"}
    monkeypatch.setattr(dispatcher, "_vision_manifest_inventory",
                        lambda target: (tmp_path / "run" / "manifest.json", {}, [shot, shot]))
    monkeypatch.setattr(vision, "analyze_screenshot", lambda path, **context: vision.VisionAnalysisResult(
        screenshot_path=str(path), status="NOT_TRUSTED", detail=GEMINI_TRUST_MESSAGE))
    result = dispatcher.dispatch_vision("demo-org", "change")
    assert result.status == "MANUAL_REQUIRED"
    assert result.detail.count(GEMINI_TRUST_MESSAGE) == 1


def test_the_prompt_overview_says_it_once(monkeypatch):
    refused = SimpleNamespace(fixture_name="one", status="NOT_TRUSTED", model="m", validation=None,
                              detail=GEMINI_TRUST_MESSAGE, to_dict=dict)
    monkeypatch.setattr(harness, "replay_directory", lambda root: [refused, refused])
    result = dispatcher.dispatch_ai_prompt("demo-org", "change")
    assert result.status != "PASS"
    assert result.detail.count(GEMINI_TRUST_MESSAGE) == 1
