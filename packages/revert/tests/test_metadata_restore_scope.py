"""Offline scope regression: an adjacent capture must never become a deploy input."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import shutil

import pytest

from jsc_revert import metadata_scope as scope, revert_planner as planner
from jsc_revert import revert_capabilities, stale_detector, snapshot_pre
from jsc_revert.wrappers import _common, deploy


def capture(root, relative, kind, name, content=None):
    path = root / "metadata-before" / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content or f'<{kind} xmlns="http://soap.sforce.com/2006/04/metadata"><label>Before</label></{kind}>', encoding="utf-8")
    return {"type": kind, "fullName": name, "before_state": "present",
            "filePath": str(path), "before_checksum": hashlib.sha256(path.read_bytes()).hexdigest()}


def snapshot(records, selectors=None):
    return {"operation_type": "deploy_metadata", "snapshot_id": "scope-test", "org": {"alias": "synthetic"},
            "payload": {"selectors": {"metadata_args": selectors or ["CustomField:Request__c.Note__c"]}, "files": records}}


def field_fixture(root):
    field = capture(root, "objects/Request__c/fields/Note__c.field-meta.xml", "CustomField", "Request__c.Note__c")
    parent = capture(root, "objects/Request__c/Request__c.object-meta.xml", "CustomObject", "Request__c")
    sibling = capture(root, "objects/Request__c/fields/Status__c.field-meta.xml", "CustomField", "Request__c.Status__c")
    return snapshot([field, parent, sibling])


def selectors(command):
    return [command[i+1] for i, arg in enumerate(command[:-1]) if arg == "--source-dir"]


def test_exact_field_plan_excludes_parent_and_sibling_and_stages_only_field(tmp_path):
    manifest = field_fixture(tmp_path)
    command = planner.build_revert_command(manifest, tmp_path)
    selected = selectors(command)
    assert selected == [manifest["payload"]["files"][0]["filePath"]]
    before = {p: p.read_bytes() for p in (tmp_path / "metadata-before").rglob("*") if p.is_file()}
    stage, args = _common.stage_source_project(selected)
    try:
        assert args == ["force-app"]
        assert sorted(p.relative_to(Path(stage)/"force-app").as_posix() for p in (Path(stage)/"force-app").rglob("*") if p.is_file()) == ["objects/Request__c/fields/Note__c.field-meta.xml"]
        assert {p: p.read_bytes() for p in before} == before
    finally:
        shutil.rmtree(stage)


def test_explicit_object_scope_preserves_captured_children(tmp_path):
    manifest = field_fixture(tmp_path)
    manifest["payload"]["files"].append(capture(tmp_path, "customMetadata/Request__c.Unrelated.md-meta.xml", "CustomMetadata", "Request__c.Unrelated"))
    manifest["payload"]["selectors"]["metadata_args"] = ["CustomObject:Request__c"]
    assert len(selectors(planner.build_revert_command(manifest, tmp_path))) == 3


def test_unsubmitted_children_need_no_restore_files_or_checksums(tmp_path):
    manifest = field_fixture(tmp_path)
    payload = manifest["payload"]
    field, parent, sibling = payload["files"]
    payload["selectors"]["metadata_args"] = ["CustomObject:Request__c"]
    payload["deployed_components"] = [{"type": "customfield", "fullName": "Request__c%2ENote__c"}]
    scope.write_capture_inventory(tmp_path / "metadata-before")
    parent["before_checksum"] = "0" * 64
    sibling["before_state"] = "unknown"
    sibling["filePath"] = 42
    assert selectors(planner.build_revert_command(manifest, tmp_path)) == [field["filePath"]]
    field["before_checksum"] = "0" * 64
    assert planner.build_revert_command(manifest, tmp_path) is None


@pytest.mark.parametrize("damaged", [None, {}, "CustomField", [None], [{"type": "CustomField"}]])
def test_invalid_report_record_never_means_legacy_restore(tmp_path, damaged):
    manifest = field_fixture(tmp_path)
    manifest["payload"]["deployed_components"] = damaged
    assert planner.build_revert_command(manifest, tmp_path) is None


def test_every_reported_part_without_a_place_is_named():
    saved = {"type": "Workflow", "fullName": "Request__c", "before_state": "present"}
    payload = snapshot([saved], ["Workflow:Request__c"])["payload"]
    payload["deployed_components"] = [{"type": "Workflow", "fullName": "Request__c", "created": False},
                                      {"type": "WorkflowAlert", "fullName": "Request__c.New", "created": True}]
    result = scope.deployment_scope(payload)
    assert result.records == [saved] and result.uncovered == ["WorkflowAlert:Request__c.New"]
    assert result.skipped == result.uncertain == []


def test_source_inventory_with_an_editor_signature_keeps_its_checksums(tmp_path):
    payload = field_fixture(tmp_path)["payload"]
    root = tmp_path / "metadata-before"
    scope.write_capture_inventory(root)
    path = root / scope.INVENTORY_FILE
    path.write_bytes(path.read_text(encoding="utf-8").replace("\n", "\r\n").encode("utf-8-sig"))
    assert scope.recovery_files(payload, tmp_path) == [Path(payload["files"][0]["filePath"])]
    Path(payload["files"][0]["filePath"]).write_bytes(b"edited")
    with pytest.raises(scope.MetadataScopeError, match="checksum"):
        scope.recovery_files(payload, tmp_path)


def test_failed_inventory_lookup_cannot_select_legacy_recovery(tmp_path, monkeypatch):
    payload = field_fixture(tmp_path)["payload"]
    root = tmp_path / "metadata-before"
    scope.write_capture_inventory(root)
    inventory = root / scope.INVENTORY_FILE
    stat, exists = Path.stat, Path.exists

    def denied(path, *args, **kwargs):
        if path == inventory:
            raise PermissionError("Access denied")
        return stat(path, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", denied)
    monkeypatch.setattr(Path, "lstat", lambda path: denied(path, follow_symlinks=False))
    monkeypatch.setattr(Path, "exists", lambda path: False if path == inventory else exists(path))
    with pytest.raises((PermissionError, scope.MetadataScopeError)):
        scope.recovery_files(payload, tmp_path)


@pytest.mark.parametrize("selector,expected", [("CustomField:Request__c.*", 2), ("CustomField", 2), ("CustomField:Request__c.Note*", 1)])
def test_original_wildcard_scopes_are_retained(tmp_path, selector, expected):
    manifest = field_fixture(tmp_path)
    manifest["payload"]["selectors"]["metadata_args"] = [selector]
    assert len(scope.recovery_files(manifest["payload"], tmp_path)) == expected


def test_apex_body_and_meta_companion_survive_but_neighbor_does_not(tmp_path):
    record = capture(tmp_path, "classes/Example.cls", "ApexClass", "Example", "public class Example {}")
    companion = Path(record["filePath"] + "-meta.xml")
    companion.write_text('<ApexClass xmlns="http://soap.sforce.com/2006/04/metadata"><apiVersion>67.0</apiVersion></ApexClass>', encoding="utf-8")
    capture(tmp_path, "classes/Neighbor.cls", "ApexClass", "Neighbor", "public class Neighbor {}")
    scope.write_capture_inventory(tmp_path / "metadata-before")
    files = scope.recovery_files(snapshot([record], ["ApexClass:Example"])["payload"], tmp_path)
    assert set(files) == {Path(record["filePath"]), companion}


def test_selected_lwc_bundle_preserves_html_js_css_without_neighbor(tmp_path):
    record = capture(tmp_path, "lwc/example/example.js-meta.xml", "LightningComponentBundle", "example")
    for name in ["example.html", "example.js", "example.css"]:
        Path(record["filePath"]).with_name(name).write_text("synthetic", encoding="utf-8")
    capture(tmp_path, "lwc/neighbor/neighbor.js-meta.xml", "LightningComponentBundle", "neighbor")
    scope.write_capture_inventory(tmp_path / "metadata-before")
    files = scope.recovery_files(snapshot([record], ["LightningComponentBundle:example"])["payload"], tmp_path)
    assert {p.name for p in files} == {"example.js-meta.xml", "example.html", "example.js", "example.css"}


def test_expanded_static_resource_keeps_only_selected_resource_contents(tmp_path):
    record = capture(tmp_path, "staticresources/example.resource-meta.xml", "StaticResource", "example")
    folder = Path(record["filePath"]).parent / "example" / "nested"
    folder.mkdir(parents=True)
    (folder / "style.css").write_text("body{}", encoding="utf-8")
    capture(tmp_path, "staticresources/neighbor.resource-meta.xml", "StaticResource", "neighbor")
    scope.write_capture_inventory(tmp_path / "metadata-before")
    files = scope.recovery_files(snapshot([record], ["StaticResource:example"])["payload"], tmp_path)
    assert set(files) == {Path(record["filePath"]), folder / "style.css"}


@pytest.mark.parametrize("corruption", ["missing", "changed", "outside", "symlink", "missing-selector", "extra-selector", "absent", "mixed-selector"])
def test_incomplete_or_unsafe_capture_never_becomes_broad_restore(tmp_path, corruption, make_link):
    manifest = field_fixture(tmp_path)
    record = manifest["payload"]["files"][0]
    path = Path(record["filePath"])
    if corruption == "missing": path.unlink()
    elif corruption == "changed": path.write_text("changed", encoding="utf-8")
    elif corruption == "outside":
        outside = tmp_path / "outside.field-meta.xml"
        outside.write_bytes(path.read_bytes())
        record["filePath"] = str(outside)
    elif corruption == "symlink":
        body = path.read_bytes(); path.unlink()
        outside = tmp_path / "outside.field-meta.xml"; outside.write_bytes(body)
        make_link(path, outside)
    elif corruption == "missing-selector": manifest["payload"]["selectors"] = {}
    elif corruption == "extra-selector": manifest["payload"]["selectors"]["metadata_args"].append("CustomField:Request__c.Missing__c")
    elif corruption == "absent": record["before_state"] = "absent"
    elif corruption == "mixed-selector": manifest["payload"]["selectors"]["source_dirs"] = ["force-app"]
    assert planner.build_revert_command(manifest, tmp_path) is None


def test_child_label_does_not_restore_whole_aggregate(tmp_path):
    record = capture(tmp_path, "labels/CustomLabels.labels-meta.xml", "CustomLabel", "Example", "<CustomLabels><labels><fullName>Example</fullName></labels><labels><fullName>Neighbor</fullName></labels></CustomLabels>")
    assert planner.build_revert_command(snapshot([record], ["CustomLabel:Example"]), tmp_path) is None


def test_capability_requires_complete_original_scope(tmp_path):
    payload = field_fixture(tmp_path)["payload"]
    payload["selectors"]["metadata_args"].append("CustomField:Request__c.Unknown__c")
    assert revert_capabilities.compute_revertibility("deploy_metadata", payload)["automatic_revertible"] is False


def test_selected_name_cannot_point_to_valid_checksummed_sibling_file(tmp_path):
    manifest = field_fixture(tmp_path)
    selected, _, sibling = manifest["payload"]["files"]
    selected["filePath"], selected["before_checksum"] = sibling["filePath"], sibling["before_checksum"]
    assert planner.build_revert_command(manifest, tmp_path) is None


@pytest.mark.parametrize("state", ["absent", "unknown", "retrieve_failed"])
def test_whole_object_with_known_uncaptured_child_cannot_silently_restore_partially(tmp_path, state):
    manifest = field_fixture(tmp_path)
    manifest["payload"]["selectors"]["metadata_args"] = ["CustomObject:Request__c"]
    manifest["payload"]["files"][0]["before_state"] = state
    assert planner.build_revert_command(manifest, tmp_path) is None
    assert revert_capabilities.compute_revertibility("deploy_metadata", manifest["payload"])["automatic_revertible"] is False


@pytest.mark.parametrize("missing", ["body", "meta"])
def test_apex_required_companion_cannot_be_omitted(tmp_path, missing):
    body = capture(tmp_path, "classes/Example.cls", "ApexClass", "Example", "public class Example {}")
    meta = capture(tmp_path, "classes/Example.cls-meta.xml", "ApexClass", "Example")
    scope.write_capture_inventory(tmp_path / "metadata-before")
    Path((body if missing == "body" else meta)["filePath"]).unlink()
    assert planner.build_revert_command(snapshot([meta if missing == "body" else body], ["ApexClass:Example"]), tmp_path) is None


def test_legacy_apex_with_both_indexed_files_remains_supported(tmp_path):
    body = capture(tmp_path, "classes/Example.cls", "ApexClass", "Example", "public class Example {}")
    meta = capture(tmp_path, "classes/Example.cls-meta.xml", "ApexClass", "Example")
    command = planner.build_revert_command(snapshot([body, meta], ["ApexClass:Example"]), tmp_path)
    assert set(selectors(command)) == {body["filePath"], meta["filePath"]}


def test_legacy_unindexed_companion_is_not_assumed_to_be_original(tmp_path):
    body = capture(tmp_path, "classes/Example.cls", "ApexClass", "Example", "public class Example {}")
    capture(tmp_path, "classes/Example.cls-meta.xml", "ApexClass", "Example")
    assert planner.build_revert_command(snapshot([body], ["ApexClass:Example"]), tmp_path) is None


@pytest.mark.parametrize("change", ["add", "remove", "modify"])
def test_bundle_cannot_import_unrecorded_or_changed_companion(tmp_path, change):
    record = capture(tmp_path, "lwc/example/example.js-meta.xml", "LightningComponentBundle", "example")
    js = Path(record["filePath"]).with_name("example.js")
    js.write_text("original", encoding="utf-8")
    scope.write_capture_inventory(tmp_path / "metadata-before")
    if change == "add": js.with_name("uncaptured.js").write_text("new", encoding="utf-8")
    elif change == "remove": js.unlink()
    else: js.write_text("modified", encoding="utf-8")
    assert planner.build_revert_command(snapshot([record], ["LightningComponentBundle:example"]), tmp_path) is None


@pytest.mark.parametrize("link_parent", [False, True])
def test_snapshot_or_parent_symlink_cannot_cross_capture_boundary(tmp_path, link_parent, make_link):
    real = tmp_path / "real" / "snapshot"
    manifest = field_fixture(real)
    alias = tmp_path / "alias"
    make_link(alias, real.parent if link_parent else real)
    selected_dir = alias / "snapshot" if link_parent else alias
    assert planner.build_revert_command(manifest, selected_dir) is None


def test_traversal_source_path_is_not_returned_for_staging(tmp_path):
    manifest = field_fixture(tmp_path)
    record = manifest["payload"]["files"][0]
    record["filePath"] = str(tmp_path / "metadata-before" / ".." / "metadata-before" / "objects/Request__c/fields/Note__c.field-meta.xml")
    assert planner.build_revert_command(manifest, tmp_path) is None


def test_retrieve_records_inventory_for_companion_not_listed_by_cli(tmp_path, monkeypatch):
    import subprocess
    def retrieve(command, **kwargs):
        base = Path(kwargs["cwd"]) / "retrieved" / "classes"
        base.mkdir(parents=True)
        body = base / "Example.cls"; body.write_text("public class Example {}", encoding="utf-8")
        (base / "Example.cls-meta.xml").write_text("<ApexClass/>", encoding="utf-8")
        result = {"status": 0, "result": {"status": "Succeeded", "files": [{"type": "ApexClass", "fullName": "Example", "state": "Changed", "filePath": str(body)}]}}
        return subprocess.CompletedProcess(command, 0, json.dumps(result), "")
    monkeypatch.setattr(snapshot_pre.subprocess, "run", retrieve)
    captured = snapshot_pre.run_pre_snapshot_retrieve(["ApexClass:Example"], "synthetic", tmp_path / "metadata-before")
    inventory = json.loads((tmp_path / "metadata-before" / scope.INVENTORY_FILE).read_text(encoding="utf-8"))
    assert set(inventory["files"]) == {"classes/Example.cls", "classes/Example.cls-meta.xml"}
    record = captured.files[0]
    payload = snapshot([{"type": record.type, "fullName": record.fullName, "before_state": record.state, "filePath": record.file_path, "before_checksum": record.checksum}], ["ApexClass:Example"])
    assert len(selectors(planner.build_revert_command(payload, tmp_path))) == 2


def test_drift_checks_only_requested_field_not_incidental_parent(tmp_path, monkeypatch):
    manifest = field_fixture(tmp_path)
    record = manifest["payload"]["files"][0]
    seen = []
    def retrieve(selectors, target, output, timeout_seconds):
        seen.extend(selectors)
        path = output / "objects/Request__c/fields/Note__c.field-meta.xml"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(Path(record["filePath"]).read_bytes())
        return snapshot_pre.RetrieveResult("Succeeded", [snapshot_pre.FileClassification("CustomField", "Request__c.Note__c", "present", record["before_checksum"], str(path), None)], output / "result.json")
    monkeypatch.setattr(snapshot_pre, "run_pre_snapshot_retrieve", retrieve)
    stale_detector.capture_deployment_state(tmp_path, manifest, "synthetic")
    seen.clear()
    result = stale_detector.classify_metadata_drift(tmp_path, manifest, "synthetic")
    assert seen == ["CustomField:Request__c.Note__c"]
    assert len(result) == 1 and result[0].state is stale_detector.DriftState.PRESENT_SAME


@pytest.mark.parametrize("inside_project", [True, False])
def test_wrapper_recovery_uses_only_scoped_source_even_inside_unrelated_project(tmp_path, monkeypatch, inside_project):
    manifest = field_fixture(tmp_path)
    observed = {}
    class Context:
        def __init__(self, **kwargs):
            self.manifest = {'snapshot_id': 'child'}; self.snap_dir = tmp_path / "revert-child"; self.snapshot_id = "child"
        def resolve_org(self): return 0
        def acquire_org_lock(self): return 0
        def release_lock(self): pass
        def init_snapshot_dir(self): self.snap_dir.mkdir()
        def set_revert_capabilities(self): pass
        def save(self): pass
        def update_phase(self, *args, **kwargs): pass
    def invoke(command, timeout_seconds, cwd):
        project = Path(cwd)
        observed["paths"] = sorted(p.relative_to(project/"force-app").as_posix() for p in (project/"force-app").rglob("*") if p.is_file())
        observed["command"] = command
        assert json.loads((project/"sfdx-project.json").read_text(encoding="utf-8"))["packageDirectories"][0]["path"] == "force-app"
        return 0, json.dumps({"status": 0, "result": {"id": "0Af000000000001AAA", "status": "Succeeded", "done": True, "success": True}}), ""
    monkeypatch.setattr(_common, "WrapperContext", Context)
    monkeypatch.setattr(_common, "in_sfdx_project", lambda: inside_project)
    monkeypatch.setattr(_common, "run_sf_subprocess", invoke)
    import argparse
    args = argparse.Namespace(target_org="synthetic", metadata=[], manifest=[], source_dir=selectors(planner.build_revert_command(manifest, tmp_path)), pre_destructive_changes=None, dry_run=False, invoking_intent="synthetic", operation_type="revert", parent_snapshot_id="scope-test")
    assert deploy.run(args) == 0
    assert observed["paths"] == ["objects/Request__c/fields/Note__c.field-meta.xml"]
    assert observed["command"][observed["command"].index("--source-dir")+1] == "force-app"


def test_a_metadata_restore_ignores_source_tracking_conflicts(tmp_path):
    """The restore runs from a new temporary project, so on an org that tracks source changes the CLI reports the very
    change being undone as a conflict and stops. Torque's own check for later changes has already passed by then."""
    from jsc_revert.cli import build_parser
    command = planner.build_revert_command(field_fixture(tmp_path), tmp_path)
    assert command.count("--ignore-conflicts") == 1
    args = build_parser().parse_args(command[command.index("deploy"):])
    assert args.operation_type == "revert" and "--ignore-conflicts" in deploy._options(args)


