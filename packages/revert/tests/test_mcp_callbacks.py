"""Publication and matching of callbacks from the earlier bridge."""
import hashlib
import io
import json
import os
from pathlib import Path

import pytest

from jsc_revert import bundle, mcp_capture as bridge


@pytest.mark.parametrize("text_only", [False, True])
def test_bridge_stdin_preserves_utf8_apex_and_checksum(tmp_path, monkeypatch, capsys, text_only):
    monkeypatch.setenv("TORQUE_WORKSPACE", str(tmp_path))
    monkeypatch.setattr(bridge.sys, "argv", ["bridge", "--operation", "apex_run_pre"])
    apex = "System.debug('Acmé');\r\n"
    text = json.dumps({"target_org": "acme", "apex_code": apex}, ensure_ascii=False)
    stream = io.StringIO(text) if text_only else io.TextIOWrapper(io.BytesIO(text.encode()), encoding="cp1252")
    monkeypatch.setattr(bridge.sys, "stdin", stream)
    assert bridge.main() == 0
    folder = Path(json.loads(capsys.readouterr().out)["manifest_dir"])
    manifest = json.loads((folder / "manifest.json").read_bytes())
    assert (folder / "apex_input.apex").read_bytes() == apex.encode()
    assert manifest["payload"]["apex_input_sha256"] == "sha256:" + hashlib.sha256(apex.encode()).hexdigest()


@pytest.mark.parametrize("raw", [b'{"target_org":"acme","apex_code":"\xe9"}', b'\xef\xbb\xbf{"target_org":"acme"}'])
def test_bridge_rejects_non_utf8_or_bom_before_capture(tmp_path, monkeypatch, capsys, raw):
    monkeypatch.setenv("TORQUE_WORKSPACE", str(tmp_path))
    monkeypatch.setattr(bridge.sys, "argv", ["bridge", "--operation", "apex_run_pre"])
    monkeypatch.setattr(bridge.sys, "stdin", io.TextIOWrapper(io.BytesIO(raw), encoding="cp1252"))
    assert bridge.main() == 1
    out, err = capsys.readouterr()
    assert not out and err.startswith("error: invalid JSON on stdin:") and "acme" not in err
    assert not list(tmp_path.rglob("manifest.json"))


def test_pending_manifest_with_an_editor_signature(tmp_path, monkeypatch):
    monkeypatch.setenv("TORQUE_WORKSPACE", str(tmp_path))
    pre = bridge.handle_deploy_pre({"target_org": "acme"})
    path = Path(pre["manifest_dir"]) / "manifest.json"
    saved = path.read_text(encoding="utf-8").replace("\n", "\r\n").encode("utf-8-sig")
    path.write_bytes(saved)
    payload = {"target_org": "acme", "snapshot_id": pre["snapshot_id"], "status": "Succeeded"}
    bridge.handle_deploy_post(payload)
    assert path.read_bytes() != saved
    with pytest.raises(ValueError):
        bridge.handle_deploy_post(payload)


def test_callback_matches_one_pending_capture(tmp_path, monkeypatch):
    monkeypatch.setenv("TORQUE_WORKSPACE", str(tmp_path))
    pre = bridge.handle_deploy_pre({"target_org": "acme.one"})
    path = Path(pre["manifest_dir"]) / "manifest.json"
    before = path.read_bytes()
    payload = {"target_org": "acme.one", "snapshot_id": pre["snapshot_id"], "status": "Succeeded"}
    with pytest.raises(ValueError):
        bridge.handle_deploy_post(dict(payload, target_org="acme_one"))
    with pytest.raises(ValueError):
        bridge.handle_apex_run_failed(payload)
    assert path.read_bytes() == before
    bridge.handle_deploy_post(payload)
    complete = path.read_bytes()
    with pytest.raises(ValueError):
        bridge.handle_deploy_failed(payload)
    assert path.read_bytes() == complete


def test_failed_final_write_preserves_pre_manifest(tmp_path, monkeypatch):
    monkeypatch.setenv("TORQUE_WORKSPACE", str(tmp_path))
    pre = bridge.handle_deploy_pre({"target_org": "acme"})
    path = Path(pre["manifest_dir"]) / "manifest.json"
    before = path.read_bytes()

    def interrupt(path, *args, **kwargs):
        if isinstance(path, Path):
            path.write_bytes(b"{")
        raise OSError("disk full")

    with monkeypatch.context() as m:
        m.setattr(Path, "write_text", interrupt)
        m.setattr(os, "write", interrupt)
        with pytest.raises(OSError, match="disk full"):
            bridge.handle_deploy_post({"target_org": "acme", "snapshot_id": pre["snapshot_id"],
                                       "status": "Succeeded"})
    assert path.read_bytes() == before


