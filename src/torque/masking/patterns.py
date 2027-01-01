"""Numbers with a known shape (with their checksums), names in labelled fields, own words.

These stand beside the models and add to their hits. They are no replacement for them: on
made-up practice documents, patterns alone left most names readable."""
from __future__ import annotations

from collections.abc import Iterable, Iterator
import ipaddress
import re
import unicodedata

from .spans import Span

_SF_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZ012345"


def luhn(digits: str) -> bool:
    if not (13 <= len(digits) <= 19 and digits.isascii() and digits.isdigit()):
        return False
    if len(set(digits)) == 1:
        return False
    total = 0
    for index, char in enumerate(reversed(digits)):
        n = int(char)
        if index % 2:
            n *= 2
        total += n - 9 if n > 9 else n
    return total % 10 == 0


def aba(digits: str) -> bool:
    return (len(digits) == 9 and digits.isascii() and digits.isdigit()
            and digits != "000000000"
            and sum(int(n) * w for n, w in zip(digits, (3, 7, 1) * 3)) % 10 == 0)


def salesforce_suffix(record_id: str) -> str:
    """Encode the uppercase flags of each group of five into one character."""
    return "".join(
        _SF_ALPHABET[sum(1 << bit for bit, c in enumerate(record_id[i:i + 5]) if c.isupper())]
        for i in (0, 5, 10)
    )


def salesforce(record_id: str) -> bool:
    if len(record_id) not in (15, 18) or not record_id.isascii() or not record_id.isalnum():
        return False
    return len(record_id) == 15 or record_id[15:] == salesforce_suffix(record_id[:15])


# ---------------------------------------------------------------- names in labelled fields

_WORD = r"(?:[^\W\d_]\.|[^\W\d_]+(?:['’.\-][^\W\d_]+)*)"
_PART = rf"""(?:{_WORD}|['"‘“(]{_WORD}['"’”)])"""
_PERSON = rf"(?P<value>{_WORD}(?:[ \t]+{_PART}){{0,5}}?)"
_NAMED = r"""(?:^|[,{;\n])[ \t"']*"""
_SEP = r"""["' \t]*[:=][ \t"']*"""
_END = r"""(?=[ \t]*(?:[<>"},;|\r\n]|'(?=\s*[,}\n]|$)|$))"""
_TERMINATOR = r"(?=[ \t]+(?:about|on|at|from|regarding|by|via|for|to|in|and|who|during)\b|[.,;:!?\r\n]|$)"
_FLAGS = re.I | re.M

_NAMES = (
    re.compile(_NAMED + r"(?:name|(?:full|contact|customer|client|patient)[ _-]?name|from|to|cc|contact|client)"
               + _SEP + _PERSON + _END, _FLAGS),
    re.compile(r"^[ \t]*(?:(?:kind |best |warm )?regards|sincerely|thank you|thanks|cheers|best|--)"
               r"[,!. \t]*\r?\n[ \t]*" + _PERSON + r"[ \t]*\r?$", _FLAGS),
)
_NOTES = (
    re.compile(r"\b(?:(?:spoke|talked) (?:to|with)|met with|interviewed|emailed|contacted|notified|"
               r"request of|signed by|assigned to|referred by|followed up with)[ \t]+"
               + _PERSON + _TERMINATOR, _FLAGS),
    re.compile(r"(?:^|[.!?][ \t]+)" + _PERSON +
               r"(?=[ \t]+(?:called|emailed|telephoned|phoned|reported|confirmed|requested|signed|replied)\b)",
               _FLAGS),
)
_NON_NAMES = {"a", "an", "i", "you", "he", "she", "it", "we", "they", "us", "the",
              "me", "them", "him", "her", "our", "my", "your", "this", "that"}
