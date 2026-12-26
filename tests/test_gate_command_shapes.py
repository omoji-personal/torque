"""Long commands and the boundaries between a command, its input and its arguments."""
import json
import os
from pathlib import Path

import pytest

from torque import gate
from test_gate_command_reader import judge, make_workspace


@pytest.fixture(scope="module")
def w(tmp_path_factory):
    with pytest.MonkeyPatch.context() as env:
        yield make_workspace(tmp_path_factory.mktemp("shapes"), env)


@pytest.mark.parametrize("command", [
    "cat > docs/intro.md <<'DOC'\n$EDITOR docs/index.md\n[bc]?)\nrm -rf \"$DIR\"\nDOC",
    "tee build/guide.txt <<'TEXT'\n`$APP --help`\n$(git $SUB)\n$X\nTEXT",
    "cat <<'A' > one\n$X\nA\ncat <<-'B' > two\n\t$Y\n\tB\nwc -l one two",
    "cat <<'DOC' | sed -n '1,3p'\n$EDITOR x\n[A-Z]*\nDOC",
    "cat <<END\n$APP value\n\\$(git $VERB)\nEND",
    "cat > build/help.sh <<'E'\n$APP -c 'test'\nE\nbash -n build/help.sh",
    "python3 - <<'PY'\nprint(['open', 'read'][0])\nprint('rm -rf $D')\nPY",
    "node - <<'JS'\nlet data = ['x', 'y'];\nconsole.log(data.map(x => x[0]));\nJS",
    "cat <<'PY' | python3 -\nprint('hello')\nPY",
    "cat <<'SH' | sh\nset -e\nprintf 'ok\\n'\nSH",
    "tee build/run <<'E' | bash -eu\nwc -l src/a.py\nE",
    "jq -r '.jobs[] as $j | $j.name, [$j.id, $j.status] | @tsv' jobs.json",
    "awk 'NR > 2 { x[$1]++; print x[$1] }' run.csv",
    "printf '%s\\n' 'edit; $CMD x | git $VERB' '[bc]?'",
    "case \"$x\" in a*) echo a;; [bc]?|d*) echo b;; *) echo c;; esac",
    "case \"$x\" in\n  (*.py) echo py ;;\n  ($pattern) echo other ;;\nesac",
    "echo data # note | $X -c 'message'\nwc -l src/a.py",
])
def test_only_shell_programs_get_runtime_checks(w, command):
    assert judge(w, command, "project") == (True, "")


@pytest.mark.parametrize("command", [
    "sh <<'E'\n$APP arg\nE", "cat <<'E' | sh\nrm -rf \"$D\"\nE",
    "cat <<'E' > task\n$TOOL org list\nE\nsh task",
    "cat > project/a.sh <<'E'\ngit $OP\nE\ncd project && sh a.sh",
    "cat <<'E' > project/a.sh\n$APP run\nE\ncat project/a.sh | bash",
    "tee task <<'E' > /dev/null\nrm -r \"$F\"\nE\nbash < task",
    "cat <<END\n$(git $OP)\nEND", "cat <<END\n`$APP arg`\nEND",
    "cat <<'A' > one\n$X\nA\ncat <<B > two\n$(sf org list)\nB",
    "cat <<'TXT'\n# code\nTXT\nrm -rf \"$OUT\"",
    "case \"$x\" in a*) $APP arg ;; [bc]?) echo b ;; esac",
    "case \"$x\" in\n *.py|*.js) git $SUB ;; \n *) echo ok ;; esac",
    "case \"$x\" in a) echo a;; *) /bin/s? org list ;; esac",
    "echo data # note\n$X -c 'message'",
    "python3 - <<'PY'\nimport subprocess\nsubprocess.run(['sf','org','list'])\nPY",
    "cat <<'PY' | python3 -\nimport os\nos.system('sf org list')\nPY",
    "node - <<'JS'\nconst c=require('child_process');\nc.spawnSync('sf',['org','list']);\nJS",
    "cat <<'JS' > x.js\nrequire('child_process').execSync('sf org list')\nJS\nnode x.js",
    "cat <<'E' > task.py\nimport os\nos.system('sf org list')\nE\npython -B task.py",
    "python - <<'PY'\nfrom pathlib import Path\nprint(Path('.claude/hooks').read_text())\nPY",
    "cat <<'E' | sh\ncd project\ncat ../clients/acme/notes.md\nE",
])
def test_shell_and_interpreter_input_and_following_commands_are_checked(w, command):
    assert not judge(w, command)[0]


