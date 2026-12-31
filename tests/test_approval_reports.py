"""Approval progress, view and log output with ordinary file and clock differences."""
from fnmatch import fnmatchcase
import hashlib
import io
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from test_approval import ORGS, YES, request, setup
from torque import approval, consent, workspace as ws


def test_payload_name_in_a_different_encoding(tmp_path, monkeypatch):
    # The name returned by a POSIX directory listing for a Latin-1 filename.
    path = tmp_path / b"caf\xe9.txt".decode("utf-8", "surrogateescape")
    monkeypatch.setattr(approval, "_payload_entries", lambda *a, **kw: [(path, "a" * 64)])
    with pytest.raises(ws.WorkspaceError, match="UTF-8"):
        approval.payload_digest(["sf", "project", "deploy", "start", "-d", "."], tmp_path)


def test_decision_does_not_create_missing_folders(setup):
    root, *_ = setup
    req = request(*setup)
    consumed = approval._dirs(root, "Acme", create=False)["consumed"]
    consumed.rename(consumed.with_name("saved"))
    assert approval.decision(root, "Acme", req["id"])[0] == "pending"
    assert not consumed.exists()


def test_view_names_the_deploy_alias():
    assert approval.operation_for("command", "sf start deploy project".split(), None) == "deploy"


def test_log_since_uses_instants():
    cutoff = "2026-12-25T12:00:00+01:00"
    assert not approval._before(cutoff, "2026-12-25T11:30:00+00:00")
    assert approval._before(cutoff, "2026-12-25T12:30:00+02:00")
    assert approval._before("2026-12-25", "2026-12-24T23:59:59+00:00")
    assert not approval._before(cutoff, "unreadable")


def test_log_since_with_z_and_short_fractions():
    assert approval._before("2026-11-01T01:30:00.2-04:00", "2026-11-01T05:30:00.1Z")
    assert not approval._before("2026-11-01T05:30:00.1Z", "2026-11-01T01:30:00.2-05:00")


def test_audit_trail_with_a_windows_editor_signature(tmp_path):
    path = tmp_path / "acme.json"
    rows = [{"CreatedDate": "2026-11-01T05:30:00.000+0000", "Display": "Acmé"}]
    path.write_bytes((json.dumps(rows, ensure_ascii=False) + "\r\n").encode("utf-8-sig"))
    assert approval._audit_trail_rows(path) == rows


def test_no_extra_poll_at_deadline(monkeypatch):
    monkeypatch.setattr(approval, "decision", lambda *a, **kw: ("pending", {}))
    ticks = iter([0, 99, 99.999, 100.001])
    sleeps = []
    state, _ = approval.wait_for_decision(None, None, None, 100, clock=lambda: next(ticks, 101), sleep=sleeps.append)
    assert state == "timeout" and sum(sleeps) < .01


def test_brackets_in_the_working_folder_are_literal():
    reads, _ = approval.delegated_path_patterns("acme", "work/acme [old]/project")
    for filename in ("work/acme [old]/project/A.cls", "work/acme [old]/sfdx-project.json"):
        assert any(fnmatchcase(filename, pattern) for pattern in reads)


def test_wait_requires_positive_interval(monkeypatch):
    monkeypatch.setattr(approval, "decision", lambda *a, **kw: ("pending", {}))
    ticks = iter(range(12))
    with pytest.raises(ws.WorkspaceError, match="poll"):
        approval.wait_for_decision(None, None, None, 10, poll=0, clock=lambda: next(ticks), sleep=lambda n: None)


def _review(setup, **options):
    root, *_ = setup
    req = request(*setup)
    out = io.StringIO()
    with pytest.raises(ws.WorkspaceError, match="confirmation code"):
        approval.grant(root, "Acme", req["id"], resolve=ORGS.get, presence=YES, confirm=lambda: False,
                       out=out, **options)
    return out.getvalue()


JOB = {"id": "0Af000000000001AAA", "done": True, "success": True, "checkOnly": True, "status": "Succeeded"}


@pytest.mark.parametrize("update", [
    {"status": None, "success": "false"}, {"success": False}, {"done": False}, {"done": 1},
    {"checkOnly": None}, {"checkOnly": "false"}, {"id": "0Af000000000002AAA"},
    {"jobId": "0Af000000000002AAA"}, {"numberTestErrors": 1}, {"numberComponentErrors": 1},
    {"status": "Acme private text"}, {"details": {"runTestResult": {"numFailures": 1}}},
    {"id": "0Af000000000001BBB"}, {"id": None},
])
def test_validation_evidence_must_agree(setup, update):
    screen = _review(setup, report=lambda *_: {**JOB, **update})
    assert "Succeeded" not in screen and "Acme private text" not in screen
    assert "unknown" in screen or "could not be read" in screen


