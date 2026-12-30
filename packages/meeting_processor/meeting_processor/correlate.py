"""Correlate frames to transcript segments by timestamp overlap."""
from __future__ import annotations
from .extract_frames import Frame
from .parse_transcript import Segment


def correlate(frames: list[Frame], segments: list[Segment]) -> list[dict]:
    result = []

    for seg in segments:
        matched_ids = []
        prior = None
        for f in frames:
            if (seg.start_seconds <= f.timestamp_seconds < seg.end_seconds
                    or seg.start_seconds == f.timestamp_seconds == seg.end_seconds):
                matched_ids.append(f.id)
            elif f.timestamp_seconds < seg.start_seconds and (prior is None or f.timestamp_seconds > prior.timestamp_seconds):
                prior = f

        if not matched_ids and prior is not None:
            matched_ids = [prior.id]

        result.append({
            "start_seconds": seg.start_seconds,
            "end_seconds": seg.end_seconds,
            "speaker": seg.speaker,
            "text": seg.text,
            "frame_ids": matched_ids,
        })

    return result
