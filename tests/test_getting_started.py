"""docs/getting-started.md, walked from an empty folder: every command block runs in the page's order, in the folder
the page has reached, and the files the page shows are written where it says. The page once deployed a folder that no
step had created; a step that needs something the page did not make fails here.

Torque's own commands run for real. `sf` is a stand-in that knows only what the page asks of it: it creates a project
folder, refuses a deploy from a folder without one, and gives the deployed source back as the org would.
"""
import contextlib
import io
import json
import os
from pathlib import Path
import re
import shlex
import shutil
from types import SimpleNamespace
import xml.etree.ElementTree as ET

import pytest

from torque import cli
from torque.checks import deployed

PAGE = Path(__file__).resolve().parents[1] / "docs" / "getting-started.md"
NS = "http://soap.sforce.com/2006/04/metadata"
# Start of a command: why the walk does not run it. Each has its own tests.
NOT_WALKED = {"torque deploy": "the page's alternative to the sf deploy before it, with a recovery snapshot",
              "torque browser login": "waits for a browser tab"}


def steps(text):
    """(kind, value) in page order: ("run", command line) and ("write", (path, content))."""
    found = []
    for match in re.finditer(r"^```(sh|xml)\n(.*?)^```$", text, re.M | re.S):
        if match.group(1) == "sh":
            found += [("run", line) for line in match.group(2).splitlines() if line.strip()]
        else:
            # The paragraph above an XML block ends with the file's path in backticks.
            path = re.findall(r"`([^`]+\.xml)`", text[:match.start()].rstrip().rsplit("\n\n", 1)[-1])[-1]
            found.append(("write", (path, match.group(2))))
    return found


class StandInSf:
    """The Salesforce CLI and one org, as far as this page needs them."""

    def __init__(self):
        self.source, self.calls = None, []

    def __call__(self, argv, **_):
        words = [str(word) for word in argv][1:]
        self.calls.append(words)
        done = lambda code, value: SimpleNamespace(returncode=code, stdout=json.dumps(value), stderr="")
        if words[:3] == ["template", "generate", "project"]:
            root = Path(words[words.index("--name") + 1])
            (root / "force-app" / "main" / "default").mkdir(parents=True)
            (root / "sfdx-project.json").write_text(json.dumps(
                {"packageDirectories": [{"path": "force-app", "default": True}], "sourceApiVersion": "66.0"}))
            return done(0, {"status": 0})
        assert words[words.index("--target-org") + 1] == "sample-sandbox", words
        if words[:3] == ["project", "deploy", "start"]:
            source = Path(words[words.index("--source-dir") + 1])
            if not Path("sfdx-project.json").is_file() or not source.is_dir():
                return done(1, {"status": 1, "name": "InvalidProjectWorkspaceError"})
            files = [self.component(path) for path in sorted(source.rglob("*-meta.xml"))]
            if not files:
                return done(1, {"status": 1, "name": "NothingToDeploy"})
            if "--dry-run" not in words:
                self.source = source.resolve()
            return done(0, {"status": 0, "result": {
                "id": "0Af000000000009AAA", "status": "Succeeded", "success": True, "done": True,
                "checkOnly": "--dry-run" in words, "numberComponentErrors": 0, "numberComponentsDeployed": len(files),
                "numberComponentsTotal": len(files), "files": [{**item, "state": "Created"} for item in files]}})
        if words[:3] == ["project", "retrieve", "start"]:
            self.retrieve(Path(words[words.index("--target-metadata-dir") + 1]) / "unpackaged")
            return done(0, {"status": 0, "result": {"done": True, "success": True, "status": "Succeeded", "messages": []}})
        if words[:2] == ["data", "query"] and "FROM FieldPermissions" in words[words.index("--query") + 1]:
            rows = [{"Field": "Account.Tier__c", "PermissionsRead": True, "PermissionsEdit": True,
                     "Parent": {"Name": "Membership_Staff", "IsOwnedByProfile": False}}]
            return done(0, {"status": 0, "result": {"records": rows, "totalSize": 1, "done": True}})
        raise AssertionError(f"the stand-in does not know: sf {' '.join(words)}")

    @staticmethod
    def component(path):
        kind = ET.parse(path).getroot().tag.split("}")[1]
        name = path.name.split(".")[0]
        return {"type": kind, "fullName": f"{path.parents[1].name}.{name}" if kind == "CustomField" else name,
                "filePath": str(path.resolve())}

    def retrieve(self, out):
        for path in self.source.rglob("*-meta.xml"):
            text = path.read_text(encoding="utf-8")
            if path.name.endswith(".permissionset-meta.xml"):
                (out / "permissionsets").mkdir(parents=True)
                (out / "permissionsets" / path.name.replace("-meta.xml", "")).write_text(text, encoding="utf-8")
            else:
                field = re.search(r"<CustomField[^>]*>(.*)</CustomField>", text, re.S).group(1)
                (out / "objects").mkdir(parents=True)
                (out / "objects" / f"{path.parents[1].name}.object").write_text(
                    f'<?xml version="1.0" encoding="UTF-8"?>\n<CustomObject xmlns="{NS}">\n<fields>{field}</fields>\n'
                    "</CustomObject>\n", encoding="utf-8")


