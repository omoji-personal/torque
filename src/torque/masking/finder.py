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


# Small words a model now and then takes for a name. With a capital they could be one.
_SMALL = frozenset("the this that he she they we you it his her their our your and or".split())


def _says_nothing(value: str) -> bool:
    if _PLAIN.fullmatch(value) or value in _SMALL:
        return True
    parts = [part.casefold() for part in _LABEL_PART.findall(value)]
    return bool(parts) and all(part in _LABELS for part in parts) and not re.search(r"[^\w ]", value)


# Words inside a name that say nothing alone.
_NOT_ALONE = frozenset("al and bin da de del della der di dos dr el for ibn jr judge la le miss mr mrs ms of prof sir "
                       "sr st the und van von y".split())
# Keep the same combining accents as own_words, without counting them as letters.
_LETTER = r"[^\W\d_][\u0300-\u036f]*"
_NAME_WORD = re.compile(rf"(?:{_LETTER}){{2,}}(?:['’-](?:{_LETTER})+)*")
# A weak hit is often no name at all; its words alone would hide ordinary text.
_SURE_NAME = 0.3


def _name_words(text: str, words: dict[str, tuple[str, float]]) -> list[Span]:
    """A first or last name that stands alone, when the full name was found elsewhere."""
    found = []
    # Split the original spelling into words before folding. For example,
    # folding İ produces two characters, one of them a combining mark.
    for match in patterns.own_words(text, (part for part, _ in words.values())):
        value = text[match.start:match.end]
        part, score = words[patterns.term_key(value)]
        # "Will" and "May" are names, "will" and "may" are not.
        if value == part or not value.islower():
            found.append(Span(match.start, match.end, "PERSON", score, "repeat"))
    return found


def _repeat(text: str, spans: list[Span], seeds: dict[str, tuple[str, Span]],
            names: dict[str, tuple[str, float]]) -> list[Span]:
    known = {(s.start, s.end) for s in spans}
    copies = _name_words(text, names)
    for match in patterns.own_words(text, (value for value, _ in seeds.values())):
        if (match.start, match.end) not in known:
            value = text[match.start:match.end]
            _, seed = seeds[patterns.term_key(value)]
            if value in _SMALL or (value.casefold() in _SMALL and seed.score < _SURE_NAME):
                continue  # one "The" taken for a name does not make every "the" one
            copies.append(Span(match.start, match.end, seed.type, seed.score, "repeat"))
    return merge_spans([*spans, *complete(text, copies)]) if copies else spans


def find(text: str, detectors: Sequence[Detector], words: Iterable[str] = ()) -> list[Span]:
    """The places to mask, in order and without overlap. Every detector must answer."""
    return find_many([text], detectors, words)[0]


def find_many(texts: Sequence[str], detectors: Sequence[Detector], words: Iterable[str] = ()) -> list[list[Span]]:
    """Share repeated values only within this run, even if first recognized in the last document."""
    listed = list(words)
    hits = [_initial(text, detectors, listed) for text in texts]
    seeds: dict[str, tuple[str, Span]] = {}
    names: dict[str, tuple[str, float]] = {}
    for text, spans in zip(texts, hits):
        for span in spans:
            if span.type not in _REPEATED:
                continue
            value = text[span.start:span.end]
            key = patterns.term_key(value)
            if key not in seeds or span.score > seeds[key][1].score:
                seeds[key] = (value, span)
            if span.type == "PERSON" and span.score >= _SURE_NAME:
                for part in _NAME_WORD.findall(value):
                    if part.casefold() not in _NOT_ALONE and not part.islower():
                        names[patterns.term_key(part)] = (part, span.score)
    return [_repeat(text, spans, seeds, names) for text, spans in zip(texts, hits)]


def _initial(text: str, detectors: Sequence[Detector], words: Iterable[str]) -> list[Span]:
    if not detectors:
        raise FinderProblem("no model is installed")
    hits = [span for name, detect in detectors for span in _hits(name, detect, text)]
    hits += patterns.shapes(text)
    found = [span for span in complete(text, hits)
             if span.type == "WORD" or not _says_nothing(text[span.start:span.end])]
    listed = list(patterns.own_words(text, words))
    if listed:
        found = merge_spans([*found, *complete(text, listed)])
    return found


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
