"""Exercise the real meeting workflow with small local ffmpeg stand-ins."""
import importlib
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

from meeting_processor import cli
from meeting_processor.correlate import correlate
from meeting_processor.parse_transcript import Segment, parse_transcript

frames = importlib.import_module("meeting_processor.extract_frames")
VTT = "WEBVTT\n\n00:00:01.000 --> 00:00:05.000\nHello"


@pytest.mark.parametrize("name", ["timeline.json", "meta.json"])
def test_meeting_outputs_never_replace_input(name, tmp_path, monkeypatch):
    video = tmp_path / "meeting.mp4"
    video.touch()
    source = tmp_path / name
    source.write_text(VTT, encoding="utf-8")
    monkeypatch.setattr(cli.shutil, "which", lambda program: program)
    monkeypatch.setattr(cli, "extract_frames", lambda **kw: frames.ExtractionResult())
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: SimpleNamespace(stdout=""))
    result = cli.main(["--video", str(video), "--transcript", str(source), "--output", str(tmp_path)])
    assert source.read_text(encoding="utf-8") == VTT
    assert result != 0


def test_meeting_module_returns_failure(tmp_path):
    result = subprocess.run(
        [sys.executable, "-m", "meeting_processor", "--video", str(tmp_path / "missing.mp4")],
        capture_output=True, text=True,
    )
    assert "video file not found" in result.stderr
    assert result.returncode == 1


def sample_video(monkeypatch, count):
    def run(command, **kwargs):
        if command[-1] == "pipe:1":
            return SimpleNamespace(returncode=1, stdout=b"")
        for i in range(1, count + 1):
            Path(command[-1] % i).write_bytes(b"jpg")
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(frames, "_require_ffmpeg", lambda: "ffmpeg")
    monkeypatch.setattr(frames, "_get_duration", lambda *a: 10 * count)
    monkeypatch.setattr(frames.subprocess, "run", run)


def test_meeting_analysis_finds_a_quoted_windows_path(tmp_path, monkeypatch):
    import os
    from jsc_common import tools

    video = tmp_path / "acme.mp4"
    video.touch()
    batch = tmp_path / "Acmé Consulting" / "gemini.cmd"
    batch.parent.mkdir()
    batch.touch()
    monkeypatch.setenv("TORQUE_EXTERNAL_AI", "on")
    monkeypatch.setattr(tools, "os", SimpleNamespace(name="nt", path=os.path, pathsep=os.pathsep,
                                                     fspath=os.fspath, environ={"PATH": f'"{batch.parent}"'}))
    monkeypatch.setattr(cli.shutil, "which", lambda name: name if name == "ffmpeg" else None)
    monkeypatch.setattr(frames, "_PILLOW_AVAILABLE", False)
    sample_video(monkeypatch, 1)
    calls = []

    def analyze(argv, **kwargs):
        calls.append(argv[0])
        return SimpleNamespace(returncode=0, stdout="Acme")

    monkeypatch.setattr(cli, "run_tool", analyze)
    assert cli.main(["--video", str(video), "--output", str(tmp_path / "out"), "--analyze"]) == 0
    assert calls == [str(batch)]


