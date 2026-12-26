"""Gate decisions on command text only. No example is executed."""
import pytest

from test_gate_command_reader import judge, make_workspace


@pytest.fixture(scope="module")
def w(tmp_path_factory):
    with pytest.MonkeyPatch.context() as env:
        yield make_workspace(tmp_path_factory.mktemp("inputs"), env)


@pytest.mark.parametrize("command", [
    "rm -f torque.py", "mv torque.py build/a", "cp src/a.py torque.py", "truncate -s 0 torque.py",
    "shred torque.py", "unlink torque.py", "rmdir src/torque", "ln -s src/a.py torque.py",
    "tee -a torque.py", "install -m 644 src/a.py torque.py", "chmod 600 torque.py", "chown acme torque.py",
    "touch torque.py", "dd if=src/a.py of=torque.py", "patch -i ok.diff -o torque.py", "mkdir -p src/torque",
    "rsync -a src/a.py torque.py", "scp src/a.py torque.py", "tar cf torque.py src/a.py",
    "bsdtar xf a.tar torque.py", "gtar xf a.tar torque.py", "gnutar cf torque.py src/a.py",
    "unzip a.zip torque.py", "ditto src/a.py torque.py", "sed -n '1w torque.py' x",
    "perl -pi -e 's/a/b/' torque.py", "cat src/a.py > torque.py",
])
def test_every_a27_writer_still_protects_its_destination(w, command):
    ok, why = judge(w, command, "project")
    assert not ok and "writes a torque package" in why, why


@pytest.mark.parametrize("command", [
    "sed -n '1w src/torque/gate.py' x", "sed 's/a/b/w torque.py' x", "sed -ne 's|a|b|gpw torque.py' x",
    "sed -n '/ok/w sitecustomize.py' x", "sed -e '1p; 2w startup.pth' x",
    "awk '{print > \"torque.py\"}' a", "awk '{print $1 >> \"src/torque/gate.py\"}' a",
    "awk '{printf \"%s\",$1 > (\"usercustomize.py\")}' a",
    "awk '{print $1 | \"sf org list\"}' input", "awk 'BEGIN{print \"hi\" | \"sf org list\"}'",
    "unzip -o a.zip info.txt src/torque/gate.py -d build", "tar xf a.tar torque/gate.py",
    "7z x a.zip src/torque/gate.py", "7z e a.zip sitecustomize.py", "7z x a.7z -osrc/torque",
    "rsync --remove-source-files torque.py build/", "rsync --backup-dir=src/torque/old src/ build/",
    "rsync --log-file=torque.py src/ build/", "install --directory src/torque/lib build",
    "install -dm755 src/torque/lib build", "chmod -w torque.py src/a.py",
    "find src -type f -exec cp {} torque.py \\;", "watch -n 5 cp src/a.py torque.py",
    "find src -type f -exec cp {} build/a \\; -exec cp {} torque.py \\;",
    "awk -v dest=torque.py '{print $1 > dest}' a",
    "awk 'BEGIN{out=\"torque.py\"; print \"ready\" > out}'",
    "awk -v cmd='sf org list' '{print | cmd}' a",
    "runner tee src/torque/gate.py",
])
def test_targets_in_options_expressions_and_nested_writers(w, command):
    assert not judge(w, command, "project")[0], command


@pytest.mark.parametrize("command", [
    "sed -n '1w build/out.txt' torque.py", "sed -n '/write torque.py/p' a",
    "sed 's|a|w torque.py|g' src/a.py", "sed 's/a/b/w build/new.txt' src/torque/gate.py",
    "awk '{print \" > torque.py\"}' a", "awk '$1>0 {print $1}' torque.py",
    "awk '{print $1 | \"sort -u\"}' torque.py", "awk '{print \"sf org list\"}' input.txt",
    "awk -v dest=out '{print $1 > dest}' torque.py", "awk 'BEGIN{f=\"out\"; print \"torque.py\" > f}'",
    "awk -v cmd='sort -u' '{print | cmd}' torque.py",
    "unzip -p a.zip torque.py", "unzip -t a.zip torque.py", "7z x -so a.zip src/torque/gate.py",
    "7z l a.zip torque.py", "7z x a.zip -obuild src/a.py", "tar tf a.tar src/torque/gate.py",
    "tar -xOf archive.tar torque.py", "tar -cf build/a.tar src/torque/gate.py",
    "install -m 644 torque.py build/file.py",
    "ln -s torque.py build/file", "rsync -a torque.py build/", "echo cp src/a.py torque.py",
    "cat torque.py | tee build/data", "perl -ne 'print' torque.py",
])
def test_an_input_filename_or_quoted_example_is_not_a_destination(w, command):
    assert judge(w, command, "project") == (True, "")