@pytest.mark.parametrize("damaged", [None, {}, {"type": "CustomField", "fullName": []},
                                      {"type": "CustomField", "filePath": [], "fullName": "Acme.Name__c",
                                       "before_state": "present"}])
def test_damaged_record_cannot_shrink_or_crash_a_wildcard_restore(tmp_path, damaged):
    manifest = field_fixture(tmp_path)
    manifest["payload"]["selectors"]["metadata_args"] = ["CustomField"]
    manifest["payload"]["files"][2] = damaged
    assert planner.build_revert_command(manifest, tmp_path) is None


def test_inventory_format_needs_a_real_version(tmp_path):
    manifest = field_fixture(tmp_path)
    root = tmp_path / "metadata-before"
    scope.write_capture_inventory(root)
    path = root / scope.INVENTORY_FILE
    inventory = json.loads(path.read_text(encoding="utf-8"))
    inventory["schema"] = True
    path.write_text(json.dumps(inventory), encoding="utf-8")
    assert planner.build_revert_command(manifest, tmp_path) is None


@pytest.mark.parametrize("xml", [
    '<Flow xmlns="https://example.com/other"/>',
    '<?xml version="1.0" encoding="acme-unknown"?><Flow/>',
])
def test_unknown_metadata_format_gives_no_plan(tmp_path, xml):
    row = capture(tmp_path, "flows/Acme.flow-meta.xml", "Flow", "Acme", xml)
    assert planner.build_revert_command(snapshot([row], ["Flow:Acme"]), tmp_path) is None


