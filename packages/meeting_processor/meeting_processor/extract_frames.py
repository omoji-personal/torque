"""Adaptive two-pass frame extraction via ffmpeg with perceptual dedup."""
from __future__ import annotations
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import warnings
from dataclasses import dataclass, field
from pathlib import Path

from jsc_common.workspace import retry_rollback
from torque.workspace import _file_lock, _unique_json_object, exclusive_directory, is_link, replace_file, temporary_directory

# Pillow checks the sampled JPEGs and provides the hashes for perceptual dedup.
# If unavailable, fall back to the old pixel-diff scroll collapse.
try:
    from PIL import Image as _PILImage
    _PILLOW_AVAILABLE = True
except ImportError:
    _PILImage = None  # type: ignore[assignment]
    _PILLOW_AVAILABLE = False


# Sensitivity presets: (diff_high, diff_low)
SENSITIVITY_PRESETS = {
    "low": (0.08, 0.04),
    "medium": (0.05, 0.02),
    "high": (0.03, 0.01),
}


@dataclass
class Frame:
    id: str
    timestamp_seconds: float
    timestamp_display: str
    path: str
    diff_score: float | None = 0.0      # None: kept without a comparison


@dataclass
class ExtractionResult:
    frames: list[Frame] = field(default_factory=list)
    total_sampled: int = 0
    kept_by_diff: int = 0
    kept_by_min_interval: int = 0
    dropped_static: int = 0
    scroll_collapsed: int = 0
    duration_seconds: float = 0.0
    processing_time_seconds: float = 0.0
    kept_uncompared: int = 0


def _require_ffmpeg() -> str:
    path = shutil.which("ffmpeg")
    if not path:
        raise RuntimeError("ffmpeg not found on PATH")
    return path


def _get_duration(video_path: str, ffmpeg: str) -> float:
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        # Fallback: try co-located with ffmpeg
        name = "ffprobe.exe" if os.path.splitext(ffmpeg)[1].lower() == ".exe" else "ffprobe"
        candidate = os.path.join(os.path.dirname(ffmpeg), name)
        if os.path.isfile(candidate):
            ffprobe = candidate
        else:
            ffprobe = "ffprobe"
    try:
        r = subprocess.run(
            [ffprobe, "-v", "quiet", "-print_format", "json", "-show_format", video_path],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
        )
        info = json.loads(r.stdout)
        duration = float(info["format"]["duration"])
        return duration if math.isfinite(duration) else 0.0
    except Exception:
        return 0.0


def _ts_display(seconds: float) -> str:
    m, s = divmod(int(seconds), 60)
    h, m = divmod(m, 60)
    if h:
        return f"{h:d}h{m:02d}m{s:02d}s"
    return f"{m:02d}m{s:02d}s"


def _frame_filename(seq: int, ts: float) -> str:
    return f"{seq:04d}_{_ts_display(ts)}.jpg"


def _pixel_diff(pixels_a: bytes, pixels_b: bytes, width: int = 320, height: int = 240,
                crop_ratio: float = 0.85) -> float:
    """Mean absolute pixel difference between two raw grayscale buffers, 0.0-1.0.

    Only compares the top-left portion of each frame (controlled by crop_ratio),
    ignoring the bottom-right region where Zoom's self-view webcam overlay typically sits.
    This reduces false positives from face movement in the self-view.
    """
    if not pixels_a or not pixels_b:
        return 1.0
    min_len = min(len(pixels_a), len(pixels_b))
    if min_len == 0:
        return 1.0

    # If the buffer is large enough to be row-major grayscale at the given dimensions,
    # crop to the top-left portion to ignore the webcam overlay region.
    expected_size = width * height
    if min_len >= expected_size and crop_ratio < 1.0:
        crop_h = int(height * crop_ratio)
        crop_w = int(width * crop_ratio)
        total = 0
        count = 0
        for row in range(crop_h):
            row_start = row * width
            for col in range(crop_w):
                idx = row_start + col
                total += abs(pixels_a[idx] - pixels_b[idx])
                count += 1
        if count == 0:
            return 1.0
        return total / (count * 255.0)
    else:
        # Fallback for buffers that don't match expected dimensions
        total = sum(abs(a - b) for a, b in zip(pixels_a[:min_len], pixels_b[:min_len]))
        return total / (min_len * 255.0)