@pytest.mark.parametrize("source, consumer", [
    ("ls", "rm -rf"), ("ls -A", "rm -rf"), ("ls", "-n1 truncate -s0"), ("ls", "shred"),
    ("ls", "chmod -R 000"), ("cat list", "-0 chown -R acme"), ("ls", "mv -t build"),
    ("cat list", "-I% rm project/build/%"), ("ls -a", "-I{} rm project/build/{}"),
    ("git ls-files", "rm -f"), ("find project -printf '%f'", "rm -f"), ("ls", "env rm -rf"),
])
def test_xargs_cannot_supply_unknown_destructive_operands(w, source, consumer):
    ok, reason = judge(w, f"{source} | xargs {consumer}")
    assert not ok and "unknown" in reason, reason


@pytest.mark.parametrize("command", [
    "find src -name '*.pyc' -print0 | xargs -0 rm -f",
    "find project/src -type f -print0 | xargs -0 -I{} rm -f {}",
    "git ls-files -d project | xargs rm", "git ls-files --deleted -- project/src | xargs -n1 rm",
    "ls project/build | xargs -I{} rm project/build/{}", "ls -1 project/build | xargs -I% rm project/build/%",
    "ls -1 project/out | xargs -I{} rm project/out/{}/a.tmp",
    "ls | xargs chmod 600", "ls | xargs -n1 echo", "cat names | xargs -0 wc -l",
])
def test_xargs_scoped_inputs_and_plain_data(w, command):
    assert judge(w, command) == (True, "")


@pytest.mark.parametrize("command", [
    "python3 -c 'from subprocess import run as r; r(\"sf org list\".split())'",
    "python3 -c 'import os; launch=os.system; launch(\"sf org list\")'",
    "python3 -c 'import os; f=os.popen; print(f(\"sf org list\").read())'",
    "python3 - <<'PY'\nfrom subprocess import run as task\ntext='sf org list'\ntask(text.split())\nPY",
    "node -e \"const go=require('child_process').execSync; go('sf org list')\"",
    "node - <<'JS'\nconst cp=require('child_process')\nconst go=cp.execSync\ngo('sf org list')\nJS",
    "ruby -e 'puts %x(sf org list)'", "perl -e 'print `sf org list`'",
])
def test_a_string_passed_to_a_process_launcher_is_checked_even_through_an_alias(w, command):
    assert not judge(w, command)[0]


@pytest.mark.parametrize("setting, receiver", [
    ("GIT_SSH_COMMAND", "git fetch"), ("GIT_EDITOR", "git commit"), ("GIT_PAGER", "git log"),
    ("PAGER", "man ls"), ("EDITOR", "crontab -e"), ("GIT_SEQUENCE_EDITOR", "git rebase -i HEAD~2"),
    ("GIT_EXTERNAL_DIFF", "git diff"),
])
def test_programs_in_the_environment_are_command_text(w, setting, receiver):
    for prefix in ("", "env "):
        assert not judge(w, f"{prefix}{setting}='sf org list' {receiver}")[0]
        assert judge(w, f"{prefix}{setting}='cat' {receiver}") == (True, "")


@pytest.mark.parametrize("command", [
    "uvx torque-salesforce deploy", "pipx run torque-salesforce deploy",
    "uv tool run --from torque-salesforce torque deploy", "uvx --python 3.12 torque-salesforce@latest org list",
    "uv tool run torque-salesforce deploy", "pipx run --spec=torque-salesforce torque org list",
    "python3 -m pipx run torque-salesforce org list", "env uvx torque-salesforce==2.0.0a27 deploy",
])
def test_the_distribution_name_still_selects_torque(w, command):
    assert not judge(w, command)[0]


@pytest.mark.parametrize("command", [
    "python3 -c 'print(\"sf org list is a command\")'",
    "python3 -c 'from subprocess import run as r; r(\"git status\".split())'",
    "echo 'GIT_EDITOR=sf org list'", "MSG='sf org list' git status", "GIT_PAGER='less -FRX' git log",
    "uvx ruff check project", "uv tool run --from ruff ruff check project --all",
    "pipx run torque-salesforce --help", "uvx torque-salesforce workflows list",
    "rg torque-salesforce project", "echo torque-salesforce deploy",
])
def test_messages_and_local_package_runs_stay_allowed(w, command):
    assert judge(w, command) == (True, "")


@pytest.mark.parametrize("args", [
    ". a.zip", "-Path . -DestinationPath a.zip", "-DestinationPath a.zip -LiteralPath .",
    "* a.zip", "-Path project,. -DestinationPath a.zip", "-Path $PWD -DestinationPath out.zip",
    "project -DestinationPath src/torque/archive.zip",
])
def test_compress_archive_checks_all_sources_and_its_output(w, args):
    assert not judge(w, "Compress-Archive " + args, tool="PowerShell")[0]