_CITY = rf"(?P<value>{_WORD}(?:[ \t]+{_WORD}){{0,5}})"
_CITY_FIELD = re.compile(_NAMED + r"(?:city|town|locality)" + _SEP + _CITY + _END, _FLAGS)
_POSTAL_CITY = re.compile(
    r"(?:,[ \t]*|[ \t]*\r?\n[ \t]*)" + _CITY
    + r"(?=(?:,?[ \t]+[A-Z]{2})?[ \t]+\d{5}\b)"
)
_ORG = r"(?P<value>[\w&'’.-]+(?:[ \t]+[\w&'’.-]+){0,9})"
_ORG_FIELD = re.compile(_NAMED + r"(?:organi[sz]ation|company|employer|org)" + _SEP + _ORG + _END, _FLAGS)
_COMPANY = re.compile(
    r"^[ \t]*(?P<value>(?:[A-Z][\w'’.-]*[ \t]+){1,6}"
    r"(?:LLC|Inc\.?|Corp\.?|Corporation|Ltd\.?|Services|Group|Bank|Associates))[ \t]*\r?$", re.M
)


def _find(pattern: re.Pattern, text: str, kind: str, score: float) -> Iterator[Span]:
    for match in pattern.finditer(text):
        if kind == "PERSON" and match["value"].split()[0].casefold() in _NON_NAMES:
            continue
        yield Span(*match.span("value"), kind, score, "pattern")


def _fields(text: str) -> Iterator[Span]:
    for pattern in _NAMES:
        yield from _find(pattern, text, "PERSON", 0.85)
    for pattern in _NOTES:
        yield from _find(pattern, text, "PERSON", 0.7)
    yield from _find(_CITY_FIELD, text, "LOCATION", 0.85)
    yield from _find(_ORG_FIELD, text, "ORG", 0.85)
    yield from _find(_COMPANY, text, "ORG", 0.75)


def _postal_city(text: str, street_end: int) -> Iterator[Span]:
    if city := _POSTAL_CITY.match(text, street_end):
        yield Span(*city.span("value"), "LOCATION", 0.83, "pattern")


# ---------------------------------------------------------------- shapes

_CASES = tuple(re.compile(p) for p in (
    r"""(?i)\b(?:case|docket)(?:[ _-]*(?:number|no|id))?\b\.?["\x27\s:#=-]*(?P<value>(?=[\w./:-]*\d)[\w]+(?:[./:-][\w]+)*)""",
    r"(?i)\b(?:\d{1,2}:)?\d{2,4}-(?:cv|cr|mc|bk|ap|ca|cf|sc)-\d{2,}(?:-[a-z0-9]+)*\b",
    r"(?i)\b(?:case|cas|dkt)-\d+(?:-\w+)*\b",
))

_EMAIL = re.compile(
    r"(?<![\w.%+\-])[\w.%+'\-]{1,64}@(?:[\w\-]{1,63}\.)+[a-z]{2,63}(?![\w-])", re.I
)
_EXT = r"(?:[ \t,]*(?:ext(?:ension)?\.?|x|#)[ \t:=.-]*\d{1,8})?"
_PHONE = re.compile(
    r"(?<![\w+])(?:\+?1[ .-]?)?(?:\([0-9]{3}\)|[0-9]{3})[ .-]?[0-9]{3}[ .-]?[0-9]{4}"
    + _EXT + r"(?!\w)", re.I
)
_INTERNATIONAL = re.compile(
    r"(?<!\w)\+[1-9](?:[ .\-()]*(?:[0-9])){6,14}" + _EXT + r"(?!\w)", re.I
)
_SSN = re.compile(r"(?<!\w)[0-9]{3}([- ])[0-9]{2}\1[0-9]{4}(?!\w)")
_NINE = re.compile(r"(?<!\w)[0-9]{9}(?!\w)")
_ZIP = re.compile(r"(?<![\w-])[0-9]{5}(?:-[0-9]{4})?(?![\w-])")
_CARD = re.compile(r"(?<!\w)[0-9](?:(?! (?:0?[1-9]|1[0-2])/[0-9]{2}(?:[0-9]{2})?\b)[ -]?[0-9]){12,18}(?!\w)")
_SF = re.compile(r"(?<![a-zA-Z0-9])[a-zA-Z0-9]{15}(?:[a-zA-Z0-9]{3})?(?![a-zA-Z0-9])")
_SF_CUE = re.compile(r"""(?:\b(?:sf|salesforce|record)[ _-]?(?:id)?\b["'\s:=#-]*|/)$""", re.I)
# Each run is taken whole, the lookahead stops a shorter try; "*+" would say the same, but only from Python 3.11 on.
_FIELD = r"""["' \t]*(?!["' \t])(?:(?:no\b\.?|number\b|num\b|id\b))?["' \t:=#-]*(?!["' \t:=#-])"""
_ACCOUNT = re.compile(
    r"\b(?:bank[ _-]*)?(?:account|acct|a/c|checking|savings)(?:[_-]?(?:number|num|id|no))?\b\.?"
    + _FIELD + r"(?P<value>\d(?:[ -]?\d){5,19})(?!\w)", re.I
)
_ROUTING_CUE = re.compile(r"\b(?:routing|aba)(?:[_-]?(?:number|num|no))?\b" + _FIELD + r"$", re.I)
_SSN_CUE = re.compile(r"\b(?:ssn|social security)\b" + _FIELD + r"$", re.I)
_ID = re.compile(
    r"\b(?:(?:member|record|client|employee|policy|patient|customer|passport|license|user|national)"
    r"[ _-]?(?:id|number|no\.?)|id(?:[_-]?number)?|passport)\b" + _FIELD
    + r"(?P<value>(?=[\w-]{0,47}\d)[\w-]{4,48})(?![\w-])", re.I
)

