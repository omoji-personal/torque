"""CLI entry point for meeting processor."""
from __future__ import annotations
from jsc_common.console import print_text
from jsc_common.workspace import external_ai_disabled, state_dir
import argparse
import json
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from torque.workspace import exclusive_directory, is_link, private_folder, temporary_directory

from . import __version__
from .extract_frames import extract_frames, previous_pictures, publish_outputs, SENSITIVITY_PRESETS
from .parse_transcript import parse_transcript
from .correlate import correlate

try:  # the shared launcher passes each argument literally to gemini's Windows batch file
    from jsc_common.tools import run as run_tool, which as which_tool
except ImportError:
    run_tool = subprocess.run
    which_tool = shutil.which


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Adaptive frame extraction from meeting recordings with transcript correlation.",
        epilog="Runs locally: frames are sampled from the video and timeline.json in the output directory ties them "
               "to the transcript. Omit --transcript when there is none. It needs ffmpeg; the sampling and "
               "sensitivity options tune long recordings. Frame sampling does not capture every moment. --analyze "
               "is optional and is the inherited adapter that sends each selected frame image to the Gemini CLI "
               "(gemini on PATH) for a visual description; it is not a generic provider selector. Missing or failed "
               "analysis is distinct from a successful local extraction.",
    )
    parser.add_argument("--video", required=True, help="Path to video file")
    parser.add_argument("--transcript", help="Path to transcript file (VTT, SRT, or Zoom plaintext)")
    parser.add_argument("--output", help="Output directory (default: selected client state/meetings; required without a selected workspace)")
    parser.add_argument("--sample-interval", type=int, default=10,
                        help="Pass 1: extract one frame every N seconds (default: 10)")
    parser.add_argument("--sensitivity", choices=["low", "medium", "high"],
                        help="Sensitivity preset: low (0.08/0.04), medium (0.05/0.02, default), high (0.03/0.01). "
                             "Overrides --diff-high and --diff-low if provided.")
    parser.add_argument("--diff-high", type=float, default=0.05,
                        help="Pixel diff threshold to always keep a frame (default: 0.05)")
    parser.add_argument("--diff-low", type=float, default=0.02,
                        help="Pixel diff below this = static, drop unless min-interval (default: 0.02)")
    parser.add_argument("--diff-mid-max-gap", type=int, default=60,
                        help="For medium-diff frames, keep if gap exceeds this many seconds (default: 60)")
    parser.add_argument("--min-interval", type=int, default=180,
                        help="Maximum gap before forcing a frame even on static content (default: 180)")
    parser.add_argument("--analyze", action="store_true", default=False,
                        help="Analyze each frame via Gemini CLI for visual descriptions (requires gemini on PATH)")

    args = parser.parse_args(argv)
    if args.analyze and external_ai_disabled():
        print("External analysis is disabled. Omit --analyze for local extraction.", file=sys.stderr)
        return 2

    # Apply sensitivity preset if provided (overrides diff_high and diff_low)
    if args.sensitivity:
        args.diff_high, args.diff_low = SENSITIVITY_PRESETS[args.sensitivity]

    if (not 0 <= args.diff_low <= args.diff_high <= 1 or args.sample_interval <= 0
            or args.min_interval < 0 or args.diff_mid_max_gap < 0):
        print("Use 0 <= diff-low <= diff-high <= 1, a positive sample interval and nonnegative gaps.", file=sys.stderr)
        return 2
    try:
        return _run(args)
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"Error: could not save the meeting: {exc}", file=sys.stderr)
        return 1