def test_an_unusable_output_folder_is_named_before_any_work(tmp_path, monkeypatch, capsys):
    video, out = tmp_path / "meeting.mp4", tmp_path / "out"
    video.touch()
    out.mkdir()
    (out / "timeline.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(cli.shutil, "which", lambda name: name)
    monkeypatch.setattr(cli, "extract_frames", lambda *a, **kw: pytest.fail("the recording was read first"))
    assert cli.main(["--video", str(video), "--output", str(out)]) == 1
    assert "Choose a different output folder" in capsys.readouterr().err


def test_a_file_named_frames_stops_processing_before_extraction(tmp_path, monkeypatch, capsys):
    video, notes = tmp_path / "meeting.mp4", tmp_path / "frames"
    video.touch()
    notes.write_bytes(b"keep")
    monkeypatch.setattr(cli.shutil, "which", lambda name: name)
    monkeypatch.setattr(cli, "_process", lambda *args: pytest.fail("processing started"))
    assert cli.main(["--video", str(video), "--output", str(tmp_path)]) == 1
    assert "frames must be a direct folder" in capsys.readouterr().err
    assert notes.read_bytes() == b"keep"


@pytest.mark.skipif(os.name == "nt", reason="POSIX umask")
@pytest.mark.parametrize("explicit", [True, False])
def test_meeting_creates_private_output_and_protects_each_new_parent(tmp_path, monkeypatch, explicit):
    video = tmp_path / "meeting.mp4"
    video.touch()
    root = tmp_path / "client" / "state" / "meetings"
    monkeypatch.setattr(cli, "state_dir", lambda name: root.parent / name)
    monkeypatch.setattr(cli.shutil, "which", lambda name: name)
    destinations = []

    def process(args, source, staged, destination):
        assert source == video.resolve() and staged.parent == destination
        destinations.append(destination)
        return 0

    monkeypatch.setattr(cli, "_process", process)
    previous = os.umask(0o002)
    try:
        assert cli.main(["--video", str(video)] + (["--output", str(root)] if explicit else [])) == 0
    finally:
        os.umask(previous)
    destination, = destinations
    assert (destination if explicit else destination.parent) == root
    assert destination.stat().st_mode & 0o777 == 0o700
    for folder in (root, root.parent, root.parent.parent):
        assert not folder.stat().st_mode & 0o022


def test_identical_hashes_preserve_first_and_interval_frames(tmp_path, monkeypatch):
    sample_video(monkeypatch, 37)
    monkeypatch.setattr(frames, "_PILLOW_AVAILABLE", True)
    monkeypatch.setattr(frames, "_dhash", lambda path: 42)
    monkeypatch.setattr(frames, "_extract_all_raw_pixels", lambda *a, **kw: [b"x"] * 37)
    result = frames.extract_frames("meeting.mp4", str(tmp_path))
    assert [f.timestamp_seconds for f in result.frames] == [0, 180, 360]


def test_utf8_signature_preserves_transcript():
    assert parse_transcript("\ufeff" + VTT) == ("vtt", [Segment(1, 5, "", "Hello")])


def test_lone_cue_number_is_unknown():
    assert parse_transcript("1\n") == ("unknown", [])


def test_overlapping_segment_uses_preceding_frame():
    images = [frames.Frame("first", 0, "", ""), frames.Frame("second", 20, "", "")]
    result = correlate(images, [Segment(0, 30, "", ""), Segment(5, 10, "", "")])
    assert result[1]["frame_ids"] == ["first"]


def test_failed_comparison_does_not_report_visual_changes(tmp_path, monkeypatch, capsys):
    sample_video(monkeypatch, 10)
    monkeypatch.setattr(frames, "_PILLOW_AVAILABLE", False)
    result = frames.extract_frames("meeting.mp4", str(tmp_path))
    assert [f.diff_score for f in result.frames] == [None] * 10
    assert (result.kept_by_diff, result.kept_uncompared) == (0, 10)
    assert "compared 0 of 10 samples" in capsys.readouterr().err


def test_transcript_outlasting_video_has_no_negative_duration():
    _, segments = parse_transcript("1:32 - Acme\nHello", fallback_duration=60.0)
    assert segments[0].end_seconds >= segments[0].start_seconds


def test_short_comparison_stream_keeps_the_rest_and_says_so(tmp_path, monkeypatch, capsys):
    video = tmp_path / "acme.mp4"
    video.touch()
    sample_video(monkeypatch, 2)
    monkeypatch.setattr(frames, "_PILLOW_AVAILABLE", False)     # the sampled files here are not pictures
    monkeypatch.setattr(cli.shutil, "which", lambda program: program)
    monkeypatch.setattr(frames, "_extract_all_raw_pixels", lambda *args, **kw: [b"one"])
    assert cli.main(["--video", str(video), "--output", str(tmp_path)]) == 0
    shown = capsys.readouterr()
    assert "compared 1 of 2 samples" in shown.err and "1 without a comparison" in shown.out
    timeline = json.loads((tmp_path / "timeline.json").read_text(encoding="utf-8"))
    assert [f["diff_score"] for f in timeline["frames"]] == [0.0, None]
    assert json.loads((tmp_path / "meta.json").read_text(encoding="utf-8"))["kept_uncompared"] == 1


@pytest.mark.parametrize("pillow", [True, False])
def test_scroll_collapses_between_interval_frames(tmp_path, monkeypatch, pillow):
    sample_video(monkeypatch, 7)
    monkeypatch.setattr(frames, "_PILLOW_AVAILABLE", pillow)
    monkeypatch.setattr(frames, "_dhash", lambda path: 42)
    monkeypatch.setattr(frames, "_extract_all_raw_pixels", lambda *a, **kw: [b"x"] * 7)
    monkeypatch.setattr(frames, "_pixel_diff", lambda a, b, **kw: 0.06 if kw else 0.01)
    result = frames.extract_frames("meeting.mp4", str(tmp_path), min_interval=30)
    assert [frame.timestamp_seconds for frame in result.frames] == [0, 30, 60]
    assert result.scroll_collapsed == 4


def test_original_extraction_result_positions():
    result = frames.ExtractionResult([], 9, 2, 1, 4, 2, 120, 4.5)
    assert (result.dropped_static, result.scroll_collapsed) == (4, 2)
    assert (result.duration_seconds, result.processing_time_seconds, result.kept_uncompared) == (120, 4.5, 0)


def test_first_picture_without_pixels_is_only_uncompared(tmp_path, monkeypatch):
    sample_video(monkeypatch, 1)
    monkeypatch.setattr(frames, "_PILLOW_AVAILABLE", False)
    result = frames.extract_frames("acme.mp4", str(tmp_path))
    assert result.frames[0].diff_score is None
    assert (result.kept_by_diff, result.kept_uncompared) == (0, 1)


@pytest.mark.parametrize("tail,code,warning", [(0, 1, "code 1"), (7, 0, "partial"), (320 * 240, 0, "3")])
def test_comparison_warning_even_with_enough_frames(tmp_path, monkeypatch, capsys, tail, code, warning):
    sample_video(monkeypatch, 2)
    sample = subprocess.run

    def run(command, **kwargs):
        if command[-1] == "pipe:1":
            return SimpleNamespace(returncode=code, stdout=bytes(2 * 320 * 240 + tail))
        return sample(command, **kwargs)

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(frames, "_PILLOW_AVAILABLE", False)
    result = frames.extract_frames("acme.mp4", str(tmp_path))
    assert result.kept_uncompared == 0
    err = capsys.readouterr().err
    assert "Warning" in err and warning in err


@pytest.mark.parametrize("suffix", ["", ".exe", ".EXE"])
def test_duration_uses_the_probe_beside_ffmpeg_when_path_lookup_fails(tmp_path, monkeypatch, suffix):
    ffmpeg = tmp_path / ("ffmpeg" + suffix)
    probe = tmp_path / ("ffprobe" + suffix.lower())
    ffmpeg.touch()
    probe.touch()
    monkeypatch.setattr(frames.shutil, "which", lambda name: None)

    def run(command, **kwargs):
        if command[0] != str(probe):
            raise FileNotFoundError(command[0])
        return SimpleNamespace(stdout='{"format":{"duration":"45.5"}}')

    monkeypatch.setattr(subprocess, "run", run)
    assert frames._get_duration("acme.mp4", str(ffmpeg)) == 45.5


@pytest.mark.parametrize("duration", ["inf", "-Infinity", "NaN"])
def test_nonfinite_probe_uses_unknown_duration(monkeypatch, duration):
    monkeypatch.setattr(frames.shutil, "which", lambda name: name)
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: SimpleNamespace(
        stdout=json.dumps({"format": {"duration": duration}})))
    assert frames._get_duration("acme.mp4", "ffmpeg") == 0.0


