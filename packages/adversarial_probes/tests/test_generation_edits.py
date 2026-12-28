"""Editing and regenerating a local pair of Apex draft files."""
import errno
import os

import pytest

from jsc_probes import apex, cli


def source(directory, name="Example"):
    path = directory / f"{name}.cls"
    path.write_text(f"public class {name} {{ public static void run() {{}} }}", encoding="utf-8")
    return path


def test_force_cannot_replace_a_production_input(tmp_path):
    source(tmp_path)
    other = source(tmp_path, "ExampleAdversarialTest")
    original = other.read_bytes()
    assert cli.main(["--target-dir", str(tmp_path), "--force"]) == 2
    assert other.read_bytes() == original
    assert len(list(tmp_path.iterdir())) == 2


def test_rollback_keeps_file_replaced_after_publication(tmp_path, monkeypatch):
    first = tmp_path / "Example.cls"
    second = tmp_path / "Example.cls-meta.xml"
    publish = cli._publish_new

    def concurrent_save(temporary, path):
        if path == second:
            raise FileExistsError("metadata already created")
        publish(temporary, path)
        edit = tmp_path / "edit"
        edit.write_bytes(b"saved elsewhere")
        os.replace(edit, first)

    monkeypatch.setattr(cli, "_publish_new", concurrent_save)
    with pytest.raises(FileExistsError):
        cli._write_pair({first: "draft", second: "metadata"}, False)
    assert first.read_bytes() == b"saved elsewhere"


@pytest.mark.parametrize("failure", ["stage", "publish"])
def test_force_keeps_both_old_files_on_error(tmp_path, monkeypatch, failure):
    first = tmp_path / "Example.cls"
    second = tmp_path / "Example.cls-meta.xml"
    first.write_bytes(b"edited class")
    second.write_bytes(b"old version")
    make, replace = cli.tempfile.mkstemp, cli.os.replace
    calls = []

    def create(*args, **kw):
        calls.append(1)
        if failure == "stage" and len(calls) == 2:
            raise OSError(errno.ENOSPC, "disk full")
        return make(*args, **kw)

    def move(src, dst):
        if failure == "publish" and dst == second:
            raise PermissionError("busy")
        replace(src, dst)

    monkeypatch.setattr(cli.tempfile, "mkstemp", create)
    monkeypatch.setattr(cli.os, "replace", move)
    with pytest.raises(OSError):
        cli._write_pair({first: "draft", second: "new version"}, True)
    assert (first.read_bytes(), second.read_bytes()) == (b"edited class", b"old version")
    assert set(tmp_path.iterdir()) == {first, second}


def test_unknown_metadata_encoding_is_a_cli_error(tmp_path):
    target = source(tmp_path)
    target.with_suffix(".cls-meta.xml").write_bytes(b'<?xml version="1.0" encoding="utf8x"?><ApexClass/>')
    assert cli.main(["--target-class", str(target)]) == 2


def test_class_directory_is_not_an_input(tmp_path):
    source(tmp_path)
    (tmp_path / "Archive.cls").mkdir()
    assert cli.main(["--target-dir", str(tmp_path)]) == 0
    assert (tmp_path / "ExampleAdversarialTest.cls").is_file()


@pytest.mark.parametrize("parameters", ["String x = null)", "String x"])
def test_unfinished_declaration_counts_once(parameters):
    result = apex.analyze_class("public class Example { public void good(){} public void bad(" + parameters + " {} }")
    assert len(result.methods) + len(result.diagnostics) == 2
    assert sum(bool(m.unsupported_reason) for m in result.methods) + len(result.diagnostics) == 1
