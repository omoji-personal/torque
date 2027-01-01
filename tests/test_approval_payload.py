"""An approval covers the files its command sends: one that was changed, added or swapped after the review is refused.
How the CLI reads each option was checked in the source of Salesforce CLI 2.161.16 (plugin-api, plugin-agent,
plugin-org, source-deploy-retrieve)."""
import io
import json
import os
import signal

import pytest

from test_approval import CONFIG, ORGS, YES, setup  # noqa: F401  (setup is a fixture)
from torque import approval, workspace as ws

REST = "sf api request rest /services/data/v66.0/sobjects/Account/001 --method PATCH"
SOURCE = "sf project deploy start --source-dir force-app/main/default/flows"
REPLACE = {"packageDirectories": [{"path": "force-app"}],
           "replacements": [{"filename": "force-app/x.cls", "stringToReplace": "KEY", "replaceWithFile": "keys/key.txt"}]}
UPLOAD = json.dumps({"body": {"mode": "formdata", "formdata": [{"key": "f", "type": "file", "src": "photo.png"}]}})


SRC = "force-app/main/default/"
DEPLOY = "sf project deploy start -d " + SRC
PLAN = json.dumps([{"sobject": "Contact", "files": ["a.json"]}])
PACKAGES = json.dumps({"packageDirectories": [
    {"path": "force-app", "package": "Core", "definitionFile": "config/core.json",
     "unpackagedMetadata": {"path": "more"}}, {"path": "other", "package": "Extra"}],
    "packageAliases": {"Core": "0Ho000000000001AAA"}})
VERSION = "sf package version create --package Core --target-dev-hub acme-sbx"


def approve(setup, command, files, folder=""):
    root, cid, _before, project = setup
    project = project / folder
    project.mkdir(exist_ok=True)
    for name, text in files.items():
        (project / name).parent.mkdir(parents=True, exist_ok=True)
        (project / name).write_text(text, encoding="utf-8")
    argv = command.split() + ([] if "--target-dev-hub" in command else ["--target-org", "acme-sbx"])
    req = approval.create_request(root, "Acme", cid, "acme-sbx", argv=argv, resolve=ORGS.get, cwd=project)
    approval.grant(root, "Acme", req["id"], presence=YES, confirm=lambda: True, out=io.StringIO(), resolve=ORGS.get)
    return lambda: approval.consume(root, "Acme", approval.call_key_for_command(req["command"]), "acme-sbx",
                                    config=CONFIG, cwd=req["cwd"])


