"""Shared bulk input parsing and lossless before-state/replay artifacts."""
import csv
import json
import io
import re
import sys
from pathlib import Path
from .. import bundle, evidence_json
from . import _common as c


def parse_identifiers(path: Path, identifier: str, *, allow_blank=False) -> tuple[list[str], list[str]]:
    with path.open(newline='', encoding='utf-8-sig') as stream:
        reader = csv.DictReader(stream, strict=True)
        fields = list(reader.fieldnames or [])
        by_lower = {field.lower(): field for field in fields}
        if len(by_lower) != len(fields) or any(not f.strip() for f in fields) or identifier.lower() not in by_lower:
            raise ValueError(f'CSV must have an unambiguous {identifier} header')
        key = by_lower[identifier.lower()]
        values = []
        for row in reader:
            value = row.get(key)
            if None in row or None in row.values() or (not allow_blank and (not value or not value.strip())):
                raise ValueError(f'CSV row {reader.line_num} has no {identifier} or the wrong number of cells')
            value = value or ''
            if identifier.lower() == 'id' and value and not re.fullmatch(r'[A-Za-z0-9]{15}(?:[A-Za-z0-9]{3})?', value):
                raise ValueError(f'CSV row {reader.line_num} has an invalid Id (expected 15 or 18 alphanumeric characters)')
            values.append(value)
        if not any(value.strip() for value in values):
            raise ValueError('CSV has no identifiers to capture')
    return values, fields


def success_result(data) -> dict | None:
    """A zero process exit may come with a conflicting CLI status."""
    if not isinstance(data, dict) or ("status" in data and (
            type(data["status"]) is not int or data["status"] != 0)):
        return None
    result = data.get("result")
    return result if isinstance(result, dict) else None


def query_records(stdout: str, *, sobject: str = "", upsert_keys: int = 0) -> list[dict] | None:
    """Distinguish a complete empty query from failed or partial evidence."""
    try:
        result = c.read_result(evidence_json.loads(stdout))
    except (TypeError, ValueError):
        return None
    if result is None:
        return None
    rows = result.get("records")
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        return None
    if sobject and any(not c.matches_object(row, sobject) for row in rows):
        return None
    # A short upsert lookup can mean inserts only if the server confirmed
    # that this was the entire result. Old replies can still cover every key.
    if len(rows) < upsert_keys and (result.get("done") is not True or "totalSize" not in result):
        return None
    total = result.get("totalSize", len(rows))
    if type(total) is not int or total != len(rows):
        return None
    return rows


def capture_fields(fields: list[str]) -> list[str]:
    selected = ['Id'] + [field for field in fields if field.lower() != 'id']
    for field in fields:
        if '.' in field:
            parent_id = field.rsplit('.', 1)[0] + '.Id'
            if parent_id.lower() not in {name.lower() for name in selected}:
                selected.append(parent_id)
    return selected


def write_capture(path: Path, fields: list[str], records: list[dict], *, missing: set[str] | None = None) -> int:
    """Save and count complete rows only. Absent keys must never become null restores."""
    requested = capture_fields(fields)
    replay_count = 1 + sum(field.lower() != 'id' for field in fields)
    def lookup(record, field):
        parts, names = field.split('.'), []
        for part in parts:
            if record is None:
                names.append(part)
                continue
            keys = [key for key in record if key.lower() == part.lower()] if isinstance(record, dict) else []
            if len(keys) != 1:
                return None
            name = keys[0]
            names.append(name)
            record = record[name]
        if isinstance(record, (dict, list)):
            return None
        return '.'.join(names), record
    rows = []
    gaps = set()
    for record in records:
        cells = [lookup(record, field) for field in requested]
        if None in cells or not cells[0][1]:
            gaps.update(field for field, cell in zip(requested, cells) if cell is None)
            if not cells[0] or not cells[0][1]:
                gaps.add("Id")
            continue
        if not rows:
            names = ["Id", *[cell[0] for cell in cells[1:]]]
        rows.append({name: cell[1] for name, cell in zip(names, cells)})
    if missing is not None:
        missing.update(gaps)
    elif gaps:
        print("error: Missing or ambiguous CSV columns: " + ", ".join(sorted(gaps)), file=sys.stderr)
    if not rows:
        return 0
    bundle.atomic_write_bytes(path.with_suffix('.json'), (json.dumps({'fields': names, 'records': rows}, indent=2) + '\n').encode('utf-8'))
    for target, replay in ((path, False), (path.with_name('replay.csv'), True)):
        stream = io.StringIO(newline='')
        output_names = names[:replay_count] if replay else names
        # Python 3.10 leaves a bare carriage return unquoted with LF endings.
        writer = csv.DictWriter(stream, fieldnames=output_names, lineterminator='\n', quoting=csv.QUOTE_ALL)
        writer.writeheader()
        if replay and any(row[key] == '#N/A' for row in rows for key in output_names):
            print('warning: literal #N/A text is skipped in replay.csv. Restore those cells manually from before.json.',
                  file=sys.stderr)
        for row in rows:
            # A null relationship must be cleared with its actual lookup field,
            # not with a null external-ID value. Keep that manual step explicit.
            writer.writerow({key: '' if replay and value == '#N/A' else
                             '#N/A' if value is None and replay and '.' not in key else
                             str(value).lower() if isinstance(value, bool) else value
                             for key, value in row.items() if key in output_names})
        bundle.atomic_write_bytes(target, stream.getvalue().encode('utf-8'))
    return len(rows)
