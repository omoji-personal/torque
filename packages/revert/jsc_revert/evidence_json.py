"""Read Salesforce replies and saved evidence without silently losing fields."""
from __future__ import annotations

import json
import math


def _object(pairs):
    row = dict(pairs)
    if len(row) != len(pairs):
        raise ValueError("Duplicate key in evidence")
    return row


def _number(text):
    number = float(text)
    if not math.isfinite(number):
        raise ValueError("Invalid number in evidence")
    return number


def loads(text: str):
    try:
        value = json.loads(text, object_pairs_hook=_object, parse_constant=_number, parse_float=_number)
        # Some decoders can read deeper documents than the writer can save.
        def check_depth(item, depth=0):
            if isinstance(item, (dict, list)):
                if depth > 512:
                    raise ValueError("Evidence nested too deeply")
                for child in item.values() if isinstance(item, dict) else item:
                    check_depth(child, depth + 1)
        check_depth(value)
        return value
    except RecursionError as exc:
        raise ValueError("Evidence nested too deeply") from exc