CHANGED = [
    (REST + " --body @body.json", {"body.json": "{}"}, "body.json"),
    (REST + " --body=@body.json", {"body.json": "{}"}, "body.json"),
    (REST + " -b @body.json", {"body.json": "{}"}, "body.json"),
    (REST + " --file req.json", {"req.json": UPLOAD, "photo.png": "1"}, "photo.png"),
    ("sf api request graphql --body q.txt", {"q.txt": "mutation {a}"}, "q.txt"),
    ("sf org create sandbox --definition-file def.json", {"def.json": "{}"}, "def.json"),
    ("sf org create user -f def.json", {"def.json": "{}"}, "def.json"),
    ("sf agent create --spec spec.yaml --api-name x", {"spec.yaml": "a: 1"}, "spec.yaml"),
    ("sf agent publish authoring-bundle --api-name X", {"force-app/main/default/aiAuthoringBundles/X/X.agent": "a"},
     "force-app/main/default/aiAuthoringBundles/X/X.agent"),
    ("sf ui-bundle upload --bundle-dir site", {"site/index.html": "a"}, "site/index.html"),
    ("sf some future-topic do-thing --new-option thing.txt", {"thing.txt": "a"}, "thing.txt"),
    ("sf data import tree --files a.json,b.json", {"a.json": "[]", "b.json": "[]"}, "b.json"),
    (SOURCE, {}, "sfdx-project.json"),
    (SOURCE, {".forceignore": ""}, ".forceignore"),
    (SOURCE, {"sfdx-project.json": json.dumps(REPLACE), "keys/key.txt": "1"}, "keys/key.txt"),
    ("sf project deploy start -m Flow:Other", {"sfdx-project.json": json.dumps(REPLACE), "keys/key.txt": "1"},
     "keys/key.txt"),
    ("torque deploy --source-dir force-app", {".forceignore": ""}, ".forceignore"),
    # a component is sent whole, whichever of its files the command names
    (DEPLOY + "classes/A.cls", {SRC + "classes/A.cls": "a", SRC + "classes/A.cls-meta.xml": "a"},
     SRC + "classes/A.cls-meta.xml"),
    (DEPLOY + "classes/A.cls-meta.xml", {SRC + "classes/A.cls": "a", SRC + "classes/A.cls-meta.xml": "a"},
     SRC + "classes/A.cls"),
    (DEPLOY + "lwc/foo/foo.js", {SRC + "lwc/foo/foo.js": "a", SRC + "lwc/foo/foo.html": "a"}, SRC + "lwc/foo/foo.html"),
    (DEPLOY + "staticresources/site", {SRC + "staticresources/site/a.css": "a",
                                       SRC + "staticresources/site.resource-meta.xml": "a"},
     SRC + "staticresources/site.resource-meta.xml"),
    (DEPLOY + "staticresources/site/a.css", {SRC + "staticresources/site/a.css": "a",
                                             SRC + "staticresources/site/b.css": "a"}, SRC + "staticresources/site/b.css"),
    (DEPLOY + "staticresources/site.js", {SRC + "staticresources/site.js": "a",
                                          SRC + "staticresources/site.resource-meta.xml": "a"},
     SRC + "staticresources/site.resource-meta.xml"),
    (DEPLOY + "objects/Account/Account.object-meta.xml",
     {SRC + "objects/Account/Account.object-meta.xml": "a", SRC + "objects/Account/fields/X__c.field-meta.xml": "a"},
     SRC + "objects/Account/fields/X__c.field-meta.xml"),
    # the object's own file goes along with one of its fields
    *((f"sf project deploy start {selector}", {SRC + "objects/X__c/X__c.object-meta.xml": "a",
                                               SRC + "objects/X__c/fields/Y__c.field-meta.xml": "a"},
       SRC + "objects/X__c/X__c.object-meta.xml")
      for selector in ("-m CustomField:X__c.Y__c", "-d " + SRC + "objects/X__c/fields",
                       "-d " + SRC + "objects/X__c/fields/Y__c.field-meta.xml")),
    ("sf project deploy start -m BotVersion:B.v1", {SRC + "bots/B/B.bot-meta.xml": "a", SRC + "bots/B/v1.botVersion-meta.xml": "a"},
     SRC + "bots/B/B.bot-meta.xml"),
    ("sf project deploy start -m DigitalExperience:site/s.view/home",
     {SRC + "digitalExperiences/site/s/s.digitalExperience-meta.xml": "a",
      SRC + "digitalExperiences/site/s/view/home/content.json": "a"}, SRC + "digitalExperiences/site/s/view/home/content.json"),
    (DEPLOY + "lightningTypes/lt/schema.json", {SRC + "lightningTypes/lt/schema.json": "a",
                                                SRC + "lightningTypes/lt/web/renderer.json": "a"},
     SRC + "lightningTypes/lt/web/renderer.json"),
    ("sf project deploy start -m Agent:MyAgent",
     {SRC + "bots/MyAgent/MyAgent.bot-meta.xml": "a", SRC + "genAiPlannerBundles/MyAgent_v1/x.genAiPlannerBundle": "a"},
     SRC + "genAiPlannerBundles/MyAgent_v1/x.genAiPlannerBundle"),
    ("sf agent preview start --authoring-bundle X --use-live-actions", {SRC + "aiAuthoringBundles/X/X.agent": "a"},
     SRC + "aiAuthoringBundles/X/X.agent"),
    # the same commands in the orders and spellings the CLI also takes
    ("sf data tree import -p plan.json", {"plan.json": PLAN, "a.json": "{}"}, "a.json"),
    ("sfdx force:data:tree:import -p plan.json", {"plan.json": PLAN, "a.json": "{}"}, "a.json"),
    ("torque data import --pla plan.json --workspace . --client Acme", {"plan.json": PLAN, "a.json": "{}"}, "a.json"),
    ("sf rest request api /services/data --method POST --file req.json", {"req.json": UPLOAD, "photo.png": "1"},
     "photo.png"),
    ("sf deploy metadata", {}, SRC + "flows/Other.flow-meta.xml"),
    ("sf start deploy project", {}, SRC + "flows/Other.flow-meta.xml"),
    # a package version takes its own folder, what its entry in the project names, and every folder's profiles
    *((VERSION, {"sfdx-project.json": PACKAGES, "config/core.json": "{}", "more/x.cls": "a",
                 "other/main/profiles/Admin.profile-meta.xml": "a"}, name)
      for name in (SRC + "flows/Other.flow-meta.xml", "config/core.json", "more/x.cls",
                   "other/main/profiles/Admin.profile-meta.xml", "sfdx-project.json")),
]
ADDED = [
    ("sf api request graphql --body later.txt", "later.txt"),      # sent as text until a file of that name exists
    ("sf some future-topic do-thing --new-option later.txt", "later.txt"),
    (SOURCE, ".forceignore"),
    (SOURCE, "force-app/main/.forceignore"),                        # the nearest one above the source folder counts
    ("sf project deploy start -m Flow:Other", "force-app/.forceignore"),
]


