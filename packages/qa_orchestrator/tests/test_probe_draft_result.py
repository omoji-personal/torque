"""Generation is prepared evidence, not a passing live QA surface."""
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from jsc_qa import dispatcher, report
from jsc_probes.cli import main as generate


@pytest.fixture
def setup_probe(tmp_path, monkeypatch):
    monkeypatch.setenv("TORQUE_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("JSC_QA_ADV_PROBE_OUT", str(tmp_path / "output"))
    monkeypatch.delenv("JSC_QA_ADV_PROBE_MAX_FILES", raising=False)
    monkeypatch.delenv("JSC_QA_ADV_PROBE_BUDGET_S", raising=False)
    source = tmp_path / "Example.cls"
    source.write_text("public class Example { public static String echo(String value){return value;} }", encoding="utf-8")
    calls = []
    def local_only(argv, **kwargs):
        assert argv[:3] == [sys.executable, "-m", "jsc_probes.cli"]
        calls.append(argv)
        return SimpleNamespace(returncode=generate(argv[3:]), stdout="local generated draft", stderr="")
    monkeypatch.setattr(dispatcher.subprocess, "run", local_only)
    return source, calls


def test_generated_draft_cannot_make_qa_pass(setup_probe):
    source, calls = setup_probe
    result = dispatcher.dispatch_adv_probe("unresolved-synthetic-org", str(source))
    assert len(calls) == 1
    assert result.status == "MANUAL_REQUIRED"
    assert report.result_exit_code([result]) == 3
    assert {key: result.metadata[key] for key in ("generated", "compiled", "executed")} == {"generated": True, "compiled": False, "executed": False}
    assert result.metadata["generated_count"] == result.metadata["identified_count"] == 1
    draft = Path(result.metadata["generated_files"][0]).read_text(encoding="utf-8")
    assert "Example.echo((String)null)" in draft
    assert "System.assert(false, 'DRAFT:" in draft


def test_default_drafts_accept_short_temp_name(setup_probe, monkeypatch):
    source, calls = setup_probe
    short = source.parent / "ACME~1"
    long = source.parent.resolve() / "Acmé Consulting"
    long.mkdir()
    resolve = Path.resolve

    def expand(path, *args, **kwargs):
        if path.is_relative_to(short):
            return long / path.relative_to(short)
        return resolve(path, *args, **kwargs)

    monkeypatch.delenv("JSC_QA_ADV_PROBE_OUT")
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(short))
    monkeypatch.setattr(Path, "resolve", expand)
    result = dispatcher.dispatch_adv_probe("acme", str(source))
    assert result.status == "MANUAL_REQUIRED", result.detail
    assert len(calls) == result.metadata["generated_count"] == 1
    assert Path(result.metadata["generated_files"][0]).is_relative_to(long)


def test_explicit_draft_folder_must_not_be_a_junction(setup_probe, monkeypatch):
    source, calls = setup_probe
    output = source.parent / "output"
    output.mkdir()
    lstat = Path.lstat

    def entry(path):
        info = lstat(path)
        if path == output:
            return SimpleNamespace(st_mode=info.st_mode, st_reparse_tag=0xA0000003)
        return info

    monkeypatch.setattr(Path, "lstat", entry)
    result = dispatcher.dispatch_adv_probe("acme", str(source))
    assert result.status == "ERROR"
    assert not calls and not list(output.iterdir())


def test_truncated_drafts_remain_incomplete(setup_probe, monkeypatch):
    source, calls = setup_probe
    second = source.with_name("Second.cls")
    second.write_text("public class Second { public static void run(){} }", encoding="utf-8")
    monkeypatch.setenv("JSC_QA_ADV_PROBE_MAX_FILES", "1")
    result = dispatcher.dispatch_adv_probe("unresolved-synthetic-org", f"{source} {second}")
    assert len(calls) == 1
    assert result.status == "MANUAL_REQUIRED"
    assert report.result_exit_code([result]) == 3
    assert result.metadata["identified_count"] == 2
    assert result.metadata["generated_count"] == result.metadata["dropped_count"] == 1


def test_exit_zero_without_output_is_an_error(setup_probe, monkeypatch):
    source, _ = setup_probe
    monkeypatch.setattr(dispatcher.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=0, stdout="", stderr=""))
    result = dispatcher.dispatch_adv_probe("unresolved-synthetic-org", str(source))
    assert result.status == "ERROR"
    assert result.metadata["generated"] is False
    assert result.metadata["compiled"] is result.metadata["executed"] is False


def test_missing_metadata_is_an_error(setup_probe, monkeypatch):
    source, _ = setup_probe
    def missing_companion(argv, **kwargs):
        output = Path(argv[-1])
        (output / "ExampleAdversarialTest.cls").write_text("synthetic incomplete output", encoding="utf-8")
        return SimpleNamespace(returncode=0, stdout="", stderr="")
    monkeypatch.setattr(dispatcher.subprocess, "run", missing_companion)
    assert dispatcher.dispatch_adv_probe("unresolved-synthetic-org", str(source)).status == "ERROR"