_MONTH = (r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|"
          r"aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\.?")
_DAY = r"\d{1,2}(?:st|nd|rd|th)?"
_DATE = re.compile(
    rf"(?<!\w)(?:\d{{4}}[./-]\d{{1,2}}[./-]\d{{1,2}}|\d{{1,2}}[./-]\d{{1,2}}[./-](?:\d{{4}}|\d{{2}})"
    rf"|{_MONTH}\s+{_DAY},?\s+\d{{4}}|{_DAY}\s+{_MONTH},?\s+\d{{4}})(?!\w)|"
    r"(?<!\w)\d{4}-\d\d-\d\d(?=T\d\d:)", re.I
)
_BIRTH_CUE = re.compile(
    r"""\b(?:d\.?o\.?b\.?|date[ _-]*of[ _-]*birth|birth[ _-]*date|born)(?:\s+(?:on|is|was))?["'\s:=-]*$""",
    re.I,
)
_COMPACT_DATE = re.compile(r"(?<!\w)[0-9]{8}(?!\w)")
_SUFFIX = (
    r"street|st|road|rd|avenue|ave?|boulevard|blvd|drive|dr|lane|ln|court|ct|circle|cir|way|"
    r"place|pl|terrace|ter|highway|hwy|parkway|pkwy|square|sq|trail|trl|plaza|plz|loop|"
    r"alley|aly|commons|crescent|cres|crossing|xing|expressway|expy|route|run|turnpike|tpke|walk|"
    r"gardens|gdns|grove|grv|heights|hts|hill|hills|manor|park|ridge|row|view|vista"
)
_ADDRESS = re.compile(
    r"(?<![\w-])\d{1,6}[a-z]?(?:-\d{1,6})?(?:\s+(?!(?:\d+|at|by|from|on|the|to|with)\s)[\w.'’\-]{1,40}){1,7}?"
    rf"(?:\s+(?:{_SUFFIX})\b\.?){{1,2}}"
    r"(?:[ \t]+(?:N[EW]?|S[EW]?|E|W)\b\.?)?"
    r"(?:,?\s+(?:(?:apt|unit|suite|ste|floor|fl)(?:\b|(?=\d))\.?\s*#?|#)\s*[\w-]{1,12})?", re.I
)
_IPV4 = re.compile(r"(?<![\w.])(?:[0-9]{1,3}\.){3}[0-9]{1,3}(?!\w|\.\d)")
_IPV6 = re.compile(
    r"(?<![\w:])(?=[a-f\d]{0,4}:[a-f\d]{0,4}:)[a-f\d:]{2,39}"
    r"(?:\.[0-9]{1,3}){0,3}(?!\w|:|\.\d)", re.I
)
_USER_URL = re.compile(
    r"""\b[a-z][a-z0-9+.\-]{0,20}://[^/@\s<>"']+@[^/\s<>"']+[^\s<>"']*""", re.I
)


def _span(match: re.Match, kind: str, score: float = 0.99) -> Span:
    which = "value" if "value" in match.re.groupindex else 0
    return Span(*match.span(which), kind, score, "pattern")


