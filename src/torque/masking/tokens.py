"""Replace values by placeholders, and put them back. All state belongs to one call."""
from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
import re
import unicodedata

from .spans import Span

_SUFFIX = re.compile(r"_[0-9]{3,9}")
_TOKEN = re.compile(r"[A-Z][A-Z0-9_]{0,47}_[0-9]{3,9}")
_LONGEST = 32 * 1024 * 1024


def _key(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def mask(texts: Sequence[str], spans: Sequence[list[Span]]) -> tuple[list[str], dict[str, str], list[dict]]:
    """(masked texts, value by placeholder, counts per text). One value has one placeholder in
    every text, whatever its case or spacing; the first spelling is the one put back."""
    kinds = {s.type for found in spans for s in found}
    # A placeholder that a text already contains would be put back as something else.
    taken = [(kind, m[0][1:]) for text in texts for m in _SUFFIX.finditer(text)
             for kind in kinds if text.endswith(kind, 0, m.start())]
    width = max(3, len(str(sum(map(len, spans)) + len(taken))))
    used = {(kind, number[:width]) for kind, number in taken}
    names: dict[str, str] = {}
    replacements: dict[str, str] = {}
    serial: Counter[str] = Counter()
    masked, counts = [], []
    for text, found in zip(texts, spans):
        parts, start = [], 0
        for span in found:
            value = text[span.start:span.end]
            key = _key(value)
            if key not in names:
                kind = span.type
                serial[kind] += 1
                while (kind, f"{serial[kind]:0{width}d}") in used:
                    serial[kind] += 1
                names[key] = f"{kind}_{serial[kind]:0{width}d}"
                replacements[names[key]] = value
            parts += [text[start:span.start], names[key]]
            start = span.end
        masked.append("".join(parts) + text[start:])
        counts.append(dict(Counter(s.type for s in found)))
    return masked, replacements, counts


def restore(text: str, replacements: dict[str, str]) -> tuple[str, int]:
    """(the text with its values back, how many placeholders are not in the list). One pass:
    a value that looks like a placeholder is not replaced again."""
    if any(not _TOKEN.fullmatch(token) for token in replacements):
        raise ValueError("the list of replacements holds something that is not a placeholder")
    # Known placeholders by the length of their type and number, so that neighbours and
    # digits that follow them are told apart without a pattern that holds a value.
    shapes = sorted({(len(kind), len(number)) for kind, number in
                     (token.rsplit("_", 1) for token in replacements)}, reverse=True)
    kinds = {token.rsplit("_", 1)[0] for token in replacements}
    parts: list[str] = []
    last = size = unknown = 0
    for match in _SUFFIX.finditer(text):
        for prefix, digits in shapes:
            start, end = match.start() - prefix, match.start() + 1 + digits
            if start < last or end > match.end() or (value := replacements.get(text[start:end])) is None:
                continue
            size += start - last + len(value)
            if size > _LONGEST:
                raise ValueError("the restored text would be too long")
            parts += [text[last:start], value]
            last = end
            break
        else:
            unknown += any(text.endswith(kind, last, match.start()) for kind in kinds)
    return "".join(parts) + text[last:], unknown
