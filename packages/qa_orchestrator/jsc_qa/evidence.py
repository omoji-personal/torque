"""Read QA evidence without losing contradictory fields or incomplete pages."""
import json
import math


def _unique(pairs):
    row = dict(pairs)
    if len(row) != len(pairs):
        raise ValueError("Repeated evidence key")
    return row


def _finite(text):
    number = float(text)
    if not math.isfinite(number):
        raise ValueError("Non-finite number in evidence")
    return number


def loads(text):
    try:
        return json.loads(text, object_pairs_hook=_unique, parse_constant=_finite, parse_float=_finite)
    except (TypeError, RecursionError) as exc:
        raise ValueError("Unreadable evidence") from exc


def query_rows(proc):
    if proc.returncode != 0:
        raise ValueError("Query failed")
    data = loads(proc.stdout)
    if not isinstance(data, dict) or type(data.get("status", 0)) is not int or data.get("status", 0) != 0:
        raise ValueError("Invalid query result")
    result = data.get("result")
    rows = result.get("records") if isinstance(result, dict) else None
    if (not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows)
            or result.get("done", True) is not True or result.get("nextRecordsUrl")
            or type(result.get("totalSize", 0)) is not int or result.get("totalSize", len(rows)) != len(rows)):
        raise ValueError("Incomplete query result")
    return rows