def test_vanished_folder_is_a_scope_error_not_a_crash(tmp_path):
    with pytest.raises(scope.MetadataScopeError, match="could not be read"):
        list(scope._source_files(tmp_path / "lwc" / "gone"))


@pytest.mark.parametrize("tag, linked", [(0, False), (0x9000001A, False), (0xA0000003, True), (0xA000000C, True)])
def test_only_redirecting_reparse_points_count_as_links(monkeypatch, tag, linked):
    """A cloud file (0x9...) is an ordinary file; a junction or a symbolic link leads elsewhere."""
    from types import SimpleNamespace

    from jsc_revert import bundle

    info = SimpleNamespace(st_mode=0o100600, st_reparse_tag=tag)
    monkeypatch.setattr(Path, "lstat", lambda self: info)
    result = bundle.is_link(Path("snapshot"))
    monkeypatch.undo()
    assert result is linked


def test_missing_path_is_no_link(tmp_path):
    from jsc_revert import bundle

    assert bundle.is_link(tmp_path / "absent") is False


@pytest.mark.parametrize("encoded,plain,other", [
    ("%2a", "*", "more"), ("%3F", "?", "x"), ("%5bAB]", "[AB]", "A"),
    ("%252A", "%252A", "*"), ("%2528", "%2528", "("),
])
def test_encoded_glob_characters_are_literal_even_next_to_a_pattern(encoded, plain, other):
    selector = f"layout:Ac*{encoded}?"
    assert scope.matches_selector(selector, "Layout", f"Acme{plain}1")
    assert not scope.matches_selector(selector, "Layout", f"Acme{other}1")


