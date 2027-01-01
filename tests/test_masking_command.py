"""`torque mask` end to end with stand-in models: no download, no model, made-up values."""
import hashlib
import io
import json
import os
import re
import stat
from pathlib import Path

import pytest

from torque import cli, masking
from torque import workspace as ws
from torque.masking import models
from torque.masking.spans import Span

NAME, MAIL = "Ari Sample", "ari@example.test"
NOTE = f"{NAME} called about the visit.\nWrite to {MAIL}.\n"


def by_name(text):
    return [Span(m.start(), m.end(), "PERSON", .9, "one") for m in re.finditer("Ari Sample|Bo Demo", text)]


@pytest.fixture
def desk(tmp_path, monkeypatch, capsys):
    root = tmp_path / "work"
    ws.init_workspace(root, "Demo Firm")
    client = ws.add_client(root, "Acme Demo")
    monkeypatch.setattr(models, "detectors", lambda: [("one", by_name)])

    class Desk:
        folder = client

        @staticmethod
        def file(name, text, encoding="utf-8"):
            path = tmp_path / name
            path.write_bytes(text if isinstance(text, bytes) else text.encode(encoding))
            return str(path)

        @staticmethod
        def run(*args, scope=True):
            code = cli.main(["mask", *args, *(["--workspace", str(root), "--client", "acme-demo"] if scope else [])])
            out = capsys.readouterr()
            return code, out.out, out.err

        def copy(self, *args):
            code, out, err = self.run("copy", *args, "--json")
            assert code == 0, err
            return json.loads(out)
    return Desk()


# ---------------------------------------------------------------- copy

def test_the_copy_holds_placeholders_and_the_original_is_unchanged(desk):
    source = desk.file("note.txt", NOTE)
    result = desk.copy(source)
    text = Path(result["documents"][0]["copy"]).read_text(encoding="utf-8")
    assert text == "PERSON_001 called about the visit.\nWrite to EMAIL_001.\n"
    assert Path(source).read_text(encoding="utf-8") == NOTE
    assert result["documents"][0]["replaced"] == {"PERSON": 1, "EMAIL": 1}


def test_the_screen_never_shows_a_value_or_the_name_of_the_file(desk):
    source = desk.file("Letter from Ari Sample.txt", NOTE)
    for extra in ((), ("--json",)):
        code, out, err = desk.run("copy", source, *extra)
        assert code == 0
        for secret in ("Ari", "Sample", MAIL, "Letter"):
            assert secret not in out + err
        assert "document-1.txt" in out


def test_every_run_says_that_a_person_has_to_read_the_copy(desk):
    source = desk.file("note.txt", NOTE)
    assert masking.MEASURED in desk.run("copy", source)[1]
    assert desk.copy(source)["read_before_use"] == masking.MEASURED


def test_the_replacements_are_private_and_apart_from_the_copy(desk):
    result = desk.copy(desk.file("note.txt", NOTE))
    folder = desk.folder / "masked" / result["run"]
    assert sorted(p.name for p in folder.iterdir()) == ["document-1.txt", "private"]
    kept = folder / "private" / "replacements.json"
    assert json.loads(kept.read_text(encoding="utf-8"))["replacements"] == {"PERSON_001": NAME, "EMAIL_001": MAIL}
    if os.name != "nt":
        assert stat.S_IMODE(kept.stat().st_mode) == 0o600
        assert stat.S_IMODE(kept.parent.stat().st_mode) == 0o700


def test_one_person_has_one_placeholder_in_all_documents_of_a_run(desk):
    result = desk.copy(desk.file("a.txt", "Bo Demo wrote."), desk.file("b.txt", "Ari Sample and Bo Demo"))
    texts = [Path(d["copy"]).read_text(encoding="utf-8") for d in result["documents"]]
    assert texts == ["PERSON_001 wrote.", "PERSON_002 and PERSON_001"]


def test_own_words_come_from_the_clients_list_and_are_not_shown(desk):
    (desk.folder / "masked").mkdir(mode=0o700)
    (desk.folder / "masked" / "words.txt").write_text("# one per line\n\nProject Bluebird\n", encoding="utf-8")
    code, out, err = desk.run("copy", desk.file("note.txt", "The PROJECT BLUEBIRD visit"), "--json")
    assert code == 0 and "bluebird" not in (out + err).lower()
    assert Path(json.loads(out)["documents"][0]["copy"]).read_text(encoding="utf-8") == "The WORD_001 visit"


