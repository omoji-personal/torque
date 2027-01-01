"""Offline and installed-wheel checks with simulated Windows paths and redirected streams."""
from contextlib import redirect_stdout
import io
import os
from pathlib import Path, PureWindowsPath
import subprocess
import sys
from types import SimpleNamespace

import pytest

from test_offline_harness import _fake_repository, _module, harness


@pytest.mark.parametrize("bom", [False, True])
def test_executable_summary_uses_the_child_encoding(harness, tmp_path, monkeypatch, capsys, bom):
    _fake_repository(harness, monkeypatch, tmp_path, ["test_measured.py"])
    if bom:
        suite = tmp_path / "source/packages/example/tests/test_measured.py"
        suite.write_bytes(b"\xef\xbb\xbf" + suite.read_bytes())
    summary = "Acmé “Beta” self-test PASSED (2 fixtures)"

    def child(command, **options):
        if not options.get("capture_output"):
            return subprocess.CompletedProcess(command, 0)
        data = summary.encode(options["env"]["PYTHONIOENCODING"])
        return subprocess.CompletedProcess(command, 0, data.decode(options.get("encoding", "cp1252")), "")

    monkeypatch.setattr(subprocess, "run", child)
    assert harness.main() == 0
    assert summary in capsys.readouterr().out


def test_redirected_runner_can_print_a_unicode_summary(harness, tmp_path, monkeypatch):
    _fake_repository(harness, monkeypatch, tmp_path, ["test_measured.py"])
    monkeypatch.delenv("PYTHONIOENCODING", raising=False)
    summary = "Acme 📁 self-test PASSED (2 fixtures)"
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, summary, ""))
    data = io.BytesIO()
    with io.TextIOWrapper(data, encoding="cp1252", write_through=True) as stream, redirect_stdout(stream):
        assert harness.main() == 0
        assert summary in data.getvalue().decode("utf-8")


def test_offline_path_advice_counts_utf16_units(harness):
    path = PureWindowsPath("C:/") / ("a" * 46 + "📁")
    assert len(str(path)) == 50
    assert "51" in harness.path_limit_note(path, True)
    assert not harness.path_limit_note(path, False)


def test_cmd_shim_does_not_embed_the_temp_path_or_expand_literal_percents(harness, tmp_path, monkeypatch):
    _fake_repository(harness, monkeypatch, tmp_path, [])
    scratch = tmp_path / "Acmé 📁 %TEMP%"
    scratch.mkdir()
    windows = SimpleNamespace(name="nt", path=os.path, pathsep=os.pathsep, environ=os.environ, devnull=os.devnull)
    monkeypatch.setattr(harness, "os", windows)
    interpreter = r"C:\Tools %TEMP%\python.exe"
    monkeypatch.setattr(harness, "sys", SimpleNamespace(executable=interpreter, modules=sys.modules))
    harness.offline_environment(tmp_path / "source", scratch)
    command = (scratch / "tools/bin/python.cmd").read_bytes().decode("ascii")
    assert command == r'@"C:\Tools %%TEMP%%\python.exe" "%~dp0..\bootstrap\offline_support.py" python %*' + "\r\n"


def test_wheel_probe_can_print_a_non_ansi_install_folder(monkeypatch):
    scripts = Path(__file__).resolve().parents[1] / "scripts"
    monkeypatch.syspath_prepend(str(scripts))
    smoke = _module(scripts / "smoke-installed.py", "smoke_under_test")
    monkeypatch.setattr(sys, "argv", ["smoke-installed.py", "--require-wheel"])
    monkeypatch.setenv("PYTHONIOENCODING", "cp1252")

    class ProbeDone(Exception):
        pass

    def child(command, **options):
        location = "Acmé 📁/site-packages/torque/__init__.py"
        # Plain Python uses the ANSI default. Torque sets redirected output to UTF-8 itself.
        default = "cp1252" if command[1] == "-c" else "utf-8"
        data = location.encode(options["env"].get("PYTHONIOENCODING", default))
        decoded = data.decode(options.get("encoding", "cp1252"))
        assert decoded == location
        if command[1] != "-c":
            raise ProbeDone
        return subprocess.CompletedProcess(command, 0, decoded, "")

    monkeypatch.setattr(subprocess, "run", child)
    with pytest.raises(ProbeDone):
        smoke.main()