def test_validation_evidence_names_positive_result_and_actual_deploy(setup):
    assert "Check-only:  0Af000000000001AAA Succeeded" in _review(setup, report=lambda *_: JOB)
    assert "NOT a check-only job" in _review(setup, report=lambda *_: {**JOB, "checkOnly": False})


@pytest.mark.parametrize("code, status", [(1, 0), (0, 1), (0, False), (0, "error")])
def test_failed_validation_read_is_unavailable(monkeypatch, code, status):
    reply = SimpleNamespace(returncode=code, stdout=json.dumps({"status": status, "result": JOB}))
    monkeypatch.setattr("jsc_common.tools.run", lambda *a, **kw: reply)
    assert approval.live_deploy_report(JOB["id"], "acme-prod") is None


@pytest.mark.parametrize("data", [
    None, {}, {"status": 1, "result": {"records": []}}, {"result": {"done": False, "records": []}},
    {"status": 0, "result": {"records": []}},
    {"records": [], "totalSize": 1}, {"records": [None]}, [{"CreatedDate": "wrong", "Display": "Acme"}],
    [{"CreatedDate": "2026-01-01T00:00:00Z", "Display": []}],
])
def test_incomplete_audit_trail_cannot_pass_as_empty(tmp_path, data):
    path = tmp_path / "audit.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ws.WorkspaceError, match="audit trail"):
        approval._audit_trail_rows(path)


def test_audit_rows_in_older_exports_still_show_drift(setup, tmp_path):
    path = tmp_path / "audit.json"
    rows = [{"CreatedDate": "2040-01-01T00:00:00.000+0000", "Display": "Changed Case_Escalation"}]
    for data in (rows, {"records": rows}, {"status": 0, "result": {"records": rows, "done": True, "totalSize": 1}}):
        path.write_text(json.dumps(data), encoding="utf-8")
        assert "Setup changed after" in _review(setup, audit_trail=path)


def test_files_changing_during_review_do_not_mix_two_versions(setup):
    root, _, _, project = setup
    req = request(*setup)

    def resolve(alias):
        path = project / "force-app/main/default/flows/Case_Escalation.flow-meta.xml"
        path.write_text("<Flow>new</Flow>", encoding="utf-8")
        return ORGS[alias]

    with pytest.raises(ws.WorkspaceError, match="changed"):
        approval.request_view(root, "Acme", req["id"], resolve=resolve)


def _request_file(root, req):
    return root / "clients/acme/approvals/requests" / f"{req['id']}.json"


@pytest.mark.parametrize("edits", [
    {"change": None}, {"change": "wrong"}, {"created_at": "9999-12-31T23:59:59+00:00"},
    {"validated_job": 7}, {"manual_recovery": {}}, {"kind": "mcp", "mcp": ["acme"]},
    {"kind": "browser", "purpose": ["Acme field"], "browser_minutes": 15},
    {"initiative": "beta"}, {"org_id_18": []}, {"before_state_event": True},
])
def test_review_catches_malformed_request_fields(setup, edits):
    root, *_ = setup
    req = request(*setup)
    _request_file(root, req).write_text(json.dumps({**req, **edits}), encoding="utf-8")
    with pytest.raises(ws.WorkspaceError):
        approval.request_view(root, "Acme", req["id"], resolve=ORGS.get)


@pytest.mark.parametrize("edits", [{"created_at": []}, {"created_at": "wrong"}, {"kind": "other"}])
def test_wait_checks_request_too(setup, edits):
    root, *_ = setup
    req = request(*setup)
    _request_file(root, req).write_text(json.dumps({**req, **edits}), encoding="utf-8")
    with pytest.raises(ws.WorkspaceError):
        approval.decision(root, "Acme", req["id"])


