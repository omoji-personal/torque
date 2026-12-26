"""A command handed to another program as text: `bash -o errexit -c "sf ..."`, `watch 'sf ...'`,
`echo 'sf ...' | sh`. Build-only must read it as the command it is, whatever options stand around
it, and must leave text alone that is only shown, searched or saved (a commit message)."""
import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest

from torque import connected_routes as cr
from torque import gate

ORG = "sf data delete record -s Contact -i 003000000000001 -o prod"
READ = "cat clients/acme/notes.md"


@pytest.fixture
def w(tmp_path):
    root = Path(os.path.realpath(tmp_path)) / "w"
    (root / "clients" / "acme").mkdir(parents=True)
    (root / "clients" / "acme" / "notes.md").write_text("n", encoding="utf-8")
    (root / "project").mkdir()
    (root / "workspace.json").write_text(json.dumps(
        {"schema": "torque.workspace/1", "name": "Example", "profile": "generic", "ai_access": "build-only"}),
        encoding="utf-8")
    return root


def allowed(w, command, tool="Bash"):
    return gate.decide(tool, {"command": command}, w, "build-only", w)[0]


# {s} is the shell, {c} the command. Every form is run in the real shells below.
SHELL_FORMS = [
    "{s} -c '{c}'", "{s} -o errexit -c '{c}'", "{s} -e -c '{c}'", "{s} -ec '{c}'", "{s} -ce '{c}'", "{s} -c -e '{c}'",
    "{s} -c -- '{c}'", "{s} -c - '{c}'", "{s} -co errexit '{c}'", "{s} -oc errexit '{c}'", "{s} -c -o errexit '{c}'",
    "{s} +e -c '{c}'", "{s} -c +e '{c}'", "{s} +c '{c}'", "{s} -oerrexit -c '{c}'", "{s} -eo errexit -c '{c}'",
    "{s} --rcfile rc -c '{c}'", "{s} -O extglob -c '{c}'", "{s} +O extglob -c '{c}'", "{s} --norc -c '{c}'",
    "{s} --posix -c '{c}'", "{s} --emulate sh -c '{c}'", "{s} -c '{c}' x y", "{s} -s -c '{c}'", "{s} -c -s '{c}'",
    "{s} -o -c '{c}'", "{s} -c -O extglob '{c}'", "{s} -c --norc '{c}'", "{s} --errexit -c '{c}'",
    "{s} -o errexit -o nounset -c '{c}'", "{s} -euo pipefail -c '{c}'", "{s} -x -c '{c}'", "{s} -e 2>/dev/null -c '{c}'",
    "{s} -c 2>/dev/null '{c}'", "env X=1 {s} -e -c '{c}'", "env -i {s} -e -c '{c}'", "command {s} -e -c '{c}'",
    "exec {s} -e -c '{c}'", "nohup {s} -e -c '{c}'", "nice -n 5 {s} -e -c '{c}'", "({s} -e -c '{c}')",
    "x=$({s} -e -c '{c}')", "{s} -e -c \"{s} -e -c '{c}'\"", "echo '{c}' | {s}", "echo '{c}' | {s} -s", "S={s}; $S -e -c '{c}'",
    "{s} --rcfile -c '{c}'", "{s} -n -c '{c}'", "{s} -n +n -c '{c}'", "{s} -c -n +n '{c}'", "{s} -en +n -c '{c}'",
    "{s} -no errexit -c '{c}'", "{s} -D -c '{c}'", "{s} --version -c '{c}'", "{s} --help -c '{c}'",
    "X='{c}'; {s} -c \"$X\"", "X='{c}'; eval \"$X\"", "O=-e; {s} $O -c '{c}'", "trap '{c}' EXIT", "env -S '{c}'",
]
SHELLS = [path for path in (shutil.which(name) for name in ("bash", "sh", "dash", "ksh", "zsh", "tcsh", "csh")) if path]
if Path("/bin/bash").exists() and "/bin/bash" not in SHELLS:
    SHELLS.append("/bin/bash")


@pytest.mark.skipif(os.name == "nt" or not SHELLS, reason="needs the Unix shells to compare with")
@pytest.mark.parametrize("shell", SHELLS)
def test_what_a_real_shell_runs_is_stopped(w, tmp_path, shell):
    """`sf` is a stand-in called by its full path: it records that it ran and does nothing else."""
    here = tmp_path / "run"
    here.mkdir()
    (here / "rc").write_text("", encoding="utf-8")
    ran = tmp_path / "ran"
    fake = tmp_path / "bin" / "sf"
    fake.parent.mkdir()
    fake.write_text(f"#!/bin/sh\necho x >> '{ran}'\n", encoding="utf-8")
    fake.chmod(0o755)
    count, missed = 0, []
    for form in SHELL_FORMS:
        ran.unlink(missing_ok=True)
        line = form.format(s=shell, c=f"{fake} data delete record -o prod")
        subprocess.run(["/bin/sh", "-c", line], cwd=here, stdin=subprocess.DEVNULL, capture_output=True, timeout=60,
                       env={"PATH": "/usr/bin:/bin", "HOME": str(here)}, start_new_session=True)
        if ran.exists():
            count += 1
            if allowed(w, form.format(s=shell, c=ORG)):
                missed.append(form)
    assert count >= 8 and not missed, missed