@pytest.mark.parametrize("inline", [True, False])
def test_missing_component_message_uses_the_same_identity_as_the_file(tmp_path, inline):
    message = "Entity of type 'Layout' named 'Acme (Old)' cannot be found"
    row = {"type": "layout", "fullName": "Acme %28Old%29", "state": "Failed"}
    reply = {"result": {"status": "Succeeded", "files": [row]}}
    if inline:
        row["error"] = message
    else:
        reply["result"]["messages"] = [{"problem": message}]
    snapshot_pre.confirmed_retrieve(reply)
    item, = snapshot_pre.classify_retrieve_result(reply, tmp_path)
    assert item.state == "absent" and item.fullName == row["fullName"]
    row["fullName"] = "Acme %2528Old%2529"
    with pytest.raises(ValueError):
        snapshot_pre.confirmed_retrieve(reply)
    assert snapshot_pre.classify_retrieve_result(reply, tmp_path)[0].state == "retrieve_failed"


def test_lowercase_object_includes_only_its_own_children_with_either_spelling(tmp_path):
    payload = field_fixture(tmp_path)["payload"]
    payload["selectors"]["metadata_args"] = ["customobject:Request__c"]
    field, parent, sibling = payload["files"]
    field.update(type="CUSTOMFIELD", fullName="Request__c%2ENote__c")
    parent.update(type="customObject", fullName="%52equest__c")
    payload["files"].append(capture(tmp_path, "objects/Other/fields/X.field-meta.xml", "CustomField", "Other.X"))
    assert set(scope.recovery_files(payload, tmp_path)) == {Path(item["filePath"]) for item in (field, parent, sibling)}
    sibling["before_state"] = "absent"
    with pytest.raises(scope.MetadataScopeError):
        scope.selected_records(payload)