def test_the_copies_can_go_to_another_folder_but_the_list_stays_with_the_client(desk, tmp_path):
    out = tmp_path / "for-the-assistant"
    out.mkdir()
    result = desk.copy(desk.file("note.txt", NOTE), "--out", str(out))
    assert [p.name for p in out.iterdir()] == [f"{result['run']}-document-1.txt"]
    assert (desk.folder / "masked" / result["run"] / "private" / "replacements.json").is_file()


def test_the_copies_never_go_to_another_client(desk):
    other = ws.add_client(desk.folder.parent.parent, "Other Demo")
    code, _, err = desk.run("copy", desk.file("note.txt", NOTE), "--out", str(other))
    assert code == 2 and "different client" in err


@pytest.mark.parametrize("name,content,reason", [
    ("scan.pdf", b"%PDF-1.7 Ari Sample", "PDF"),
    ("letter.docx", b"PK\x03\x04 word/document.xml", "Word"),
    ("letter.rtf", b"{\\rtf1 Ari Sample}", "RTF"),
    ("picture.txt", b"\x89PNG\r\n\x00\x00", "not a text file"),
    ("old.txt", "Zoë Sample".encode("latin-1"), "not a text file"),
    ("empty.txt", b"  \n", "empty"),
    ("mail.eml", b"Content-Transfer-Encoding: base64\n\nQXJp", "line 1"),
])
def test_a_file_it_cannot_read_is_refused_by_number_and_nothing_is_written(desk, name, content, reason):
    good, bad = desk.file("good.txt", NOTE), desk.file(name, content)
    code, out, err = desk.run("copy", good, bad)
    assert code == 2
    assert "document 2" in err and reason in err and "Ari" not in out + err
    assert not (desk.folder / "masked").exists()


def test_a_text_saved_by_windows_notepad_is_read(desk):
    result = desk.copy(desk.file("note.txt", NOTE.replace("\n", "\r\n"), "utf-16"))
    assert Path(result["documents"][0]["copy"]).read_bytes().decode("utf-8").startswith("PERSON_001 called")


def test_a_failing_model_writes_nothing_and_says_which_one(desk, monkeypatch):
    def broken(text):
        raise RuntimeError(text)
    monkeypatch.setattr(models, "detectors", lambda: [("one", by_name), ("second", broken)])
    code, out, err = desk.run("copy", desk.file("note.txt", NOTE))
    assert code == 2 and "second" in err and "Ari" not in out + err
    assert not (desk.folder / "masked").exists()


def test_without_the_models_it_refuses_and_names_the_next_step(desk, monkeypatch, tmp_path):
    monkeypatch.undo()
    monkeypatch.setenv("TORQUE_MASK_MODELS", str(tmp_path / "none"))
    code, _, err = desk.run("copy", desk.file("note.txt", NOTE))
    assert code == 2 and "torque mask setup" in err
    assert not (desk.folder / "masked").exists()


# ---------------------------------------------------------------- restore

@pytest.mark.parametrize("earlier", [False, True])
def test_placeholder_with_extra_digits_respects_saved_run(desk, earlier):
    run = desk.copy(desk.file("note.txt", NOTE))["run"]
    if earlier:
        path = desk.folder / "masked" / run / "private" / "replacements.json"
        path.write_text(json.dumps({"schema": "torque.mask/1", "run": run, "documents": [],
                                    "replacements": {"PERSON_001": NAME}}), encoding="utf-8")
    answer = desk.file("answer.txt", "PERSON_00125 and PERSON_001")
    code, out, err = desk.run("restore", answer, "--run", run, "--json")
    assert code == 0, err
    result = json.loads(out)
    assert result["unknown_placeholders"] == (0 if earlier else 1)
    expected = NAME + "25" if earlier else "PERSON_00125"
    assert Path(result["restored"]).read_text(encoding="utf-8") == expected + " and " + NAME