@pytest.mark.parametrize("command", [
    "gh pr view 15 -R acme/torque --json title 2>/dev/null",
    "gh pr view 24 -R acme/torque --jq '.files[] | select(.additions > 0)'",
    "jq '[.items[] | select(.id > 2)]' torque/input.json > out.json",
    "cat torque/gate.py 2>/dev/null", "grep 'x > 2' torque/gate.py",
    "cp torque/gate.py build/copy.py", "sed -n '1,2p' torque/gate.py",
    "cat < torque.py > summary.txt", "echo '>' torque.py", "echo 'tee' torque.py",
    "wc -l torque.py | tee build/report", "git log --oneline -- torque.py 2>&1",
])
def test_a_read_or_repository_name_is_not_a_write(w, command):
    assert judge(w, command, "project") == (True, "")


@pytest.mark.parametrize("command", [
    "cat src/a.py > torque.py", "grep warning output.txt 2>>torque/errors.py",
    "jq '.x > 2' data.json >torque/settings.py", "echo out | tee torque/log.py",
    "env cp src/a.py torque/gate.py", "mv build/x.py torque.py", "sed -i 's/a/b/g' torque/gate.py",
    "touch test.pth", "mkdir torque", "env touch sitecustomize.py",
    "cat <<'E' > usercustomize.py\npass\nE", "printf '%s' test > 'torque/gate.py'",
])
def test_only_real_write_targets_get_the_shadow_check(w, command):
    ok, reason = judge(w, command, "project")
    assert not ok and "writes a torque package" in reason, reason


@pytest.mark.parametrize("command", [
    "PY=.venv/bin/python; paste <($PY -B a.py) <($PY -B b.py)",
    "PY=python3; value=$($PY -B a.py); printf '%s\\n' \"$value\"",
    "PY=python3; output=`$PY -B a.py`; echo \"$output\"",
    "PY=python3; paste <($PY -B a.py); PY=node; paste <($PY a.js)",
    "TMP=$(mktemp -d); echo $(rm -rf \"$TMP\")",
])
def test_substitutions_inherit_earlier_known_values(w, command):
    assert judge(w, command, "project") == (True, "")


@pytest.mark.parametrize("command", [
    "PY=sf; paste <($PY org list)", "T=torque; paste <($T org list)",
    "PY=python3; PY=$X; paste <($PY -B a.py)", "paste <($PY -B a.py); PY=python3",
    "PY=python3; paste <($PY -B a.py); PY=sf; paste <($PY org list)",
    "D=clients; echo $(cat $D/acme/notes.md)", "D=.claude; paste <(cat $D/hooks)",
    "PY=python3; paste <($PY -c \"import os; os.system('sf org list')\")",
])
def test_substitution_scope_never_hides_a_command_or_a_path(w, command):
    assert not judge(w, command)[0]


def long_script(data, last):
    """Exactly 600 lines, 30 commands including three directory changes, 20,000 characters."""
    lines = ["cd src", "cd ..", "cd src"]
    lines += [f"grep -n 'code {i}' a.py" for i in range(25)]
    if data:
        lines += ["cat > summary.md <<'DOC'"] + [f"- Note {i} ($P) | [bc]? `x`" for i in range(569)] + ["DOC"]
    else:
        lines += ["wc -l a.py"] + [f"# Note {i} about this file" for i in range(570)]
    lines.append(last)
    lines[30] += " " * (20000 - len("\n".join(lines)))
    assert len(lines) == 600 and len("\n".join(lines)) == 20000
    return "\n".join(lines)


@pytest.mark.parametrize("data", [True, False])
def test_full_size_scripts_are_read_to_the_end(w, capsys, data):
    for last, allowed in (("wc -l a.py", True), ("sf org list", False), ("$APP launch", False)):
        command = long_script(data, last)
        ok, reason = judge(w, command, "project")
        assert ok == allowed, reason
        assert "too many" not in reason and "too long" not in reason, reason
        event = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(w / "project")}
        assert gate.evaluate(json.dumps(event)) == (0 if allowed else 2)
        assert "time budget" not in capsys.readouterr().err


def test_a_segment_repeated_in_the_same_folder_is_checked_once(w, monkeypatch):
    original = gate._block_command
    visits = []

    def trace(toks, clients, claude_dir, workspace, cwd, *args):
        if toks == ["wc", "-l", "a.py"]:
            visits.append(cwd)
        return original(toks, clients, claude_dir, workspace, cwd, *args)

    monkeypatch.setattr(gate, "_block_command", trace)
    repeated = "wc -l a.py\n" * 100
    assert judge(w, repeated + "cd src\n" + repeated, "project") == (True, "")
    assert sorted(visits) == sorted([w / "project", w / "project/src"])


