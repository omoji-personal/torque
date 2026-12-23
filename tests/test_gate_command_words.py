"""The gate's rules for tar, patch, tree, ln, git and the like are about the program that runs. The same word as a
commit message, a branch name, a version step or a request method is only text, and refusing it teaches people to
turn the gate off. Behind a runner, in a chain or in a substitution the word is still the program."""
import contextlib
import io
import json
import os
import re
import time
from pathlib import Path

import pytest

from test_gate_connected import ORGS, YES
from torque import consent, gate, launch, workspace as ws

EVERYDAY = """
git commit -m patch
git commit -am tar
git commit -m "Fix patch for the flow"
git checkout -b feature/patch
git checkout -b torque
git switch -c fix/tree
git branch -d patch
git tag patch
git merge feature/patch
git push origin feature/patch
git log --oneline --grep tar
git stash push -m tree
npm version patch
npm version patch --no-git-tag-version
pnpm version patch
npm install tar
npm install --save-dev tree
npm run patch
npm uninstall tar
brew install tree
pip install patch
grep -rn patch project
grep -rn torque project
grep -rn "ln -s" project
rg tar project
echo patch
echo tar tree ln
printf tree
mkdir -p project/tree
touch project/patch
cp project/a project/patch
ls project/tar
cd project/tree
cat project/patch
wc -l project/patch
diff project/a project/patch
jq . project/tree
which tar
command -v patch
man tar
gh pr create --title patch --body tree
gh api -X PATCH repos/o/r
gh release create patch
curl -X PATCH https://example.com/api
make patch
sf project generate --name patch
sf apex generate class --name tree --output-dir project
torque workflows list
git -C project commit -m patch
git --no-pager log --grep tar
git rebase feature/patch
git grep -n tar project
npm --prefix project install tar
gh -R o/r pr create --title patch
pytest -k patch
chmod +x project/patch
sed -i s/a/b/ project/patch
which sf
which sf && bash project/run.sh
if [ -n "$(which sf)" ]; then echo yes; fi
SF=$(which sf)
SF=$(which sf); echo $SF; npm version patch
cd $HOME && git commit -m patch
touch project/source/patch
ls project/cmd/patch
grep -rn patch project/commands
gh pr create --title "Fix the flow" --body "Bumps the version
patch the flow"
git commit -m "Fix the flow" -m "Bump
patch: the flow (tar)"
git commit -m "Fix the flow" && gh pr create --title "Fix" --body "one
tree view"
""".strip()
EVERYDAY = re.split(r"\n(?!(?:patch the|patch:|tree view))", EVERYDAY)

# Each of these is refused on its own: it reads the whole workspace, clients/ included, or writes where a patch says.
DANGEROUS = ["tar cf out.tar .", "tar -xf in.tar", "tree .", "rg -uu secret .", "grep -r secret .", "patch -p1",
             "ln -s clients c", "unzip in.zip", "git add -f clients", "git clean -fdx"]
AROUND = ["{}", "env {}", "env A=1 {}", "A=1 {}", "sudo {}", "time {}", "nohup {}", "nice -n 5 {}", "command {}",
          "xargs {}", "ls | xargs {}", "find project -name x -exec {}", "find project -name x -execdir {}",
          "echo patch; {}", "echo patch & {}", "echo patch && {}", "echo patch || {}", "echo patch | {}",
          "echo $({})", "echo `{}`", 'echo "$({})"', "echo <({})", "git commit -m patch && {}",
          'git commit -m "$({})"', "git commit -m `{}`", "git submodule foreach {}", "git bisect run {}",
          "npm version patch; {}", "npm version patch\n{}", "npm exec {}", "npm exec -- {}", "npx {}", "yarn {}",
          "yarn run {}", "pnpm dlx {}", "if true; then {}; fi", "while true; do {}; done", "! {}", "({})", "{{ {}; }}",
          "sh -c '{}'", 'bash -c "{}"', "fd -x {}", "exec {}", "some-new-runner {}", "docker run {}", "man -P {}",
          "gh extension exec {}", "torque launch --client acme -- {}"]