def test_unreadable_diagnostic_byte_is_replaced(tmp_path, monkeypatch):
    run = subprocess.run

    def sampler(command, **kwargs):
        return run([sys.executable, "-c", "import os, sys; os.write(2, bytes([255])); sys.exit(1)"], **kwargs)

    monkeypatch.setattr(frames, "_require_ffmpeg", lambda: "ffmpeg")
    monkeypatch.setattr(frames, "_get_duration", lambda *a: 10)
    monkeypatch.setattr(subprocess, "run", sampler)
    with pytest.raises(RuntimeError, match="\ufffd"):
        frames.extract_frames("acme.mp4", str(tmp_path))


def test_no_pictures_stops_even_with_unknown_duration(tmp_path, monkeypatch, capsys):
    video = tmp_path / "acme.mp4"
    video.touch()
    sample_video(monkeypatch, 0)
    monkeypatch.setattr(cli.shutil, "which", lambda name: name)
    assert cli.main(["--video", str(video), "--output", str(tmp_path)]) == 1
    assert "0 sampled frames" in capsys.readouterr().err
    assert not (tmp_path / "timeline.json").exists() and not (tmp_path / "meta.json").exists()


def jpeg_meeting(tmp_path, monkeypatch, count, broken=()):
    image = pytest.importorskip("PIL.Image")
    video = tmp_path / "acme.mp4"
    video.touch()

    def sample(command, **kwargs):
        if command[-1] == "-version":
            return SimpleNamespace(stdout="ffmpeg version fake")
        if command[-1] == "pipe:1":
            return SimpleNamespace(returncode=0, stdout=bytes(320 * 240))
        for i in range(1, count + 1):
            path = Path(command[-1] % i)
            if i in broken:
                path.write_bytes(b"broken")
            else:
                image.new("RGB", (32, 32), "blue").save(path)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(frames, "_get_duration", lambda *a: count * 10)
    monkeypatch.setattr(cli.shutil, "which", lambda name: name)
    monkeypatch.setattr(subprocess, "run", sample)
    return cli.main(["--video", str(video), "--output", str(tmp_path)])


