"""The closing line of a check: how many items it was given, how many it looked at and the names of the rest.

Silence about an item reads as a pass, so every check that judges a change ends with this line."""
from __future__ import annotations

NAMES = 10      # per reason; a caller with a JSON report lists them all there


def closing_line(total: int, left: list[tuple[str, str]], noun: str, where: str, verb: str = "checked",
                 past: str | None = None, plural: str | None = None) -> str:
    """`left`: (name, why it was not looked at), named together by reason in the order the reasons come."""
    past = past or verb
    head = f"Coverage: {total} {noun if total == 1 else plural or noun + 's'} {where}, "
    if not total:
        return head + f"so nothing was {verb}."
    if not left:
        return head + (past if total == 1 else f"all {past}") + "."
    reasons: dict[str, list[str]] = {}
    for name, why in left:
        reasons.setdefault(why, []).append(name)
    parts = [", ".join(names[:NAMES]) + (f" and {len(names) - NAMES} more" if len(names) > NAMES else "") + f" ({why})"
             for why, names in reasons.items()]
    return head + f"{total - len(left) or 'none'} {past}. Not {verb}: {'; '.join(parts)}."