@pytest.mark.parametrize("command,files,changed", CHANGED)
def test_a_file_changed_after_the_approval_refuses_it(setup, command, files, changed):
    use = approve(setup, command, files)
    path = setup[3] / changed
    path.write_text(path.read_text(encoding="utf-8") + " ", encoding="utf-8")
    ok, why = use()
    assert not ok and "changed" in why


@pytest.mark.parametrize("command,files,changed", CHANGED)
def test_the_same_command_with_nothing_changed_is_used(setup, command, files, changed):
    assert approve(setup, command, files)()[0]


@pytest.mark.parametrize("command,added", ADDED)
def test_a_file_added_after_the_approval_refuses_it(setup, command, added):
    use = approve(setup, command, {})
    (setup[3] / added).write_text("x", encoding="utf-8")
    ok, why = use()
    assert not ok and "changed" in why


@pytest.mark.parametrize("option", ["--flags-dir more", "--flags-dir=more"])
def test_a_write_whose_options_come_from_a_folder_is_not_approved(setup, option):
    with pytest.raises(ws.WorkspaceError, match="--flags-dir"):
        approve(setup, "sf project deploy start -m Flow:Other " + option, {"more/metadata": "Flow:Other"})


def test_a_body_file_that_is_missing_is_named_at_the_request(setup):
    with pytest.raises(ws.WorkspaceError, match="absent.json does not exist"):
        approve(setup, REST + " --body @absent.json", {})


def test_a_missing_file_does_not_hide_a_missing_component(tmp_path):
    (tmp_path / "force-app").mkdir()
    (tmp_path / "sfdx-project.json").write_text(
        json.dumps({"packageDirectories": [{"path": "force-app"}]}), encoding="utf-8")
    argv = "sf project deploy start -m Flow:Acme --post-destructive-changes absent.xml".split()
    problems = approval.payload_problems(argv, tmp_path)
    assert any("absent.xml does not exist" in s for s in problems)
    assert any("Flow:Acme has no file" in s for s in problems)


@pytest.mark.parametrize("command,changed", [
    ("sf data update record -s Account -i 001000000000001AAA -v Name=A", "data/notes.txt"),    # a command word
    ("sf project deploy start -m Flow:Other --results-dir out", "out/results.json"),            # where it writes
    ("sf data update record -s Account -i 001000000000001AAA -v Name=A", "acme-sbx/notes.txt"),  # the org's alias
    ("sf data update record -s Account -i 001000000000001AAA -v Name=A", "sfdx-project.json"),   # not read by it
    ("torque data update --sobject Account --record-id 001000000000001AAA --values Name=A --workspace . --client Acme",
     "notes.txt"),                                                                              # its workspace
    ("sf org create sandbox --name Sales --definition-file def.json", "Sales/notes.txt"),       # a name
    ("sf data update record -s Account -i 001000000000001AAA -v Tags__c=x,docs", "docs/notes.txt"),   # a value
    ("sf agent publish authoring-bundle --api-name X", SRC + "flows/Other.flow-meta.xml"),      # another component
    ("sf agent publish authoring-bundle --api-name X", ".DS_Store"),
    (VERSION, "other/main/x.cls"),                                                              # another package
])
def test_a_file_the_command_does_not_send_can_change(setup, command, changed):
    use = approve(setup, command, {changed: "1", "def.json": "{}", SRC + "aiAuthoringBundles/X/X.agent": "a",
                                   **({"sfdx-project.json": PACKAGES} if command == VERSION else {})})
    (setup[3] / changed).write_text("2", encoding="utf-8")
    assert use()[0]