def _dhash(image_path: str, hash_size: int = 8) -> int:
    """Compute a difference hash (dHash) for an image file using Pillow.

    Opens the JPEG, resizes to (hash_size+1, hash_size) grayscale, then computes
    the difference hash: for each pixel, 1 if pixel > right neighbor, 0 otherwise.
    Returns an integer hash (hash_size * hash_size bits).

    Requires Pillow (PIL). Raises RuntimeError if Pillow is not available.
    """
    if not _PILLOW_AVAILABLE:
        raise RuntimeError("Pillow is not available for dHash computation")
    with _PILImage.open(image_path) as image:
        pixels = image.convert("L").resize((hash_size + 1, hash_size)).tobytes()
    hash_val = 0
    for row in range(hash_size):
        for col in range(hash_size):
            idx = row * (hash_size + 1) + col
            if pixels[idx] > pixels[idx + 1]:
                hash_val |= 1 << (row * hash_size + col)
    return hash_val


def _hamming_distance(hash_a: int, hash_b: int) -> int:
    """Count the number of differing bits between two integer hashes."""
    return bin(hash_a ^ hash_b).count("1")


def _extract_all_raw_pixels(ffmpeg: str, video_path: str, sample_interval: int,
                            width: int = 320, height: int = 240,
                            timeout: int = 600) -> list[bytes]:
    """Extract ALL sampled frames as one raw grayscale pixel stream via a single ffmpeg process.

    Returns a list of raw pixel byte chunks, one per frame.
    Each chunk is width*height bytes of grayscale pixels.
    """
    frame_size = width * height
    cmd = [
        ffmpeg, "-i", video_path,
        "-vf", f"fps=1/{sample_interval},scale={width}:{height}",
        "-pix_fmt", "gray",
        "-f", "rawvideo",
        "pipe:1",
    ]
    # A damaged recording can end this early. The caller counts the whole frames.
    result = subprocess.run(cmd, capture_output=True, timeout=timeout)
    raw = result.stdout
    if result.returncode:
        print(f"Warning: ffmpeg comparison exited with code {result.returncode}.", file=sys.stderr)
    if len(raw) % frame_size:
        print("Warning: ffmpeg comparison ended with a partial frame.", file=sys.stderr)
    frames: list[bytes] = []
    offset = 0
    while offset + frame_size <= len(raw):
        frames.append(raw[offset:offset + frame_size])
        offset += frame_size
    return frames


def previous_pictures(output: Path) -> set[str]:
    """Only retire pictures actually named by the old timeline."""
    timeline, counts = output / "timeline.json", output / "meta.json"
    if not timeline.exists() and not counts.exists():
        return set()
    try:
        rows = json.loads(timeline.read_text(encoding="utf-8-sig"), object_pairs_hook=_unique_json_object)["frames"]
        total = json.loads(counts.read_text(encoding="utf-8-sig"), object_pairs_hook=_unique_json_object)["total_kept"]
        if not isinstance(rows, list) or type(total) is not int or len(rows) != total:
            raise ValueError
        paths = {row["path"] for row in rows}
        if len(paths) != total or not all(re.fullmatch(r"frames/\d{4,}_(?:\d+h)?[0-5]\dm[0-5]\ds\.jpg", p)
                                          for p in paths):
            raise ValueError
        return paths
    except (OSError, ValueError, TypeError, KeyError, RecursionError) as exc:
        raise OSError("Cannot verify the previous meeting files. Choose a different output folder.") from exc


def publish_outputs(staged: Path, output: Path, *, reports: bool) -> None:
    """Withdraw the old timeline first and publish the new one last, under one writer lock."""
    with _file_lock(output / ".meeting.lock"):
        names = ("timeline.json", "meta.json", "frames") if reports else ("frames",)
        for name in names:
            target = output / name
            if is_link(target) or (target.exists() and
                                   not (target.is_dir() if name == "frames" else target.is_file())):
                raise OSError(f"Unexpected meeting output: {target}")
        if not reports and any(os.path.lexists(output / name) for name in ("timeline.json", "meta.json")):
            raise OSError("Choose a new folder for pictures, separate from the existing meeting.")
        retired = previous_pictures(output) if reports else set()
        previous = exclusive_directory(output, ".previous-")
        moves = []

        def move(source, target):
            initial = source.lstat()

            def unchanged():
                now = source.lstat()
                if (not os.path.samestat(initial, now) or initial.st_mtime_ns != now.st_mtime_ns
                        or initial.st_size != now.st_size or os.path.lexists(target)):
                    raise OSError(f"Meeting output changed while saving: {source}")

            # An interruption can arrive just after the rename has taken effect.
            moves.append((source, target))
            replace_file(source, target, check=unchanged)

        try:
            for name in names:
                if (output / name).exists():
                    move(output / name, previous / name)
            move(staged / "frames", output / "frames")
            # An output folder can also hold the original recording or user notes.
            if (previous / "frames").is_dir():
                for item in list((previous / "frames").iterdir()):
                    target = output / "frames" / item.name
                    if f"frames/{item.name}" in retired:
                        if is_link(item) or not item.is_file():
                            raise OSError(f"Expected a plain picture file at {target}")
                        continue
                    if os.path.lexists(target):
                        raise OSError("A new picture would replace an unrelated file. Choose another folder.")
                    move(item, target)
            if reports:
                move(staged / "meta.json", output / "meta.json")
                move(staged / "timeline.json", output / "timeline.json")
        except BaseException:
            try:
                for source, target in reversed(moves):
                    if os.path.lexists(source):  # the forward move never happened
                        continue

                    def restore():
                        if os.path.lexists(source):
                            raise FileExistsError(f"Meeting output changed during rollback: {source}")
                        # Keep rename's no-overwrite behavior on Windows.
                        target.rename(source)

                    retry_rollback(restore)
            except OSError as exc:
                raise OSError(f"Could not restore all meeting files. Check {previous} and {output}: {exc}") from exc
            previous.rmdir()
            raise
        shutil.rmtree(previous, ignore_errors=True)