def test_encoded_characters_inside_a_raw_glob_class_are_already_literal():
    for char in "A*?[":
        assert scope.matches_selector("Flow:Acme[A%2A%3F%5B]", "Flow", "Acme" + char)
    assert not scope.matches_selector("Flow:Acme[A%2A%3F%5B]", "Flow", "AcmeB")


def test_derived_source_uses_the_component_spelling_once(tmp_path):
    record = capture(tmp_path, "layouts/Acme (Old).layout-meta.xml", "Layout", "Acme (Old)")
    root = tmp_path / "metadata-before"
    row = {"type": "LAYOUT", "fullName": "Acme %28Old%29", "state": "Created"}
    result, = snapshot_pre.classify_retrieve_result({"result": {"files": [row]}}, root)
    assert result.state == "present" and result.file_path == record["filePath"]
    row["fullName"] = "Acme %2528Old%2529"
    assert snapshot_pre.classify_retrieve_result({"result": {"files": [row]}}, root)[0].state == "retrieve_failed"


@pytest.mark.parametrize("kind,files", [
    ("ApexClass", ["classes/%41cme.cls", "classes/%41cme.cls-meta.xml"]),
    ("StaticResource", ["staticresources/%41cme.resource", "staticresources/%41cme.resource-meta.xml"]),
    ("LightningComponentBundle", ["lwc/%41cme/%41cme.js", "lwc/%41cme/%41cme.js-meta.xml"]),
])
def test_matching_does_not_rewrite_captured_paths(tmp_path, kind, files):
    records = [capture(tmp_path, path, kind, "Acme") for path in files]
    payload = snapshot(records, [f"{kind}:Acme"])["payload"]
    assert set(scope.recovery_files(payload, tmp_path)) == {Path(row["filePath"]) for row in records}