def test_uncompared_count_after_duplicate_removal(tmp_path, monkeypatch, capsys):
    assert jpeg_meeting(tmp_path, monkeypatch, 4) == 0
    shown = capsys.readouterr()
    meta = json.loads((tmp_path / "meta.json").read_text(encoding="utf-8"))
    kept = json.loads((tmp_path / "timeline.json").read_text(encoding="utf-8"))["frames"]
    assert [f["diff_score"] for f in kept] == [0.0, None]
    assert meta["kept_uncompared"] == 1 and meta["scroll_collapsed"] == 2
    assert "1 without a comparison" in shown.out and "3 are kept" not in shown.err


def test_unreadable_pictures_are_named_counted_and_omitted(tmp_path, monkeypatch, capsys):
    assert jpeg_meeting(tmp_path, monkeypatch, 4, broken=(1, 3)) == 0
    err = capsys.readouterr().err
    assert "2 unreadable" in err and "sample_000001.jpg" in err and "sample_000003.jpg" in err
    kept = json.loads((tmp_path / "timeline.json").read_text(encoding="utf-8"))["frames"]
    assert [f["timestamp_seconds"] for f in kept] == [10, 30]
    assert len(list((tmp_path / "frames").glob("*.jpg"))) == 2
    meta = json.loads((tmp_path / "meta.json").read_text(encoding="utf-8"))
    assert (meta["total_kept"], meta["kept_by_diff"], meta["kept_uncompared"]) == (2, 0, 2)


def test_only_picture_is_unreadable(tmp_path, monkeypatch, capsys):
    assert jpeg_meeting(tmp_path, monkeypatch, 1, broken=(1,)) == 1
    err = capsys.readouterr().err
    assert "sample_000001.jpg" in err and "no usable" in err.lower()
    assert not (tmp_path / "timeline.json").exists() and not (tmp_path / "meta.json").exists()