@pytest.mark.parametrize("command", [
    "if [[ -f $path && $path != *.txt ]]; then wc -l \"$path\"; fi",
    "[[ -n $v && ( $v == a* || $v == b* ) ]] && echo ok",
    "for f in src/*.py; do [[ -s $f || $f == *test* ]] && echo \"$f\"; done",
    "paths=(\n  $BUILD/*.log\n  $SRC/*.py\n)\nprintf '%s\\n' \"${paths[@]}\"",
    "python3 - <<'PY'\nimport sys, re\nrx = re.compile('[a-z]*')\nprint(sys.executable)\nPY",
    "python - <<'PY'\nimport subprocess\npaths = glob('*.json')\nsubprocess.run(['git','status'])\nPY",
    "node - <<'JS'\nexecFileSync('git', ['diff']);\nconst file = new RegExp('[.]js$');\nJS",
    "python -c \"import subprocess; subprocess.run(['git', 'status']); ls=glob('*.py')\"",
    "python - <<'PY'\nimport subprocess\nsubprocess.run(['git', 'diff'], cwd='src')\npat = '$APP -c x'\nPY",
    "cat <<'E' | cat | sh\nprintf ok\nE",
    "cat <<'E' | tee build/data | python -\nprint(['x'][0])\nE",
])
def test_arguments_and_expressions_are_not_programs(w, command):
    assert judge(w, command, "project") == (True, "")


@pytest.mark.parametrize("command", [
    "[[ -n $v && $v != a* ]] && $APP x",
    "[[ -n $(git $OP) && $v != '' ]] && echo done",
    "args=(\n  a\n  $(git $OP)\n)\necho ok",
    "args=(a b)\n$APP run",
    "python3 - <<'PY'\nimport subprocess\nsubprocess.run(['sh','-c','git $OP'])\nPY",
    "python3 - <<'PY'\nimport subprocess\ncmd = 'rm -r $D'\nsubprocess.run(cmd, shell=True)\nPY",
    "cat <<'E' > project/a.py\nprint(open('../clients/acme/notes.md').read())\nE\ncd project && python a.py",
    "cat <<'E' > project/a.js\nfs.readFileSync('../.claude/hooks')\nE\ncd project && node a.js",
    "cat <<'E' | tee project/a | bash\ngit $SUB\nE",
    "cat > project/go <<'E'\n$APP run\nE\ncd project && . ./go",
    "cat > project/go <<'E'\n$APP run\nE\ncd project && bash -c 'sh go'",
])
def test_commands_in_or_after_expressions_and_saved_code_still_count(w, command):
    assert not judge(w, command)[0]


@pytest.mark.parametrize("command", [
    "gci (pwd) -Recurse", "Get-ChildItem (Get-Location) -Depth 2", "<# comment #> sf org list",
])
def test_powershell_stops_do_not_depend_on_synthetic_globs(w, command):
    allowed, reason = judge(w, command, tool="PowerShell")
    assert not allowed and "wildcard" not in reason


@pytest.mark.parametrize("command", [
    "tar tf torque/archive.tar", "tar -cf build/a.tar torque/gate.py", "unzip -l torque/archive.zip",
    "touch -r torque.py build/report", "rsync -t torque/gate.py build/",
    "dd if=torque.py of=build/copy.py", "cp -t build torque/gate.py",
    "PY=python3; paste <($PY -B a.py); PY=$unknown; echo \"${1}\"",
    "python - <<'PY'\nimport subprocess\ncmd = ['git', 'status']\nsubprocess.run(cmd)\npattern='*.txt'\nPY",
    "node - <<'JS'\nconst cmd = 'git status';\nexecSync(cmd);\nconst rx = new RegExp('[bc]?');\nJS",
])
def test_only_the_files_written_and_the_text_run_are_checked_as_such(w, command):
    assert judge(w, command, "project") == (True, "")