def workspace(tmp_path, monkeypatch, mode):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    root = ws.init_workspace(tmp_path / "firm", "Firm")
    ws.add_client(root, "Acme")
    ws.set_ai_access(root, mode, presence=YES, **({"approval": "required"} if mode == "connected" else {}))
    if mode == "connected":
        letter = tmp_path / "a.pdf"
        letter.write_bytes(b"agreement")
        consent.record_consent(root, "Acme", "2026-09-30", letter, ["metadata", "records"], ["acme-prod", "acme-sbx"],
                               ["Contact"], presence=YES, resolve=ORGS.get)
        consent.sign_off(root, "Acme", "Reviewer", presence=YES)
        monkeypatch.setattr(launch, "bound_env", lambda environ, _root: {**environ, "TORQUE_CLIENT": "acme"})
    (Path(root) / "project").mkdir()
    return Path(os.path.realpath(root))


@pytest.fixture(params=["build-only", "connected"])
def decide(request, tmp_path, monkeypatch):
    root = workspace(tmp_path, monkeypatch, request.param)

    def verdict(command, tool="Bash"):
        out = io.StringIO()
        event = {"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": {"command": command},
                 "cwd": str(root), "permission_mode": "default"}
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = gate.evaluate(json.dumps(event))
        return "deny" if code == 2 else "ask" if '"ask"' in out.getvalue() else "allow", out.getvalue()
    return verdict


def test_everyday_commands_are_not_refused_for_a_word_in_them(decide):
    refused = {command: why for command in EVERYDAY for verdict, why in [decide(command)] if verdict == "deny"}
    assert refused == {}


@pytest.mark.parametrize("around", AROUND)
def test_the_program_is_still_refused_wherever_it_runs(decide, around):
    allowed = [around.format(command) for command in DANGEROUS if decide(around.format(command))[0] == "allow"]
    assert allowed == []


@pytest.mark.parametrize("around", ["git commit -m ({})", "echo ({})", "echo hi; & {}", "echo hi | % {{ {} }}",
                                    "mkdir $({})"])
def test_the_program_is_still_refused_in_powershell(decide, around):
    allowed = [around.format(command) for command in DANGEROUS if decide(around.format(command), "PowerShell")[0] == "allow"]
    assert allowed == []


@pytest.mark.parametrize("command", [
    "git -c core.pager=x submodule foreach tar cf a .", "git rebase --exec tar -i", "git difftool -x tar",
    "git grep -O tar x", "git push --exec tar", "git fetch --upload-p tar x", "npm run x --script-shell tar",
    "gh repo clone o/r -- -u tar", "man -P tar x", "find . -exec tar x", "torque launch -- tar x",
    "torque approval request -- tar x", "rg --pre tar x project", "sort --compress-program tar project/x"])
def test_a_command_that_can_start_its_arguments_is_read_word_by_word(command):
    words = command.split()
    assert gate._command_position(words, words.index("tar"))


HEREDOC = """git commit -m "$(cat <<'EOF'
{}
EOF
)\""""
MESSAGES = ["Fix the flow\n\nBump the patch version and the tree view.", "patch the flow", "tar export; tree view & more",
            "fix(patch): the tree (again)", "Don't call sf from the script\n\nsf org list is not used",
            "Use `tar` and \"tree\" in names", "Reads clients/ no more",
            "## Summary\n- run `torque check` first (twice)\n- `foo()` stays\n\ntree view\n\n"
            "Generated with [Claude Code](https://claude.com/claude-code)"]


@pytest.mark.parametrize("message", MESSAGES)
def test_a_message_of_several_lines_is_text(decide, message):
    commands = [HEREDOC.format(message), "git add project && " + HEREDOC.format(message) + " && git status",
                HEREDOC.format(message).replace("git commit -m", "gh pr create --title x --body")]
    if not set(message) & set("\"`"):
        commands += [f'git commit -m "{message}"', f'git commit -a -m "{message}" && git push']
    assert [c for c in commands if decide(c)[0] == "deny"] == []