def test_unreadable_picture_cannot_hide_the_next_usable_change(tmp_path, monkeypatch):
    # The screen changes at sample two, but only the third JPEG can show that change.
    monkeypatch.setattr(frames, "_extract_all_raw_pixels", lambda *a, **kw: [bytes([0]), bytes([255]), bytes([255])])
    assert jpeg_meeting(tmp_path, monkeypatch, 3, broken=(2,)) == 0
    kept = json.loads((tmp_path / "timeline.json").read_text(encoding="utf-8"))["frames"]
    assert [f["timestamp_seconds"] for f in kept] == [0, 20]
    assert kept[-1]["diff_score"] == 1.0


def test_only_pictures_that_would_be_kept_are_opened(tmp_path, monkeypatch):
    sample_video(monkeypatch, 40)
    opened = []
    monkeypatch.setattr(frames, "_PILLOW_AVAILABLE", True)
    monkeypatch.setattr(frames, "_dhash", lambda path: opened.append(path) or len(opened) * 0xFFFF)
    monkeypatch.setattr(frames, "_extract_all_raw_pixels", lambda *a, **kw: [b"x"] * 40)
    monkeypatch.setattr(frames, "_pixel_diff", lambda a, b, **kw: 0.0)
    result = frames.extract_frames("meeting.mp4", str(tmp_path), min_interval=100)
    assert len(opened) < 10 and result.dropped_static > 30


@pytest.fixture
def rerun(tmp_path, monkeypatch):
    video = tmp_path / "beta.mp4"
    video.touch()
    output = tmp_path / "meeting"
    (output / "frames").mkdir(parents=True)
    (output / "notes.txt").write_bytes(b"keep notes")
    (output / "frames/other.jpg").write_bytes(b"keep other")
    previous = []
    for i in (1, 2, 3):
        name = "frames/" + frames._frame_filename(i, (i - 1) * 10)
        (output / name).write_bytes(f"acme {i}".encode())
        previous.append({"path": name})
    (output / "timeline.json").write_text(json.dumps({"frames": previous}), encoding="utf-8")
    (output / "meta.json").write_bytes(b'{"total_kept": 3}')

    def contents():
        return {p.relative_to(output): p.read_bytes() for p in output.rglob("*")
                if p.is_file() and not p.name.endswith(".lock")}

    monkeypatch.setattr(cli.shutil, "which", lambda name: name)
    monkeypatch.setattr(frames, "_PILLOW_AVAILABLE", False)
    sample_video(monkeypatch, 2)
    monkeypatch.setattr(frames, "_extract_all_raw_pixels", lambda *a, **kw: [b"x"])
    run = lambda: cli.main(["--video", str(video), "--output", str(output)])
    return output, contents, run


@pytest.mark.parametrize("operation", ["copy", "meta", "timeline"])
def test_failed_meeting_rerun_keeps_all_previous_files(rerun, monkeypatch, capsys, operation):
    _, contents, run = rerun
    before = contents()
    copy, write = frames.shutil.copy2, Path.write_text

    def full_on_copy(src, dest, **kwargs):
        if operation == "copy" and Path(src).name.endswith("000002.jpg"):
            raise OSError("disk full")
        return copy(src, dest, **kwargs)

    def full_on_report(path, *args, **kwargs):
        if path.name == operation + ".json":
            raise OSError("disk full")
        return write(path, *args, **kwargs)

    monkeypatch.setattr(frames.shutil, "copy2", full_on_copy)
    monkeypatch.setattr(Path, "write_text", full_on_report)
    assert run() == 1
    assert contents() == before
    shown = capsys.readouterr()
    assert "disk full" in shown.err and "Output written" not in shown.out


def test_failed_direct_frame_copy_keeps_previous_pictures(rerun, monkeypatch):
    output, contents, _ = rerun
    before = contents()
    copy = frames.shutil.copy2

    def fail(src, dest, **kwargs):
        if Path(src).name.endswith("000002.jpg"):
            raise OSError("disk full")
        return copy(src, dest, **kwargs)

    monkeypatch.setattr(frames.shutil, "copy2", fail)
    with pytest.raises(OSError, match="disk full"):
        frames.extract_frames("acme.mp4", str(output))
    assert contents() == before