def _numbers(text: str) -> Iterator[Span]:
    for match in _ACCOUNT.finditer(text):
        yield _span(match, "ACCOUNT_NUMBER", 1.0)
    for match in _CARD.finditer(text):
        if luhn(re.sub(r"\D", "", match[0])):
            yield _span(match, "CREDIT_CARD", 1.0)
    for match in _NINE.finditer(text):
        before = text[max(0, match.start() - 48):match.start()]
        if _SSN_CUE.search(before):
            yield _span(match, "SSN")
        elif aba(match[0]):
            yield _span(match, "ROUTING_NUMBER", 1.0)
        elif not _ROUTING_CUE.search(before):
            yield _span(match, "SSN", 0.75)
    yield from record_ids(text)
    for match in _ID.finditer(text):
        yield _span(match, "ID_NUMBER", 0.91)


def record_ids(text: str) -> Iterator[Span]:
    for match in _SF.finditer(text):
        value = match[0]
        # A 15-character ID lacks a checksum. Avoid classifying ordinary words.
        mixed = not value.isalpha() and not value.isdigit()
        cue = _SF_CUE.search(text[max(0, match.start() - 48):match.start()])
        if salesforce(value) and (len(value) == 18 or mixed or cue):
            yield _span(match, "SALESFORCE_ID", 1.0)


def _network(text: str) -> Iterator[Span]:
    for match in _USER_URL.finditer(text):
        value = match[0].rstrip(".,;:!?)")
        yield Span(match.start(), match.start() + len(value), "URL", 0.99, "pattern")
    for pattern in (_IPV4, _IPV6):
        for match in pattern.finditer(text):
            try:
                ipaddress.ip_address(match[0])
            except ValueError:
                continue
            yield _span(match, "IP_ADDRESS")


def shapes(text: str) -> Iterator[Span]:
    """Values with a known shape, and names in a labelled field."""
    yield from _numbers(text)
    yield from _network(text)
    yield from _fields(text)
    for match in _ADDRESS.finditer(text):
        yield _span(match, "ADDRESS", 0.92)
        yield from _postal_city(text, match.end())
    for pattern, kind, score in (
        (_EMAIL, "EMAIL", 0.99), (_PHONE, "PHONE", 0.97), (_INTERNATIONAL, "PHONE", 0.97),
        (_SSN, "SSN", 0.99), (_ZIP, "ZIP", 0.8),
    ):
        for match in pattern.finditer(text):
            yield _span(match, kind, score)
    for match in _DATE.finditer(text):
        before = text[max(0, match.start() - 64):match.start()]
        yield _span(match, "DOB" if _BIRTH_CUE.search(before) else "DATE", 0.95)
    for match in _COMPACT_DATE.finditer(text):
        if _BIRTH_CUE.search(text[max(0, match.start() - 64):match.start()]):
            yield _span(match, "DOB", 0.9)
    for pattern in _CASES:
        for match in pattern.finditer(text):
            span = _span(match, "CASE_NUMBER", 0.98)
            if span.start < span.end:
                yield span


# Keep combining accents with their word. Normalize comparisons only, so the
# returned offsets still point into the original, possibly decomposed, text.
_TERM_PART = re.compile(r"[\w\u0300-\u036f]+|\W")
_TERM_START = re.compile(r"(?<![\w\u0300-\u036f])(?=.)", re.S)
_TERM_END = re.compile(r"(?![\w\u0300-\u036f])")


def term_key(value: str) -> str:
    return unicodedata.normalize("NFC", value.casefold())


def own_words(text: str, terms: Iterable[str]) -> Iterator[Span]:
    """The user's own words, whole and in any case. A prefix tree built for this call: the
    words never reach Python's cache of patterns."""
    root = {}
    for term in terms:
        node = root
        for piece in _TERM_PART.finditer(term):
            node = node.setdefault(term_key(piece[0]), {})
        node[None] = True
    for match in _TERM_START.finditer(text):
        start = end = match.start()
        node = root
        while piece := _TERM_PART.match(text, end):
            node = node.get(term_key(piece[0]))
            if node is None:
                break
            end = piece.end()
            if None in node and _TERM_END.match(text, end):
                yield Span(start, end, "WORD", 1.0, "word")
