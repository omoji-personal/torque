"""Connected mode: a file named like a known program is not that program."""
import os
import sys
from pathlib import Path

import pytest

from torque import connected_routes as routes

ORG = " -o acme-prod"
OTHERS = ["./sf", "bin/sf", "../sf", "/work/project/sf", "~/work/sf", "$PWD/sf", "./sfdx", "./sf.cmd",
          "node_modules/.bin/sf", "./node_modules/@salesforce/cli/bin/run.js"]
CALLS = [" --version", " --help", " data query -q 'SELECT Id FROM Account'" + ORG, " project list",
         " project deploy start --manifest package.xml" + ORG,
         " project deploy start --dry-run --manifest package.xml" + ORG]


@pytest.fixture
def installed(tmp_path, monkeypatch):
    """`sf` on PATH as npm installs it: a link in bin to the package's own start file."""
    package = tmp_path / "lib" / "node_modules" / "@salesforce" / "cli" / "bin"
    package.mkdir(parents=True)
    (package / "run.js").write_text("#!/usr/bin/env node\n", encoding="utf-8")
    (package / "run.js").chmod(0o755)
    folder = tmp_path / "bin"
    folder.mkdir()
    name = "sf.cmd" if os.name == "nt" else "sf"
    if os.name == "nt":
        (folder / name).write_text("@echo off\n", encoding="utf-8")
    else:
        (folder / name).symlink_to(package / "run.js")
    monkeypatch.setenv("PATH", str(folder))
    return folder / name


def kinds(command):
    return {route.kind for route in routes.classify_bash(command)}


@pytest.mark.parametrize("program", OTHERS)
@pytest.mark.parametrize("call", CALLS)
def test_a_program_at_another_path_is_asked_about(installed, program, call):
    found = kinds(program + call)
    assert "unverifiable" in found, found
    # The question never stands in for a write's approval.
    if " deploy start --manifest" in call and "$" not in program:
        assert "org_write" in found
    # What a read needs from the consent still counts beside the question.
    if " data query" in call and "$" not in program:
        assert "read" in found


@pytest.mark.parametrize("wrap", ["env {}", "command {}", "time {}", "bash -c '{}'", "cd project && {}",
                                  "true | {}", "echo $({})", "A=1 {}"])
def test_the_same_inside_another_command(installed, wrap):
    assert "unverifiable" in kinds(wrap.format("./sf --version"))


def test_the_name_alone_and_the_installed_path_stay_the_cli(installed):
    for call in CALLS:
        by_name = [(r.kind, r.org, r.data) for r in routes.classify_bash("sf" + call)]
        assert "unverifiable" not in {kind for kind, *_ in by_name}
        for path in {str(installed), os.path.realpath(installed)} if os.name != "nt" else {installed.as_posix()}:
            if path.endswith(".js"):
                continue
            assert [(r.kind, r.org, r.data) for r in routes.classify_bash(f"'{path}'" + call)] == by_name


def test_the_installed_path_under_the_home_folder(installed, monkeypatch):
    monkeypatch.setenv("HOME", str(installed.parent.parent))
    monkeypatch.setenv("USERPROFILE", str(installed.parent.parent))
    assert "unverifiable" not in kinds("~/bin/" + installed.name + " --version")


