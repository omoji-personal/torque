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


@pytest.mark.parametrize("edit", [False, True])
def test_forced_drafts_recheck_after_a_windows_file_hold(tmp_path, monkeypatch, edit):
    first, second = tmp_path / "Acme.cls", tmp_path / "Acme.cls-meta.xml"
    first.write_bytes(b"previous")
    second.write_bytes(b"metadata")
    move = os.replace
    blocked = []

    def busy(src, dst):
        if dst == second and not blocked:
            blocked.append(dst)
            if edit:
                second.write_bytes(b"Beta")
            error = PermissionError("sharing violation")
            error.winerror = 32
            raise error
        return move(src, dst)

    monkeypatch.setattr(os, "replace", busy)
    if edit:
        with pytest.raises(OSError, match="changed"):
            cli._write_pair({first: "Acme", second: "next"}, True)
        assert (first.read_bytes(), second.read_bytes()) == (b"previous", b"Beta")
    else:
        cli._write_pair({first: "Acme", second: "next"}, True)
        assert (first.read_bytes(), second.read_bytes()) == (b"Acme", b"next")
    assert set(tmp_path.iterdir()) == {first, second}


@pytest.mark.parametrize("edit", [False, True])
def test_draft_rollback_after_a_windows_file_hold(tmp_path, monkeypatch, edit):
    first, second = tmp_path / "Acme.cls", tmp_path / "Acme.cls-meta.xml"
    first.write_bytes(b"old class")
    second.write_bytes(b"old metadata")
    move = os.replace
    restores = []
    failed = False

    def busy(src, dst):
        nonlocal failed
        if dst == second:
            failed = True
            raise OSError("metadata failed")
        if failed and dst == first:
            restores.append(src)
            if len(restores) == 1:
                if edit:
                    first.write_bytes(b"newer edit")
                error = PermissionError("sharing violation")
                error.winerror = 32
                raise error
        return move(src, dst)

    monkeypatch.setattr(os, "replace", busy)
    with pytest.raises(OSError) as caught:
        cli._write_pair({first: "new class", second: "new metadata"}, True)
    assert second.read_bytes() == b"old metadata"
    if edit:
        assert len(restores) == 1 and str(restores[0]) in str(caught.value)
        assert first.read_bytes() == b"newer edit" and restores[0].read_bytes() == b"old class"
    else:
        assert first.read_bytes() == b"old class" and str(caught.value) == "metadata failed"
        assert set(tmp_path.iterdir()) == {first, second}


@pytest.mark.parametrize("edit", [False, True])
def test_new_draft_rollback_after_a_windows_file_hold(tmp_path, monkeypatch, edit):
    first, second = tmp_path / "Acme.cls", tmp_path / "Acme.cls-meta.xml"
    publish, unlink = cli._publish_new, cli.Path.unlink
    held = []

    def fail(src, dst):
        if dst == second:
            raise OSError("metadata failed")
        publish(src, dst)

    def busy(path, **kwargs):
        if path == first and not held:
            held.append(path)
            if edit:
                path.write_bytes(b"newer edit")
            error = PermissionError("sharing violation")
            error.winerror = 32
            raise error
        return unlink(path, **kwargs)

    monkeypatch.setattr(cli, "_publish_new", fail)
    monkeypatch.setattr(cli.Path, "unlink", busy)
    with pytest.raises(OSError, match="metadata failed"):
        cli._write_pair({first: "new class", second: "new metadata"}, False)
    assert held and not second.exists()
    if edit:
        assert first.read_bytes() == b"newer edit"
    else:
        assert not first.exists()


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
    make, replace = cli.exclusive_temporary, cli.os.replace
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

    monkeypatch.setattr(cli, "exclusive_temporary", create)
    monkeypatch.setattr(cli.os, "replace", move)
    with pytest.raises(OSError) as caught:
        cli._write_pair({first: "draft", second: "new version"}, True)
    if failure == "stage":
        assert caught.value.errno == errno.ENOSPC and len(calls) == 2
    else:
        assert isinstance(caught.value, PermissionError)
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


def test_concurrent_force_edit_is_kept(tmp_path, monkeypatch):
    first = tmp_path / "Acme.cls"
    second = tmp_path / "Acme.cls-meta.xml"
    first.write_bytes(b"acme")
    second.write_bytes(b"previous")
    move = os.replace

    def edit_after_first(src, dst):
        move(src, dst)
        if dst == first and first.read_bytes() == b"new":
            second.write_bytes(b"acme edit")

    monkeypatch.setattr(cli.os, "replace", edit_after_first)
    with pytest.raises(OSError):
        cli._write_pair({first: "new", second: "updated"}, True)
    assert (first.read_bytes(), second.read_bytes()) == (b"acme", b"acme edit")