def test_restore_reads_an_earlier_replacements_file_with_utf8_signature(desk):
    run_id = desk.copy(desk.file("acme.txt", NOTE))["run"]
    path = desk.folder / "masked" / run_id / "private" / "replacements.json"
    earlier = {"schema": "torque.mask/1", "run": run_id, "replacements": {"PERSON_001": "Acmé"}}
    path.write_bytes((json.dumps(earlier, ensure_ascii=False) + "\r\n").encode("utf-8-sig"))
    answer = desk.file("beta.txt", "PERSON_001", encoding="utf-8-sig")
    code, out, err = desk.run("restore", answer, "--run", run_id, "--json")
    assert code == 0, err
    assert Path(json.loads(out)["restored"]).read_text(encoding="utf-8") == "Acmé"


def test_an_answer_gets_its_values_back_in_a_private_file(desk):
    run = desk.copy(desk.file("note.txt", NOTE))["run"]
    answer = desk.file("answer.txt", "Dear PERSON_001, we wrote to EMAIL_001 and PERSON_009.")
    code, out, err = desk.run("restore", answer, "--run", run, "--json")
    result = json.loads(out)
    assert code == 0 and "Ari" not in out + err
    assert result["unknown_placeholders"] == 1
    path = Path(result["restored"])
    assert path.parent == desk.folder / "masked" / run / "private"
    assert path.read_text(encoding="utf-8") == f"Dear {NAME}, we wrote to {MAIL} and PERSON_009."
    if os.name != "nt":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    again = json.loads(desk.run("restore", answer, "--run", run, "--json")[1])["restored"]
    assert again != result["restored"]


@pytest.mark.parametrize("run", ["../../other", "20261223-000000-none", ""])
def test_an_unknown_run_is_refused(desk, run):
    code, _, err = desk.run("restore", desk.file("answer.txt", "PERSON_001"), "--run", run)
    assert code == 2 and "run" in err


# ---------------------------------------------------------------- setup and status

@pytest.fixture
def shelf(tmp_path, monkeypatch):
    """One tiny model on a stand-in for the download site."""
    content = {"config.json": b"{}", "deep/model.onnx": b"weights"}
    model = models.Model("tiny", "example/tiny", "a" * 40, "Apache-2.0", .5, lambda folder: by_name,
                         {name: (len(data), hashlib.sha256(data).hexdigest()) for name, data in content.items()})
    asked = []

    def site(url, timeout):
        asked.append(url)
        return io.BytesIO(content[url.split("/resolve/" + "a" * 40 + "/")[1]])
    monkeypatch.setattr(models, "MODELS", (model,))
    monkeypatch.setattr(models, "missing_packages", lambda: [])
    monkeypatch.setattr(models, "_open", site)
    monkeypatch.setenv("TORQUE_MASK_MODELS", str(tmp_path / "models"))
    return content, asked, tmp_path / "models"


def run(capsys, *args):
    code = cli.main(["mask", *args])
    out = capsys.readouterr()
    return code, out.out, out.err


def test_setup_says_what_it_would_load_and_loads_nothing_without_yes(shelf, capsys):
    code, out, err = run(capsys, "setup")
    assert code == 2 and "example/tiny" in out and "Apache-2.0" in out and "--yes" in out + err
    assert shelf[1] == [] and not shelf[2].exists()


def test_setup_loads_a_fixed_version_checks_it_and_loads_it_once(shelf, capsys):
    content, asked, folder = shelf
    assert run(capsys, "status")[0] == 1
    assert run(capsys, "setup", "--yes")[0] == 0
    assert asked == [f"https://huggingface.co/example/tiny/resolve/{'a' * 40}/{name}" for name in content]
    assert {p.relative_to(folder / "tiny").as_posix() for p in (folder / "tiny").rglob("*") if p.is_file()} == set(content)
    assert run(capsys, "setup", "--yes")[0] == 0 and len(asked) == 2
    assert run(capsys, "status")[0] == 0
    assert [name for name, _ in models.detectors()] == ["tiny"]


@pytest.mark.parametrize("limit", ["length", "sharing"])
def test_model_setup_in_a_deep_windows_home(shelf, monkeypatch, limit):
    content, asked, folder = shelf
    create, replace = os.open, os.replace
    blocked = []

    def short_path(name, flags, *args, **kwargs):
        if limit == "length" and flags & os.O_CREAT and 230 + ws.windows_length(Path(name).name) >= 260:
            raise OSError("path too long")
        return create(name, flags, *args, **kwargs)

    def busy(source, target):
        if limit == "sharing" and not blocked:
            blocked.append(target)
            error = PermissionError("sharing violation")
            error.winerror = 32
            raise error
        return replace(source, target)

    monkeypatch.setattr(os, "open", short_path)
    monkeypatch.setattr(os, "replace", busy)
    models.download(lambda _: None)
    assert len(asked) == len(content)
    assert not list(folder.rglob("*.part"))
    assert all((folder / "tiny" / name).read_bytes() == data for name, data in content.items())