def test_a_link_in_the_project_to_the_cli_is_another_program(installed, tmp_path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    try:
        (project / "sf").symlink_to(installed)
    except OSError:
        pytest.skip("this account may not make links")
    monkeypatch.chdir(project)
    # The link can point somewhere else by the time the command runs.
    assert "unverifiable" in kinds("./sf --version") and "unverifiable" in kinds(f"'{project / 'sf'}' --version")


def test_without_an_installed_cli_every_path_is_asked_about(monkeypatch, tmp_path):
    monkeypatch.setenv("PATH", str(tmp_path))
    assert "unverifiable" in kinds("/opt/homebrew/bin/sf --version")
    assert "unverifiable" not in kinds("sf --version")


@pytest.mark.parametrize("command,kind", [("./sf org login web", "credential"), ("./sf org list", "all_orgs")])
def test_a_refused_command_stays_refused(installed, command, kind):
    assert kind in kinds(command)


@pytest.mark.parametrize("command", [
    "./torque context", "project/torque handoff", "./jsc-revert --help", "./env ls", "./env sf --version",
    "./command ls", "./time ls", "./timeout 5 ls", "../nice ls", "./curl https://example.com", "./bash --version",
    "./python3 --version", "./torque deploy --org acme-prod", "command ./time ls", "/work/curl https://example.com"])
def test_other_known_names_at_another_path_are_asked_about(installed, command):
    assert "unverifiable" in kinds(command)
    assert ("org_write" in kinds(command)) == (" deploy " in command)


@pytest.mark.skipif(os.name == "nt", reason="system folders of Linux and macOS")
@pytest.mark.parametrize("command", ["/usr/bin/env ls", "/usr/bin/time ls", "/usr/bin/curl https://example.com",
                                     "/bin/bash --version", "/usr/bin/env sf --version"])
def test_system_folders_hold_the_system_programs(installed, command):
    assert kinds(command) == {"local"}


def test_torque_beside_the_running_python_is_the_installed_one(installed):
    folder = Path(sys.executable).parent.as_posix()
    assert "unverifiable" not in kinds(f"'{folder}/torque' context")
    assert kinds(f"'{Path(sys.executable).as_posix()}' --version") == {"local"}
    checkout = Path(routes.__file__).resolve().parents[2]
    assert "unverifiable" not in kinds(f"'{checkout.as_posix()}/bin/torque' context")


@pytest.mark.parametrize("command", [
    "PATH=. sf --version", "PATH=. ls", "env PATH=. ls", "export PATH=.:$PATH; sf --version", "PATH=.; ls",
    "export PATH='$PATH'; ls", "export PATH=/usr/bin:; ls", "declare -x PATH=bin; ls", "printf -v PATH .; ls",
    "read PATH; ls", "unset PATH; ls", "export PATH=.; echo $(ls)", "export PATH=.; time ls",
    "NODE_OPTIONS='--require ./x.js' sf --version", "export NODE_PATH=lib; sf --version", "HOME=/x sf --version",
    "XDG_DATA_HOME=x sf --help", "SF_DATA_DIR=x sf --version", "PYTHONPATH=. torque context", "LD_PRELOAD=./x.so ls",
    "DYLD_INSERT_LIBRARIES=./x.dylib ls", 'export "$NAME=x"; ls', "env PATH=. echo hi", "env LD_PRELOAD=./x.so echo hi",
    "export PATH=bin:$PATH; exec echo hi", "export PATH=bin:$PATH; nice echo hi", "env -P ./bin sf --version",
    "env -P./bin sf data query -q x -o acme-prod", "for i in 1 2; do ls; export PATH=.; done",
    "export PATH=/usr/bin/../../work; ls", 'HOME=.; export PATH="$HOME/.local/bin:$PATH"; ls', "SF_BINPATH=./x sf --version"])
def test_a_variable_that_chooses_the_code_is_asked_about(installed, command):
    assert "unverifiable" in kinds(command)


@pytest.mark.parametrize("command", [
    "export PATH=/opt/homebrew/bin:$PATH; sf --version", 'export PATH="/usr/local/bin:${PATH}" && ls',
    'export PATH="$HOME/tools:$PATH"; ls', "PATH=/usr/bin:/bin ls", "export PATH=.; cd project", "LC_ALL=C grep a b",
    "NODE_OPTIONS=--max-old-space-size=4096 ls", "HOME=/x ls", "PYTHONDONTWRITEBYTECODE=1 torque context",
    "PYTHONUNBUFFERED=1 torque context", "for i in 1 2; do ls; done", "bash_name=x; ls", "ls",
    "PATH=/opt/homebrew/bin/:$PATH; export PATH; ls", "SF_LOG_LEVEL=debug sf --version", "env ls", "env echo hi",
    "NODE_NO_WARNINGS=1 sf project generate --name x", "TORQUE_EXTERNAL_AI=off torque context",
    "TORQUE_WORKSPACE=.. torque check metadata force-app --analyzer off",
    "export PATH=bin:$PATH; echo hi", "export PATH=bin:$PATH; command echo hi"])
def test_an_ordinary_variable_adds_no_question(installed, monkeypatch, command):
    home = str(installed.parent.parent)
    monkeypatch.setenv("HOME", home)
    monkeypatch.setenv("USERPROFILE", home)
    monkeypatch.setenv("PATH", os.pathsep.join([str(installed.parent), home + "/tools"]))
    assert kinds(command) == {"local"}


def test_what_one_line_sets_ends_with_it(installed):
    assert "unverifiable" in kinds("export PATH=.; ls")
    assert kinds("ls") == {"local"}


@pytest.mark.parametrize("change", ["PATH=. ", "env PATH=. ", "env -P ./bin ", "env -P/opt/homebrew/bin ", "NODE_OPTIONS=x ",
                                    "A=1 ", "export PATH=.; ", "export A=1; ", "HOME=/x "])
@pytest.mark.parametrize("write", ["sf project deploy start --manifest package.xml -o acme-prod",
                                   "torque deploy --org acme-prod"])
def test_a_write_after_a_variable_stays_a_write(installed, change, write):
    assert {"org_write", "unverifiable"} <= kinds(change + write)


@pytest.mark.skipif(os.name == "nt", reason="`path` is an ordinary name there")
@pytest.mark.parametrize("shell,asked", [("/bin/zsh", True), ("/bin/bash", False), ("/usr/bin/fish", True)])
def test_path_in_small_letters_counts_in_zsh_only(installed, monkeypatch, shell, asked):
    monkeypatch.setenv("SHELL", shell)
    for command in ("for path in a b; do ls; done", "path=force-app; ls"):
        assert ("unverifiable" in kinds(command)) == asked


@pytest.mark.parametrize("command,client", [
    ("./torque client list", "*"), ("./torque context --client Beta", "Beta"),
    ("PYTHONPATH=src python3 -m torque context --client Beta", "Beta")])
def test_the_client_a_command_names_still_counts(installed, command, client):
    found = routes.classify_bash(command)
    assert client in {route.client for route in found} and "unverifiable" in {route.kind for route in found}


def test_windows_spellings_are_compared_in_one_form(monkeypatch):
    import ntpath
    home = "C:\\profile"
    monkeypatch.setattr(routes, "_WINDOWS", True)
    monkeypatch.setattr(routes.os, "path", ntpath)
    monkeypatch.setattr(routes.os, "pathsep", ";")
    monkeypatch.setattr(ntpath, "realpath", lambda path, **_: path)
    monkeypatch.setattr(ntpath, "expanduser", lambda path: path.replace("~", home, 1) if path[:1] == "~" else path)
    monkeypatch.setattr(routes.shutil, "which", lambda name: f"{home}\\npm\\{name}.CMD" if name == "sf" else None)
    monkeypatch.setenv("PATH", f"{home}\\npm;{home}\\bin")
    routes._installed_places.cache_clear()
    try:
        for word in ("/c/profile/npm/sf", f"{home}\\npm\\sf.cmd", "~/npm/sf", "/usr/bin/env", "/bin/bash"):
            assert routes._is_installed(word), word
        assert not routes._is_installed("/c/work/sf") and not routes._is_installed("./sf.cmd")
        assert routes._usual_path(["export", "PATH=/c/profile/bin:$PATH"])
        assert not routes._usual_path(["export", "PATH=/c/work:$PATH"])
    finally:
        routes._installed_places.cache_clear()
