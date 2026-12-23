"""Exercise the screenshot check with a simulated Gemini folder refusal."""
import os
import subprocess

import pytest

from jsc_browser_tests import vision


@pytest.mark.parametrize("code, stderr", [
    (55, ""),
    (1, "Auth check: Not running in a trusted directory."),
    (1, "500: not running in a trusted directory"),
    (0, "Not running in a trusted directory"),
])
def test_vision_stops_at_an_untrusted_folder(monkeypatch, tmp_path, code, stderr):
    monkeypatch.setenv("TORQUE_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("TORQUE_EXTERNAL_AI", "on")
    monkeypatch.delenv("GEMINI_CLI_TRUST_WORKSPACE", raising=False)
    monkeypatch.setattr(vision, "gemini_available", lambda: True)
    asked = []

    def refuse(cmd, **kwargs):
        asked.append(cmd[cmd.index("-m") + 1])
        assert "--skip-trust" not in cmd
        assert "GEMINI_CLI_TRUST_WORKSPACE" not in kwargs.get("env", os.environ)
        return subprocess.CompletedProcess(cmd, code, '{"findings": []}', stderr)

    monkeypatch.setattr(vision, "run_tool", refuse)
    shot = tmp_path / "shot.png"
    shot.write_bytes(vision.PNG_MAGIC + b"sample")
    result = vision.analyze_screenshot(shot, models=("first", "second"))

    assert result.status == "NOT_TRUSTED"
    assert asked == [result.model] == ["first"]
    assert result.detail == (
        "The Gemini program does not trust this folder. Open `gemini` there once and trust it, "
        "or set GEMINI_CLI_TRUST_WORKSPACE=true for this run."
    )