def walk(text, start, monkeypatch):
    """Run the page's steps from `start`. Returns [(command, exit code, output)], or stops at the first failure."""
    sf, ran = StandInSf(), []
    monkeypatch.setattr(deployed, "run_tool", sf)
    monkeypatch.setattr("jsc_advisory.sf.run_tool", sf)
    monkeypatch.setattr("torque.host_checks._sf", lambda run: {"resolves": True, "path": "sf", "json_clean": True,
                                                               "update_notice": False, "detail": ""})
    found = cli.shutil.which
    monkeypatch.setattr(cli.shutil, "which", lambda name, *more, **named: "sf" if name == "sf" else found(name, *more, **named))
    monkeypatch.chdir(start)
    for kind, value in steps(text):
        if kind == "write":
            path = Path(value[0])
            assert Path("sfdx-project.json").is_file(), f"{value[0]} is written outside a project: {Path.cwd()}"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(value[1], encoding="utf-8")
            continue
        words = shlex.split(value)
        target = words[words.index(">") + 1] if ">" in words else None
        words = words[:words.index(">")] if target else words
        if any(value.startswith(name) for name in NOT_WALKED):
            continue
        if words[0] == "cd":
            os.chdir(words[1])
            continue
        out, err = io.StringIO(), io.StringIO()
        if words[0] == "sf":
            done = sf(words)
            code, printed = done.returncode, done.stdout
        else:
            assert words[0] == "torque", value
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = cli.main(words[1:])
            printed = out.getvalue()
        if target:
            Path(target).write_text(printed, encoding="utf-8")
        ran.append((value, code, printed + err.getvalue()))
        if code:
            break
    return ran


def test_the_page_works_from_an_empty_folder(tmp_path, monkeypatch):
    start = tmp_path / "torque"
    start.mkdir()
    ran = walk(PAGE.read_text(encoding="utf-8"), start, monkeypatch)
    command, code, output = ran[-1]
    assert code == 0, (command, output[-1500:])
    said = {command: output for command, _, output in ran}
    assert command.startswith("torque handoff"), command                       # the last step was reached
    metadata = next(text for name, text in said.items() if name.startswith("torque check metadata"))
    assert "2 component(s)" in metadata and "No findings in scope." in metadata, metadata   # the page's files pass
    landed = next(text for name, text in said.items() if name.startswith("torque check deployed"))
    assert ": 2 same, 0 submitted" in landed.replace("as submitted", "submitted") and " 0 different, " in landed, landed
    assert "Membership_Staff" in landed, landed