def test_a_download_with_other_content_is_thrown_away(shelf, capsys):
    shelf[0]["deep/model.onnx"] = b"changed"
    code, _, err = run(capsys, "setup", "--yes")
    assert code == 2 and "deep/model.onnx" in err
    assert not list(shelf[2].rglob("model.onnx*"))
    assert run(capsys, "status")[0] == 1


def test_missing_packages_are_named_before_anything_is_loaded(shelf, capsys, monkeypatch):
    monkeypatch.setattr(models, "missing_packages", lambda: ["gliner", "torch"])
    code, _, err = run(capsys, "setup", "--yes")
    assert code == 2 and "gliner; torch" in err and shelf[1] == []


def test_a_package_of_another_version_counts_as_missing(monkeypatch):
    have = {"gliner": "0.2.30", "gliner2": "2.2.2", "onnxruntime": "1.32.0", "torch": "2.16.0", "transformers": "5.22.2"}
    monkeypatch.setattr(models, "_version", have.get)
    assert models.missing_packages() == ["torch 2.16.0, needs >=2.6,<2.16"]
    have["torch"] = "2.15.0+cpu"
    assert models.missing_packages() == []
    del have["gliner"]
    assert models.missing_packages() == ["gliner"]


def test_the_package_ranges_are_the_ones_the_extra_installs():
    text = (Path(__file__).resolve().parents[1] / "pyproject.toml").read_text(encoding="utf-8")
    extra = json.loads(re.search(r"^mask = (\[.*\])$", text, re.M).group(1))
    assert extra == [name + needs for name, needs in models.PACKAGES.items()]
    guide = (Path(__file__).resolve().parents[1] / "docs" / "masking.md").read_text(encoding="utf-8")
    assert all(f'"{item}"' in guide for item in extra)


def test_setup_ends_with_a_real_trial(shelf, capsys, monkeypatch):
    broken = models.Model(**{**vars(models.MODELS[0]), "load": lambda folder: 1 / 0})
    monkeypatch.setattr(models, "MODELS", (broken,))
    code, out, err = run(capsys, "setup", "--yes")
    assert code == 2 and "tiny could not be loaded (ZeroDivisionError)" in err and "Ready" not in out
    monkeypatch.setattr(models, "detectors", lambda: [("tiny", lambda text: 1 / 0)])
    assert "tiny failed (ZeroDivisionError)" in run(capsys, "setup", "--yes")[2]


def test_the_two_real_models_are_fixed_by_version_and_content():
    assert len(models.MODELS) == 2
    for model in models.MODELS:
        assert re.fullmatch("[0-9a-f]{40}", model.revision) and model.licence == "Apache-2.0"
        assert all(size > 0 and re.fullmatch("[0-9a-f]{64}", digest) for size, digest in model.files.values())
        assert not any(name.endswith((".bin", ".pkl", ".pt")) for name in model.files)


def test_a_long_text_is_read_in_overlapping_windows_with_the_right_places():
    text = "x " * 600 + NAME + " y" * 600
    found = models.in_windows(by_name, text)
    assert {text[s.start:s.end] for s in found} == {NAME}
    split = "x " * (models.WINDOW // 2 - 1) + NAME
    assert {split[s.start:s.end] for s in models.in_windows(by_name, split)} == {NAME}


def test_torque_without_the_extra_loads_none_of_its_packages():
    import subprocess
    import sys
    code = ("import sys; from torque import cli; cli.build_parser(); "
            "print([m for m in ('torch','gliner','gliner2','onnxruntime','transformers','torque.masking.models') "
            "if m in sys.modules])")
    assert subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True).stdout.strip() == "[]"