@pytest.mark.parametrize("command", [REST + " --body @../b.json", "sf api request graphql --body ../b.json",
                                     "sf org create sandbox --definition-file ../b.json"])
def test_a_delegated_approver_reads_none_of_them_outside_the_working_folder(setup, command):
    (setup[3].parent / "b.json").write_text("{}", encoding="utf-8")
    argv = [*command.split(), "--target-org", "acme-sbx"]
    assert "outside the working folder" in approval.payload_root_problems(argv, setup[3])[0]


def test_a_replacement_file_outside_the_working_folder_is_refused_for_a_delegated_approver(setup):
    outside = {"packageDirectories": [{"path": "force-app"}],
               "replacements": [{"glob": "**/*", "stringToReplace": "K", "replaceWithFile": "../key.txt"}]}
    (setup[3].parent / "key.txt").write_text("k", encoding="utf-8")
    (setup[3] / "sfdx-project.json").write_text(json.dumps(outside), encoding="utf-8")
    [problem] = approval.payload_root_problems(SOURCE.split(), setup[3])
    assert "key.txt" in problem and "outside the working folder" in problem


@pytest.mark.parametrize("command", ["sf project deploy start", "sf project deploy start -m Flow:Other"])
def test_a_command_run_below_the_project_covers_the_projects_source(setup, command):
    use = approve(setup, command, {}, folder="docs")
    (setup[3] / SRC / "flows" / "Other.flow-meta.xml").write_text("<Flow>other</Flow>", encoding="utf-8")
    ok, why = use()
    assert not ok and "changed" in why


@pytest.mark.parametrize("command", ["sf agent publish authoring-bundle --api-name X", VERSION])
def test_a_large_project_can_still_publish(setup, command):
    many = setup[3] / "force-app" / "main" / "default" / "classes"
    many.mkdir()
    for n in range(approval.PAYLOAD_FILE_CAP + 1):
        (many / f"C{n}.cls").write_text("x", encoding="utf-8")
    assert approve(setup, command, {SRC + "aiAuthoringBundles/X/X.agent": "a", "sfdx-project.json": PACKAGES,
                                    "config/core.json": "{}", "more/x.cls": "a"})()[0]


def test_a_command_torque_has_no_route_for_is_not_sent_to_one(setup, monkeypatch):
    monkeypatch.setattr(approval, "PAYLOAD_FILE_CAP", 1)
    bundle = {SRC + "aiAuthoringBundles/X/X.agent": "a", SRC + "aiAuthoringBundles/X/X.bundle-meta.xml": "a"}
    with pytest.raises(ws.WorkspaceError, match="the consultant runs it in their own terminal"):
        approve(setup, "sf agent publish authoring-bundle --api-name X", bundle)
    with pytest.raises(ws.WorkspaceError, match="torque deploy"):
        approve(setup, SOURCE, {})


def test_an_agent_that_is_not_in_the_project_is_named_at_the_request(setup):
    with pytest.raises(ws.WorkspaceError, match="AiAuthoringBundle:Absent has no file"):
        approve(setup, "sf agent publish authoring-bundle --api-name Absent", {})


@pytest.mark.parametrize("command,files,reason", [
    ("sf project:deploy:start -m Flow:Other", {}, "sf project deploy start"),
    ("sf data:import:tree -p plan.json", {"plan.json": PLAN, "a.json": "{}"}, "sf data import tree"),
    ("sf project deploy quick --use-most-recent", {}, "--job-id"),
    ("sf project deploy quick -r", {}, "--job-id"),
    ("sf data import tree --plan plan.json", {"plan.json": "[{,"}, "plan.json"),
    (REST + " --file req.json", {"req.json": "{'body'"}, "req.json"),
])
def test_a_command_whose_effect_cannot_be_read_is_not_approved(setup, command, files, reason):
    with pytest.raises(ws.WorkspaceError, match=reason):
        approve(setup, command, files)


def test_a_plan_is_read_as_the_cli_reads_it(setup):
    """Node replaces a byte that is not UTF-8 and goes on, so the files the plan names are still sent."""
    (setup[3] / "plan.json").write_bytes(PLAN.replace("Contact", "Cont\u00e9").encode("latin-1"))
    assert approval._json(setup[3] / "plan.json")[0]["sobject"] == "Cont\ufffd"
    use = approve(setup, "sf data import tree --plan plan.json", {"a.json": "{}"})
    (setup[3] / "a.json").write_text("[]", encoding="utf-8")
    assert not use()[0]


