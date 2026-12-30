"""QA must use the checks and input files the operator selected."""
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from jsc_qa import cli, dispatcher, router, seed_validator


def change(identifier, surfaces):
    return {"id": identifier, "category": "metadata", "name": "Acme", "surfaces": surfaces}


def test_duplicate_router_ids_cannot_hide_a_required_check(tmp_path):
    table = {"schema_version": 1, "surfaces": {"MetaAPI": {}, "Side-Eff": {}}, "change_types": [
        change("A3", {"MetaAPI": "required_automated"}),
        change("A3", {"Side-Eff": "required_automated"}),
    ]}
    path = tmp_path / "router.yaml"
    path.write_text(json.dumps(table), encoding="utf-8")
    with pytest.raises(router.RouterValidationError, match="A3"):
        router.load_router(path)


def test_unreadable_run_prevents_using_earlier_screenshots(tmp_path, monkeypatch):
    monkeypatch.setenv("TORQUE_WORKSPACE", str(tmp_path))
    root = dispatcher.state_dir("qa-tests") / "acme"
    for run in ("old", "new"):
        folder = root / run
        folder.mkdir(parents=True)
        (folder / "step.png").write_bytes(b"image")
        manifest = {"target_org": "acme", "cells": [
            {"flow": "Login", "profile": "admin", "steps": [{"screenshot": "step.png"}]},
        ]}
        (folder / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    scandir = os.scandir

    def limited_access(path):
        if isinstance(path, (str, Path)) and Path(path).name == "new":
            raise PermissionError("unreadable run")
        return scandir(path)

    monkeypatch.setattr(os, "scandir", limited_access)
    with pytest.raises(OSError, match="unreadable run"):
        dispatcher._vision_manifest_inventory("acme")


def test_admin_requires_all_expected_permission_sets(monkeypatch):
    def query(args, **kwargs):
        admin = {"Id": "005000000000001AAA", "IsActive": True,
                 "Profile": {"Name": "Admin", "UserLicense": {"Name": "Full"}}}
        records = [] if "PermissionSetAssignment" in args[args.index("--query") + 1] else [admin]
        return SimpleNamespace(returncode=0, stdout=json.dumps({"result": {"records": records}}))

    monkeypatch.setattr(seed_validator, "run_tool", query)
    ok, message = seed_validator.validate_user_via_soql(
        "acme", "005000000000001AAA", "admin", "Admin", "Full", ["Admin_Tools"], False, False,
    )
    assert not ok and "Admin_Tools" in message


def test_quoted_file_is_not_replaced_by_its_last_word(tmp_path, monkeypatch):
    monkeypatch.setenv("TORQUE_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("JSC_QA_ADV_PROBE_OUT", str(tmp_path / "out"))
    wanted = tmp_path / "Client A" / "Example.cls"
    other = tmp_path / "A" / "Example.cls"
    for source in (wanted, other):
        source.parent.mkdir()
        source.touch()
    calls = []

    def record_command(args, **kwargs):
        calls.append(args)
        return SimpleNamespace(returncode=1, stdout="", stderr="")

    monkeypatch.setattr(dispatcher.subprocess, "run", record_command)
    dispatcher.dispatch_adv_probe("acme", f'Updated "{wanted}"')
    assert len(calls) == 1 and str(wanted.resolve()) in calls[0]


def test_explicit_preference_runs_beside_separately_required_check(monkeypatch):
    checks = [change("A3", {"Funct-Pl": "required_automated"}),
              change("A4", {"Funct-Pl": "one_of", "Funct-MCP": "one_of"})]
    monkeypatch.setattr(router, "load_router", lambda: {"change_types": checks})
    monkeypatch.setattr(cli, "_is_production_alias", lambda alias: False)
    called = []

    def check(surface, *args, **kwargs):
        called.append(surface)
        return dispatcher.DispatchResult(surface, "PASS", "ok")

    monkeypatch.setattr(dispatcher, "dispatch_surface", check)
    args = SimpleNamespace(org="acme", change_type=[], description="A3 A4", prefer_surface=["Funct-MCP"])
    cli.cmd_run(args)
    assert called == ["Funct-Pl", "Funct-MCP"]



@pytest.mark.parametrize("defect", ["invalid", "bytes", "examples", "risk", "name", "extra_row", "version"])
def test_bad_router_is_a_private_command_error(tmp_path, monkeypatch, capsys, defect):
    row = change("A3", {"MetaAPI": "required_manual"})
    table = {"schema_version": 1, "surfaces": {"MetaAPI": {}}, "change_types": [row]}
    if defect == "examples":
        row["examples"] = None
    if defect == "risk":
        row["risk_modifiers"] = []
    if defect == "name":
        row["name"] = 5
    if defect == "extra_row":
        table["change_types"].append({"note": "private Acme note"})
    if defect == "version":
        table["schema_version"] = True
    path = tmp_path / "router.yaml"
    path.write_bytes({"invalid": b"[private Acme note:", "bytes": b"\xff"}.get(defect, json.dumps(table).encode()))
    monkeypatch.setenv("TORQUE_QA_ROUTER", str(path))
    monkeypatch.setattr(cli, "_is_production_alias", lambda alias: False)
    assert cli.main(["run", "A3", "--org", "acme"]) == 2
    assert "private Acme note" not in capsys.readouterr().err


@pytest.mark.parametrize("mode", ["key", "case"])
def test_duplicate_requirements_cannot_be_overwritten(tmp_path, mode):
    first = change("A3", {"Side-Eff": "required_automated"})
    rows = [first, change("a3", {"MetaAPI": "required_automated"})] if mode == "case" else [first]
    text = json.dumps({"schema_version": 1, "surfaces": {"MetaAPI": {}, "Side-Eff": {}}, "change_types": rows})
    if mode == "key":
        text = text.replace('"Side-Eff": "required_automated"', '"Side-Eff": "required_automated", "Side-Eff": "optional"')
    path = tmp_path / "router.yaml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(router.RouterValidationError):
        router.load_router(path)


def test_custom_router_ids_work_in_text_and_as_options(monkeypatch):
    row = change("beta-9", {"MetaAPI": "required_manual"})
    table = {"change_types": [row]}
    monkeypatch.setattr(router, "load_router", lambda: table)
    monkeypatch.setattr(cli, "_is_production_alias", lambda alias: False)
    called = []

    def check(surface, *a, **kw):
        called.append(surface)
        return dispatcher.DispatchResult(surface, "PASS", "ok")

    monkeypatch.setattr(dispatcher, "dispatch_surface", check)
    assert router.match_change_types("updated Beta-9", table) == [row]
    assert router.match_change_types_scored("updated Beta-9", table) == [(row, 100)]
    assert cli.main(["run", "xyzzy", "--change-type", "beta-9", "--org", "acme"]) == 0
    assert called == ["MetaAPI"]