@pytest.mark.parametrize("shape", ["duplicate", "link", "depth", "pipe"])
def test_review_reads_one_regular_unambiguous_record(setup, shape, monkeypatch):
    root, *_ = setup
    req = request(*setup)
    path = _request_file(root, req)
    if shape == "link":
        original = path.rename(path.with_suffix(".original"))
        try:
            path.symlink_to(original)
        except OSError:
            pytest.skip("links unavailable")
    elif shape == "pipe":
        if not hasattr(os, "mkfifo"):
            pytest.skip("pipes unavailable")
        path.rename(path.with_suffix(".original"))
        os.mkfifo(path)
        read = Path.read_bytes

        def no_pipe(p):
            assert p != path, "a read here would hang"
            return read(p)
        monkeypatch.setattr(Path, "read_bytes", no_pipe)
    elif shape == "depth":
        path.write_text("[" * 1500 + "]" * 1500, encoding="utf-8")
    else:
        path.write_text('{"client":"beta",' + json.dumps(req)[1:], encoding="utf-8")
    with pytest.raises(ws.WorkspaceError):
        approval.request_view(root, "Acme", req["id"], resolve=ORGS.get)


@pytest.mark.parametrize("step", ["view", "grant"])
def test_old_request_stays_with_its_org_after_consent_replacement(setup, tmp_path, step):
    root, *_ = setup
    req = request(*setup)
    moved = {"acme-prod": ORGS["acme-prod"]._replace(org_id_18="00D000000000009AAA")}
    consent.record_consent(root, "Acme", "2026-12-15", tmp_path / "a.pdf", ["metadata"], ["acme-prod"],
                           [], presence=YES, resolve=moved.get)
    consent.sign_off(root, "Acme", "Reviewer", presence=YES)
    with pytest.raises(ws.WorkspaceError, match="org ID"):
        if step == "view":
            approval.request_view(root, "Acme", req["id"], resolve=moved.get)
        else:
            approval.grant(root, "Acme", req["id"], resolve=moved.get, presence=YES, confirm=lambda: True,
                           out=io.StringIO())
    assert not approval.list_approvals(root, "Acme")


@pytest.mark.parametrize("step", ["append_approval_event", "add_note"])
def test_partial_request_save_names_the_record_to_check(setup, monkeypatch, step):
    root, cid, _, project = setup

    def failed(*args, **kwargs):
        raise ws.WorkspaceError("save failed")

    monkeypatch.setattr(approval.changes, step, failed)
    with pytest.raises(ws.WorkspaceError) as caught:
        request(root, cid, None, project, manual_recovery="Restore the original flow from the Acme archive.")
    saved, = approval.list_requests(root, "Acme")
    assert saved["id"] in str(caught.value) and "saved" in str(caught.value)


@pytest.mark.parametrize("reader", [approval.list_requests, approval.list_approvals])
def test_inventory_does_not_create_approval_folders(setup, reader):
    root, *_ = setup
    directory = root / "clients/beta/approvals"
    assert reader(root, "Beta") == []
    assert not directory.exists()


@pytest.mark.parametrize("name,reader", [("requests", approval.list_requests), ("granted", approval.list_approvals)])
@pytest.mark.parametrize("damage", ["client", "name", "truncated", "link", "missing_fields"])
def test_inventory_cannot_show_foreign_or_damaged_records_as_good(setup, name, reader, damage):
    from test_approval import granted
    root, *_ = setup
    req, record = granted(*setup)
    item = req if name == "requests" else record
    path = root / "clients/acme/approvals" / name / f"{item['id']}.json"
    if damage == "truncated":
        path.write_text("{", encoding="utf-8")
    elif damage == "link":
        original = path.rename(path.with_suffix(".original"))
        try:
            path.symlink_to(original)
        except OSError:
            pytest.skip("links unavailable")
    else:
        if damage == "client":
            item.update(client="beta", command="Beta private")
        elif damage == "name":
            item["id"] = item["id"][:4] + "0" * 12
        else:
            del item["command"]
        path.write_text(json.dumps(item), encoding="utf-8")
    with pytest.raises(ws.WorkspaceError) as caught:
        reader(root, "Acme")
    assert "Beta private" not in str(caught.value)


@pytest.mark.parametrize("name,reader", [
    ("requests", approval.list_requests), ("granted", approval.list_approvals), ("consumed", approval.approval_log),
    ("granted", approval.approval_log), ("granted", approval.decision),
])
def test_unreadable_approval_directory_is_not_empty(setup, name, reader, monkeypatch):
    root, *_ = setup
    req = request(*setup)
    directory = root / "clients/acme/approvals" / name
    scan = os.scandir

    def fail(path):
        if isinstance(path, (str, Path)) and Path(path) == directory:
            raise PermissionError("cannot list")
        return scan(path)
    monkeypatch.setattr(os, "scandir", fail)
    args = (req["id"],) if reader is approval.decision else ()
    with pytest.raises(ws.WorkspaceError, match=name):
        reader(root, "Acme", *args)


