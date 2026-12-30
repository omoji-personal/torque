import json
import os
import subprocess

import pytest

from torque import before_state as bs, changes, workspace as ws


@pytest.fixture
def change(tmp_path):
    root = ws.init_workspace(tmp_path / "firm", "Synthetic consultants")
    ws.add_client(root, "Acme")
    ws.add_client(root, "Beta")
    return root, changes.create_change(root, "Acme", "Flow fix", "Cases escalate", [], "acme-prod")["id"]


def retrieved(tmp_path):
    src = tmp_path / "retrieved" / "force-app" / "main" / "default"
    (src / "flows").mkdir(parents=True)
    (src / "flows" / "Case_Escalation.flow-meta.xml").write_text("<Flow/>", encoding="utf-8")
    (src / "objects" / "Case" / "fields").mkdir(parents=True)
    (src / "objects" / "Case" / "fields" / "Tier__c.field-meta.xml").write_text("<x/>", encoding="utf-8")
    return tmp_path / "retrieved"


def test_import_hashes_every_file(change, tmp_path):
    root, cid = change
    item = bs.import_before_state(root, "Acme", cid, retrieved(tmp_path))
    assert {f["path"].split("/")[-1] for f in item["files"]} == {"Case_Escalation.flow-meta.xml",
                                                                 "Tier__c.field-meta.xml"}
    assert bs.load_before_state(root, "Acme", cid, item["event_id"])["sha256"] == item["sha256"]
    assert "before_state" in [e["kind"] for e in changes.get_change(root, "Acme", cid)["events"]]


def test_changed_before_state_is_refused(change, tmp_path):
    root, cid = change
    item = bs.import_before_state(root, "Acme", cid, retrieved(tmp_path))
    stored = root / "clients" / "acme" / "changes" / cid / item["files"][0]["path"]
    stored.write_text("<edited/>", encoding="utf-8")
    with pytest.raises(ws.WorkspaceError, match="changed"):
        bs.load_before_state(root, "Acme", cid, item["event_id"])


def test_other_client_folder_refused(change, tmp_path):
    root, cid = change
    other = root / "clients" / "beta" / "artifacts" / "x"
    other.mkdir(parents=True)
    (other / "a.txt").write_text("x", encoding="utf-8")
    with pytest.raises(ws.WorkspaceError, match="different client"):
        bs.import_before_state(root, "Acme", cid, other)


def test_empty_directory_refused(change, tmp_path):
    root, cid = change
    (tmp_path / "empty").mkdir()
    with pytest.raises(ws.WorkspaceError, match="no files"):
        bs.import_before_state(root, "Acme", cid, tmp_path / "empty")


def test_links_refused(change, tmp_path):
    root, cid = change
    src = retrieved(tmp_path)
    (src / "link").symlink_to(root / "clients" / "beta" / "context.md")
    with pytest.raises(ws.WorkspaceError, match="links"):
        bs.import_before_state(root, "Acme", cid, src)


def test_coverage_by_component(change, tmp_path):
    root, cid = change
    item = bs.import_before_state(root, "Acme", cid, retrieved(tmp_path))
    assert bs.coverage(["Flow:Case_Escalation", "CustomField:Case.Tier__c"], item) == []
    assert bs.coverage(["ApexClass:CaseRouter", "ApexClass:*"], item) == ["ApexClass:CaseRouter", "ApexClass:*"]


def test_coverage_metadata_format():
    before = {"files": [{"path": "evidence/before-1/unpackaged/flows/Case_Escalation.flow"},
                        {"path": "evidence/before-1/unpackaged/objects/Case.object"}]}
    assert bs.coverage(["Flow:Case_Escalation", "CustomField:Case.Tier__c", "CustomObject:Case"], before) == []


def test_components_from_command(tmp_path):
    argv = ["sf", "project", "deploy", "start", "-m", "Flow:Case_Escalation", "--metadata=ApexClass:A", "-o", "x"]
    assert bs.deploy_components(argv, tmp_path) == ["Flow:Case_Escalation", "ApexClass:A"]
    manifest = tmp_path / "package.xml"
    manifest.write_text("<Package><types><members>X</members><name>ApexClass</name></types></Package>",
                        encoding="utf-8")
    assert bs.deploy_components(["sf", "project", "deploy", "start", "-x", str(manifest)], tmp_path) == ["ApexClass:X"]
    with pytest.raises(ws.WorkspaceError):
        bs.deploy_components(["-x", "missing.xml"], tmp_path)


