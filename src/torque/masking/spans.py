"""Where a value starts and ends in a text, and how hits are joined into whole values."""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, replace
import re
import unicodedata


@dataclass(frozen=True, slots=True)
class Span:
    start: int
    end: int
    type: str
    score: float
    source: str


def merge_spans(candidates: Iterable[Span]) -> list[Span]:
    """Spans that do not overlap: longest first, then the higher score. What a losing span
    covers alone stays covered."""
    ranked = sorted(candidates, key=lambda s: (s.start - s.end, -s.score))
    occupied = bytearray(max((s.end for s in ranked), default=0))
    winners: list[Span] = []
    overlaps: list[Span] = []
    for span in ranked:
        if occupied.find(b"\x01", span.start, span.end) != -1:
            overlaps.append(span)
            # A crossing hit can be the only one on part of a value, even when its
            # type disagrees with the winner.
            pos = span.start
            while (a := occupied.find(b"\x00", pos, span.end)) != -1:
                b = occupied.find(b"\x01", a, span.end)
                if b == -1:
                    b = span.end
                winners.append(replace(span, start=a, end=b))
                occupied[a:b] = b"\x01" * (b - a)
                pos = b
            continue
        winners.append(span)
        occupied[span.start:span.end] = b"\x01" * (span.end - span.start)
    winners.sort(key=lambda s: s.start)
    ends = [s.end for s in winners]
    for span in overlaps:
        index = bisect_right(ends, span.start)
        while index < len(winners) and winners[index].start < span.end:
            if winners[index].score < span.score:
                winners[index] = replace(winners[index], score=span.score)
            index += 1
    return winners


# A word can contain join control characters, combining marks and internal
# punctuation. Keep flags, keycaps and ZWJ emoji as separate, atomic units.
_CONNECTORS = {"-", "‐", "‑", "'", "’", "/", "\u200c", "\u200d"}
_POSSESSIVE = re.compile(r"['’]s\b", re.I)
_HOUSE_LEFT = re.compile(r"(?<![\w./-])#?\d{1,8}(?:[-/]\d{1,8})?[A-Za-z]?[ \t]{1,4}$")
_HOUSE_RIGHT = re.compile(r"(?:[ \t]{1,4}#?|#)\d{1,8}(?:[-/]\d{1,8})?[A-Za-z]?(?![\w/-])")
_EXTENSION = re.compile(r"[ \t]*(?:ext(?:ension)?\.?|x)[ \t]*\d{1,8}\b", re.I)
_WEB_TOKEN = re.compile(r"(?:(https?://)|(?<![\w.+%-])[\w.+%-]+@)[\w./:@?&=+#%~!$()*,-]+", re.I)
_POSTAL = {"ADDRESS", "ZIP", "LOCATION"}
_IDS = {"ID", "ID_NUMBER", "ACCOUNT_NUMBER", "SALESFORCE_ID"}


def _clusters(text: str) -> Iterator[tuple[int, int]]:
    """Group marks, emoji modifiers, flags and joined sequences without normalizing."""
    i = 0
    while i < len(text):
        start = i
        i += 1
        if ("🇦" <= text[start] <= "🇿" and i < len(text) and "🇦" <= text[i] <= "🇿"):
            i += 1
        while i < len(text):
            c = text[i]
            if (unicodedata.category(c).startswith("M") or "🏻" <= c <= "🏿"
                    or "\U000e0020" <= c <= "\U000e007f" or c == "\u200c"):
                i += 1
            elif c == "\u200d" and i + 1 < len(text):
                i += 2
            else:
                break
        yield start, i


def _tokens(text: str) -> tuple[list[int], list[int]]:
    """Index the original string once. Offsets always count Python code points."""
    starts, ends = [], []
    word = False
    for start, end in _clusters(text):
        cluster = text[start:end]
        letter = (cluster[0].isalnum() or cluster[0] == "_") and "\u20e3" not in cluster
        connector = (word and cluster in _CONNECTORS and end < len(text)
                     and text[end].isalnum() and not _POSSESSIVE.match(text, start))
        if word and (letter or connector):
            ends[-1] = end
        else:
            starts.append(start)
            ends.append(end)
        word = letter or connector
    return starts, ends


def _joined_type(left: Span, right: Span, gap: str) -> str | None:
    a, b = left.type, right.type
    if a in _POSTAL and b in _POSTAL and "ADDRESS" in (a, b):
        if len(gap) <= 6 and not gap.replace("\\n", "").strip(" \t\r\n,،\\"):
            return "ADDRESS"
    if a in _IDS and b in _IDS and gap in ("", " ", "-", "/"):
        return a
    if a != b:
        return None
    if not gap:
        return a
    if a in ("PERSON", "ORG") and (gap in (" ", "-", "’", "'")
                                   or (gap == ". " and left.end - left.start == 1)):
        return a
    if a == "PHONE" and gap in (" ", "-", ". ", "."):
        return a
    return None


def join_adjacent(text: str, spans: list[Span]) -> list[Span]:
    joined: list[Span] = []
    for span in spans:
        if joined:
            prev = joined[-1]
            gap = text[prev.end:span.start]
            kind = _joined_type(prev, span, gap)
            if gap == ", " and prev.type == span.type == "PERSON" and text[prev.start:span.end].isupper():
                kind = "PERSON"  # SURNAME, GIVEN NAME as court papers write it
            if kind:
                source = span.source if kind != prev.type else prev.source
                joined[-1] = Span(prev.start, span.end, kind, max(prev.score, span.score), source)
                continue
        joined.append(span)
    return joined


def complete(text: str, spans: Iterable[Span]) -> list[Span]:
    """Widen every hit to the whole value it belongs to and join the parts of one value.
    This never adds a hit of its own."""
    spans = list(spans)
    if not spans:
        return []
    starts, ends = _tokens(text)
    web = [(m.start(), m.start() + len(m[0].rstrip(".,;:!?)]}")), "URL" if m[1] else "EMAIL")
           for m in _WEB_TOKEN.finditer(text)]
    web_ends = [end for _, end, _ in web]
    extended = []
    for s in spans:
        a = starts[bisect_right(starts, s.start) - 1]
        b = ends[bisect_right(starts, s.end - 1) - 1]
        if s.type == "ADDRESS":
            house = _HOUSE_LEFT.search(text, max(0, a - 26), a)
            if house:
                a = house.start()
            if house := _HOUSE_RIGHT.match(text, b):
                b = house.end()
        elif s.type == "PHONE":
            if extension := _EXTENSION.match(text, b):
                b = extension.end()
        elif s.type in ("URL", "EMAIL"):
            i = bisect_right(web_ends, a)
            if i < len(web) and web[i][0] < b and web[i][2] == s.type:
                a, b = min(a, web[i][0]), max(b, web[i][1])
        # A web or numeric suffix can itself end on a combining character.
        extended.append(replace(s, start=starts[bisect_right(starts, a) - 1],
                                end=ends[bisect_right(starts, b - 1) - 1]))
    return join_adjacent(text, merge_spans(extended))
