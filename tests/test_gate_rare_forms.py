"""Rare ways to start a program: zsh's `=name`, the first line of a script, and curlie.
None of these examples go to a shell, a network or an org."""
import pytest

from torque import gate
from test_gate_command_reader import judge, w  # noqa: F401 - the build-only workspace
from test_gate_connected import run, w as connected  # noqa: F401 - the connected one

WEB = "https:" + "//"  # split, so that the public-content scan does not take a variable for a real host


@pytest.mark.parametrize("command", [
    "=sf org list", "zsh -c '=sf org list'", "env =sf org list", "command =sf org list", "=npx @salesforce/cli org list",
    "=sf data delete record -s Account -i 001000000000001", '=curl -X POST "$U" -d a=b', "echo 'sf org list' | =sh",
    "=cat ../clients/acme/notes.md", "=torque context --client acme", "=cci org list",
])
def test_zsh_names_a_program_with_an_equals_sign(w, command):  # noqa: F811
    assert not judge(w, command, "project")[0]


@pytest.mark.parametrize("command", [
    "=git status", "=ls src", "make A=sf", "test a = sf", '[ "$a" = sf ]', "echo =sf org list", "git log --format=sf",
    "=python3 -m pytest", "grep '=sf org list' src/a.py", "awk '$1==\"sf\"' notes.txt",
])
def test_an_equals_sign_elsewhere_is_only_text(w, command):  # noqa: F811
    assert judge(w, command, "project") == (True, "")


FIRST = ["/usr/bin/env -S sf org list", " /usr/bin/env -S sf org list", "/opt/homebrew/bin/sf org list",
         "/usr/bin/env -S cat ../clients/acme/notes.md", "/usr/bin/env -S npx @salesforce/cli org list"]


@pytest.mark.parametrize("first", FIRST)
@pytest.mark.parametrize("line", [
    "printf '#!{0}\\n' > x && chmod +x x && ./x", "echo '#!{0}' > x; chmod +x x; ./x",
    "cat > x <<'E'\n#!{0}\nE\nchmod +x x\n./x", "cat > x <<'E'\n#!{0}\necho hi\nE\nchmod +x x && env ./x",
    "echo '#!{0}' | tee x; chmod 755 x; $PWD/x",
])
def test_the_first_line_of_a_script_that_is_started_is_a_command(w, first, line):  # noqa: F811
    assert not judge(w, line.format(first), "project")[0]


@pytest.mark.parametrize("first, body", [
    ("/usr/bin/env python3", "print('hi')"), ("/bin/bash", "echo hi"), ("/bin/sh -e", "ls"),
    ("/usr/bin/env -S python3 -u", "print(1)"), ("/usr/bin/env node", "console.log(1)"), ("/usr/bin/env bash", "git status"),
])
def test_a_harmless_first_line_passes(w, first, body):  # noqa: F811
    assert judge(w, f"cat > x <<'E'\n#!{first}\n{body}\nE\nchmod +x x && ./x", "project") == (True, "")


def test_a_first_line_nobody_runs_is_a_comment(w):  # noqa: F811
    for line in ("printf '#!/usr/bin/env -S sf org list\\n' > x && wc -l x",
                 "printf '#!/usr/bin/env -S sf org list\\necho hi\\n' > x && bash x"):
        assert judge(w, line, "project") == (True, ""), line


@pytest.mark.parametrize("args, hidden", [
    (["post", "$U", "a=b"], True), (["$U", "a=b"], True), (["-X", "DELETE", "$U/x"], True), (["delete", "$U"], True),
    (["-d", "a=b", "$U"], True), (["$U"], True), (["$M", "$U"], True), (["-X", "GET", "$U"], False), (["get", "$U"], False),
    ([WEB + "example.org"], False), (["get", WEB + "example.org/a"], False), (["--help"], False),
    (["post", WEB + "api.example.com/items", "a=b"], False), (["-sS", "-H", "$AUTH", WEB + "example.org", "a==b"], False),
    ([WEB + "api.example.com/items", "a=b", "-d", "c=d"], False), (["get", "$BASE/services/data/v65.0/query"], True),
])
def test_curlie_takes_the_words_of_httpie_and_the_options_of_curl(args, hidden):
    assert bool(gate.web_request_hidden("curlie", args)) is hidden


def test_curlie_in_both_modes(w, connected):  # noqa: F811
    for line in ('curlie post "$U" a=b', 'curlie -X DELETE "$U/x"', "curlie " + WEB + "x.my.salesforce.com/services/data"):
        assert not judge(w, line)[0], line
        assert run(connected, "Bash", {"command": line}).action in ("ask", "deny"), line
    for line in ("curlie get " + WEB + "example.org/a", "curlie post " + WEB + "api.example.com/items a=b"):
        assert judge(w, line) == (True, ""), line
        assert run(connected, "Bash", {"command": line}).action == "ask", line  # not a program it knows


def test_connected_mode_reads_these_forms_too(connected):  # noqa: F811
    for line in ("=sf data delete record -s Account -i 001000000000001 -o prod",
                 "printf '#!/usr/bin/env -S sf data delete record -s Account -i 001 -o prod\\n' > x && chmod +x x && ./x"):
        assert run(connected, "Bash", {"command": line}).action != "allow", line


@pytest.mark.parametrize("tool", ["Bash", "PowerShell"])
@pytest.mark.parametrize("command", [
    "=ls", "=hostname", "=git status", "=cat notes.md", "=sf org list", "=curl https://example.org", "env =ls",
    "=rm -rf project/x", "=python3 a.py",
])
def test_connected_mode_still_asks_about_other_names_with_an_equals_sign(connected, tool, command):  # noqa: F811
    assert run(connected, tool, {"command": command}).action in ("ask", "deny")


@pytest.mark.parametrize("command", ["gcat notes.md", "gls", "grm -rf project/x", "gtimeout 5 ls", "nvim notes.md",
                                     "ggrep x notes.md", "fdfind x", "genv ls"])
def test_connected_mode_still_asks_about_another_name_of_a_known_program(connected, command):  # noqa: F811
    """Build-only mode reads gcat as cat. Here only the names Torque knows run without a question."""
    assert run(connected, "Bash", {"command": command}).action in ("ask", "deny")