def _run(args) -> int:
    video_path = Path(args.video).resolve()
    if not video_path.is_file():
        print(f"Error: video file not found: {video_path}", file=sys.stderr)
        return 1

    if not shutil.which("ffmpeg"):
        print("Error: ffmpeg not found on PATH", file=sys.stderr)
        return 1

    if args.output:
        output_dir = Path(args.output)
    else:
        ts = datetime.now().strftime("%Y%m%d-%H%M%S")
        root = state_dir("meetings")
        private_folder(root)
        output_dir = exclusive_directory(root, f"meeting-{ts}-")

    timeline_path = output_dir / "timeline.json"
    meta_path = output_dir / "meta.json"
    inputs = [video_path]
    if args.transcript and Path(args.transcript).is_file():
        inputs.append(Path(args.transcript))
    frames_dir = output_dir / "frames"
    if is_link(frames_dir) or (frames_dir.exists() and not frames_dir.is_dir()):
        raise OSError("Meeting frames must be a direct folder.")
    outputs = [timeline_path, meta_path]
    if frames_dir.is_dir():
        outputs.extend(p for p in frames_dir.iterdir() if p.suffix.lower() == ".jpg")
    if any(out.is_file() and out.samefile(src) for out in outputs for src in inputs):
        print("Error: an output file is also an input. Choose a different --output folder.", file=sys.stderr)
        return 1

    previous_pictures(output_dir)       # says now, not after the work, that these files cannot be replaced
    private_folder(output_dir)
    with temporary_directory(output_dir, ".meeting-") as folder:
        return _process(args, video_path, folder, output_dir)