@pytest.mark.parametrize("since", ["not-a-date", "2026-02-29", ""])
def test_log_does_not_drop_an_invalid_time_filter(setup, since):
    root, *_ = setup
    with pytest.raises(ws.WorkspaceError, match="since"):
        approval.approval_log(root, "Acme", since=since)


def test_log_uses_instants_to_link_later_observations(setup, monkeypatch):
    root, cid, *_ = setup
    events = [{"kind": "approval_consume", "org_alias": "acme-prod", "validated_job": "0Af000000000001AAA",
               "created_at": "2026-12-15T12:00:00+01:00"}]
    for when, job in [("2026-12-15T11:30:00+00:00", "0Af000000000001AAA"),
                      ("2026-12-15T12:30:00+02:00", "0Af000000000002AAA")]:
        events.append({"kind": "metadata_observation", "target_org": "acme-prod", "created_at": when,
                       "result": "pass", "job_id": job})
    monkeypatch.setattr(approval.changes, "get_change", lambda *_: {"id": cid, "events": events})
    row, = approval.approval_log(root, "Acme")
    assert row["later_observations"] == [{"job_id": "0Af000000000001AAA", "result": "pass", "linked": True}]


@pytest.mark.parametrize("changes", [
    {"client": "beta"}, {"workspace": "other"}, {"id": "launch-111111111111"}, {"schema": "other"},
    {"created_at": "not a time"}, {"via": []}, {"kind": ["Beta private"]},
])
def test_damaged_launch_stays_a_problem_without_private_content(setup, changes):
    root, *_ = setup
    folder = approval._dirs(root, "Acme")["consumed"]
    record = {"schema": "torque.launch/1", "id": "launch-aaaaaaaaaaaa", "kind": "human", "via": "presence",
              "client": "acme", "workspace": str(root), "pid": 1, "pid_started": "x",
              "created_at": "2026-12-15T12:00:00+00:00", "approver": {"approver": "Beta private"}, **changes}
    (folder / "launch-aaaaaaaaaaaa.launch").write_text(json.dumps(record), encoding="utf-8")
    row, = [r for r in approval.approval_log(root, "Acme") if r["kind"] == "launch"]
    assert row["problem"] and "Beta private" not in json.dumps(row)


def test_a_launch_from_before_the_workspace_moved_keeps_its_time_and_kind(setup):
    root, *_ = setup
    folder = approval._dirs(root, "Acme")["consumed"]
    record = {"schema": "torque.launch/1", "id": "launch-aaaaaaaaaaaa", "kind": "human", "via": "presence",
              "client": "acme", "workspace": str(root.parent / "older name"), "pid": 1, "pid_started": "x",
              "created_at": "2026-12-15T12:00:00+00:00", "approver": {"approver": "jo"}}
    (folder / "launch-aaaaaaaaaaaa.launch").write_text(json.dumps(record), encoding="utf-8")
    row, = [r for r in approval.approval_log(root, "Acme", since="2026-12-15") if r["kind"] == "launch"]
    assert (row["created_at"], row["approver_kind"], row["verified"]) == (record["created_at"], "human", False)
    assert "another path" in row["problem"]
    assert not [r for r in approval.approval_log(root, "Acme", since="2026-12-16") if r["kind"] == "launch"]


@pytest.mark.parametrize("name,reader", [("requests", approval.list_requests), ("granted", approval.list_approvals)])
def test_one_bad_file_does_not_hide_the_others(setup, name, reader, capsys):
    from test_approval import granted
    from torque import cli
    root, *_ = setup
    req, record = granted(*setup)
    good = req if name == "requests" else record
    folder = root / "clients/acme/approvals" / name
    (folder / f"{good['id'][:4]}000000000000.json").write_text("{", encoding="utf-8")
    (folder / f"{good['id']} 2.json").write_bytes((folder / f"{good['id']}.json").read_bytes())
    problems = []
    assert [row["id"] for row in reader(root, "Acme", problems)] == [good["id"]]
    assert len(problems) == 2 and all("invalid" in problem for problem in problems)
    assert cli.main(["approval", "list", "--workspace", str(root), "--client", "Acme"]) == 0
    text = capsys.readouterr().out
    assert req["id"] in text and text.count("Not read: ") == 2
    assert cli.main(["approval", "list", "--workspace", str(root), "--client", "Acme", "--json"]) == 0
    assert len(json.loads(capsys.readouterr().out)["problems"]) == 2


