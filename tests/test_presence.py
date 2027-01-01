import io
import os
import posixpath
from types import SimpleNamespace

import pytest

from torque import presence


class Tty(io.StringIO):
    def __init__(self, text="", tty=True):
        super().__init__(text)
        self._tty = tty

    def isatty(self):
        return self._tty


def check(env=None, stdin=None, stdout=None, ancestors=lambda: [(1, "login")]):
    return presence.operator_present(env={} if env is None else env, stdin=stdin or Tty(), stdout=stdout or Tty(),
                                     ancestors=ancestors)


def test_requires_real_terminal():
    result = check(stdin=Tty(tty=False))
    assert not result.ok and "terminal" in result.reason
    assert not check(stdout=Tty(tty=False)).ok


@pytest.mark.parametrize("name", presence.AGENT_ENV)
def test_refuses_agent_environment(name):
    result = check(env={name: "1"})
    assert not result.ok and "agent" in result.reason


def test_empty_agent_variable_is_still_a_marker():
    assert not check(env={"CLAUDECODE": ""}).ok


@pytest.fixture
def posix_ancestry(monkeypatch):
    # These cases supply the process list and need no real ps.
    if os.name == "nt":
        monkeypatch.setattr(presence, "os", SimpleNamespace(name="posix", path=posixpath))


def test_windows_checks_terminal_and_markers_without_ps(monkeypatch):
    monkeypatch.setattr(presence, "os", SimpleNamespace(name="nt"))
    ancestors = lambda: pytest.fail("Windows must not invoke ps")
    assert check(ancestors=ancestors).ok
    assert not check(ancestors=ancestors, env={"CLAUDECODE": "1"}).ok
    assert not check(ancestors=ancestors, stdout=Tty(tty=False)).ok


def test_refuses_agent_ancestor(posix_ancestry):
    result = check(ancestors=lambda: [(10, "zsh"), (9, "/usr/local/bin/claude")])
    assert not result.ok and "claude" in result.reason


@pytest.mark.parametrize("command,name", [("/usr/local/bin/agy", "agy"), ("agy", "agy"),
                                          ("/opt/Antigravity/antigravity", "antigravity"),
                                          ("/Applications/Antigravity.app/Contents/MacOS/Antigravity", "antigravity")])
def test_refuses_an_antigravity_ancestor(command, name, posix_ancestry):
    result = check(ancestors=lambda: [(10, "zsh"), (9, command)])
    assert not result.ok and result.reason == f"an agent process ({name}) is an ancestor of this command"
    assert presence.agent_reason({}, lambda: [(10, "zsh"), (9, command)]) == result.reason


def test_an_ordinary_ancestry_is_not_an_agent_session(posix_ancestry):
    assert check(ancestors=lambda: [(12, "zsh"), (11, "tmux: server"), (10, "/usr/bin/login"), (9, "sshd")]).ok


def test_markers_come_from_the_host_registry():
    from torque import hosts
    assert presence.AGENT_ENV == hosts.env_markers() == ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT")
    assert presence.AGENT_PROCESS_MARKERS == hosts.process_markers() == ("claude", "agy", "antigravity")


def test_unknown_ancestry_fails_closed(posix_ancestry):
    assert not check(ancestors=lambda: [(-1, "<unknown>")]).ok


def test_unreadable_process_name_reports_unknown_ancestry(monkeypatch):
    def ps(command, **options):
        assert command[0] == "ps" and options["text"]
        return SimpleNamespace(stdout=b"1 Acm\xe9".decode("utf-8"))

    monkeypatch.setattr(presence, "os", SimpleNamespace(name="posix", path=posixpath, getppid=lambda: 42))
    monkeypatch.setattr(presence.subprocess, "run", ps)
    result = check(ancestors=presence._process_ancestors)
    assert not result.ok and "could not read the process ancestry" in result.reason


def test_present_operator():
    assert check().ok


def test_confirm_code_matches_typed_text():
    picks = iter("ABCDEF")
    out = Tty()
    assert presence.confirm_code(stdin=Tty("abcdef\n"), stdout=out, choose=lambda _: next(picks))
    assert "ABCDEF" in out.getvalue()


def test_confirm_code_rejects_other_text():
    picks = iter("ABCDEF")
    assert not presence.confirm_code(stdin=Tty("yes\n"), stdout=Tty(), choose=lambda _: next(picks))


def test_confirm_code_rejects_end_of_input():
    picks = iter("ABCDEF")
    assert not presence.confirm_code(stdin=Tty(""), stdout=Tty(), choose=lambda _: next(picks))


def test_code_is_random_by_default():
    codes = set()
    for _ in range(5):
        out = Tty()
        presence.confirm_code(stdin=Tty("x\n"), stdout=out)
        codes.add(out.getvalue())
    assert len(codes) > 1


@pytest.mark.skipif(os.name == "nt", reason="ps ancestry is macOS and Linux only")
def test_real_ancestry_is_readable():
    chain = presence._process_ancestors()
    assert chain and all(isinstance(pid, int) for pid, _ in chain)