@pytest.mark.parametrize("action", ["copy", "restore"])
@pytest.mark.parametrize("link", [False, True])
def test_mask_input_cannot_come_from_another_client(desk, action, link, tmp_path):
    other = ws.add_client(desk.folder.parent.parent, "Beta")
    source = other / "beta-private.txt"
    source.write_text("PERSON_001", encoding="utf-8")
    if link:
        try:
            (tmp_path / "alias").symlink_to(source)
        except (OSError, NotImplementedError):
            pytest.skip("file links unavailable")
        source = tmp_path / "alias"
    args = []
    if action == "restore":
        run_id = desk.copy(desk.file("note.txt", NOTE))["run"]
        args = ["--run", run_id]
    code, out, err = desk.run(action, str(source), *args)
    assert code == 2 and "different client" in err
    assert "beta-private" not in out + err
    if action == "copy":
        assert not (desk.folder / "masked").exists()
    else:
        assert not list((desk.folder / "masked").rglob("restored-*"))


@pytest.mark.parametrize("damage", ["run", "schema", "type", "empty", "link"])
def test_restore_requires_the_runs_own_intact_list(desk, damage, tmp_path):
    run_id = desk.copy(desk.file("note.txt", NOTE))["run"]
    private = desk.folder / "masked" / run_id / "private"
    path = private / "replacements.json"
    record = json.loads(path.read_text(encoding="utf-8"))
    if damage == "link":
        saved = path.rename(tmp_path / "replacements.json")
        try:
            path.symlink_to(saved)
        except (OSError, NotImplementedError):
            pytest.skip("file links unavailable")
    else:
        if damage in {"run", "schema"}:
            record[damage] = "other"
        else:
            record["replacements"]["PERSON_001"] = None if damage == "type" else ""
        path.write_text(json.dumps(record), encoding="utf-8")
    code, out, err = desk.run("restore", desk.file("answer.txt", "PERSON_001"), "--run", run_id)
    assert code == 2 and err and NAME not in out + err
    assert not list(private.glob("restored-*"))


def test_mask_does_not_treat_a_damaged_word_list_as_no_words(desk):
    folder = desk.folder / "masked"
    (folder / "words.txt").mkdir(parents=True)
    code, out, err = desk.run("copy", desk.file("note.txt", "Acme"))
    assert code == 2 and "words.txt" in err
    assert not list(folder.glob("*/document-*.txt"))


@pytest.mark.parametrize("which", ["answer", "list"])
def test_restore_does_not_open_a_pipe(desk, which, monkeypatch):
    run_id = desk.copy(desk.file("note.txt", NOTE))["run"]
    answer = Path(desk.file("answer.txt", "PERSON_001"))
    files = {"list": desk.folder / "masked" / run_id / "private" / "replacements.json", "answer": answer}
    original = Path.stat

    def stat_with_pipe(path, *args, **kwargs):
        result = original(path, *args, **kwargs)
        if path == files[which]:
            return os.stat_result((stat.S_IFIFO, *result[1:]))
        return result

    monkeypatch.setattr(Path, "stat", stat_with_pipe)
    code, _, err = desk.run("restore", str(answer), "--run", run_id)
    assert code == 2 and err


def test_interleaved_setups_keep_the_file_each_one_checked(shelf, capsys, monkeypatch):
    _, _, folder = shelf
    open_fake = models._open
    second = []

    def during_read(url, timeout):
        response = open_fake(url, timeout)
        read = response.read

        def read_block(size):
            if not second:
                second.append(True)
                models.download(lambda message: None)
            return read(size)

        response.read = read_block
        return response

    monkeypatch.setattr(models, "_open", during_read)
    assert run(capsys, "setup", "--yes")[0] == 0
    assert second and run(capsys, "status")[0] == 0
    assert not list(folder.rglob("*.part"))


def test_restore_never_chooses_between_duplicate_mappings(desk):
    run_id = desk.copy(desk.file("note.txt", NOTE))["run"]
    private = desk.folder / "masked" / run_id / "private"
    path = private / "replacements.json"
    text = path.read_text(encoding="utf-8")
    path.write_text(text.replace('"PERSON_001":', '"PERSON_001":"Beta", "PERSON_001":'), encoding="utf-8")
    code, out, err = desk.run("restore", desk.file("answer.txt", "PERSON_001"), "--run", run_id)
    assert code == 2 and "Beta" not in out + err and NAME not in out + err
    assert not list(private.glob("restored-*"))