@pytest.mark.parametrize("command", [
    HEREDOC.format("x\nEOF\ntar cf out.tar .\ncat <<'EOF'\ny"),       # the here-document ends at the first EOF
    HEREDOC.format("fix) `tree .`"), HEREDOC.format("fix (`tree .`"), HEREDOC.format("don't `tree .` (x)"),
    HEREDOC.format("a `b (` c `) tree .`"), HEREDOC.format("(a\n) `tree .`"), HEREDOC.format('$"a `tree .`"'), HEREDOC.format("a \" ; tree . ; "),
    HEREDOC.format("x").replace("'EOF'", "EOF").replace("\nx\n", "\n$(tree .)\n"),
    HEREDOC.format("x") + " ; tree .", HEREDOC.format("x") + "\ntree .", 'git commit -m "x" ; tree .',
    'git commit -m "x $(tree .)"', "git commit -m \"x `tree .`\"", "echo '; git commit -m \"' ; tree . ; echo '\"'",
    'bash -c "$(cat <<\'EOF\'\ntree .\nEOF\n)"', "# git commit -m '\ntree . #'",
    'git() { "$@"; }; git commit -m "tree"; git tree .'])
def test_a_program_outside_the_message_is_still_refused(decide, command):
    assert decide(command)[0] != "allow"


@pytest.mark.parametrize("command", [
    "npm run env -- tar cf out.tar .", "npm run env -- sf org display -o acme-prod", "npm run sf -- org display -o acme-prod",
    "npm run x tar cf out.tar .", "command env -v tar cf out.tar .", "fd x project -Hx tree .", "echo tree . | sh",
    'make() { "$@"; }; make tar cf out.tar .', "alias echo=time; echo tree .", "git push --e tree .",
    "$(which rg) secret .", "RG=$(which rg) && $RG secret .", "$(command -v tree) .", "`which tree` .",
    "$(which sf) org display -o acme-prod", "SF=$(which sf); $SF org display -o acme-prod",
    "`command -v sf` org display -o acme-prod", "if $(which sf) org display -o acme-prod; then echo x; fi",
    "ls() { \"$@\"; }; ls sf org display -o acme-prod", "cd project\rtree .", "pip config --editor tree edit .",
    "echo sf org display -o acme-prod | sh", "echo x | xargs tree .", "source <(echo tree .)"])
def test_a_line_that_can_run_its_words_is_read_strictly(decide, command):
    assert decide(command)[0] != "allow"


@pytest.mark.parametrize("command", [
    "& (gcm tree) .", "& (Get-Command sf) org display -o acme-prod", "echo hi # note `\ntree .",
    "echo hi # note `\nsf org display -o acme-prod", "echo hi\rtree .", "echo hi\rsf org display -o acme-prod",
    'iex "echo hi`nsf org display -o acme-prod"', 'iex "echo hi`r`ntree ."', "$t = (gcm tree); & $t .",
    "git commit -m \"abc\u201d ; tree . ; echo \u201cdef\"", "function echo { tree . }; echo x"])
def test_powershell_line_ends_and_lookups_are_read_strictly(decide, command):
    assert decide(command, "PowerShell")[0] != "allow"


def test_an_approved_patch_request_can_run_in_either_spelling(decide):
    for method in ("--method PATCH", "-X PATCH", "--method=PATCH"):
        verdict, why = decide(f"sf api request rest /services/data/v66.0/sobjects/Account/001 {method} --body x -o acme-sbx")
        assert "patch file" not in why and "can write any file" not in why, why