@pytest.fixture
def no_waiting():
    def late(*_):
        raise AssertionError("still waiting for a file that is not a regular one")
    before = signal.signal(signal.SIGALRM, late)
    signal.alarm(10)
    yield
    signal.alarm(0)
    signal.signal(signal.SIGALRM, before)


posix_only = pytest.mark.skipif(os.name == "nt", reason="named pipes and /dev are POSIX")


@posix_only
@pytest.mark.parametrize("command,pipe", [
    (SOURCE, ".forceignore"), (SOURCE, "sfdx-project.json"), (SOURCE, SRC + "flows/New.flow-meta.xml"),
    (REST + " --file req.json", "req.json"), ("sf data import tree --plan plan.json", "plan.json"),
    (REST + " --body @body.json", "body.json")])
def test_a_pipe_is_refused_and_never_read(setup, no_waiting, command, pipe):
    path = setup[3] / pipe
    path.unlink(missing_ok=True)
    os.mkfifo(path)
    with pytest.raises(ws.WorkspaceError, match="not a regular file"):
        approve(setup, command, {})
    assert approval.payload_root_problems(command.split(), setup[3]) is not None


# The device is the empty one, never an endless one such as /dev/zero: code that read that would fill the machine's
# memory before the test could fail, and no alarm interrupts such a read.
@posix_only
@pytest.mark.parametrize("target", ["/dev/null", "pipe"])
def test_a_replacement_that_is_not_a_regular_file_is_refused(setup, no_waiting, target):
    os.mkfifo(setup[3] / "pipe")
    config = {**REPLACE, "replacements": [{**REPLACE["replacements"][0], "replaceWithFile": target}]}
    with pytest.raises(ws.WorkspaceError, match="not a regular file"):
        approve(setup, SOURCE, {"sfdx-project.json": json.dumps(config)})


def test_an_approval_reads_a_linked_forceignore(setup):
    (setup[3] / "shared-ignore").write_text("a", encoding="utf-8")
    (setup[3] / ".forceignore").symlink_to("shared-ignore")
    assert approve(setup, SOURCE, {})()[0]
    use = approve(setup, SOURCE, {})
    (setup[3] / "shared-ignore").write_text("b", encoding="utf-8")
    assert not use()[0]


def test_a_delegated_approver_is_not_led_outside_by_a_package_folder(setup):
    outside = setup[3].parent / "outside"
    outside.mkdir()
    (outside / ".forceignore").write_text("", encoding="utf-8")
    (setup[3] / "linked").symlink_to(outside, target_is_directory=True)
    (setup[3] / "sfdx-project.json").write_text(
        json.dumps({"packageDirectories": [{"path": "force-app"}, {"path": "linked"}]}), encoding="utf-8")
    [problem] = approval.payload_root_problems(SOURCE.split(), setup[3])
    assert "linked" in problem and "outside the working folder" in problem


def test_a_delegated_approver_is_told_where_to_run_a_deploy(setup):
    folder = setup[3] / "force-app" / "main" / "default"
    [problem] = approval.payload_root_problems("sf project deploy start -d flows".split(), folder)
    assert "run the command from the project's own folder" in problem


# -- the third review: more parts of one component, big folders, odd names -----------------------------------------
BOT = {SRC + "bots/B/B.bot-meta.xml": "a", SRC + "bots/B/v1.botVersion-meta.xml": "a",
       SRC + "bots/B/v2.botVersion-meta.xml": "a"}