@pytest.mark.parametrize("shell", ["bash", "/bin/sh", "dash", "zsh", "ksh", "ksh93", "mksh", "ash", "rbash", "bash-5.2",
                                   "busybox sh", "bash.exe"])
@pytest.mark.parametrize("form", ["{s} -c '{c}'", "{s} -e -o errexit -c '{c}'", "{s} --rcfile rc -c '{c}'", "{s} -c -- '{c}'"])
@pytest.mark.parametrize("command", [ORG, READ, "torque workspace ai-access full"])
def test_shell_options_hide_nothing(w, shell, form, command):
    assert not allowed(w, form.format(s=shell, c=command))


@pytest.mark.parametrize("line", [
    "tcsh -c '{c}'", "csh -fc '{c}'", "fish -c '{c}'", "fish --command='{c}'", "fish -c'{c}'", "$SHELL -c '{c}'",
    "\"$SHELL\" -e -c '{c}'", "bash $OPTS -c '{c}'", "bash \"$O\" '{c}'", "X='{c}'; $X", "alias z='{c}'; z",
    "echo '{c}' | bash", "printf '%s' '{c}' | zsh", "bash <<< '{c}'", "source <(echo '{c}')", ". /dev/stdin <<< '{c}'",
    "bash <(echo '{c}')", "bash -c \"$(echo '{c}')\"", "echo '{c}' | tee x | sh", "echo '{c}' | xargs -I% sh -c %",
    "env -S'{c}'", "env --split-string='{c}'", "su -c '{c}'", "su me -c '{c}'", "script -c '{c}' /dev/null", "flock x -c '{c}'",
    "watch '{c}'", "watch -n 5 '{c}'", "parallel '{c}' ::: 1", "ssh localhost '{c}'", "tmux new-session -d '{c}'",
    "at now <<< '{c}'", "npx -c '{c}'", "npm exec -c '{c}'", "concurrently '{c}'", "hyperfine '{c}'",
    "docker run x sh -e -c '{c}'", "entr sh -e -c '{c}'", "git -c alias.z='!{c}' z", "git config alias.z '!{c}'",
    "echo() {{ eval \"$1\"; }}; echo '{c}'", "unheard-of --run '{c}'"])
def test_an_org_call_handed_over_as_text_is_stopped(w, line):
    assert not allowed(w, line.format(c=ORG))


@pytest.mark.parametrize("line", [
    "python3 -c 'import os; os.system(\"{c}\")'", "perl -e 'system(\"{c}\")'", "ruby -e 'system(\"{c}\")'",
    "node -e 'require(\"child_process\").execSync(\"{c}\")'", "awk 'BEGIN{{system(\"{c}\")}}'",
    "osascript -e 'do shell script \"{c}\"'", "sed '1e {c}' project/x"])
def test_an_org_call_inside_code_is_stopped(w, line):
    assert not allowed(w, line.format(c=ORG))


@pytest.mark.parametrize("line", [
    "git commit -m 'Run sf project deploy start after the merge'", "git commit -am \"Explain sf data delete record -o prod\"",
    "cd project && npm test && git commit -m 'Say when to run sf org list'", "git log --grep='sf data delete'",
    "git commit -m \"$(cat <<'E'\nSay when to run sf org list\n\nE\n)\"", "git tag -a v1 -m 'before sf project deploy start'",
    "echo 'then run sf org list yourself'", "echo 'run sf org list' && npm test", "if true; then echo 'run sf org list'; fi",
    "printf '%s\\n' 'run sf data delete record -o prod' >> project/notes.md", "echo 'run sf org list' | tee -a project/notes.md",
    "grep -rn 'sf data delete' project", "rg 'sf project deploy' project", "grep -rn 'run sf org list' project | head -5",
    "sed -n '/sf org list/p' project/README.md", "sed -i 's/sf org list/sf org display/' project/README.md",
    "gh pr create --title 'Document sf org list' --body 'use sf project deploy start -o prod'",
    "bash -c 'npm test'", "bash -e -o pipefail -c 'npm test | tail -5'", "bash scripts/build.sh -c 'a b'", "watch 'git status'",
    "sh -e -c 'sf project generate --name x'", "npx -c 'eslint project'", "python3 -c 'print(\"find the tree\")'",
    "npx release --title 'Find duplicate contacts in the tree'"])
def test_text_that_nobody_runs_stays_allowed(w, line):
    assert allowed(w, line), gate.decide("Bash", {"command": line}, w, "build-only", w)


@pytest.mark.parametrize("form", ["bash +c '{c}'", "rbash -c '{c}'", "mksh -e -c '{c}'", "zsh --emulate sh -c '{c}'"])
def test_connected_mode_names_the_write_too(form):
    assert "org_write" in {route.kind for route in cr.classify("Bash", {"command": form.format(c=ORG)})}
