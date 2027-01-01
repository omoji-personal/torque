"""Report one consistent view of incomplete or changing inputs."""
import json

from torque import approval, consent, doctor_connected


def test_windows_relative_interpreter_is_looked_up_under_the_workspace(tmp_path, monkeypatch):
    workspace = tmp_path / "acme"
    interpreter = workspace / "local env" / "python.exe"
    interpreter.parent.mkdir(parents=True)
    interpreter.write_bytes(b"")
    interpreter.chmod(0o755)
    monkeypatch.chdir(tmp_path)
    command = r'"local env\python.exe" -I -c acme'
    assert doctor_connected._interpreter_problem(command, "fix", workspace) == ""
    monkeypatch.chdir(workspace)
    assert "missing" in doctor_connected._interpreter_problem(command, "fix", tmp_path)


def test_malformed_grants_are_omitted_from_both_counts(tmp_path, monkeypatch):
    row = {"kind": "approval_grant", "approver_kind": "ai", "approver": "acme"}
    monkeypatch.setattr(approval, "approval_log", lambda *a: [row, dict(row, approver=["beta"])])
    history = doctor_connected.approval_history(tmp_path, "acme")
    assert history["malformed"] == 1
    assert doctor_connected.approvals_by_kind(tmp_path, "acme")["ai"] == history["identities"][0]["grants"] == 1


def test_a_null_list_in_older_settings_does_not_crash_doctor(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    (tmp_path / "settings.json").write_text('{"permissions":{"allow":null}}', encoding="utf-8")
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude" / "settings.json").write_text('{"permissions":{"allow":[]}}', encoding="utf-8")
    assert doctor_connected._settings(tmp_path)["permissions"]["allow"] == []


def test_doctor_uses_the_consent_it_read(tmp_path, monkeypatch):
    from torque import workspace as ws
    from torque.presence import Presence
    root = ws.init_workspace(tmp_path / "firm", "Example firm")
    ws.add_client(root, "Acme")
    ws.set_ai_access(root, "connected", approval="required", presence=lambda: Presence(True, ""))
    (root / "clients" / "acme" / "consent.json").write_text(json.dumps({
        "schema": "torque.consent/1", "client": "acme", "status": "active", "agreed_on": "2026-09-01",
        "reviewer": {"name": "R", "signed_off_at": "2026-09-30T10:00:00+00:00"}, "data_allowed": ["metadata"],
        "approved_orgs": [{"alias": "a", "kind": "sandbox", "org_id_18": "00D000000000001AAA"}]}), encoding="utf-8")
    original = consent.load_consent(root, "Acme")
    reads = []

    def changing(*args, **kwargs):
        reads.append(True)
        return original if len(reads) <= 2 else None

    # Count this report's reads only. Launch and history use their own checks.
    from types import SimpleNamespace
    monkeypatch.setattr(doctor_connected, "consent", SimpleNamespace(
        load_consent=changing, consent_problems=consent.consent_problems,
        approved_org=consent.approved_org))
    report = doctor_connected.report(root, "Acme", probe=lambda event: (2, ""))
    assert report["client"]["consent"] == original["status"]
    assert len(reads) == 1


def test_approval_summary_counts_one_read_of_each_log(tmp_path, monkeypatch):
    from torque import workspace as ws
    root = ws.init_workspace(tmp_path / "firm", "Acme")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    ws.add_client(root, "Acme")
    ws.add_client(root, "Beta")
    seen = []

    def changing(workspace, slug):
        seen.append(slug)
        return [{"kind": "approval_grant", "approver_kind": "ai" if seen.count(slug) == 1 else "human"},
                {"kind": "approval_grant"}, {"kind": "approval_deny", "approver_kind": "ai"}]

    monkeypatch.setattr(approval, "approval_log", changing)
    report = doctor_connected.report(root, None, probe=lambda event: (2, ""))
    assert report["approvals_by_kind"] == {"human": 0, "ai": 2, "unrecorded": 2}
    assert sum(r["grants"] for r in report["approval_history"]["identities"] if r["kind"] == "ai") == 2
    assert seen == ["acme", "beta"]


def test_renamed_client_cannot_double_the_doctor_totals(tmp_path, monkeypatch):
    import pytest
    from torque import workspace as ws
    root = ws.init_workspace(tmp_path / "firm", "Acme")
    ws.add_client(root, "Acme")
    folder = root / "clients/Acme!"
    folder.mkdir()
    (folder / "client.json").write_bytes((root / "clients/acme/client.json").read_bytes())
    monkeypatch.setattr(approval, "approval_log", lambda *a: [{"kind": "approval_grant", "approver_kind": "ai"}])
    for count in (doctor_connected.approvals_by_kind, doctor_connected.approval_history):
        with pytest.raises(ws.WorkspaceError, match="folder"):
            count(root)


def test_unreadable_settings_layer_is_reported(tmp_path, monkeypatch):
    from torque import workspace as ws
    root = ws.init_workspace(tmp_path / "firm", "Acme")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    local = root / ".claude/settings.local.json"
    for text in ("[", "null", '{"permissions": true}', '{"permissions": {}, "permissions": {}}'):
        local.write_text(text, encoding="utf-8")
        result = doctor_connected.report(root, None, probe=lambda event: (2, ""))
        assert any("settings.local.json" in p for p in result["problems"])


def test_sidecar_with_no_digest_cannot_match_unreadable_settings(tmp_path):
    issues = doctor_connected._sidecar_problems(tmp_path, {}, "interactive", {}, "fix")
    assert any("settings_sha256" in msg for msg in issues)