def test_source_must_be_written_before_publishing_manifest(tmp_path, monkeypatch):
    monkeypatch.setenv("TORQUE_WORKSPACE", str(tmp_path))

    def fail_source(path, text, *args, **kwargs):
        if path.suffix == ".apex":
            raise OSError("disk full")
        path.write_bytes(text.encode())

    monkeypatch.setattr(Path, "write_text", fail_source)
    monkeypatch.setattr(bundle, "atomic_write_text", fail_source)
    with pytest.raises(OSError, match="disk full"):
        bridge.handle_apex_run_pre({"target_org": "acme", "apex_code": "System.debug(1);"})
    assert not list(tmp_path.rglob("manifest.json"))


@pytest.mark.parametrize("op,data", [
    ("apex_run", {}), ("apex_run", {"result": {"success": False, "compiled": True}}),
    ("apex_run", {"result": {"success": "true", "compiled": False}}),
    ("deploy", {}), ("deploy", {"status": "InProgress"}), ("deploy", {"status": "Failed"}),
])
def test_bridge_post_needs_a_confirmed_result(tmp_path, monkeypatch, op, data):
    import json

    monkeypatch.setenv("TORQUE_WORKSPACE", str(tmp_path))
    pre = bridge.HANDLERS[op + "_pre"]({"target_org": "acme", "apex_code": "System.debug(1);"})
    post = bridge.HANDLERS[op + "_post"]
    result = post(dict(data, target_org="acme", snapshot_id=pre["snapshot_id"]))
    saved = json.loads((Path(pre["manifest_dir"]) / "manifest.json").read_bytes())
    assert result["status"] == saved["snapshot_status"] and result["status"] != "complete"


@pytest.mark.parametrize("edit", ["source", "ambiguous", "while_waiting"])
def test_bridge_never_replaces_edited_evidence(tmp_path, monkeypatch, edit):
    from contextlib import contextmanager

    monkeypatch.setenv("TORQUE_WORKSPACE", str(tmp_path))
    pre = bridge.handle_apex_run_pre({"target_org": "acme", "apex_code": "System.debug(1);"})
    folder = Path(pre["manifest_dir"])
    path = folder / "manifest.json"
    old = path.read_bytes()
    modified = b'{"annotation":"acme",' + old[1:]
    if edit == "source":
        (folder / "apex_input.apex").write_bytes(b"Hand edit")
        modified = old
    elif edit == "ambiguous":
        modified = b'{"phase":"complete",' + old[1:]
        path.write_bytes(modified)
    else:
        @contextmanager
        def take_lock(*args):
            path.write_bytes(modified)
            yield

        monkeypatch.setattr(bridge, "_lease_edit", take_lock)
    with pytest.raises(ValueError):
        bridge.handle_apex_run_post({"target_org": "acme", "snapshot_id": pre["snapshot_id"],
                                     "result": {"success": True, "compiled": True}})
    assert path.read_bytes() == modified


def test_duplicate_bridge_directory_preserves_old_snapshot(tmp_path, monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setenv("TORQUE_WORKSPACE", str(tmp_path))
    pre = bridge.handle_deploy_pre({"target_org": "acme"})
    folder = Path(pre["manifest_dir"])
    old = (folder / "manifest.json").read_bytes()
    monkeypatch.setattr(bridge.uuid, "uuid4", lambda: SimpleNamespace(hex=pre["snapshot_id"]))
    with pytest.raises((OSError, ValueError)):
        bridge.handle_apex_run_pre({"target_org": "acme", "apex_code": "System.debug(1);"})
    assert (folder / "manifest.json").read_bytes() == old
    assert not (folder / "apex_input.apex").exists()


def test_linked_bridge_org_never_gets_a_snapshot(tmp_path, monkeypatch):
    monkeypatch.setenv("TORQUE_WORKSPACE", str(tmp_path))
    base = tmp_path / "state" / "revert"
    beta = tmp_path / "beta"
    beta.mkdir()
    base.mkdir(parents=True)
    try:
        (base / "acme").symlink_to(beta, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable")
    with pytest.raises((OSError, ValueError)):
        bridge.handle_deploy_pre({"target_org": "acme"})
    assert not list(beta.iterdir())


def test_bridge_diagnostic_avoids_input_text(monkeypatch, capsys):
    import io

    monkeypatch.setattr(bridge.sys, "argv", ["bridge", "--operation", "deploy_post"])
    text = '{"target_org":"acme", "snapshot_id":"private Acme note"}'
    monkeypatch.setattr(bridge.sys, "stdin", io.StringIO(text))
    assert bridge.main() != 0
    assert "private Acme note" not in capsys.readouterr().err