LABELS = {SRC + "labels/CustomLabels.labels-meta.xml": "a", SRC + "classes/L.cls": "a", SRC + "classes/L.cls-meta.xml": "a"}
MANIFEST = "<Package><types><members>L</members><name>customlabel</name></types></Package>"
MORE_CHANGED = [
    ("sf project deploy start -m BotVersion:B.v1", BOT, SRC + "bots/B/v2.botVersion-meta.xml"),
    ("sf project deploy start -m PermissionSet:PS", {SRC + "permissionsets/PS/PS.permissionset-meta.xml": "a",
                                                     SRC + "permissionsets/PS/objectSettings/A.objectSettings-meta.xml": "a"},
     SRC + "permissionsets/PS/objectSettings/A.objectSettings-meta.xml"),
    ("sf project deploy start -m customlabel:L", LABELS, SRC + "labels/CustomLabels.labels-meta.xml"),
    ("sf project deploy start -x package.xml", {**LABELS, "package.xml": MANIFEST},
     SRC + "labels/CustomLabels.labels-meta.xml"),
    ("sf project deploy start -m workflowrule:Account.R", {SRC + "workflows/Account.workflow-meta.xml": "a",
                                                           SRC + "classes/R.cls": "a"},
     SRC + "workflows/Account.workflow-meta.xml"),
    *[(DEPLOY + "objects/crm/O__c/" + one, {SRC + "objects/crm/O__c/O__c.object-meta.xml": "a",
                                           SRC + "objects/crm/O__c/fields/F__c.field-meta.xml": "a"},
       SRC + "objects/crm/O__c/" + other) for one, other in (
        ("O__c.object-meta.xml", "fields/F__c.field-meta.xml"), ("fields/F__c.field-meta.xml", "O__c.object-meta.xml"))],
    (DEPLOY + "documents/F/D.png", {SRC + "documents/F/D.png": "a", SRC + "documents/F/D.document-meta.xml": "a"},
     SRC + "documents/F/D.document-meta.xml"),
    *[(DEPLOY + f"{folder}/X/one.json", {SRC + f"{folder}/X/one.json": "a", SRC + f"{folder}/X/two.json": "a"},
       SRC + f"{folder}/X/two.json") for folder in (
        "contentTypes", "appTemplates", "computeApps", "integArtifactDefs", "experiencePropertyTypeBundles",
        "aiAgentDefinitionVersions", "uiWidgets")],
]


@pytest.mark.parametrize("command,files,changed", MORE_CHANGED)
def test_another_part_of_the_component_changed_after_the_approval(setup, command, files, changed):
    use = approve(setup, command, files)
    (setup[3] / changed).write_text("changed", encoding="utf-8")
    allowed, reason = use()
    assert not allowed and "changed" in reason, (allowed, reason)


@pytest.mark.parametrize("value,decoy", [("a.json, b.json", " b.json"), ("a.json,b.json ", "b.json "), (" b.json", " b.json")])
def test_a_list_of_files_is_read_as_the_cli_reads_it(setup, value, decoy):
    """The CLI trims each piece: `--files "a.json, b.json"` sends b.json, whatever else has a like name."""
    root, cid, _before, project = setup
    for name in ("a.json", "b.json", decoy):
        (project / name).write_text("[]", encoding="utf-8")
    argv = ["sf", "data", "import", "tree", "--files", value, "--target-org", "acme-sbx"]
    before = approval.payload_digest(argv, project)[0]
    assert approval.payload_problems(argv, project) == []
    (project / "b.json").write_text("[1]", encoding="utf-8")
    assert approval.payload_digest(argv, project)[0] != before


def test_a_forceignore_above_the_project_is_covered_when_the_project_has_none(setup):
    project = setup[3]
    (project / "force-app/main/default/flows").mkdir(parents=True, exist_ok=True)
    (project / "force-app/main/default/flows/F.flow-meta.xml").write_text("a", encoding="utf-8")
    above = project.parent / ".forceignore"
    above.write_text("", encoding="utf-8")
    argv = SOURCE.split()
    before = approval.payload_digest(argv, project)[0]
    above.write_text("**/F.flow-meta.xml", encoding="utf-8")
    assert approval.payload_digest(argv, project)[0] != before
    (project / ".forceignore").write_text("", encoding="utf-8")          # now the nearer one decides
    before = approval.payload_digest(argv, project)[0]
    above.write_text("", encoding="utf-8")
    assert approval.payload_digest(argv, project)[0] == before


def _write(folder, names):
    for name in names:
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text("x", encoding="utf-8")


def test_naming_many_files_of_one_folder_reads_that_folder_once(setup, monkeypatch):
    project = setup[3]
    parts = [SRC + f"staticresources/app/f{i}.js" for i in range(120)]
    sets = [SRC + f"permissionsets/P{i}.permissionset-meta.xml" for i in range(120)]
    _write(project, [*parts, *sets, SRC + "staticresources/app/extra.js"])
    reads = []
    for name in ("scandir", "listdir"):
        real = getattr(os, name)
        monkeypatch.setattr(os, name, lambda path=".", real=real: (reads.append(str(path)), real(path))[1])
    argv = ["sf", "project", "deploy", "start", "-d", *parts, *sets, "--target-org", "acme-sbx"]
    files = approval.payload_files(argv, project)
    assert files is not None and len(files) == len(set(files)) and {project / name for name in (*parts, *sets)} <= set(files)
    assert project / SRC / "staticresources/app/extra.js" in files
    assert reads.count(str(project / SRC / "staticresources" / "app")) <= 1
    assert reads.count(str(project / SRC / "permissionsets")) <= 1