@pytest.mark.parametrize("force", [False, True])
def test_interrupted_pair_is_rolled_back(tmp_path, monkeypatch, force):
    first = tmp_path / "Acme.cls"
    second = tmp_path / "Acme.cls-meta.xml"
    if force:
        first.write_bytes(b"acme")
        second.write_bytes(b"previous")
    move = os.replace if force else cli._publish_new

    def interrupt_second(src, dst):
        if dst == second:
            raise KeyboardInterrupt
        move(src, dst)

    if force:
        monkeypatch.setattr(cli.os, "replace", interrupt_second)
    else:
        monkeypatch.setattr(cli, "_publish_new", interrupt_second)
    with pytest.raises(KeyboardInterrupt):
        cli._write_pair({first: "new", second: "updated"}, force)
    if force:
        assert (first.read_bytes(), second.read_bytes()) == (b"acme", b"previous")
    else:
        assert not first.exists() and not second.exists()


def test_single_target_preserves_production_class(tmp_path):
    target = source(tmp_path, "Acme")
    other = source(tmp_path, "AcmeAdversarialTest")
    previous = other.read_bytes()
    assert cli.main(["--target-class", str(target), "--force"]) == 2
    assert other.read_bytes() == previous
    assert not other.with_suffix(".cls-meta.xml").exists()


def test_collision_of_shortened_draft_names(tmp_path):
    long_name = "Acme" * 8
    source(tmp_path, long_name)
    source(tmp_path, apex.test_class_name(long_name).removesuffix("AdversarialTest"))
    assert cli.main(["--target-dir", str(tmp_path), "--force"]) == 2
    assert len(list(tmp_path.iterdir())) == 2


@pytest.mark.parametrize("item", ["drafts", "source", "companion", "dangling"])
def test_link_between_folders_stops_generation(tmp_path, item):
    acme, beta = tmp_path / "acme", tmp_path / "beta"
    acme.mkdir()
    beta.mkdir()
    drafts = acme / "drafts"
    other = source(beta, "Acme")
    xml = other.with_suffix(".cls-meta.xml")
    xml.write_text('<ApexClass xmlns="http://soap.sforce.com/2006/04/metadata">'
                   '<apiVersion>62.0</apiVersion></ApexClass>', encoding="utf-8")
    try:
        if item == "source":
            (acme / "Acme.cls").symlink_to(other)
        else:
            target = source(acme, "Acme")
            if item == "drafts":
                drafts.symlink_to(beta, target_is_directory=True)
            else:
                target.with_suffix(".cls-meta.xml").symlink_to(xml if item == "companion" else beta / "missing")
    except OSError:
        pytest.skip("links unavailable")
    assert cli.main(["--target-dir", str(acme), "--output", str(drafts)]) == 2
    assert not (drafts / "AcmeAdversarialTest.cls").exists()


@pytest.mark.parametrize("single", [False, True])
def test_extension_case_is_ignored(tmp_path, single):
    target = tmp_path / "Acme.CLS"
    target.write_text("public class Acme { public void run(){} }", encoding="utf-8")
    argv = ["--target-class", str(target)] if single else ["--target-dir", str(tmp_path)]
    if not single:
        source(tmp_path, "Beta")
    assert cli.main(argv) == 0
    assert (tmp_path / "AcmeAdversarialTest.cls").is_file()


@pytest.mark.parametrize("empty", [False, True])
def test_class_discovery_errors(tmp_path, monkeypatch, empty):
    target = source(tmp_path, "Acme")
    if not empty:
        def unreadable(path):
            raise PermissionError("acme")

        monkeypatch.setattr(type(target), "exists", unreadable)
    assert cli.main(["--target-class", "" if empty else str(target)]) == 2


def test_api_version_rejects_nested_markup(tmp_path):
    target = source(tmp_path, "Acme")
    target.with_suffix(".cls-meta.xml").write_text(
        '<ApexClass xmlns="http://soap.sforce.com/2006/04/metadata">'
        '<apiVersion>62.0<extra/>1</apiVersion></ApexClass>', encoding="utf-8")
    assert cli.main(["--target-class", str(target)]) == 2
    assert not (tmp_path / "AcmeAdversarialTest.cls").exists()


@pytest.mark.parametrize("text", [
    "public class Acme {} public interface Beta {}",
    "public interface Beta {} public class Acme {}",
    "public class Acme {} public",
])
def test_extra_source_outside_class_rejected(text):
    with pytest.raises(ValueError):
        apex.analyze_class(text)


