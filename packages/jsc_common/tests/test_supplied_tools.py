"""Windows launcher choices without executing any tool."""
import os
from types import SimpleNamespace

import pytest

from jsc_common import tools


def windows(monkeypatch):
    command = tools.command
    monkeypatch.setattr(tools, "command", lambda argv, env: command(argv, env, windows=True))
    monkeypatch.setattr(tools, "os", SimpleNamespace(name="nt", path=os.path, pathsep=os.pathsep,
                                                      fspath=os.fspath, environ={"PATH": ""}))
    monkeypatch.setattr(tools.subprocess, "run", lambda argv, **kwargs: (argv, kwargs))


@pytest.mark.parametrize("extension", [".exe", ".com"])
def test_resolved_program_reaches_windows(tmp_path, monkeypatch, extension):
    program = tmp_path / ("example" + extension)
    program.touch()
    if extension == ".com":
        (tmp_path / "example.cmd").touch()
    windows(monkeypatch)
    line, extra = tools.run(["example", "one"], env={"PATH": str(tmp_path)})
    assert extra.get("executable", line[0]) == str(program)


def test_mixed_case_path(tmp_path):
    batch = tmp_path / "example.cmd"
    batch.touch()
    line, extra = tools.command(["example"], {"Path": str(tmp_path)}, windows=True)
    assert str(batch) in line and extra["executable"].lower().endswith("cmd.exe")


@pytest.mark.parametrize("options", [{"text": True, "encoding": None}, {"errors": "replace"}])
def test_windows_implicit_text_mode_uses_utf8(monkeypatch, options):
    windows(monkeypatch)
    _, extra = tools.run(["example"], capture_output=True, **options)
    assert extra.get("encoding") == "utf-8"