@pytest.mark.parametrize("edit", [False, True])
def test_meeting_rerun_after_a_windows_file_hold(rerun, monkeypatch, edit):
    output, contents, run = rerun
    previous = contents()
    move = frames.os.replace
    blocked = []

    def busy(src, dst):
        if src == output / "timeline.json" and not blocked:
            blocked.append(src)
            if edit:
                src.write_bytes(b"Beta")
            error = PermissionError("sharing violation")
            error.winerror = 32
            raise error
        return move(src, dst)

    monkeypatch.setattr(frames.os, "replace", busy)
    assert run() == (1 if edit else 0)
    assert blocked
    if edit:
        previous[Path("timeline.json")] = b"Beta"
        assert contents() == previous
    else:
        assert contents()[Path("timeline.json")] != previous[Path("timeline.json")]
        assert contents()[Path("frames/other.jpg")] == b"keep other"


@pytest.mark.parametrize("last", ["meta.json", "timeline.json", "frames"])
def test_failed_meeting_publication_rolls_back(rerun, monkeypatch, capsys, last):
    output, contents, run = rerun
    before = contents()
    replace = frames.os.replace
    stopped = []

    def fail(source, target, *args, **kwargs):
        if Path(target) == output / last and not stopped:
            stopped.append(last)
            raise OSError("publication failed")
        return replace(source, target, *args, **kwargs)

    monkeypatch.setattr(frames.os, "replace", fail)
    assert run() == 1 and stopped == [last]
    assert "publication failed" in capsys.readouterr().err
    assert contents() == before


@pytest.mark.parametrize("edit", [False, True])
def test_meeting_rollback_retries_a_windows_file_hold(rerun, monkeypatch, capsys, edit):
    output, contents, run = rerun
    before = contents()
    timeline = output / "timeline.json"
    replace, rename = frames.os.replace, Path.rename
    held = []

    def fail(source, target):
        if target == timeline:
            raise OSError("publication failed")
        return replace(source, target)

    def busy(source, target):
        if target == timeline and not held:
            held.append(source)
            if edit:
                target.write_bytes(b"newer edit")
            error = PermissionError("sharing violation")
            error.winerror = 32
            raise error
        return rename(source, target)

    monkeypatch.setattr(frames.os, "replace", fail)
    monkeypatch.setattr(Path, "rename", busy)
    assert run() == 1 and held
    error = capsys.readouterr().err
    if edit:
        assert timeline.read_bytes() == b"newer edit"
        assert held[0].read_bytes() == before[Path("timeline.json")]
        assert str(held[0].parent) in error
    else:
        assert contents() == before
        assert "publication failed" in error


@pytest.mark.parametrize("step", ["timeline.json", "frames", "frames/other.jpg"])
def test_meeting_rollback_handles_an_error_after_a_rename(rerun, monkeypatch, step):
    output, contents, run = rerun
    before = contents()
    replace = frames.os.replace

    def interrupted(source, target):
        replace(source, target)
        if Path(source) == output / step or Path(target) == output / step:
            raise OSError("rename completed before the interruption")

    monkeypatch.setattr(frames.os, "replace", interrupted)
    assert run() == 1
    assert contents() == before


