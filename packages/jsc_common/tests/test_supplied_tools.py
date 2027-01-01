"""Windows launcher choices without executing any tool."""
import ntpath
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


def test_quoted_drive_and_unc_entries_only(monkeypatch):
    monkeypatch.setattr(tools, "os", SimpleNamespace(path=ntpath, pathsep=";"))
    folders = tools._folders({"Path": r'"\Acmé";\beta;C:acme;"C:\Acmé Consulting\bin";"\\acme\beta\bin"'})
    assert folders == [r"C:\Acmé Consulting\bin", r"\\acme\beta\bin"]


@pytest.mark.parametrize("native", [True, False])
def test_doctor_and_the_launcher_select_the_same_windows_tool(tmp_path, monkeypatch, native):
    from torque import host_checks

    batch = tmp_path / "sf.cmd"
    batch.touch()
    later = tmp_path / "Beta"
    later.mkdir()
    exe = later / "sf.exe"
    if native:
        exe.touch()
    windows(monkeypatch)
    tools.os.environ["PATH"] = os.pathsep.join([str(tmp_path), str(later)])
    # A generic Windows lookup checks the first folder first, and only
    # includes .cmd when it is present in PATHEXT.
    monkeypatch.setattr(tools.shutil, "which", lambda name, **kw: str(batch) if native else None)
    calls = []

    def answer(argv, **options):
        calls.append(argv)
        return SimpleNamespace(returncode=0, stdout="{}", stderr="")

    found = host_checks._sf(answer)
    expected = str(exe if native else batch)
    assert found["path"] == expected and found["resolves"]
    assert calls == [[expected, "version", "--json"]]
    line, extra = tools.run(["sf", "version", "--json"])
    if native:
        assert extra["executable"] == expected
    else:
        assert extra["executable"].lower().endswith("cmd.exe") and expected in line


@pytest.mark.parametrize("extension", [".cmd", ".bat"])
def test_percent_in_batch_filename_stays_literal(tmp_path, extension):
    folder = tmp_path / "Acmé %OS%"
    folder.mkdir()
    batch = folder / ("sf" + extension)
    batch.touch()
    line, extra = tools.command(["sf", "hello"], {"PATH": str(folder)}, windows=True)
    assert extra["executable"].lower().endswith("cmd.exe")
    assert "Acmé %%cd:~,%OS%%cd:~,%" in line
    assert str(batch) not in line


@pytest.mark.parametrize("options", [{"text": True, "encoding": None}, {"errors": "replace"}])
def test_windows_implicit_text_mode_uses_utf8(monkeypatch, options):
    windows(monkeypatch)
    _, extra = tools.run(["example"], capture_output=True, **options)
    assert extra.get("encoding") == "utf-8"


@pytest.mark.parametrize("encoding", ["ascii", "cp1252"])
def test_utf8_tool_in_a_non_utf8_posix_locale(monkeypatch, encoding):
    import locale

    command = tools.command
    monkeypatch.setattr(tools, "command", lambda argv, env: command(argv, env, windows=False))
    monkeypatch.setattr(tools, "os", SimpleNamespace(name="posix"))
    monkeypatch.setattr(locale, "getpreferredencoding", lambda *_: encoding)
    monkeypatch.setattr(locale, "getencoding", lambda: encoding, raising=False)

    def child(argv, **kwargs):
        return "Acmé".encode("utf-8").decode(kwargs.get("encoding") or encoding)

    monkeypatch.setattr(tools.subprocess, "run", child)
    assert tools.run(["acme"], text=True) == "Acmé"
    assert tools.run(["acme"], text=True, encoding="cp1252") == "Acmé".encode().decode("cp1252")