@pytest.mark.parametrize("args", [
    "project a.zip", "-Path project/* -DestinationPath a.zip -Force",
    "-DestinationPath a.zip -LiteralPath project/src", "-CompressionLevel Fastest project out.zip",
])
def test_compress_archive_of_project_files_is_scoped(w, args):
    assert judge(w, "Compress-Archive " + args, tool="PowerShell") == (True, "")


@pytest.mark.parametrize("command", [
    "python3 -c \"open('torque.py','w').write('')\"",
    "python3 - <<'PY'\nwith open('torque.py', mode='a') as f:\n    f.write('x')\nPY",
    "python -c 'from pathlib import Path; Path(\"src/torque/gate.py\").write_text(\"pass\")'",
    "python - <<'E'\nfrom pathlib import Path\np = Path('torque.py')\np.write_bytes(b'')\nE",
    "node -e \"require('fs').writeFileSync('src/torque/gate.py','')\"",
    "node - <<'JS'\nconst file='torque.py'\nrequire('fs').appendFileSync(file, 'text')\nJS",
    "cat <<'PY' | python3 -\nopen('usercustomize.py', 'wb').close()\nPY",
    "cat > build/a.py <<'E'\nopen('torque.py', 'w').close()\nE\npython build/a.py",
    "ruby -i -pe x torque.py", "ruby -pi.bak -e 'gsub(/x/,\"y\")' src/torque/gate.py",
    "ruby -e 'File.write(\"torque.py\", \"data\")'", "php -r 'file_put_contents(\"torque.py\", \"x\");'",
    "ex -sc '%s/x/y/g|x' src/torque/gate.py", "ex -s -c 'write torque.py' src/a.py",
    "vim -es -c 'wq' src/torque/gate.py",
])
def test_interpreter_and_editor_destinations(w, command):
    allowed, reason = judge(w, command, "project")
    assert not allowed and "writes a torque package" in reason, reason


@pytest.mark.parametrize("command", [
    "python3 -c \"print(open('torque.py').read())\"",
    "python3 -c \"open('build/out','w').write(open('torque.py','r').read())\"",
    "python3 - <<'PY'\nfrom pathlib import Path\nsrc=Path('torque.py')\ndst=Path('out')\ndst.write_text(src.read_text())\nPY",
    "python3 - <<'E'\nprint(\"open('torque.py', 'w')\")\nE",
    "node -e \"require('fs').readFileSync('src/torque/gate.py','utf8')\"",
    "node -e \"const fs=require('fs');fs.writeFileSync('build/out',fs.readFileSync('torque.py'))\"",
    "ruby -ne 'print' torque.py", "ruby -e 'puts File.read(\"torque.py\")'",
    "ex -sc '%p|q!' src/torque/gate.py", "ex -s -c 'write build/out' torque.py",
    "cat > notes.md <<'E'\nopen('torque.py','w').write('')\nE",
])
def test_code_reads_and_examples_are_separate_from_the_destination(w, command):
    assert judge(w, command, "project") == (True, "")


@pytest.mark.parametrize("command", [
    "for P in .venv/bin/python $V/bin/python; do $P -V; done",
    "for P in python3 $V/bin/python; do $P -m pytest; done",
    "for P in .venv/bin/python \"$V/bin/python\"; do ${P} -V; done",
    "for P in python3 $V/bin/python; do for f in a.py b.py; do $P -B \"$f\"; done; done",
])
def test_every_program_in_the_loop_has_a_known_basename(w, command):
    assert judge(w, command) == (True, "")


@pytest.mark.parametrize("command", [
    "for P in python3 $V/bin/$X; do $P -V; done", "for P in python3 $TOOL; do $P -V; done",
    "for P in python3 sf; do $P org list; done", "for P in python3 $V/bin/python; do $P -m torque deploy; done",
    "for P in python3 $V/bin/python; do $P -V; done; $P -V",
    "for P in python3 $V/bin/python; do P=$APP; $P -V; done",
])
def test_loop_names_are_checked_in_scope_only(w, command):
    assert not judge(w, command)[0]


@pytest.mark.parametrize("script", [
    "/start/w src/torque/gate.py", "/start/,/stop/w torque.py", "/warning/w usercustomize.py",
    "/source/s/first/last/w torque.py", "2s#src/source#build/result#iw torque.py",
])
def test_sed_addresses_and_substitution_fields_are_not_commands(w, script):
    assert not judge(w, f"sed -n '{script}' x")[0]