def test_capture_records_runs_one_read_per_record(change):
    root, cid = change
    calls = []

    def fake(cmd, **kw):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, json.dumps({"status": 0, "result": {"Id": "001x", "Name": "A"}}), "")

    item = bs.capture_records(root, "Acme", cid, "acme-prod", ["Account:001x"], run=fake)
    assert calls[0][:4] == ["sf", "data", "get", "record"] and "acme-prod" in calls[0]
    assert bs.coverage(["Record:Account:001x"], item) == []
    with pytest.raises(ws.WorkspaceError, match="Object:Id"):
        bs.capture_records(root, "Acme", cid, "acme-prod", ["Account;rm:001x"], run=fake)


def test_capture_metadata_records_job(change):
    root, cid = change

    def fake(cmd, **kw):
        out = cmd[cmd.index("--target-metadata-dir") + 1]
        folder = os.path.join(out, "unpackaged", "flows")
        os.makedirs(folder)
        with open(os.path.join(folder, "Case_Escalation.flow"), "w", encoding="utf-8") as handle:
            handle.write("<Flow/>")
        return subprocess.CompletedProcess(cmd, 0, json.dumps({"status": 0, "result": {"id": "09S000000000001"}}), "")

    item = bs.capture_metadata(root, "Acme", cid, "acme-prod", ["Flow:Case_Escalation"], run=fake)
    assert item["job"] == "09S000000000001" and bs.coverage(["Flow:Case_Escalation"], item) == []


def test_failed_capture_records_nothing(change):
    root, cid = change

    def fake(cmd, **kw):
        return subprocess.CompletedProcess(cmd, 1, json.dumps({"status": 1, "message": "no such org"}), "")

    with pytest.raises(ws.WorkspaceError, match="no before-state"):
        bs.capture_metadata(root, "Acme", cid, "acme-prod", ["Flow:X"], run=fake)
    assert "before_state" not in [e["kind"] for e in changes.get_change(root, "Acme", cid)["events"]]


# R44 (D4 fix round 1): write_components must stay exactly a15's behavior for an
# upsert (empty for both flag spellings; grant()'s production before-state check,
# via _derive_command, reads this function's output, not the view-only
# Record:Object:external:Field normalization added in approval.view_components).


def test_write_components_upsert_names_no_record_in_either_spelling():
    long = ["sf", "data", "upsert", "record", "--sobject", "Contact", "--external-id", "Email_Ext_Id__c",
            "--values", "Email_Ext_Id__c=steward@acme.example Title=Steward", "--target-org", "acme-dev"]
    assert bs.write_components(long, None) == []
    # Up to 2.0.0a28 the short -i, which is --record-id's short spelling elsewhere, was
    # read as a record ID here. It names the external-ID field, so no record is known.
    short = ["sf", "data", "upsert", "record", "-s", "Contact", "-i", "Email_Ext_Id__c",
             "-v", "Email_Ext_Id__c=steward@acme.example Title=Steward", "-o", "acme-dev"]
    assert bs.write_components(short, None) == []


def test_a_tree_past_the_windows_path_limit_is_refused_before_anything_is_copied(change, tmp_path, monkeypatch):
    root, cid = change
    source = retrieved(tmp_path)
    evidence = root / "clients" / "acme" / "changes" / cid / "evidence"
    target = evidence / ("before-" + "0" * 32)
    longest = max(len(str(path.relative_to(source))) for path in source.rglob("*") if path.is_file())
    room = 259 - len(str(target)) - 1 - longest
    assert bs.path_limit_problem(source, target, limited=True) == ("" if room >= 0 else bs.path_limit_problem(
        source, target, limited=True))
    deep = type(target)(str(target) + "x" * (max(room, 0) + 3))
    problem = bs.path_limit_problem(source, deep, limited=True)
    # Three characters past the limit, plus whatever a long temporary folder was already over by.
    over = 3 + max(-room, 0)
    assert f"path limit by {over} character(s)" in problem and "Nothing was stored" in problem
    assert bs.path_limit_problem(source, deep, limited=False) == ""
    # A PC with the limit refuses the import and leaves no partial copy behind.
    monkeypatch.setattr(bs, "path_limit_problem", lambda *args, **kwargs: problem)
    with pytest.raises(ws.WorkspaceError, match="path limit"):
        bs.import_before_state(root, "Acme", cid, source)
    assert not evidence.exists() or not list(evidence.glob("before-*"))


