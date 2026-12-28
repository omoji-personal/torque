"""Exercise the real meeting workflow with small local ffmpeg stand-ins."""
import importlib
import json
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


def test_identical_hashes_preserve_first_and_interval_frames(tmp_path, monkeypatch):
    sample_video(monkeypatch, 37)
    monkeypatch.setattr(frames, "_PILLOW_AVAILABLE", True)
    monkeypatch.setattr(frames, "_dhash", lambda path: 42)
    monkeypatch.setattr(frames, "_extract_all_raw_pixels", lambda *a, **kw: [b"x"] * 37)
    result = frames.extract_frames("meeting.mp4", str(tmp_path))
    assert [f.timestamp_seconds for f in result.frames] == [0, 180, 360]


def test_utf8_signature_preserves_transcript():
    assert parse_transcript("\ufeff" + VTT) == ("vtt", [Segment(1, 5, "", "Hello")])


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