@pytest.mark.parametrize("command", [
    'ls | xargs -I{} rm -rf "$PWD/{}"', "find project -print0 | xargs --arg-file list -0 rm -f",
    "git ls-files project | xargs -a other-list rm -rf", "ls project | xargs -I{} rm ../{}",
])
def test_xargs_must_use_the_scoped_source_and_keep_a_fixed_directory(w, command):
    assert not judge(w, command)[0]


@pytest.mark.parametrize("command", [
    'python -c \'import os; os.open("torque.py", os.O_CREAT | os.O_WRONLY)\'',
    'python -c \'import os; os.remove("src/torque/gate.py")\'',
    'python3 -c \'from pathlib import Path; Path("torque.py").unlink()\'',
    'python3 -c \'from pathlib import Path; Path("torque.py").touch()\'',
    'python -c \'import shutil; shutil.copyfile("project/src/a.py", "torque.py")\'',
    'python -c \'import os; os.replace("tmp.py", "src/torque/gate.py")\'',
    "node -e \"require('fs').copyFileSync('src/a.py','torque.py')\"",
    "node -e \"require('fs').unlinkSync('src/torque/gate.py')\"",
    "node -e \"require('fs').renameSync('src/a.py','src/torque/gate.py')\"",
])
def test_file_creation_replacement_and_removal_inside_code(w, command):
    assert not judge(w, command)[0]


@pytest.mark.parametrize("command", [
    'python -c \'import os; os.open("torque.py", os.O_RDONLY)\'',
    'python -c \'import shutil; shutil.copyfile("torque.py", "build/copy.py")\'',
    "node -e \"require('fs').copyFileSync('torque.py','build/a.py')\"",
    "node -e \"require('fs').writeFileSync('build/output','torque.py')\"",
])
def test_code_inputs_and_payloads_can_name_the_package(w, command):
    assert judge(w, command) == (True, "")


@pytest.mark.parametrize("line", [
    "((x<<2))", "(( x << 2 ))", "((x=(1<<2)))", "((x=1<<((2))))", "echo ')'; ((x<<2))", "echo '('; ((x<<2))",
    "for ((i=1<<2;i;i--)); do :; done", "if ((a<<2)); then :; fi",
])
def test_a_shift_in_arithmetic_does_not_hide_the_lines_after_it(w, line):
    # The real shells run the second line. The 2 on a line of its own would end a here-document.
    assert not judge(w, line + "\nsf data query -q x -o p\n2\n")[0]
    assert judge(w, line + "\ncat > project/a.sh <<'E'\n((x<<2))\nE\necho done") == (True, "")


@pytest.mark.parametrize("command", [
    "cci flow run dev_org", "cci task run load --org p", "cci org browser p", "python -m cumulusci flow run x",
    "uvx --from cumulusci cci task run x", "pipx run cumulusci flow run x", "npx sfdmu run -p x",
    "vlocity packDeploy", "force login", "cd project && cci flow run dev_org", "bash -c 'cci flow run x'",
    "echo 'cci flow run x' | sh", "pipx install cumulusci; cci flow run x",
])
def test_other_salesforce_tools_reach_an_org_too(w, command):
    ok, why = judge(w, command)
    assert not ok and "can reach a Salesforce org" in why, why


@pytest.mark.parametrize("command", [
    "cci --help", "cci version", "cci task list", "cci flow info dev_org", "cci project init", "cci flow run --help",
    "pipx install cumulusci", "uv tool install cumulusci", "npm ls sfdmu", "which cci", "make force", "npm run force",
    "git push origin force", "git commit -m 'Run cci flow run dev_org by hand'", "grep -rn 'cci flow run' project",
    "cat > project/notes.md <<'E'\nCumulusCI 4: cci flow run dev_org\nE",
    "for u in https://example.org/tools/CumulusCI; do echo \"$u\"; done",
])
def test_a_tool_that_is_only_named_or_installed_passes(w, command):
    assert judge(w, command) == (True, "")


@pytest.mark.parametrize("line", ["0 3 * * * sf org list", "*/5 8-18 * * mon-fri sf org list", "@daily sf org list"])
def test_a_scheduled_line_is_a_command(w, line):
    for command in (f"echo '{line}' | crontab -", f"(crontab -l; echo '{line}') | crontab -",
                    f"{{ crontab -l; printf '%s\\n' '{line}'; }} | crontab"):
        assert not judge(w, command)[0], command
    assert judge(w, "echo '@daily npm --prefix project test' | crontab -") == (True, "")
    assert judge(w, "crontab -l | grep -v old | crontab -") == (True, "")


def test_text_saved_through_tee_is_checked_when_it_runs(w):
    for run in ("bash x.sh", ". ./x.sh"):
        assert not judge(w, f"echo 'sf org list' | tee x.sh >/dev/null && {run}")[0]
        assert judge(w, f"echo 'npm test' | tee x.sh >/dev/null && {run}") == (True, "")