@pytest.mark.parametrize("in_target", [True, False])
def test_windows_path_limit_counts_utf16_units(tmp_path, in_target):
    from pathlib import PureWindowsPath

    # Leave room for the separate 247-unit limit on the parent directory.
    name = "acme-export.csv" if in_target else "acme-export📁.csv"
    (tmp_path / name).touch()
    base = PureWindowsPath("C:/Acme 📁" if in_target else "C:/Acme")
    target = base / ("x" * (259 - len(str(base / name)) - 1))
    assert len(str(target / name)) == 259
    assert "limit by 1 character" in bs.path_limit_problem(tmp_path, target, limited=True)
    assert not bs.path_limit_problem(tmp_path, target.with_name(target.name[:-1]), limited=True)


def test_windows_limit_includes_the_destination_itself(tmp_path):
    from pathlib import PureWindowsPath

    (tmp_path / "a").touch()
    target = PureWindowsPath("C:/") / ("x" * 245)
    assert "limit by 1 character" in bs.path_limit_problem(tmp_path, target, limited=True)
    assert bs.path_limit_problem(tmp_path, target.with_name(target.name[:-1]), limited=True) == ""
    assert bs.path_limit_problem(tmp_path, target, limited=False) == ""


@pytest.mark.parametrize("ending", ["\n", "\r\n"])
@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig"])
def test_an_export_with_its_saved_record_from_the_other_system(change, tmp_path, ending, encoding):
    root, cid = change
    source = tmp_path / "acme"
    (source / "records").mkdir(parents=True)
    record = {"attributes": {"type": "Account"}, "Id": "001x", "Name": "Acmé"}
    (source / "export.json").write_text(json.dumps([record]), encoding="utf-8")
    saved = source / "records/Account__001x.json"
    contents = json.dumps(record, indent=2).replace("\n", ending).encode(encoding)
    saved.write_bytes(contents)
    stored = bs.import_before_state(root, "Acme", cid, source)
    folder = changes.load_change(root, "Acme", cid)[0] / stored["path"]
    assert (folder / saved.relative_to(source)).read_bytes() == contents
    saved.write_bytes(json.dumps(dict(record, Name="Beta"), indent=2).replace("\n", ending).encode(encoding))
    with pytest.raises(ws.WorkspaceError, match="two records"):
        bs.import_before_state(root, "Acme", cid, source)


@pytest.mark.parametrize("scope", ["initiative", "initiatives", "workspace"])
def test_an_import_cannot_contain_another_engagement(change, scope):
    root, cid = change
    other = root / "initiatives" / "beta"
    other.mkdir(parents=True)
    (other / "notes.txt").write_text("Beta notes", encoding="utf-8")
    source = {"initiative": other, "initiatives": other.parent, "workspace": root}[scope]
    with pytest.raises(ws.WorkspaceError, match="different client"):
        bs.import_before_state(root, "Acme", cid, source)
    assert not changes.get_change(root, "Acme", cid)["events"]


def test_import_rejects_links_before_creating_record_copies(change, tmp_path):
    root, cid = change
    external = root / "clients" / "beta" / "artifacts"
    src = tmp_path / "export"
    src.mkdir()
    (src / "accounts.csv").write_text("Id,Name\n001x,Acme\n", encoding="utf-8")
    (src / "records").symlink_to(external, target_is_directory=True)
    with pytest.raises(ws.WorkspaceError, match="links"):
        bs.import_before_state(root, "Acme", cid, src, sobject="Account")
    assert not (external / "Account__001x.json").exists()


@pytest.mark.parametrize("stage", ["copy", "hash"])
def test_an_incomplete_copy_is_not_left_in_the_evidence_folder(change, tmp_path, monkeypatch, stage):
    root, cid = change
    earlier = bs.import_before_state(root, "Acme", cid, retrieved(tmp_path))
    path, _ = changes.load_change(root, "Acme", cid)
    evidence = path / "evidence"
    kept = list(evidence.iterdir())

    def full(*a, **kw):
        raise OSError("disk full")

    with monkeypatch.context() as patch:
        if stage == "copy":
            patch.setattr(ws, "copy_private", full)
        else:
            patch.setattr(bs, "_file_sha", full)
        with pytest.raises((OSError, ws.WorkspaceError)):
            bs.import_before_state(root, "Acme", cid, tmp_path / "retrieved")
    assert list(evidence.iterdir()) == kept
    assert bs.load_before_state(root, "Acme", cid, earlier["event_id"]) == earlier


@pytest.mark.parametrize("result", [None, {}, {"id": "acme", "done": False}, {"success": False},
                                    {"status": "Failed"}, {"status": "InProgress"}, {"success": "false"}])
