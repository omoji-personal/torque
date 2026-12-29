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