@pytest.mark.parametrize("immediate", [False, True])
def test_recovery_deploy_example_feeds_the_same_check(tmp_path, monkeypatch, capsys, immediate):
    from jsc_revert import org_detect, snapshot_pre
    from jsc_revert.wrappers import _common as common

    start = tmp_path / "acme project"
    start.mkdir()
    setup, section = PAGE.read_text(encoding="utf-8").split("## 5.", 1)
    assert walk(setup, start, monkeypatch)[-1][1] == 0
    commands = [shlex.split(value) for kind, value in steps(section.split("## 6.", 1)[0]) if kind == "run"]
    check = next(cmd for cmd in commands if cmd[:3] == ["torque", "check", "deployed"])
    deploy = next(cmd for cmd in commands if cmd[:2] == ["torque", "deploy"])
    sf = StandInSf()
    final = json.loads(Path("dry-run.json").read_bytes())
    final["result"]["checkOnly"] = False
    job = final["result"]["id"]

    def respond(command, **kwargs):
        assert command[command.index("--target-org") + 1] == "sample-sandbox"
        if command[1:4] == ["project", "deploy", "start"]:
            assert "--async" in command
            assert {"CustomField:Account.Tier__c", "PermissionSet:Membership_Staff"} <= set(command)
            if not immediate:
                return 0, json.dumps({"result": {"id": job, "status": "Pending"}}), ""
        else:
            assert command[1:4] == ["project", "deploy", "report"] and job in command
        sf.source = Path("force-app").resolve()
        return 0, json.dumps(final), ""

    def retrieve(command, *, cwd, **kwargs):
        assert command[1:4] == ["project", "retrieve", "start"]
        if sf.source is None:
            files = [{"type": item["type"], "fullName": item["fullName"], "state": "Failed",
                      "error": f"Entity of type '{item['type']}' named '{item['fullName']}' cannot be found"}
                     for item in final["result"]["files"]]
        else:
            root = shutil.copytree(sf.source / "main" / "default", Path(cwd) / "retrieved")
            files = [{**sf.component(path), "state": "Created"} for path in root.rglob("*-meta.xml")]
        return SimpleNamespace(returncode=0, stdout=json.dumps({"result": {"status": "Succeeded", "files": files}}))

    org = org_detect.OrgInfo("sample-sandbox", "00D000000000001EAA", "00D000000000001", False,
                             "https://example.com", "https://example.com", "sandbox")
    monkeypatch.setenv("TORQUE_ORG_LOCK_DIR", str(tmp_path / "locks"))
    monkeypatch.setattr(org_detect, "resolve_org", lambda *a, **kw: org)
    monkeypatch.setattr(common.mf, "get_sf_cli_version", lambda: "offline")
    monkeypatch.setattr(common, "auto_enqueue_if_pending", lambda *a: None)
    monkeypatch.setattr(common, "run_sf_subprocess", respond)
    monkeypatch.setattr(snapshot_pre.tool_launch, "run", retrieve)
    monkeypatch.setattr(deployed, "run_tool", sf)
    assert cli.main(deploy[1:]) == 0
    folder = Path(re.search(r"captured at (.+)", capsys.readouterr().err)[1])
    snapshot = json.loads((folder / "manifest.json").read_bytes())
    assert snapshot["revert_capabilities"]["automatic_revertible"] is False
    assert {row["fullName"] for row in snapshot["payload"]["after_state"] if row["state"] == "present"
            and row["checksum"]} == {"Account.Tier__c", "Membership_Staff"}
    assert (folder / "deploy-report.json").exists() == (not immediate)
    assert commands[-1] == deploy        # nothing else to run: the check reads the file Torque saved
    saved = folder / ("underlying-result.json" if immediate else "deploy-report.json")
    assert saved.name in section
    check = [str(saved) if word == "deploy.json" else word for word in check]
    assert cli.main(check[1:]) == 0
    assert "2 same" in capsys.readouterr().out


def test_a_missing_step_stops_the_walk(tmp_path, monkeypatch):
    text = PAGE.read_text(encoding="utf-8")
    without = re.sub(r"^sf template generate project .*\n", "", text, flags=re.M)
    assert without != text
    try:
        ran = walk(without, tmp_path, monkeypatch)
    except (AssertionError, OSError):
        return                                                                   # the next step had no project
    assert ran[-1][1] != 0


def test_what_the_walk_leaves_out_is_on_the_page():
    lines = [value for kind, value in steps(PAGE.read_text(encoding="utf-8")) if kind == "run"]
    assert all(any(line.startswith(name) for line in lines) for name in NOT_WALKED)