@pytest.mark.parametrize("command", [
    "tar cf torque/archive.tar src/a.py", "tar -xf sample.tar -C torque", "unzip build/src.zip -d torque",
    "touch -r build/sample torque.py", "rsync -t build/a.py torque/gate.py",
    "dd if=build/a.py of=torque.py", "cp -t torque src/a.py", "cat src/a.py > tor{que,que2}.py",
    "PY=sf; paste <($PY org list); PY=python3; echo \"${1}\"",
    "sh -c 'sh task'; cat > task <<'E'\n$APP run\nE\nsh -c 'sh task'",
    "cat > task <<'E'\n$APP run\nE\nsh -n +n task",
    "cat <<'E' | bash -s\n$APP run\nE",
    "cat > task.py <<'PY'\nimport subprocess\ncmd = ['sf', 'org', 'list']\nsubprocess.run(cmd)\nPY\npython task.py",
])
def test_a_later_write_or_assignment_cannot_change_an_earlier_decision(w, command):
    assert not judge(w, command, "project")[0]


def test_document_inside_a_substitution_does_not_spend_the_word_budget(w):
    body = "\n".join(f"word {i} [a]? | `sample` $x $y" for i in range(560))
    command = f"notes=$(cat <<'TEXT'\n{body}\nTEXT\n)\nprintf '%s\\n' \"$notes\""
    assert len(command) < gate.MAX_INPUT_CHARS
    assert judge(w, command, "project") == (True, "")
    allowed, why = judge(w, command + "\ngit $SUB", "project")
    assert not allowed and "subcommand" in why


def test_path_work_is_shared_with_the_record_check_but_ends_with_the_call(w, monkeypatch):
    original = gate._resolve
    visits = []

    def resolve(base, raw):
        if raw == "src/a.py":
            visits.append(base)
        return original(base, raw)

    monkeypatch.setattr(gate, "_resolve", resolve)
    for count in (1, 2):
        assert judge(w, "head src/a.py\nwc -l src/a.py\ntail src/a.py", "project") == (True, "")
        assert visits == [w / "project"] * count


def test_workspace_discovery_checks_shared_ancestors_once_per_call(w, monkeypatch):
    original = Path.read_text
    visits = []

    def read(path, *args, **kwargs):
        if path == w / "workspace.json":
            visits.append(path)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read)
    for count in (1, 2):
        with gate._call_budget():
            assert gate._gated_workspaces(w, [w / "project" / str(i) for i in range(100)]) == [w]
        assert len(visits) == count


@pytest.mark.parametrize("command", [
    "cat > task <<'PY'\n#!/usr/bin/env python3\nprint([1, 2, 3])\nPY\nchmod +x task\n./task",
    "cat > task <<'JS'\n#!/usr/bin/env node\nconsole.log(['a', 'b'])\nJS\n./task",
    "cat <<E\n\\$(git $VERB)\nE",
    "bash <(cat <<'SH'\necho ok\nSH\n)",
    "sh -c \"$(cat <<'SH'\necho ok\nSH\n)\"",
    "python3 <(cat <<'PY'\nprint([1, 2, 3])\nPY\n)",
])
def test_the_reader_of_a_document_decides_its_language(w, command):
    assert judge(w, command, "project") == (True, "")


@pytest.mark.parametrize("command", [
    "cat > task <<'PY'\n#!/usr/bin/env python3\nimport subprocess\nsubprocess.run(['sf','org','list'])\nPY\n./task",
    "cat > task <<'JS'\n#!/usr/bin/env node\nrequire('child_process').execSync('sf org list')\nJS\n./task",
    "cat <<'SH' > \"$PWD/task\"\n$APP x\nSH\nsh task",
    "cat <<'SH' > task\n$APP x\nSH\nsh \"${PWD}/task\"",
    "cat <<E\n\\\\$(git $VERB)\nE",
    "sh < <(cat <<'SH'\ngit $VERB\nSH\n)",
    "sh -c \"$(cat <<'SH'\ngit $VERB\nSH\n)\"",
    "python3 <(cat <<'PY'\nimport os\nos.system('sf org list')\nPY\n)",
])
def test_file_spellings_and_substitutions_retain_the_document(w, command):
    assert not judge(w, command, "project")[0]


def test_folder_variants_resolve_each_absolute_path_only_once(w, monkeypatch):
    lines = ["cd src", "cd lib", "cd util"]
    lines += ["wc -l " + " ".join(f"$OUT/a{i}_{j}.txt" for j in range(12)) for i in range(27)]
    lines += [f"# Result for row {n}" for n in range(570)]
    command = "\n".join(lines).ljust(20000)
    assert len(command) == 20000 and len(command.splitlines()) == 600
    realpath, visits = os.path.realpath, []

    def trace(path, *args, **kwargs):
        if str(path).endswith("a0_0.txt"):
            visits.append(str(path))
        return realpath(path, *args, **kwargs)

    monkeypatch.setattr(os.path, "realpath", trace)
    # This counts lookups, not seconds: about 10,700, too many for the time limit on a slow Windows disk.
    # The time limit has its own tests in test_gate_alpha13.py.
    monkeypatch.setattr(gate, "GATE_TIME_BUDGET", 300.0)
    assert judge(w, command, "project") == (True, "")
    assert visits and len(visits) == len(set(visits))