def test_a_package_version_up_to_its_stated_limit_is_approved(setup, monkeypatch):
    monkeypatch.setattr(approval, "PAYLOAD_FILE_CAP", 20)
    monkeypatch.setattr(approval, "PAYLOAD_WALK_CAP", 200)
    project = setup[3]
    (project / "sfdx-project.json").write_text(PACKAGES, encoding="utf-8")
    _write(project, [SRC + f"lwc/c{i}/c{i}.js" for i in range(90)])
    (project / "config").mkdir()
    (project / "config/core.json").write_text("{}", encoding="utf-8")
    assert len(approval.payload_files(VERSION.split(), project)) >= 90


def test_publishing_an_agent_beside_a_large_folder_is_approved(setup, monkeypatch):
    monkeypatch.setattr(approval, "PAYLOAD_WALK_CAP", 60)
    project = setup[3]
    _write(project, [SRC + "aiAuthoringBundles/X/X.agent", *(SRC + f"uiBundles/app/node_modules/p/f{i}.js" for i in range(150))])
    assert len(approval.payload_files("sf agent publish authoring-bundle --api-name X".split(), project)) == 2


@pytest.mark.parametrize("name", ["a\0b.json", "x" * 5000, "\ud800.json"])
def test_a_plan_with_a_name_no_file_can_have_is_refused(setup, name):
    project = setup[3]
    (project / "plan.json").write_text(json.dumps([{"sobject": "Contact", "files": [name]}]), encoding="utf-8")
    argv = ["sf", "data", "import", "tree", "--plan", "plan.json", "--target-org", "acme-sbx"]
    assert approval.payload_problems(argv, project)


@pytest.mark.parametrize("name,command", [("plan.json", "sf data import tree --plan plan.json"),
                                          ("req.json", "sf api request rest --file req.json"),
                                          ("sfdx-project.json", SOURCE)])
def test_json_nested_too_deep_to_read_is_refused(setup, name, command):
    project = setup[3]
    (project / name).write_text("[" * 200_000 + "]" * 200_000, encoding="utf-8")
    assert "cannot be read as JSON" in " ".join(approval.payload_problems(command.split(), project))


def test_another_document_in_the_folder_can_change(setup):
    use = approve(setup, DEPLOY + "documents/F/D.png", {SRC + "documents/F/D.png": "a", SRC + "documents/F/E.png": "a"})
    (setup[3] / SRC / "documents/F/E.png").write_text("changed", encoding="utf-8")
    assert use()[0]


@pytest.mark.parametrize("project", [{"packageDirectories": [{"path": "force-app", "package": {"a": 1}}]},
                                     {"packageDirectories": [{"path": "force-app", "package": "Core"}],
                                      "packageAliases": {"Core": ["x"]}}])
def test_a_package_entry_of_the_wrong_kind_is_passed_over(setup, project):
    (setup[3] / "sfdx-project.json").write_text(json.dumps(project), encoding="utf-8")
    _write(setup[3], [SRC + "classes/A.cls"])
    assert setup[3] / SRC / "classes/A.cls" in approval.payload_files(VERSION.split(), setup[3])
    _, found = approval._package_version(VERSION.split(), setup[3])
    assert found is isinstance(project["packageDirectories"][0]["package"], str)