def test_edited_draft_survives_repeated_dispatch(setup_probe):
    source, _ = setup_probe
    first = dispatcher.dispatch_adv_probe("unresolved-synthetic-org", str(source))
    draft = Path(first.metadata["generated_files"][0])
    draft.write_text("retained business expectations", encoding="utf-8")
    second = dispatcher.dispatch_adv_probe("unresolved-synthetic-org", str(source))
    assert second.status == "FAIL"
    assert second.metadata["generated"] is False
    assert draft.read_text(encoding="utf-8") == "retained business expectations"


def test_no_sources_never_becomes_passing_qa(setup_probe):
    _, calls = setup_probe
    result = dispatcher.dispatch_adv_probe("unresolved-synthetic-org", "No source files")
    assert result.status == "MANUAL_REQUIRED"
    assert report.result_exit_code([result]) == 3
    assert calls == []


def test_explicit_private_codebase_output_has_no_legacy_shield(setup_probe, monkeypatch):
    source, calls = setup_probe
    output = source.parent / "codebase" / "drafts"
    monkeypatch.setenv("JSC_QA_ADV_PROBE_OUT", str(output))
    result = dispatcher.dispatch_adv_probe("unresolved-synthetic-org", str(source))
    assert result.status == "MANUAL_REQUIRED"
    assert len(calls) == len(list(output.rglob("*AdversarialTest.cls"))) == 1



def test_draft_coverage_includes_uppercase_extensions(setup_probe):
    source, calls = setup_probe
    upper = source.with_name("Acme.CLS")
    upper.write_text("public class Acme { public static void run(){} }", encoding="utf-8")
    result = dispatcher.dispatch_adv_probe("acme", f'Changed "{source}" and "{upper}" plus Beta.TRIGGER')
    assert len(calls) == 2 and result.metadata["identified_count"] == 2
    assert any("Beta.TRIGGER" in item for item in result.metadata["dropped_paths"])


@pytest.mark.parametrize("problem", ["old", "empty", "linked"])
def test_exit_zero_needs_new_draft_and_metadata(setup_probe, monkeypatch, problem):
    source, _ = setup_probe
    first = dispatcher.dispatch_adv_probe("acme", str(source))
    old = Path(first.metadata["generated_files"][0])
    if problem != "old":
        old.rename(old.with_suffix(".before"))
        old.with_suffix(".cls-meta.xml").rename(old.with_suffix(".meta-before"))

    def child(*a, **kw):
        if problem == "empty":
            old.touch()
            old.with_suffix(".cls-meta.xml").touch()
        elif problem == "linked":
            try:
                old.symlink_to(old.with_suffix(".before"))
                old.with_suffix(".cls-meta.xml").symlink_to(old.with_suffix(".meta-before"))
            except (OSError, NotImplementedError):
                pytest.skip("symlinks unavailable")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(dispatcher.subprocess, "run", child)
    result = dispatcher.dispatch_adv_probe("acme", str(source))
    assert result.status == "ERROR" and not result.metadata["generated"]


def test_redirected_draft_folder_stays_untouched(setup_probe):
    source, calls = setup_probe
    first = dispatcher.dispatch_adv_probe("acme", str(source))
    draft_dir = Path(first.metadata["generated_files"][0]).parent
    draft_dir.rename(draft_dir.with_name("original"))
    beta = source.parent / "beta"
    beta.mkdir()
    try:
        draft_dir.symlink_to(beta, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable")
    result = dispatcher.dispatch_adv_probe("acme", str(source))
    assert result.status == "ERROR" and len(calls) == 1 and not list(beta.iterdir())


@pytest.mark.parametrize("problem", ["disclosure", "environment", "decode", "permissions"])
def test_draft_child_keeps_dependencies_and_omits_client_text(setup_probe, monkeypatch, problem):
    source, _ = setup_probe
    monkeypatch.setenv("PYTHONPATH", str(source.parent))
    note = "private Acme note"

    def fail(*a, **kw):
        if problem == "environment":
            assert str(source.parent) in kw["env"]["PYTHONPATH"].split(dispatcher.os.pathsep)
        if problem == "decode":
            raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, note)
        if problem == "permissions":
            raise PermissionError(note)
        return SimpleNamespace(returncode=1, stdout=note, stderr=note)

    monkeypatch.setattr(dispatcher.subprocess, "run", fail)
    result = dispatcher.dispatch_adv_probe("acme", str(source))
    assert result.status in ("ERROR", "FAIL")
    assert note not in result.detail + result.raw_output
