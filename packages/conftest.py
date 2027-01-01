"""Shared offline fixtures for the package tests."""
import os
import shutil
import stat
from pathlib import Path

import pytest


@pytest.fixture(params=["native", "no-link-privilege"])
def make_link(monkeypatch, request):
    """Exercise the same assertions even on Windows without SeCreateSymbolicLinkPrivilege."""
    if request.param == "no-link-privilege":
        def denied(*args, **kwargs):
            error = OSError("A required privilege is not held by the client")
            error.winerror = 1314
            raise error

        monkeypatch.setattr(Path, "symlink_to", denied)

    def link(path, target):
        try:
            path.symlink_to(target, target_is_directory=target.is_dir())
            return
        except OSError as exc:
            if getattr(exc, "winerror", None) != 1314:
                raise

        # Keep real contents for reads. Stand in only for the two ways the
        # packages ask about the link itself, including on Python 3.14.
        if target.is_dir():
            shutil.copytree(target, path)
        else:
            path.hardlink_to(target)
        original, is_link = Path.lstat, Path.is_symlink

        def lstat(entry):
            info = original(entry)
            return os.stat_result((stat.S_IFLNK | 0o777, *info[1:])) if entry == path else info

        monkeypatch.setattr(Path, "lstat", lstat)
        monkeypatch.setattr(Path, "is_symlink", lambda entry: entry == path or is_link(entry))

    return link


@pytest.fixture
def windows_sf_cmd(tmp_path, monkeypatch):
    """Use the batch launcher even on POSIX. No installed sf or cmd can run."""
    from jsc_common import tools

    (tmp_path / "sf.cmd").touch()
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setattr(tools, "_cmd_exe", lambda: str(tmp_path / "cmd.exe"))
    command = tools.command
    monkeypatch.setattr(tools, "command", lambda argv, env: command(argv, env, windows=True))