@pytest.mark.parametrize("source", ["cwd", "direct", "plan", "replacement", "project"])
def test_request_for_acme_does_not_collect_beta_files(setup, source):
    root, cid, _, project = setup
    beta = root / "clients/beta"
    foreign = beta / "contacts.json"
    foreign.write_text("[]", encoding="utf-8")
    argv = ["sf", "data", "import", "tree", "--files", str(foreign)]
    if source == "cwd":
        project = beta
        argv = ["sf", "data", "import", "tree", "--files", "contacts.json"]
    elif source == "plan":
        argv = ["sf", "data", "import", "tree", "--plan", "plan.json"]
        (project / "plan.json").write_text(json.dumps([{"sobject": "Contact", "files": [str(foreign)]}]),
                                            encoding="utf-8")
    elif source in ("replacement", "project"):
        argv = ["sf", "project", "deploy", "start", "-d", "force-app"]
        cfg = {"packageDirectories": [{"path": "force-app"}], "replacements": [{"replaceWithFile": str(foreign)}]}
        if source == "project":
            cfg = {"packageDirectories": [{"path": str(beta)}]}
            argv = ["sf", "project", "deploy", "start"]
        (project / "sfdx-project.json").write_text(json.dumps(cfg), encoding="utf-8")
    with pytest.raises(ws.WorkspaceError, match="another client"):
        approval.create_request(root, "Acme", cid, "acme-sbx", argv=[*argv, "-o", "acme-sbx"],
                                resolve=ORGS.get, cwd=project)
    assert not approval.list_requests(root, "Acme")


def _deploy(setup, folder, cwd=None):
    root, cid, _, project = setup
    return approval.create_request(root, "Acme", cid, "acme-sbx", resolve=ORGS.get, cwd=cwd or project,
                                   argv=["sf", "project", "deploy", "start", "-d", str(folder), "-o", "acme-sbx"])


@pytest.mark.parametrize("place", ["clients", "initiatives", "CLIENTS", ".", "..", "clients/beta", "other", "other/clients"])
def test_request_refuses_a_folder_that_holds_other_clients(setup, place):
    root = setup[0]
    folder = root / place
    if place.startswith("other"):
        other = ws.init_workspace(root.parent / "other", "Beta")
        ws.add_client(other, "Beta")
        folder = root.parent / place
    (root / "initiatives").mkdir(exist_ok=True)
    if not folder.is_dir():
        pytest.skip("names differ by case here")
    for parent in {folder, *([folder / "beta"] if (folder / "beta").is_dir() else [])}:
        (parent / "A.cls").write_text("x", encoding="utf-8")
    with pytest.raises(ws.WorkspaceError, match="another client"):
        _deploy(setup, folder)
    assert not approval.list_requests(root, "Acme")


def test_the_clients_own_folder_and_a_plain_folder_named_clients_can_be_approved(setup):
    root, _, _, project = setup
    for folder in (root / "clients/acme/force-app/classes", project / "clients/classes"):
        folder.mkdir(parents=True)
        (folder / "A.cls").write_text("x", encoding="utf-8")
        assert _deploy(setup, folder)["payload_digest"]


def test_a_linked_package_folder_is_bound_by_its_content(setup, tmp_path):
    root, cid, _, project = setup
    shared = tmp_path / "shared" / "classes"
    shared.mkdir(parents=True)
    (shared / "A.cls").write_text("x", encoding="utf-8")
    try:
        (project / "shared-app").symlink_to(shared.parent, target_is_directory=True)
    except OSError:
        pytest.skip("links unavailable")
    (project / "sfdx-project.json").write_text(json.dumps({"packageDirectories": [{"path": "shared-app"}]}),
                                               encoding="utf-8")
    req = approval.create_request(root, "Acme", cid, "acme-sbx", resolve=ORGS.get, cwd=project,
                                  argv=["sf", "project", "deploy", "start", "-o", "acme-sbx"])
    before = approval.payload_digest(req["payload_argv"], project)[0]
    assert before == req["payload_digest"]
    (shared / "A.cls").write_text("y", encoding="utf-8")
    assert approval.payload_digest(req["payload_argv"], project)[0] != before


@pytest.mark.parametrize("relative", [False, True])
def test_request_does_not_include_another_workspace_under_the_clients_folder(setup, relative):
    root, cid, _, project = setup
    copied = ws.init_workspace(root / "clients/acme/artifacts/copy", "Beta")
    beta = ws.add_client(copied, "Beta")
    source = beta / "records.json"
    source.write_text("[]", encoding="utf-8")
    argv = ["sf", "data", "import", "tree", "--files", source.name if relative else str(source), "-o", "acme-sbx"]
    with pytest.raises(ws.WorkspaceError, match="another client"):
        approval.create_request(root, "Acme", cid, "acme-sbx", argv=argv, resolve=ORGS.get,
                                cwd=beta if relative else project)
    assert not approval.list_requests(root, "Acme")