def test_new_meeting_is_installed_together_and_keeps_unrelated_files(rerun, monkeypatch):
    output, contents, run = rerun
    before = contents()
    write = Path.write_text

    def check(path, *args, **kwargs):
        if path.name in ("meta.json", "timeline.json"):
            assert path.parent != output
            for name, value in before.items():
                assert (output / name).read_bytes() == value
        return write(path, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", check)
    assert run() == 0
    rows = json.loads((output / "timeline.json").read_bytes())["frames"]
    assert len(rows) == json.loads((output / "meta.json").read_bytes())["total_kept"] == 2
    assert [(output / row["path"]).read_bytes() for row in rows] == [b"jpg", b"jpg"]
    assert not (output / "frames" / frames._frame_filename(3, 20)).exists()
    assert (output / "notes.txt").read_bytes() == b"keep notes"
    assert (output / "frames/other.jpg").read_bytes() == b"keep other"


def test_meeting_never_moves_files_out_of_a_junction(rerun, monkeypatch):
    output, contents, run = rerun
    before = contents()
    original = Path.lstat

    def junction(path):
        info = original(path)
        if path == output / "frames":
            return SimpleNamespace(st_mode=info.st_mode, st_reparse_tag=0xA0000003)
        return info

    monkeypatch.setattr(Path, "lstat", junction)
    assert run() == 1
    assert contents() == before


def test_meeting_never_removes_a_folder_at_a_picture_path(rerun):
    output, contents, run = rerun
    path = output / "frames" / frames._frame_filename(1, 0)
    path.rename(path.with_suffix(".previous"))
    path.mkdir()
    (path / "notes.txt").write_bytes(b"keep this")
    before = contents()
    assert run() == 1
    assert contents() == before


def test_unlisted_picture_survives_a_file_name_collision(rerun):
    output, contents, run = rerun
    timeline = output / "timeline.json"
    previous = json.loads(timeline.read_bytes())
    previous["frames"].pop(0)
    timeline.write_text(json.dumps(previous), encoding="utf-8")
    (output / "meta.json").write_bytes(b'{"total_kept": 2}')
    before = contents()
    assert run() != 0
    assert contents() == before


@pytest.mark.parametrize("unrelated", ["timeline.json", "meta.json", "other.jpg"])
def test_unrelated_meeting_files_do_not_get_retired(rerun, unrelated):
    output, contents, run = rerun
    if unrelated == "other.jpg":
        timeline = output / "timeline.json"
        previous = json.loads(timeline.read_bytes())
        previous["frames"][-1]["path"] = "frames/other.jpg"
        timeline.write_text(json.dumps(previous), encoding="utf-8")
    else:
        (output / unrelated).write_bytes(b'{"note": "keep this"}')
    before = contents()
    assert run() != 0
    assert contents() == before


def test_frames_folder_never_replaces_a_file(tmp_path):
    staged = tmp_path / "staged"
    (staged / "frames").mkdir(parents=True)
    existing = tmp_path / "frames"
    existing.write_bytes(b"notes")
    with pytest.raises(OSError, match="Unexpected meeting output"):
        frames.publish_outputs(staged, tmp_path, reports=False)
    assert existing.read_bytes() == b"notes"


def test_direct_extraction_never_mixes_recordings(rerun):
    output, contents, _ = rerun
    before = contents()
    with pytest.raises(OSError):
        frames.extract_frames("beta.mp4", str(output))
    assert contents() == before


def test_same_second_default_meetings_get_distinct_directories(tmp_path, monkeypatch):
    class FixedTime(cli.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 1, 1, tzinfo=tz)

    monkeypatch.setattr(cli, "datetime", FixedTime)
    monkeypatch.setattr(cli, "state_dir", lambda name: tmp_path / name)
    monkeypatch.setattr(cli.shutil, "which", lambda name: name)
    monkeypatch.setattr(frames, "_PILLOW_AVAILABLE", False)
    sample_video(monkeypatch, 1)
    for name in ("acme.mp4", "beta.mp4"):
        video = tmp_path / name
        video.touch()
        assert cli.main(["--video", str(video)]) == 0
    sources = {Path(json.loads(p.read_bytes())["meeting"]["source_video"]).name
               for p in (tmp_path / "meetings").glob("*/timeline.json")}
    assert sources == {"acme.mp4", "beta.mp4"}


def test_unreadable_output_is_a_command_error(rerun, monkeypatch, capsys):
    output, contents, run = rerun
    before = contents()
    iterdir = Path.iterdir

    def deny(path):
        if path == output / "frames":
            raise PermissionError("cannot list frames")
        return iterdir(path)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "iterdir", deny)
        assert run() == 1
    assert "cannot list frames" in capsys.readouterr().err
    assert contents() == before