def test_an_unsuccessful_retrieve_cannot_supply_a_backup(change, result):
    root, cid = change

    def fake(cmd, **kw):
        folder = bs.Path(cmd[cmd.index("--target-metadata-dir") + 1]) / "flows"
        folder.mkdir()
        (folder / "Acme.flow").write_text("<Flow/>", encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, json.dumps({"status": 0, "result": result}), "")

    with pytest.raises(ws.WorkspaceError, match="no before-state"):
        bs.capture_metadata(root, "Acme", cid, "acme-prod", ["Flow:Acme"], run=fake)
    assert not changes.get_change(root, "Acme", cid)["events"]


@pytest.mark.parametrize("response", [
    {"status": False, "result": {"Id": "001x"}},
    {"status": 0, "result": {"Id": "001x", "attributes": {"type": "Contact"}}},
])
def test_wrong_record_type_or_invalid_status_is_not_a_record_backup(change, response):
    root, cid = change

    def fake(cmd, **kw):
        return subprocess.CompletedProcess(cmd, 0, json.dumps(response), "")

    with pytest.raises(ws.WorkspaceError):
        bs.capture_records(root, "Acme", cid, "acme-prod", ["Account:001x"], run=fake)
    assert not changes.get_change(root, "Acme", cid)["events"]


def test_verified_event_path_must_point_to_its_own_files(change, tmp_path):
    root, cid = change
    item = bs.import_before_state(root, "Acme", cid, retrieved(tmp_path))
    change_root, _ = changes.load_change(root, "Acme", cid)
    event = change_root / "events" / (item["event_id"] + ".json")
    record = json.loads(event.read_text(encoding="utf-8"))
    record["path"] = "evidence/before-beta"
    event.write_text(json.dumps(record), encoding="utf-8")
    with pytest.raises(ws.WorkspaceError, match="before-state"):
        bs.load_before_state(root, "Acme", cid, item["event_id"])


@pytest.mark.parametrize("xml", [
    '<?xml version="1.0" encoding="acme"?><Package/>',
    '<Acme><types><members>Beta</members><name>Flow</name></types></Acme>',
    '<Package><types><members>Acme</members></types></Package>',
    '<Package><types><members> </members><name>Flow</name></types></Package>',
])
def test_an_unusable_manifest_never_supplies_a_recovery_list(tmp_path, xml):
    path = tmp_path / "package.xml"
    path.write_text(xml, encoding="utf-8")
    with pytest.raises(ws.WorkspaceError, match="manifest"):
        bs.deploy_components(["sf", "project", "deploy", "start", "-x", str(path)], tmp_path)


def test_readable_members_do_not_hide_a_blocked_source_folder(tmp_path, monkeypatch):
    source = retrieved(tmp_path)
    scan = os.scandir

    def blocked(path):
        if str(path).endswith("flows"):
            raise PermissionError("blocked")
        return scan(path)

    monkeypatch.setattr(os, "scandir", blocked)
    with pytest.raises(ws.WorkspaceError, match="source"):
        bs.deploy_components(["sf", "project", "deploy", "start", "-d", str(source)], tmp_path)


@pytest.mark.parametrize("csv", ["Id,Name,Phone\n001x,Acme\n", "Id,Name,Name\n001x,Acme,Beta\n",
                                 'Id,Name\n001x,"Acme\n', "Id,Name\n001x,Acme,Beta\n"])
def test_incomplete_record_export_is_not_normalized_as_a_good_backup(change, tmp_path, csv):
    root, cid = change
    source = tmp_path / "accounts.csv"
    source.write_text(csv, encoding="utf-8")
    with pytest.raises(ws.WorkspaceError, match="CSV"):
        bs.import_before_state(root, "Acme", cid, source, sobject="Account")
    assert changes.get_change(root, "Acme", cid)["events"] == []


def test_a_cli_error_does_not_repeat_client_data(change):
    root, cid = change

    def fake(cmd, **kw):
        return subprocess.CompletedProcess(cmd, 1, json.dumps({"status": 1, "message": "acme-private"}), "")

    with pytest.raises(ws.WorkspaceError, match="no before-state") as raised:
        bs.capture_records(root, "Acme", cid, "acme-prod", ["Account:001x"], run=fake)
    assert "acme-private" not in str(raised.value)


@pytest.mark.parametrize("selection", ["root", "clients", "parent"])
def test_a_folder_import_does_not_absorb_a_separate_workspace(change, tmp_path, selection):
    root, cid = change
    other = ws.init_workspace(tmp_path / "exports" / "Acme", "Acme")
    beta = ws.add_client(other, "Beta")
    (beta / "artifacts/draft.txt").write_text("Beta", encoding="utf-8")
    folder = {"root": other, "clients": other / "clients", "parent": other.parent}[selection]
    with pytest.raises(ws.WorkspaceError, match="different client"):
        bs.import_before_state(root, "Acme", cid, folder)
    assert changes.get_change(root, "Acme", cid)["events"] == []