def test_bad_id_on_an_unrelated_grant_cannot_break_the_log(setup):
    root, *_ = setup
    folder = approval._dirs(root, "Acme")["granted"]
    (folder / "apr-000000000000.json").write_text('{"id":[],"delegated":true}', encoding="utf-8")
    assert not [r for r in approval.approval_log(root, "Acme") if r["kind"] == "approval_grant"]


def _recovery_request(setup, *, damaged=False):
    root, cid, _, project = setup
    org = ORGS["acme-sbx"].org_id_18
    identifier = "abcdef0123456789"
    snap = root / "clients/acme/state/revert" / f"{org[:15]}-acme-sbx" / f"20261215T120000Z-{identifier[:8]}"
    snap.mkdir(parents=True)
    from jsc_revert import manifest
    payload = {"record_id": "003000000000001AAA"}
    if not damaged:
        payload["object_api_name"] = "Contact"
    data = {"schema_version": manifest.SCHEMA_VERSION, "org": {"alias": "acme-sbx", "org_id_18": org},
            "operation_type": "data_record_create", "snapshot_id": identifier, "wrapper_command": "acme",
            "operator": "acme", "tooling": {}, "phases": {}, "payload": payload, "revert_capabilities": {},
            "revert": {}}
    manifest.save(snap, data)
    argv = ["torque", "recover", "run", identifier, "--org", "acme-sbx", "--workspace", str(root), "--client", "Acme"]
    return snap, approval.create_request(root, "Acme", cid, "acme-sbx", argv=argv, resolve=ORGS.get, cwd=project)


def test_recovery_review_includes_the_snapshot(setup):
    root, *_ = setup
    snap, req = _recovery_request(setup)
    view = approval.request_view(root, "Acme", req["id"], resolve=ORGS.get)
    assert view["payload"]["digest"] == req["payload_digest"]
    assert (snap / "manifest.json").as_posix() in [f["path"] for f in view["payload"]["files"]]


def test_recovery_review_detects_a_change_before_the_grant(setup):
    root, *_ = setup
    snap, req = _recovery_request(setup)
    view = approval.request_view(root, "Acme", req["id"], resolve=ORGS.get)
    (snap / "notes.txt").write_text("Acme update", encoding="utf-8")
    with pytest.raises(ws.WorkspaceError, match="changed"):
        approval.grant(root, "Acme", req["id"], resolve=ORGS.get, presence=YES, confirm=lambda: True,
                       request_sha256=view["request_sha256"], payload_digest=view["payload"]["digest"],
                       out=io.StringIO())


def test_incomplete_recovery_data_says_that_nothing_would_run(setup):
    root, *_ = setup
    _, req = _recovery_request(setup, damaged=True)
    assert req["recovery_plan"] == []
    shown = io.StringIO()
    approval.grant(root, "Acme", req["id"], resolve=ORGS.get, presence=YES, confirm=lambda: True, out=shown)
    assert "NOTHING (no plan)" in shown.getvalue()


def test_recovery_never_takes_a_snapshot_from_a_linked_org_folder(setup):
    root, *_ = setup
    snap, req = _recovery_request(setup)
    other = root / "clients/beta/state" / snap.parent.name
    other.parent.mkdir(parents=True, exist_ok=True)
    snap.parent.rename(other)
    try:
        snap.parent.symlink_to(other, target_is_directory=True)
    except OSError:
        pytest.skip("links unavailable")
    with pytest.raises(ws.WorkspaceError, match="symlink|another client|cannot read recovery snapshot"):
        approval.grant(root, "Acme", req["id"], resolve=ORGS.get, presence=YES, confirm=lambda: True,
                       out=io.StringIO())


