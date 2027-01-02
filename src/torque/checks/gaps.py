"""What a check was asked to look at and could not: each with its name, the reason and what to do. Any gap ends the
command with exit 3, so that a check that did not happen never reads as a pass. What a check leaves out by design
(types without rules, deletions, ignored paths) is no gap; the coverage line names it."""
from __future__ import annotations

from jsc_common.coverage import NAMES


def gap(name: str, why: str, do: str) -> dict:
    return {"name": name, "why": why, "do": do}


def _together(gaps: list[dict], *keys: str) -> dict[tuple, str]:
    """The names with the same reason in one list, shortened like the coverage line; the JSON report has them all."""
    groups: dict[tuple, list[str]] = {}
    for g in gaps:
        groups.setdefault(tuple(g[k] for k in keys), []).append(g["name"])
    return {key: ", ".join(names[:NAMES]) + (f" and {len(names) - NAMES} more" if len(names) > NAMES else "")
            for key, names in groups.items()}


def line(gaps: list[dict]) -> str:
    """The last line of a text report."""
    return "Not complete: " + " ".join(f"{names}: {why}. {do}" for (why, do), names in _together(gaps, "why", "do").items())


def error_line(gaps: list[dict]) -> str:
    return "the check is not complete, so exit 3. " + " ".join(
        f"{names}: {do}" for (do,), names in _together(gaps, "do").items())