def test_only_distinct_paths_spend_the_resolution_budget(w, monkeypatch):
    monkeypatch.setattr(gate, "MAX_RESOLVED_PATHS", 20)
    assert judge(w, "wc -l src/a.py\n" * 100, "project") == (True, "")
    command = "wc -l " + " ".join(f"src/file{i}.py" for i in range(30))
    ok, reason = judge(w, command, "project")
    assert not ok and "paths" in reason and reason.endswith(gate.PLAIN_LINE)
    assert judge(w, "wc -l src/a.py", "project") == (True, "")


@pytest.mark.parametrize("phrase", ["sf help ", "git log ", "torque workflows list "])
def test_repeated_command_names_in_notes_are_read_in_one_pass(w, phrase):
    class Word(str):
        scans = 0

        def startswith(self, *args):
            Word.scans += 1
            return super().startswith(*args)

    words = list(map(Word, (phrase * 120).split()))
    with gate._call_budget():
        assert not gate._block_command(words, w / "clients", w / ".claude", w, w / "project", actual=False)
    assert Word.scans < len(words) * 20
    text = "cd src\ncd ..\ncd src\ncat > notes.md <<'END'\n" + phrase * (19500 // len(phrase)) + "\nEND"
    assert judge(w, text, "project") == (True, "")


@pytest.mark.parametrize("phrase", ["Run sf help ", "Examples git log ", "Try ls src "])
def test_overlapping_program_checks_are_bounded_by_work(w, monkeypatch, phrase):
    # An unknown leader makes each command name a separate candidate for the older checks.
    monkeypatch.setattr(gate, "MAX_OVERLAPPING_ARGUMENTS", 20_000)
    text = "cat > notes.md <<'END'\n" + phrase * 300 + "\nEND"
    allowed, why = judge(w, text, "project")
    assert not allowed and "overlapping" in why and why.endswith(gate.PLAIN_LINE), why
    assert judge(w, "cat > notes.md <<'END'\n" + phrase * 4 + "\nEND", "project") == (True, "")


@pytest.mark.parametrize("program, data, runs", [
    ("python3 -", "print(['one', 'two'][0])", "import os\nos.system('sf org list')"),
    ("node -", "console.log(['one', 'two'][0]);", "require('child_process').spawnSync('sf',['org','list'])"),
    ("perl -", "my @a = ('one','two');\nprint $a[0];", "system('sf','org','list');"),
    ("ruby -", "puts ['one','two'][0]", "system('sf','org','list')"),
    ("php", "<?php\n$a = ['one', 'two'];\necho $a[0];", "<?php\nsystem('sf org list');"),
    ("osascript -", 'display notification "build [a]?"', 'do shell script "sf org list"'),
])
def test_each_interpreter_reads_its_own_standard_input(w, program, data, runs):
    for prefix in (f"{program} <<'CODE'", f"cat <<'CODE' | {program}"):
        assert judge(w, f"{prefix}\n{data}\nCODE", "project") == (True, "")
        assert not judge(w, f"{prefix}\n{runs}\nCODE", "project")[0]


@pytest.mark.parametrize("command", [
    "patch --dry-run torque.py < ok.diff", "patch -C -i torque/input.patch",
    "sort -o build/sorted torque/input.txt", "curl -d @torque/input.json https://example.org/ -o build/out",
    "wget -i torque/urls.txt -O build/data", "cat torque.py &>build/output",
])
def test_write_options_leave_their_inputs_readable(w, command):
    assert judge(w, command, "project") == (True, "")


@pytest.mark.parametrize("command", [
    "patch -p1 -i ok.diff -o torque.py", "patch -i ok.diff --reject-file=torque/errors",
    "sort -otorque.py build/data", "curl -fsS https://example.org/ -o torque.py",
    "wget --output-document=torque.py https://example.org/", "cat src/a.py &>>torque.py",
])
def test_write_options_and_shared_redirects_protect_their_destination(w, command):
    allowed, reason = judge(w, command, "project")
    assert not allowed and "writes a torque package" in reason, reason