def extract_frames(
    video_path: str,
    output_dir: str,
    min_interval: int = 180,
    sample_interval: int = 10,
    diff_high: float = 0.05,
    diff_low: float = 0.02,
    diff_mid_max_gap: int = 60,
) -> ExtractionResult:
    """Two-pass adaptive frame extraction with perceptual dedup.

    Pass 1: Sample frames at fixed intervals (sample_interval seconds) — extracts
            JPEGs to a temp directory for final output, AND extracts all frames as
            a single raw grayscale pixel stream for comparison (one ffmpeg process).
    Pass 2: Compare consecutive frames via pixel diff on downscaled grayscale
            (with webcam crop heuristic — ignores bottom-right 15% where Zoom
            self-view typically sits).
      - diff >= diff_high  → keep (meaningful visual change)
      - diff <  diff_low   → drop (static / talking head)
      - diff in between    → keep only if >diff_mid_max_gap seconds since last kept
    Pass 3: Perceptual dedup — for adjacent kept frames, compute their dHash
            (Pillow). If Hamming distance < 5 (out of 64 bits), they're
            perceptually identical — drop the earlier one. Falls back to old
            pixel-diff scroll collapse if Pillow is unavailable.
    Always keep the first usable frame.
    Removing duplicates must not open a gap longer than min_interval.
    """
    t_start = time.monotonic()
    ffmpeg = _require_ffmpeg()
    video_path = str(Path(video_path).resolve())

    duration = _get_duration(video_path, ffmpeg)
    if duration == 0.0:
        print("Warning: could not determine video duration (ffprobe failed or returned 0). "
              "Continuing with extraction.", file=sys.stderr)

    # Scale Pass 1 timeout based on duration
    pass1_timeout = max(120, int(duration * 1.5)) if duration > 0 else 600

    # ── Pass 1: extract JPEG frames to temp dir + raw pixels for comparison ──
    with tempfile.TemporaryDirectory() as tmp:
        # Extract JPEGs for final output
        tmp_pattern = os.path.join(tmp, "sample_%06d.jpg")
        cmd_jpeg = [
            ffmpeg, "-i", video_path,
            "-vf", f"fps=1/{sample_interval}",
            "-q:v", "2",
            tmp_pattern,
        ]
        p1_result = subprocess.run(cmd_jpeg, capture_output=True, text=True, encoding="utf-8",
                                   errors="replace", timeout=pass1_timeout)

        sample_files = sorted(Path(tmp).glob("sample_*.jpg"))
        total_sampled = len(sample_files)
        if p1_result.returncode != 0:
            note = " Unreadable bytes (\ufffd) in diagnostics." if "\ufffd" in (p1_result.stderr or "") else ""
            raise RuntimeError(f"ffmpeg sampling stopped with exit code {p1_result.returncode} "
                               f"after {total_sampled} frames. No pictures published.{note}")

        if total_sampled == 0:
            raise RuntimeError("ffmpeg produced 0 sampled frames. The video may be corrupt or in an "
                               "unsupported format.")

        # Extract raw grayscale pixels via single ffmpeg process for diff comparison
        print(f"  Pass 2: comparing {total_sampled} frames...", file=sys.stderr)
        raw_pixels = _extract_all_raw_pixels(
            ffmpeg, video_path, sample_interval, timeout=pass1_timeout
        )

        if len(raw_pixels) > total_sampled:
            print(f"Warning: ffmpeg comparison returned {len(raw_pixels)} frames for {total_sampled} samples. "
                  "Ignoring extra frames.", file=sys.stderr)
        elif len(raw_pixels) < total_sampled:
            print(f"Warning: ffmpeg compared {len(raw_pixels)} of {total_sampled} samples.", file=sys.stderr)
            raw_pixels += [b""] * (total_sampled - len(raw_pixels))

        # ── Pass 2: adaptive diff-based filtering ──
        kept: list[tuple[float, Path, float | None, bytes]] = []  # (timestamp, path, diff_score, pixels)
        last_kept_ts = -999.0
        dhashes: list[int] = []
        unreadable = []
        previous_pixels = b""
        dropped = 0

        for i, fp in enumerate(sample_files):
            if (i + 1) % 50 == 0:
                print(f"  Processing frame {i + 1}/{total_sampled}...", file=sys.stderr)
            ts = i * sample_interval
            cur_pixels = raw_pixels[i]
            if not cur_pixels:
                diff = None
            elif not kept:
                diff = 0.0
            else:
                diff = _pixel_diff(previous_pixels, cur_pixels, crop_ratio=0.85)
            baseline, previous_pixels = previous_pixels, cur_pixels
            if kept and diff is not None:
                gap = diff_mid_max_gap if diff >= diff_low else min_interval
                if diff < diff_high and ts - last_kept_ts < gap:
                    dropped += 1
                    continue
            if _PILLOW_AVAILABLE:       # opened only when it would be kept: a meeting has thousands
                try:
                    dhashes.append(_dhash(str(fp)))
                except (OSError, ValueError, SyntaxError, _PILImage.DecompressionBombError):
                    unreadable.append(fp.name)
                    previous_pixels = baseline      # only a readable picture is compared with
                    continue
            kept.append((ts, fp, diff, cur_pixels))
            last_kept_ts = ts

        if unreadable:
            noun = "picture" if len(unreadable) == 1 else "pictures"
            print(f"Warning: skipped {len(unreadable)} unreadable {noun}: " + ", ".join(unreadable),
                  file=sys.stderr)
        if not kept:
            raise RuntimeError("No usable pictures were extracted.")

        # ── Pass 3: perceptual dedup (or pixel-diff fallback) ──
        scroll_collapsed = 0
        collapse_mask = [False] * len(kept)
        if len(kept) > 1 and _PILLOW_AVAILABLE:
            for j in range(len(kept) - 1):
                if _hamming_distance(dhashes[j], dhashes[j + 1]) < 5:
                    collapse_mask[j] = True
        elif len(kept) > 1:
            # Fallback: old pixel-diff scroll collapse (Pillow not available)
            if not _PILLOW_AVAILABLE:
                warnings.warn(
                    "Pillow not available — falling back to pixel-diff scroll collapse. "
                    "Install Pillow for stronger perceptual dedup.",
                    stacklevel=2,
                )
            for j in range(len(kept) - 1):
                ts_a, _, _, px_a = kept[j]
                ts_b, _, _, px_b = kept[j + 1]
                if (ts_b - ts_a) <= 30 and px_a and px_b:
                    pairwise_diff = _pixel_diff(px_a, px_b)
                    if pairwise_diff < 0.04:
                        collapse_mask[j] = True

        # Keep the first sample. Measure each possible gap from the last
        # retained frame, including across a long chain of similar frames.
        if any(collapse_mask):
            retained = [kept[0]]
            for j in range(1, len(kept) - 1):
                if collapse_mask[j] and kept[j + 1][0] - retained[-1][0] <= min_interval:
                    scroll_collapsed += 1
                else:
                    retained.append(kept[j])
            retained.append(kept[-1])
            kept = retained

        # ── Copy kept frames to output ──
        frames: list[Frame] = []
        kept_by_diff = kept_by_min = uncompared = 0
        for seq, (ts, src, diff_score, _px) in enumerate(kept, 1):
            if diff_score is None:
                uncompared += 1
            elif seq == 1 or diff_score >= diff_high:
                kept_by_diff += 1
            else:
                kept_by_min += 1
            fname = _frame_filename(seq, ts)
            frames.append(Frame(
                id=f"{seq:04d}",
                timestamp_seconds=round(ts, 2),
                timestamp_display=_ts_display(ts),
                path=f"frames/{fname}",
                diff_score=None if diff_score is None else round(diff_score, 4),
            ))
        output = Path(output_dir)
        output.mkdir(parents=True, exist_ok=True)
        with temporary_directory(output, ".pictures-") as staged:
            (staged / "frames").mkdir()
            for frame, (_, src, _, _) in zip(frames, kept):
                shutil.copy2(str(src), str(staged / frame.path))
            publish_outputs(staged, output, reports=False)

    elapsed = time.monotonic() - t_start
    return ExtractionResult(
        frames=frames,
        total_sampled=total_sampled,
        kept_by_diff=kept_by_diff,
        kept_by_min_interval=kept_by_min,
        kept_uncompared=uncompared,
        dropped_static=dropped,
        scroll_collapsed=scroll_collapsed,
        duration_seconds=round(duration, 2),
        processing_time_seconds=round(elapsed, 2),
    )