@pytest.mark.parametrize("words, expected", [
    (["torque", "data", "bulk", "delete"], "delete"),
    (["torque", "data", "--workspace", "Acme Files", "--client", "Beta", "bulk", "upsert"], "data upsert"),
    (["torque", "data", "--client=beta", "--workspace", "Acme Files", "update"], "data update"),
    (["sfdx", "force:data:bulk:upsert"], "data upsert"),
    (["sfdx", "force:data:bulk:delete"], "delete"),
    (["sfdx", "force:data:tree:import"], "data import"),
])
def test_operation_names_the_write_instead_of_a_folder_or_bulk(words, expected):
    assert approval.operation_for("command", [*words, "--target-org", "acme"], None) == expected


def test_activity_cannot_append_to_another_clients_file(setup):
    root, *_ = setup
    folder = approval._dirs(root, "Acme")["base"]
    file = root / "clients/beta/context.md"
    saved = file.read_bytes()
    activity = folder / "activity.jsonl"
    try:
        activity.symlink_to(file)
    except (NotImplementedError, OSError):
        pytest.skip("links unavailable")
    with pytest.raises((ws.WorkspaceError, OSError)):
        approval.log_activity(root, "Acme", {"action": "Acme"})
    assert file.read_bytes() == saved


@pytest.mark.parametrize("with_new", [True, False])
def test_an_undo_approval_names_the_new_components_that_stay(setup, with_new):
    from jsc_revert import manifest
    from jsc_revert.metadata_scope import write_capture_inventory
    root, *_ = setup
    snap, _ = _recovery_request(setup)
    saved = snap / "metadata-before" / "flows" / "Reminder.flow-meta.xml"
    saved.parent.mkdir(parents=True)
    saved.write_text("<Flow/>", encoding="utf-8")
    digest = hashlib.sha256(saved.read_bytes()).hexdigest()
    write_capture_inventory(snap / "metadata-before")
    names = ["Reminder", "Welcome"] if with_new else ["Reminder"]
    data = manifest.load(snap)
    data.update(operation_type="deploy_metadata", snapshot_status="complete", payload={
        "selectors": {"metadata_args": [f"Flow:{name}" for name in names]}, "recovery_readiness": "captured",
        "files": [{"type": "Flow", "fullName": "Reminder", "before_state": "present", "before_checksum": digest,
                   "filePath": str(saved)},
                  {"type": "Flow", "fullName": "Welcome", "before_state": "absent", "before_checksum": None,
                   "filePath": None}][:len(names)],
        "after_state": [{"type": "Flow", "fullName": name, "state": "present", "checksum": "0" * 64}
                        for name in names]})
    manifest.save(snap, data)
    root, cid, _, project = setup
    argv = ["torque", "recover", "run", data["snapshot_id"], "--org", "acme-sbx", "--workspace", str(root),
            "--client", "Acme"]
    req = approval.create_request(root, "Acme", cid, "acme-sbx", argv=argv, resolve=ORGS.get, cwd=project)
    shown = io.StringIO()
    approval.grant(root, "Acme", req["id"], resolve=ORGS.get, presence=YES, confirm=lambda: True, out=shown)
    lines = shown.getvalue().splitlines()
    assert any(line.startswith("Recovery:") and "Reminder.flow-meta.xml" in line for line in lines)
    left = [line for line in lines if line.startswith("Not undone:")]
    assert len(left) == with_new and all("Flow:Welcome" in line and "stay in Salesforce" in line for line in left)


@pytest.mark.parametrize("reported, said", [
    (["Reminder", "Welcome"], None), (["Reminder"], "Flow:Welcome. The deploy report did not say whether"),
    (["Reminder", "Welcome", "Other"], "Flow:Other. The deploy sent these too, but undo does not cover them"),
    ("damaged", "Torque could not read what stays as it is"),
])
def test_an_undo_approval_names_what_the_deploy_report_leaves_open(monkeypatch, tmp_path, reported, said):
    from jsc_revert import manifest
    data = {"operation_type": "deploy_metadata", "payload": {
        "selectors": {"metadata_args": ["Flow:Reminder", "Flow:Welcome"]}, "recovery_readiness": "captured",
        "deployed_components": reported if reported == "damaged" else [{"type": "Flow", "fullName": n} for n in reported],
        "files": [{"type": "Flow", "fullName": n, "before_state": "present", "before_checksum": "0" * 64,
                   "filePath": f"flows/{n}.flow-meta.xml"} for n in ("Reminder", "Welcome")]}}
    monkeypatch.setattr(manifest, "load", lambda folder: data)
    text = approval._recovery_left({"recovery_plan": ["x"], "recovery_snapshot_dir": str(tmp_path)})
    assert said in text if said else text == ""
