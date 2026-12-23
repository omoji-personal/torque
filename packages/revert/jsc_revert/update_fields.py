"""Recover the explicit update scope; a full before-image is not a restore payload."""
from __future__ import annotations

import json
import re
from typing import NamedTuple

_FIELD = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_SYSTEM = {"id", "attributes", "createddate", "createdbyid", "lastmodifieddate",
           "lastmodifiedbyid", "systemmodstamp"}


def parse_assignments(values: str) -> list[tuple[str, str]] | None:
    """Read sf's quoted key=value input without interpreting values.

    sf's parser treats whitespace outside paired single/double quotes as a separator
    and does not apply shell backslash escaping. An unbalanced pair is not sufficient
    evidence of scope. Malformed input returns None; callers decide whether that
    blocks the write or prevents automatic recovery.
    """
    if not isinstance(values, str) or not values.strip():
        return None
    tokens, current = [], []
    quote = None
    paired = {char for char in ("'", '"') if values.count(char) >= 2}
    for char in values.strip():
        if char in paired and (quote is None or quote == char):
            quote = char if quote is None else None
        elif char.isspace() and quote is None:
            if current:
                tokens.append("".join(current))
                current = []
        else:
            current.append(char)
    if quote is not None:
        return None
    if current:
        tokens.append("".join(current))
    assignments = []
    for token in tokens:
        field, separator, value = token.partition("=")
        if not separator or not _FIELD.fullmatch(field):
            return None
        assignments.append((field, value))
    return assignments or None


# What JavaScript's \\s and trim() treat as white space; Python's isspace() differs.
_JS_SPACE = frozenset("\t\n\v\f\r \u00a0\u1680\u2028\u2029\u202f\u205f\u3000\ufeff"
                      + "".join(map(chr, range(0x2000, 0x200b))))
_JS_TRIM = "".join(_JS_SPACE)


def read_as_sf(values: str) -> dict | None:
    """What `sf data update record --values` would write for this text, or None where the CLI stops with an error.

    Follows plugin-data's dataUtils.js (Salesforce CLI 2.161.16): white space outside quotes separates the pairs,
    a quote character counts as a quote only when the whole text holds two or more of it, a value that is JSON text
    becomes an object, and the word true or false becomes a checkbox value.
    """
    text = values.strip(_JS_TRIM)
    paired = {char for char in ("'", '"') if text.count(char) >= 2}
    tokens, current, quote = [], [], None
    for char in text:
        if char in paired and quote in (None, char):
            quote = char if quote is None else None
        elif char in _JS_SPACE and quote is None:
            if current:
                tokens.append("".join(current))
                current = []
        else:
            current.append(char)
    if current:
        tokens.append("".join(current))
    out: dict = {}
    for token in tokens:
        field, separator, value = token.partition("=")
        if not separator:
            return None
        if "{" in token and "}" in token:
            try:
                out[field] = json.loads(value)
                continue
            except ValueError:
                pass
        out[field] = {"true": True, "false": False}.get(value.strip(_JS_TRIM).lower(), value)
    return out


# A value the CLI reads as it stands: no white space, quote, brace or equals sign.
_PLAIN_VALUE = re.compile(r"[^\s'\"={}\ufeff]+")


class Restore(NamedTuple):
    """How an undo writes captured values back with `--values`."""
    assignments: list[str]
    blank: list[str]          # held nothing before: `--values` cannot clear a field
    unwritable: list[str]     # the CLI would write something else (an apostrophe, JSON text, the word true)


def restore_assignments(selected: dict) -> Restore:
    """sf splits the pairs on white space, reads a double quote as a quote as well and splits each pair on the first
    `=`, so anything but a plain word goes in single quotes (Name='Acme Inc'). What the CLI would read is compared
    with what was captured, value by value and then for the whole line."""
    out, intended = Restore([], [], []), {}
    for field, value in selected.items():
        if value is None:
            out.blank.append(field)
            continue
        text = str(value)
        wanted = value if isinstance(value, (str, bool)) else text
        pair = f"{field}={text}" if _PLAIN_VALUE.fullmatch(text) else f"{field}='{text}'"
        if "'" in text or read_as_sf(pair) != {field: wanted}:
            out.unwritable.append(field)
            continue
        out.assignments.append(pair)
        intended[field] = wanted
    if out.assignments and read_as_sf(" ".join(out.assignments)) != intended:
        out.unwritable.extend(intended)
    return out


def parse_update_fields(values: str) -> list[str] | None:
    """Retain only explicit field names for a scoped recovery payload."""
    assignments = parse_assignments(values)
    if assignments is None:
        return None
    # The CLI ends a pair at other white space than Python does (U+FEFF), so the names it would write count.
    names = list(read_as_sf(values) or {})
    if not names or not all(map(_FIELD.fullmatch, names)):
        names = [field for field, _ in assignments]
    fields, seen = [], set()
    for field in names:
        if field.lower() not in seen:
            fields.append(field)
            seen.add(field.lower())
    return fields or None


def requested_fields(payload: dict, wrapper_command: str | None = None) -> list[str] | None:
    """Prefer structured capture; support the exact legacy wrapper's terminal log format."""
    if "fields_updated" in payload:
        fields = payload["fields_updated"]
        if not isinstance(fields, list) or not fields:
            return None
        if not all(isinstance(field, str) and _FIELD.fullmatch(field) for field in fields):
            return None
        return list(dict.fromkeys(fields))
    # Historical data_update.run records raw values between one added outer pair.
    # Extract those bytes, not shell-tokenized prose and never a before/after diff:
    # the latter includes formula, system and automation changes.
    if isinstance(wrapper_command, str) and wrapper_command.startswith("jsc data update -o "):
        prefix, separator, suffix = wrapper_command.partition(" --values '")
        if separator and suffix.endswith("'") and " --record-id " in prefix and " --sobject " in prefix:
            return parse_update_fields(suffix[:-1])
    return None


def selected_before_values(payload: dict, wrapper_command: str | None = None) -> dict | None:
    fields = requested_fields(payload, wrapper_command)
    before = payload.get("before_row")
    if not fields or not isinstance(before, dict) or not before:
        return None
    canonical = {key.lower(): key for key in before if isinstance(key, str)}
    if len(canonical) != len(before):
        return None
    selected = {}
    for field in fields:
        key = canonical.get(field.lower())
        if key is None or field.lower() in _SYSTEM:
            return None
        value = before[key]
        if value is not None and not isinstance(value, (str, bool, int, float)):
            return None
        selected[key] = value
    return selected or None
