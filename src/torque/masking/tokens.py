"""Replace values by placeholders, and put them back. All state belongs to one call."""
from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
import re
import unicodedata

from .patterns import record_ids
from .spans import Span

_SUFFIX = re.compile(r"_[0-9]{3,9}")
_TOKEN = re.compile(r"[A-Z][A-Z0-9_]{0,47}_[0-9]{3,9}")
# What the finders call a detail. A placeholder of one of these that is not in the list is counted.
_TYPES = frozenset("""ACCESS_TOKEN ACCOUNT_NUMBER ADDRESS API_KEY CARD_CVV CARD_EXPIRY CASE_NUMBER CREDIT_CARD DATE DOB
    EMAIL ID_NUMBER IP_ADDRESS LOCATION ORG PASSWORD PERSON PHONE RECOVERY_CODE ROUTING_NUMBER SALESFORCE_ID SECRET SSN
    URL USERNAME WORD ZIP""".split())
_DIGITS = re.compile(r"[0-9]*")
_LONGEST = 32 * 1024 * 1024
# The shape of a Salesforce record ID. A model may take one for a user name or a phone number.
_RECORD_ID = re.compile(r"(?=[A-Za-z]*[0-9])[A-Za-z0-9]{15}(?:[A-Za-z0-9]{3})?")


def _key(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def mask(texts: Sequence[str], spans: Sequence[list[Span]]) -> tuple[list[str], dict[str, str], list[dict]]:
    """(masked texts, value by placeholder, counts per text). One value has one placeholder in
    every text. Keep Salesforce IDs case-sensitive. For names, restore the first spelling."""
    kinds = {s.type for found in spans for s in found}
    # A placeholder that a text already contains would be put back as something else.
    taken = [(kind, m[0][1:]) for text in texts for m in _SUFFIX.finditer(text)
             for kind in kinds if text.endswith(kind, 0, m.start())]
    width = max(3, len(str(sum(map(len, spans)) + len(taken))))
    used = {(kind, number[:width]) for kind, number in taken}
    # Restore reads the longest type, even when its number is unknown. Collect the
    # prefixes at every occurrence before numbering a value shared across texts.
    prefixes = {kind: [other[:-len(kind)] for other in _TYPES | kinds
                       if other != kind and other.endswith(kind)] for kind in kinds}
    indices: dict[tuple[str, tuple[str, ...]], int] = {}
    values: list[tuple[str, str, set[str]]] = []
    documents, counts = [], []
    for text, found in zip(texts, spans):
        parts, start = [], 0
        for i, span in enumerate(found):
            # Include any bare digits that would extend the placeholder number.
            bound = found[i + 1].start if i + 1 < len(found) else len(text)
            end = _DIGITS.match(text, span.end, bound).end()
            value = text[span.start:end]
            exact = span.type == "SALESFORCE_ID" or _RECORD_ID.fullmatch(value) is not None
            ids = (value,) if exact else tuple(value[s.start:s.end] for s in record_ids(value))
            key = (_key(value), ids)
            if key not in indices:
                indices[key] = len(values)
                values.append((span.type, value, {""}))
            index = indices[key]
            kind, _, forms = values[index]
            literal = text[start:span.start]
            forms.update(prefix for prefix in prefixes[kind] if literal.endswith(prefix))
            parts += [literal, index]
            start = end
        documents.append([*parts, text[start:]])
        counts.append(dict(Counter(s.type for s in found)))

    names, replacements = [], {}
    serial: Counter[str] = Counter()
    for kind, value, forms in values:
        while True:
            serial[kind] += 1
            number = f"{serial[kind]:0{width}d}"
            if all((prefix + kind, number) not in used for prefix in forms):
                break
        name = f"{kind}_{number}"
        names.append(name)
        for prefix in sorted(forms):
            # IP_ + ADDRESS must restore the literal IP_ as well as the street.
            used.add((prefix + kind, number))
            replacements[prefix + name] = prefix + value
    masked = ["".join(names[p] if isinstance(p, int) else p for p in parts) for parts in documents]
    return masked, replacements, counts


def restore(text: str, replacements: dict[str, str], *, legacy_numbers: bool = False) -> tuple[str, int]:
    """(the text with its values back, how many placeholders are not in the list). One pass:
    a value that looks like a placeholder is not replaced again. A placeholder may touch other
    text (`PERSON_001_2024`, `ACME_PERSON_001`): that is what a masked `Ari_2024` looks like.
    Only more digits make it another one, unless `legacy_numbers` says that its list was
    written before 2.0.0a30, when a digit of the text could follow a placeholder."""
    if any(not _TOKEN.fullmatch(token) for token in replacements):
        raise ValueError("the list of replacements holds something that is not a placeholder")
    # Known placeholders by the length of their type and number, so that neighbours and
    # digits that follow them are told apart without a pattern that holds a value.
    shapes = sorted({(len(kind), len(number)) for kind, number in
                     (token.rsplit("_", 1) for token in replacements)}, reverse=True)
    kinds = _TYPES | {token.rsplit("_", 1)[0] for token in replacements}
    parts: list[str] = []
    last = size = unknown = 0
    for match in _SUFFIX.finditer(text):
        longest = max((len(kind) for kind in kinds if text.endswith(kind, last, match.start())), default=0)
        number = _DIGITS.match(text, match.start() + 1).end()
        for prefix, digits in shapes:
            if prefix != longest:
                continue
            start, end = match.start() - prefix, match.start() + 1 + digits
            if (start < last or (end > match.end() if legacy_numbers else end != number)
                    or (value := replacements.get(text[start:end])) is None):
                continue
            size += start - last + len(value)
            if size > _LONGEST:
                raise ValueError("the restored text would be too long")
            parts += [text[last:start], value]
            last = end
            break
        else:
            unknown += bool(longest)
    if size + len(text) - last > _LONGEST:
        raise ValueError("the restored text would be too long")
    return "".join(parts) + text[last:], unknown