@pytest.mark.parametrize("relative,name", [
    ("layouts/Acme/Neighbor.layout-meta.xml", "Acme%2FNeighbor"),
    ("%6Cayouts/Acme.layout-meta.xml", "Acme"),
    ("layouts/Acme%2Elayout-meta.xml", "Acme"),
])
def test_decoding_a_name_cannot_change_the_required_path_structure(tmp_path, relative, name):
    record = capture(tmp_path, relative, "Layout", name)
    payload = snapshot([record], ["Layout:" + name])["payload"]
    with pytest.raises(scope.MetadataScopeError):
        scope.recovery_files(payload, tmp_path)


@pytest.mark.parametrize("kind", ["inventory", "verify", "read-inventory", "read-xml"])
def test_unreadable_file_gives_the_same_plain_message_as_a_folder(tmp_path, monkeypatch, kind):
    payload = field_fixture(tmp_path)["payload"]
    root = tmp_path / "metadata-before"
    source = Path(payload["files"][0]["filePath"])
    if kind != "inventory":
        scope.write_capture_inventory(root)
    if kind == "read-inventory":
        source = root / scope.INVENTORY_FILE
    read = Path.read_text if kind == "read-inventory" else Path.read_bytes

    def deny(path, *args, **kwargs):
        if path == source:
            raise PermissionError(13, "private OS text", str(path))
        return read(path, *args, **kwargs)

    if kind == "read-xml":
        monkeypatch.setattr(scope.ET, "parse", deny)
    else:
        monkeypatch.setattr(Path, read.__name__, deny)
    with pytest.raises(scope.MetadataScopeError) as problem:
        if kind == "inventory":
            scope.write_capture_inventory(root)
        else:
            scope.recovery_files(payload, tmp_path)
    assert str(problem.value) == "Captured source could not be read completely."
    assert (root / scope.INVENTORY_FILE).exists() == (kind != "inventory")