@pytest.mark.parametrize("source", [
    None, b"", b"not a transcript", VTT.encode() + b"\xff", b"WEBVTT\n\n00:01.000 -->\nAcme",
    b"WEBVTT\n\n00:05.000 --> 00:02.000\nAcme", b"WEBVTT\n\n00:01.000 --> NaN\nAcme",
    b"1\n00:00:01,000 -->\nAcme", b"1\n00:00:01,000 --> 00:01:90,000\nAcme",
    b"WEBVTT\n\nprivate Acme note --> 00:02.000\nAcme",
])
def test_bad_transcript_keeps_the_previous_meeting(rerun, source, capsys):
    output, contents, _ = rerun
    transcript = output.parent / "acme.vtt"
    if source is not None:
        transcript.write_bytes(source)
    before = contents()
    result = cli.main(["--video", str(output.parent / "beta.mp4"), "--output", str(output),
                       "--transcript", str(transcript)])
    shown = capsys.readouterr()
    assert result == 1 and "transcript" in shown.err.lower()
    assert "private Acme note" not in shown.err and "Output written" not in shown.out
    assert contents() == before


@pytest.mark.parametrize("prefix", ["WEBVTT\n\n", "1\n", ""])
@pytest.mark.parametrize("gap", ["\n\t\n", "\r\n\r\n"])
def test_subtitles_keep_separate_cues(prefix, gap):
    second = "2\n" if prefix == "1\n" else ""
    first = "00:00:01,000 --> 00:00:02,000\nAcme"
    last = "00:00:02,000 --> 00:00:03,000\nBeta"
    content = prefix + first + gap + second + last
    if prefix.startswith("WEBVTT"):
        content = content.replace(",", ".")
    fmt, segments = parse_transcript(content)
    assert fmt == ("vtt" if prefix.startswith("WEBVTT") else "srt")
    assert segments == [Segment(1, 2, "", "Acme"), Segment(2, 3, "", "Beta")]


@pytest.mark.parametrize("prefix", ["WEBVTT\n\n", "1\n"])
def test_subtitles_preserve_literal_comparisons(prefix):
    text = "<b>Amount</b> < 10 and Count > 2"
    _, segments = parse_transcript(prefix + "00:00:01.000 --> 00:00:02.000\n" + text)
    assert segments[0].text == "Amount < 10 and Count > 2"


def test_speaker_change_shows_the_right_picture():
    _, segments = parse_transcript("0:05 - Acme\nFirst\n0:10 - Beta\nSecond")
    images = [frames.Frame("a", 0, "", ""), frames.Frame("b", 10, "", "")]
    assert [r["frame_ids"] for r in correlate(images, segments)] == [["a"], ["b"]]


@pytest.mark.parametrize("option,value", [
    ("--diff-high", "nan"), ("--diff-low", "inf"), ("--diff-low", "0.9"),
    ("--sample-interval", "0"), ("--min-interval", "-1"), ("--diff-mid-max-gap", "-1"),
])
def test_invalid_sampling_settings_do_not_publish(rerun, option, value):
    output, contents, _ = rerun
    before = contents()
    result = cli.main(["--video", str(output.parent / "beta.mp4"), "--output", str(output), option, value])
    assert result != 0 and contents() == before


@pytest.mark.parametrize("count", [0, 1])
def test_failed_sampling_keeps_the_old_meeting_and_hides_diagnostics(rerun, count, monkeypatch, capsys):
    _, contents, run = rerun
    before = contents()

    def fail(command, **kwargs):
        if command[-1] != "-version" and count:
            Path(command[-1] % 1).write_bytes(b"jpg")
        return SimpleNamespace(returncode=1, stdout="", stderr="private Acme note")

    monkeypatch.setattr(subprocess, "run", fail)
    assert run() == 1
    shown = capsys.readouterr()
    assert "private Acme note" not in shown.err and "Output written" not in shown.out
    assert "ffmpeg" in shown.err and contents() == before