def _process(args, video_path: Path, output_dir: Path, destination: Path) -> int:
    print_text(f"Processing {video_path.name}...")
    print(f"  Pass 1: sampling every {args.sample_interval}s")
    print(f"  Pass 2: adaptive diff filter (high={args.diff_high}, low={args.diff_low}, mid-gap={args.diff_mid_max_gap}s, min-interval={args.min_interval}s)")

    try:
        result = extract_frames(
            video_path=str(video_path),
            output_dir=str(output_dir),
            sample_interval=args.sample_interval,
            diff_high=args.diff_high,
            diff_low=args.diff_low,
            diff_mid_max_gap=args.diff_mid_max_gap,
            min_interval=args.min_interval,
        )
    except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
        print(f"Error: frame extraction failed: {exc}", file=sys.stderr)
        return 1

    (output_dir / "frames").mkdir(exist_ok=True)
    print_text(f"  Sampled {result.total_sampled} frames → kept {len(result.frames)} "
               f"({result.kept_by_diff} by visual change, {result.kept_by_min_interval} by min-interval, "
               + (f"{result.kept_uncompared} without a comparison, " if result.kept_uncompared else "") +
               f"{result.dropped_static} dropped as static, {result.scroll_collapsed} scroll-collapsed)")
    print(f"  Processing time: {result.processing_time_seconds:.1f}s")

    transcript_segments = []
    transcript_format = None
    transcript_path = None

    if args.transcript is not None:
        try:
            transcript_path = Path(args.transcript).resolve()
            content = transcript_path.read_text(encoding="utf-8")
            transcript_format, segments = parse_transcript(content, result.duration_seconds)
            if not segments:
                raise ValueError("No transcript segments")
        except (OSError, ValueError, OverflowError, RuntimeError):
            print("Cannot read the supplied transcript. Check the UTF-8 text, format and times.", file=sys.stderr)
            return 1
        print(f"  {len(segments)} transcript segments parsed (format: {transcript_format})")
        transcript_segments = correlate(result.frames, segments)

    ffmpeg_version = ""
    try:
        r = subprocess.run(["ffmpeg", "-version"], capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=5)
        m = __import__("re").search(r"ffmpeg version (\S+)", r.stdout)
        if m:
            ffmpeg_version = m.group(1)
    except Exception:
        pass

    # ── Optional Gemini analysis ──
    analyzed_frames = 0
    frame_descriptions: dict[str, str] = {}  # frame_id → description

    if args.analyze:
        gemini_path = which_tool("gemini")
        if not gemini_path:
            print("Warning: --analyze requested but 'gemini' CLI not found on PATH. Skipping analysis.",
                  file=sys.stderr)
        elif len(result.frames) == 0:
            print("  No frames to analyze.", file=sys.stderr)
        else:
            total_frames = len(result.frames)
            for idx, f in enumerate(result.frames, 1):
                frame_path = str(output_dir / f.path)
                print(f"  Analyzing frame {idx}/{total_frames} via Gemini...", file=sys.stderr)
                try:
                    gemini_result = run_tool(
                        [
                            gemini_path, "-p",
                            "Describe what is shown in this meeting screenshot in 1-2 sentences. "
                            "Focus on: slide content, screen-shared application, UI elements, or text visible. "
                            "If it's just a webcam view of a person, say 'Webcam view of [person name if visible].' "
                            f"@{frame_path}",
                        ],
                        capture_output=True, text=True, timeout=60,
                        stdin=subprocess.DEVNULL,
                    )
                    desc = gemini_result.stdout.strip() if gemini_result.returncode == 0 else "(analysis failed)"
                    if not desc:
                        desc = "(analysis failed)"
                    if desc != "(analysis failed)":
                        analyzed_frames += 1
                except Exception:
                    desc = "(analysis failed)"
                frame_descriptions[f.id] = desc
                # Rate limiting: 2-second delay between calls to avoid free-tier limits
                if idx < total_frames:
                    time.sleep(2)
            print(f"  Analyzed {analyzed_frames} of {total_frames} frames via Gemini.", file=sys.stderr)

    timeline = {
        "meeting": {
            "source_video": str(video_path),
            "source_transcript": str(transcript_path) if transcript_path else None,
            "duration_seconds": result.duration_seconds,
            "processed_at": datetime.now(timezone.utc).isoformat(),
        },
        "frames": [
            {
                "id": f.id,
                "timestamp_seconds": f.timestamp_seconds,
                "timestamp_display": f.timestamp_display,
                "path": f.path,
                "diff_score": f.diff_score,
                **({"visual_description": frame_descriptions[f.id]} if f.id in frame_descriptions else {}),
            }
            for f in result.frames
        ],
        "transcript_segments": transcript_segments,
    }

    meta = {
        "tool_version": __version__,
        "ffmpeg_version": ffmpeg_version,
        "strategy": "two_pass_adaptive_with_perceptual_dedup",
        "sample_interval": args.sample_interval,
        "diff_high": args.diff_high,
        "diff_low": args.diff_low,
        "diff_mid_max_gap": args.diff_mid_max_gap,
        "min_interval": args.min_interval,
        "sensitivity": args.sensitivity or "custom",
        "total_sampled": result.total_sampled,
        "total_kept": len(result.frames),
        "kept_by_diff": result.kept_by_diff,
        "kept_by_min_interval": result.kept_by_min_interval,
        "kept_uncompared": result.kept_uncompared,
        "dropped_static": result.dropped_static,
        "scroll_collapsed": result.scroll_collapsed,
        "total_transcript_segments": len(transcript_segments),
        "transcript_format_detected": transcript_format,
        "duration_seconds": result.duration_seconds,
        "processing_time_seconds": result.processing_time_seconds,
    }
    if args.analyze:
        meta["analysis"] = {"requested": True, "completed": analyzed_frames,
                            "missing": len(result.frames) - analyzed_frames}
    if analyzed_frames:
        meta["analyzed_with"] = "gemini"

    (output_dir / "timeline.json").write_text(json.dumps(timeline, indent=2, ensure_ascii=False), encoding="utf-8")
    (output_dir / "meta.json").write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
    publish_outputs(output_dir, destination, reports=True)

    print_text(f"\nOutput written to {destination}/")
    print(f"  timeline.json  ({len(result.frames)} frames, {len(transcript_segments)} segments)")
    print(f"  meta.json")
    print(f"  frames/        ({len(result.frames)} images)")

    return 0


if __name__ == "__main__":
    sys.exit(main())
