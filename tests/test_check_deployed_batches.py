"""`torque check deployed` with more components than fit in one retrieve, and with components it cannot check."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from check_fixtures import DEFAULT, Tree, tag, xml
from test_check_deployed import run
from torque.checks import deployed


class RequestOrg:
    """An org that answers like the Metadata API: a retrieve returns only what was asked for, all fields of one
    object in one file, and a profile holds entries only for components in the same request."""

    def __init__(self, fields, profile_grants=()):
        self.fields, self.profile_grants, self.requests = fields, set(profile_grants), []

    def __call__(self, argv, **kw):
        argv = [str(a) for a in argv]
        if argv[1:3] == ["data", "query"]:
            return self.answer({"records": [], "totalSize": 0, "done": True})
        assert argv[1:4] == ["project", "retrieve", "start"], argv
        asked = [argv[i + 1] for i, word in enumerate(argv) if word == "--metadata"]
        self.requests.append(asked)
        out = Path(argv[argv.index("--target-metadata-dir") + 1]) / "unpackaged"
        fields = [m.partition(".")[2] for m in asked if m.startswith("CustomField:Shift__c.")]
        if fields:
            (out / "objects").mkdir(parents=True, exist_ok=True)
            body = "".join(f"<fields>{tag('fullName', n)}{tag('description', 'Why it exists and what writes it.')}"
                           f"{tag('inlineHelpText', 'What to enter.')}{tag('label', self.fields[n])}"
                           f"{tag('type', 'Text')}</fields>\n" for n in fields if n in self.fields)
            (out / "objects/Shift__c.object").write_text(xml("CustomObject", body), encoding="utf-8")
        if "Profile:Desk" in asked:
            (out / "profiles").mkdir(parents=True, exist_ok=True)
            body = "".join(access(n, n in self.profile_grants) for n in fields) + tag("custom", "true")
            (out / "profiles/Desk.profile").write_text(xml("Profile", body), encoding="utf-8")
        return self.answer({"done": True, "success": True, "status": "Succeeded", "messages": []})

    @staticmethod
    def answer(result):
        return SimpleNamespace(returncode=0, stderr="", stdout=json.dumps({"status": 0, "result": result}))


def access(field, granted):
    flag = str(bool(granted)).lower()
    return (f"    <fieldPermissions><editable>{flag}</editable><field>Shift__c.{field}</field>"
            f"<readable>{flag}</readable></fieldPermissions>\n")


def label(name):
    return name.replace("__c", "").replace("_", " ")


@pytest.fixture
def many(tmp_path, monkeypatch):
    def build(count, profile=False, granted=()):
        names = [f"F{i:03}__c" for i in range(count)]
        tree = Tree(tmp_path / "p")
        for name in names:
            tree.field("Shift__c", name)
        if profile:
            body = "".join(access(n, False) for n in names) + tag("custom", "true")
            tree.add(f"{DEFAULT}/profiles/Desk.profile-meta.xml", xml("Profile", body))
        org = RequestOrg({n: label(n) for n in names}, granted)
        monkeypatch.setattr(deployed, "run_tool", org)
        monkeypatch.setattr("jsc_advisory.sf.run_tool", org)
        return tree, org
    return build


def report(tree, *extra):
    code, out, err = run("check", "deployed", "--target-org", "practice", "--source-dir", str(tree.root), "--json", *extra)
    assert code == 0, err
    return {(r["type"], r["name"]): r for r in json.loads(out)["components"]}


@pytest.mark.parametrize("count", [30, 99, 100, 130, 260])
def test_a_profile_that_keeps_access_the_change_removes_is_never_the_same(many, count):
    names = [f"F{i:03}__c" for i in range(count)]
    tree, org = many(count, profile=True, granted=names)
    row = report(tree)[("Profile", "Desk")]
    assert row["comparison"] != "same", (len(org.requests), row)
    if len(org.requests) == 1:
        assert row["comparison"] == "different" and "source revokes it" in row["differences"][0]


@pytest.mark.parametrize("count", [99, 130, 260])
def test_every_field_of_one_object_is_compared_when_they_need_several_requests(many, count):
    tree, org = many(count)
    rows = report(tree)
    assert {r["comparison"] for r in rows.values()} == {"same"} and len(rows) == count


@pytest.mark.parametrize("position", [0, 129])
def test_a_difference_is_found_in_whichever_request_it_comes(many, position):
    tree, org = many(130)
    name = f"F{position:03}__c"
    org.fields[name] = "Another label"
    different = [(key, r["comparison"]) for key, r in report(tree).items() if r["comparison"] != "same"]
    assert different == [(("CustomField", "Shift__c." + name), "different")]


def deploy(tmp_path, files):
    path = tmp_path / "deploy.json"
    path.write_text(json.dumps({"status": 0, "result": {
        "checkOnly": False, "id": "0Af000000000009AAA", "status": "Succeeded", "success": True, "done": True,
        "files": [{"type": t, "fullName": n, "state": s, "filePath": ""} for t, n, s in files]}}), encoding="utf-8")
    return str(path)


def test_what_could_not_be_checked_is_listed(tmp_path, many):
    tree, _org = many(1)
    result = deploy(tmp_path, [("CustomField", "Shift__c.F000__c", "Changed"), ("CustomField", "Shift__c.Gone__c", "Created"),
                               ("CustomLabels", "CustomLabels", "Changed"), ("CustomField", "Shift__c.Old__c", "Deleted")])
    args = ("check", "deployed", "--target-org", "practice", "--source-dir", str(tree.root), "--changed-from", result)
    code, out, err = run(*args)
    assert code == 3 and "Shift__c.Gone__c" in err and "CustomLabels" not in err     # only the file that is not here is a gap
    assert "1 same" in out or "same: 1" in out or "same" in out
    for missing in ("Shift__c.Gone__c", "CustomLabels", "Shift__c.Old__c"):
        assert missing in out, out
    listed = json.dumps(json.loads(run(*args, "--json")[1])["scope"])
    assert all(m in listed for m in ("Shift__c.Gone__c", "CustomLabels", "Shift__c.Old__c")), listed


def test_a_misspelled_name_is_not_a_success(many):
    tree, org = many(1)
    code, out, err = run("check", "deployed", "--target-org", "practice", "--source-dir", str(tree.root),
                         "--only", "CustomField:Shift__c.F00O__c")
    assert code == 2 and org.requests == [] and "Shift__c.F00O__c" in out + err