@pytest.mark.parametrize("tag", [0xA0000003, 0xA000000C, 0xA000001D, 0x9000001A, 0])
def test_metadata_and_bundle_share_the_windows_link_rule(tmp_path, monkeypatch, tag):
    from types import SimpleNamespace
    from jsc_revert import bundle

    payload = field_fixture(tmp_path)["payload"]
    root = tmp_path / "metadata-before"
    file = Path(payload["files"][0]["filePath"])
    lstat = Path.lstat

    def reparse(path):
        info = lstat(path)
        if path == target:
            return SimpleNamespace(st_mode=info.st_mode, st_reparse_tag=tag, st_file_attributes=0x400)
        return info

    target = file
    monkeypatch.setattr(Path, "lstat", reparse)
    if tag & 0x20000000:
        assert bundle.is_link(file)
        with pytest.raises(scope.MetadataScopeError):
            scope.write_capture_inventory(root)
        with pytest.raises(scope.MetadataScopeError):
            scope.recovery_files(payload, tmp_path)
    else:
        assert not bundle.is_link(file)
        assert scope.recovery_files(payload, tmp_path) == [file]

    # A cloud folder can be read but is never a safe parent for publishing a snapshot.
    target = root
    with pytest.raises(scope.MetadataScopeError):
        scope.write_capture_inventory(root)
    assert not (root / scope.INVENTORY_FILE).exists()
    monkeypatch.setattr(bundle, "revert_dir", lambda: tmp_path)
    target = tmp_path / "001-acme"
    with pytest.raises(ValueError, match="link|reparse"):
        bundle.new_snapshot_dir("001", "acme")


def test_contradictory_before_states_cannot_be_captured_under_two_spellings(tmp_path):
    payload = field_fixture(tmp_path)["payload"]
    payload["files"].append({"type": "customfield", "fullName": "Request__c%2ENote__c", "before_state": "absent"})
    with pytest.raises(scope.MetadataScopeError):
        scope.selected_records(payload, include_absent=True)