@pytest.mark.parametrize("damage", ["duplicate", "deep", "truncated", "number", "two-ids"])
def test_damaged_json_cannot_supply_a_record_copy(change, tmp_path, damage):
    root, cid = change
    source = tmp_path / "acme.json"
    raw = '[{"Id":"001x","Name":"Acme"}]'
    if damage == "duplicate":
        raw = raw.replace('"Name":', '"Name":"Beta","Name":')
    elif damage == "deep":
        raw = "[" * 2000 + raw + "]" * 2000
    elif damage == "truncated":
        raw = raw[:-1]
    elif damage == "number":
        raw = raw.replace('"Acme"', "1e999")
    else:
        raw = raw.replace('"Id":', '"id":"001y","Id":')
    source.write_text(raw, encoding="utf-8")
    with pytest.raises(ws.WorkspaceError, match="JSON"):
        bs.import_before_state(root, "Acme", cid, source, sobject="Account")
    assert not changes.get_change(root, "Acme", cid)["events"]


@pytest.mark.parametrize("damage", ["failed", "boolean", "unfinished", "short", "size", "two-answers", "wrong-list",
                                   "missing-row", "failed-without-rows"])
def test_query_export_must_agree_with_its_rows(change, tmp_path, damage):
    root, cid = change
    source = tmp_path / "acme.json"
    rows = [{"attributes": {"type": "Account"}, "Id": "001x", "Name": "Acme"}]
    reply = {"status": 0, "result": {"done": True, "totalSize": 1, "records": rows}}
    if damage in ("failed", "boolean"):
        reply["status"] = 1 if damage == "failed" else False
    elif damage == "two-answers":
        reply["records"] = rows
        reply["result"].update(totalSize=0, records=[])
    elif damage == "wrong-list":
        reply["result"]["records"] = rows[0]
    elif damage == "missing-row":
        reply["result"].update(totalSize=2, records=rows + [None])
    elif damage == "failed-without-rows":
        reply = {"status": 1, "name": "Acme", "message": "Beta"}
    else:
        key, value = {"unfinished": ("done", False), "short": ("totalSize", 2),
                      "size": ("totalSize", True)}[damage]
        reply["result"][key] = value
    source.write_text(json.dumps(reply), encoding="utf-8")
    with pytest.raises(ws.WorkspaceError, match="JSON"):
        bs.import_before_state(root, "Acme", cid, source)
    assert not changes.get_change(root, "Acme", cid)["events"]


@pytest.mark.parametrize("shape", ["list", "tree", "query", "compact", "bom"])
def test_export_shapes_keep_the_original_and_each_identified_record(change, tmp_path, shape):
    root, cid = change
    source = tmp_path / "acme.json"
    record = {"attributes": {"type": "Account"}, "Id": "001x", "Name": "Acme"}
    rows = [record]
    answer = {"done": True, "totalSize": 1, "records": rows}
    raw = {"list": rows, "tree": {"records": [{"attributes": {"referenceId": "beta"}}, record]},
           "compact": {"result": {"records": rows}}, "query": {"status": 0, "result": answer}, "bom": answer}[shape]
    source.write_text(json.dumps(raw), encoding="utf-8-sig" if shape == "bom" else "utf-8")
    stored = bs.import_before_state(root, "Acme", cid, source)
    folder = changes.load_change(root, "Acme", cid)[0] / stored["path"]
    assert (folder / source.name).read_bytes() == source.read_bytes()
    assert json.loads((folder / "records/Account__001x.json").read_bytes()) == record


@pytest.mark.parametrize("damage", ["duplicate", "deep", "number"])
def test_a_damaged_record_answer_is_never_a_backup(change, damage):
    root, cid = change
    raw = '{"status":0,"result":{"Id":"001x","Name":"Acme"}}'
    if damage == "duplicate":
        raw = raw.replace('"Id":', '"Id":"001y","Id":')
    elif damage == "deep":
        raw = raw.replace('"Acme"', "[" * 2000 + "]" * 2000)
    else:
        raw = raw.replace('"Acme"', "NaN")

    def fake(cmd, **kw):
        return subprocess.CompletedProcess(cmd, 0, raw, "")

    with pytest.raises(ws.WorkspaceError):
        bs.capture_records(root, "Acme", cid, "acme-prod", ["Account:001x"], run=fake)
    assert not changes.get_change(root, "Acme", cid)["events"]