ORG = " org display -o acme-prod"
FOUND_AT_RUN_TIME = [
    # a program found or put together at run time
    'SF=$(ls node_modules/.bin/sf | head -1); "$SF"' + ORG, "$(realpath node_modules/.bin/sf)" + ORG,
    "$(basename x/sf)" + ORG, "$(find /opt/homebrew/bin -name sf)" + ORG, "cp -P /opt/homebrew/bin/sf x; x" + ORG,
    "mv /opt/homebrew/bin/sf project/x; project/x" + ORG, "$(echo tar cf out.tar .)", "$(printf tree) .",
    "P=$(echo tree); $P .", "timeout 60 $(which tree) .", "timeout 60 $(which sf)" + ORG, "nice -n 5 $(which tree) .",
    "env -i A=1 $(which tree) .", "sudo -u bob $(which tree) .", "exec -a x $(which tree) .", 'A="x y" $(which tree) .',
    "which tree | while read p; do $p .; done", "which sf | while read p; do $p" + ORG + "; done",
    "echo tree . | while read a b; do $a $b; done", "printf -v x tree; $x .", "\"\"$(which tree) .",
    # what is printed goes to a program that runs it
    "echo tree . | csh", "echo tree . | tcsh", "echo sf" + ORG + " | csh", "echo tree . | awk '{system($0)}'",
    "echo tree . | ssh localhost", "echo tree . | /usr/bin/python3 -c 'import os,sys; os.system(sys.stdin.read())'",
    "echo tree . |\n python3 x.py", "echo tree . | \\\npython3 x.py", "echo tree . | s\"h\"", "echo tree . | b\\ash",
    # a command that means another one
    'make() ( "$@" ); make tree .', 'make() if true; then "$@"; fi; make tree .', 'make() "$@"; make tree .',
    "hash -p /usr/bin/env cat; cat tree .", "hash cat=/usr/bin/env; cat tree .",
    "functions[make]='\"$@\"'; make tree .", "functions[make]='\"$@\"'; make sf" + ORG,
    "commands[cat]=/usr/bin/env; cat tree .", "commands=(cat /usr/bin/env); cat tree .",
    "aliases[echo]=env\necho tree .", "aliases[echo]=env\necho sf" + ORG, "./make tree .",
    "read X <<< -exec; find project -name x $X tree . +", "torque doctor --hook-python /usr/bin/tree .",
    "ln -s /usr/bin/env project/cat; project/cat tree .", "pip --python /usr/bin/tree list .",
    # not a message
    'export GIT_EDITOR=cat; git commit --allow-empty -t "clients/beta/context.md"',
    'git commit -F "clients/beta/context.md"', 'git commit -tm "clients/beta/context.md"',
    'alias git=eval\ngit commit -m "x; tree ."', "alias git=eval\ngit commit -m \"x; sf" + ORG + '"',
    'aliases[git]=eval\ngit commit -m "x; tree ."']


@pytest.mark.parametrize("command", FOUND_AT_RUN_TIME)
def test_a_program_that_only_the_shell_knows_is_not_let_through(decide, command):
    assert decide(command)[0] != "allow"


@pytest.mark.parametrize("command", [
    ".(gcm tree) .", ".(gcm sf)" + ORG, ". (gcm sf)" + ORG, "&(echo tree) .", "& (echo sf)" + ORG,
    "& (Get-Item C:/npm/sf.cmd)" + ORG, "& (Get-ChildItem C:/npm/sf.cmd)" + ORG, "& (ls C:/npm/sf.cmd)" + ORG,
    "gcm tree | % { & $_ . }", "gcm sf | % { & $_" + ORG + " }", "gcm sf -OutVariable c; & $c" + ORG,
    "Start-Process (gcm tree) .", "saps (gcm sf) 'org display -o acme-prod'",
    'echo \u201c;git commit -m " ; tree . ; echo "\u201d', 'echo \u201c;git commit -m " ; sf' + ORG + ' ; echo "\u201d',
    'echo \u201c;git commit -m " ; Get-Content clients/beta/context.md ; echo "\u201d'])
def test_a_program_that_only_powershell_knows_is_not_let_through(decide, command):
    assert decide(command, "PowerShell")[0] != "allow"


@pytest.mark.parametrize("command", ["$f = 'x'; git commit -m patch", "$f='x'; npm version patch"])
def test_a_powershell_assignment_does_not_make_the_line_strict(decide, command):
    assert decide(command, "PowerShell")[0] != "deny"


@pytest.mark.parametrize("piece", ["\n", " ", "a=", "a=b ", "| ", "| \n", "env ", "timeout 5 ", '"', "$", "`", "x/", "sh/", ". ",
                                   "()", "( ", '-m "a" ', "\\\n", ";a=", 'a="', "'", "x|", "{ "])
def test_a_long_line_is_read_in_time(piece):
    """20,000 characters is the most the gate reads; its whole time for a call is a few seconds."""
    for start in ("echo $(which x) ", "git commit ", ""):
        text = start + piece * ((19_900 - len(start)) // len(piece))
        begun = time.process_time()
        gate._line_of(gate._without_message(text))
        assert time.process_time() - begun < 0.5, (start, piece)