def test_very_deep_types_remain_visible_for_review():
    nested = "List<" * 1200 + "String" + ">" * 1200
    text = "public class Acme { public static void run(" + nested + " a) {} }"
    result = apex.analyze_class(text)
    assert result.methods[0].unsupported_reason
    assert "testDraftNeedsReview" in apex.generate_probes_for_class(text, "Acme")



@pytest.mark.parametrize("force", [False, True])
def test_interruption_as_the_file_is_published(tmp_path, monkeypatch, force):
    first = tmp_path / "Acme.cls"
    second = tmp_path / "Acme.cls-meta.xml"
    if force:
        first.write_bytes(b"previous")
        second.write_bytes(b"metadata")
    move = os.replace if force else cli._publish_new

    def interrupt(src, dst):
        move(src, dst)
        if dst == second and dst.read_bytes() == b"next":
            raise KeyboardInterrupt

    monkeypatch.setattr(cli.os if force else cli, "replace" if force else "_publish_new", interrupt)
    with pytest.raises(KeyboardInterrupt):
        cli._write_pair({first: "acme", second: "next"}, force)
    if force:
        assert (first.read_bytes(), second.read_bytes()) == (b"previous", b"metadata")
    else:
        assert not first.exists() and not second.exists()


@pytest.mark.skipif(os.name == "nt", reason="Windows uses a non-replacing rename")
def test_claim_on_a_disk_without_links_does_not_remove_another_file(tmp_path, monkeypatch):
    target = tmp_path / "Acme.cls"
    replacement = tmp_path / "beta"
    replacement.touch()
    temporary = tmp_path / "temporary"
    temporary.write_bytes(b"acme")
    move = os.replace

    def no_links(*args):
        raise OSError(errno.EPERM, "links unavailable")

    def lose_claim(src, dst):
        move(replacement, dst)
        raise PermissionError("busy")

    monkeypatch.setattr(cli.os, "link", no_links)
    monkeypatch.setattr(cli.os, "replace", lose_claim)
    with pytest.raises(OSError):
        cli._publish_new(temporary, target)
    assert target.is_file() and target.read_bytes() == b""


def test_empty_directory_option_does_not_select_working_copy(monkeypatch, tmp_path):
    source(tmp_path, "Acme")
    monkeypatch.chdir(tmp_path)
    assert cli.main(["--target-dir", ""]) == 2
    assert not (tmp_path / "AcmeAdversarialTest.cls").exists()


def test_unreadable_folder_does_not_look_empty(tmp_path, monkeypatch, capsys):
    source(tmp_path, "Acme")

    def failed(*args, **kwargs):
        raise PermissionError("acme")

    monkeypatch.setattr(cli.os, "scandir", failed)
    assert cli.main(["--target-dir", str(tmp_path)]) == 2
    assert "No .cls files" not in capsys.readouterr().err


@pytest.mark.parametrize("conflict", ["edit", "replace", "busy"])
def test_failed_companion_restore_does_not_discard_the_class_backup(tmp_path, monkeypatch, conflict):
    first = tmp_path / "Acme.cls"
    second = tmp_path / "Acme.cls-meta.xml"
    first.write_bytes(b"edited class")
    second.write_bytes(b"original companion")
    move = os.replace

    def interrupted(source, target):
        if target != second:
            return move(source, target)
        if source.read_bytes() == b"original companion":
            assert conflict == "busy"
            raise PermissionError("busy")
        move(source, target)
        if conflict == "edit":
            second.write_bytes(b"other edit")
        elif conflict == "replace":
            replacement = tmp_path / "beta"
            replacement.write_bytes(b"other edit")
            move(replacement, target)
        raise KeyboardInterrupt

    monkeypatch.setattr(cli.os, "replace", interrupted)
    with pytest.raises((KeyboardInterrupt, OSError)) as error:
        cli._write_pair({first: "new class", second: "new companion"}, True)
    assert first.read_bytes() == b"edited class"
    assert second.read_bytes() == (b"new companion" if conflict == "busy" else b"other edit")
    backup, = tmp_path.glob(".probe-backup-*")
    assert backup.read_bytes() == b"original companion"
    assert str(backup) in str(error.value)


def test_no_link_fallback_works_without_optional_errno_names(tmp_path, monkeypatch):
    def unavailable(*args, **kwargs):
        raise PermissionError(errno.EPERM, "links unavailable")

    monkeypatch.delattr(errno, "ENOTSUP", raising=False)
    monkeypatch.delattr(errno, "EOPNOTSUPP", raising=False)
    monkeypatch.setattr(cli.os, "link", unavailable)
    path = tmp_path / "Acme.cls"
    temporary = tmp_path / "draft"
    temporary.write_bytes(b"acme")
    cli._publish_new(temporary, path)
    assert path.read_bytes() == b"acme"
