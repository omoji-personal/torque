"""Find every value in a text, or refuse. A text a model could not read is never passed on."""
from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
import re

from . import patterns
from .spans import Span, complete, merge_spans

Detector = tuple[str, Callable[[str], Iterable[Span]]]
# Types that name one person or thing: found once, masked wherever they stand.
_REPEATED = {"PERSON", "ORG", "ID_NUMBER", "ACCOUNT_NUMBER", "SALESFORCE_ID", "SSN", "CASE_NUMBER"}


class FinderProblem(Exception):
    """Nothing may be written. The message never holds text from a document."""


def _hits(name: str, detect: Callable[[str], Iterable[Span]], text: str) -> list[Span]:
    problem = ""
    try:
        found = list(detect(text))
        if all(0 <= s.start < s.end <= len(text) for s in found):
            return found
        problem = "it answered with a place outside the text"
    except Exception as exc:  # A library's own message can hold the whole text.
        problem = type(exc).__name__
    raise FinderProblem(f"the model {name} failed ({problem})") from None


# A log or an export is useless without its field names. A hit that is nothing but one of
# these stays readable. A name can never pass: every part must be a word for a kind of value.
_LABELS = frozenset("account address birth birthdate case city client contact county customer date dob docket donor email "
                    "first full id last last4 mail mailing member middle name no num number owner patient phone postal "
                    "previous primary record sf ssn street suffix tel telephone type url user username zip".split())
_LABEL_PART = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+4?|\d+|[^\W\d_]+")
_PLAIN = re.compile(r"\w+__(?:c|r|e|b|x|mdt|kav|pc|pr|share|history)"  # a Salesforce field or object
                    r"|(?:[01]?\d|2[0-3]):[0-5]\d(?::[0-5]\d)?(?:\s?[ap]\.?m\.?)?"  # a time of day
                    r"|v\d{1,3}(?:\.\d{1,4}){1,3}|P[0-5]", re.I)  # a version, a priority


def _says_nothing(value: str) -> bool:
    if _PLAIN.fullmatch(value):
        return True
    parts = [part.casefold() for part in _LABEL_PART.findall(value)]
    return bool(parts) and all(part in _LABELS for part in parts) and not re.search(r"[^\w ]", value)


# Words inside a name that say nothing alone.
_NOT_ALONE = frozenset("al and bin da de del della der di dos dr el for ibn jr judge la le miss mr mrs ms of prof sir "
                       "sr st the und van von y".split())
_NAME_WORD = re.compile(r"[^\W\d_]{2,}(?:['’-][^\W\d_]+)*")
# A weak hit is often no name at all; its words alone would hide ordinary text.
_SURE_NAME = 0.3


def _name_words(text: str, spans: list[Span]) -> list[Span]:
    """A first or last name that stands alone, when the full name was found elsewhere."""
    words = {}
    for span in spans:
        if span.type == "PERSON" and span.score >= _SURE_NAME:
            for part in _NAME_WORD.findall(text[span.start:span.end]):
                if part.casefold() not in _NOT_ALONE and not part.islower():
                    words[part.casefold()] = (part, span.score)
    found = []
    for match in patterns.own_words(text, words):
        value = text[match.start:match.end]
        part, score = words[value.casefold()]
        # "Will" and "May" are names, "will" and "may" are not.
        if value == part or not value.islower():
            found.append(Span(match.start, match.end, "PERSON", score, "repeat"))
    return found


def _repeat(text: str, spans: list[Span]) -> list[Span]:
    seeds: dict[str, Span] = {}
    for span in spans:
        if span.type in _REPEATED:
            value = text[span.start:span.end].casefold()
            if value not in seeds or span.score > seeds[value].score:
                seeds[value] = span
    known = {(s.start, s.end) for s in spans}
    copies = _name_words(text, spans)
    for match in patterns.own_words(text, [text[s.start:s.end] for s in seeds.values()]):
        if (match.start, match.end) not in known:
            seed = seeds[text[match.start:match.end].casefold()]
            copies.append(Span(match.start, match.end, seed.type, seed.score, "repeat"))
    return merge_spans([*spans, *complete(text, copies)]) if copies else spans


def find(text: str, detectors: Sequence[Detector], words: Iterable[str] = ()) -> list[Span]:
    """The places to mask, in order and without overlap. Every detector must answer."""
    if not detectors:
        raise FinderProblem("no model is installed")
    hits = [span for name, detect in detectors for span in _hits(name, detect, text)]
    hits += patterns.shapes(text)
    hits += patterns.own_words(text, words)
    return _repeat(text, [span for span in complete(text, hits)
                          if span.type == "WORD" or not _says_nothing(text[span.start:span.end])])


# Encodings that hide a value from every model but not from the AI that reads the copy.
_ENCODED = (
    ("base64 or quoted-printable mail part",
     re.compile(r"^content-transfer-encoding:[ \t]*(?:base64|quoted-printable)", re.I | re.M)),
    ("encoded mail header", re.compile(r"=\?[\w-]+\?[bq]\?", re.I)),
    ("base64 text", re.compile(r"[A-Za-z0-9+/]{64,}={0,2}(?:\s+[A-Za-z0-9+/]{4,}={0,2})*")),
    ("JSON \\u codes", re.compile(r"(?:\\u[0-9a-f]{4}){2,}", re.I)),
    ("HTML character codes", re.compile(r"(?:&#x?[0-9a-f]{1,6};){2,}", re.I)),
    ("percent codes", re.compile(r"(?:%[0-9a-f]{2}){3,}", re.I)),
)


def unreadable_parts(text: str) -> list[tuple[int, str]]:
    """(line, what it is) for each encoded part, the first of each kind."""
    found = []
    for name, pattern in _ENCODED:
        if match := pattern.search(text):
            found.append((text.count("\n", 0, match.start()) + 1, name))
    return sorted(found)
