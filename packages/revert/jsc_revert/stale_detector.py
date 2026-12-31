"""Compare the current recovery scope with its captured post-deployment state."""
from __future__ import annotations

import hashlib
import json
import re
from enum import Enum
from pathlib import Path
from typing import Iterable, NamedTuple

from torque.workspace import exclusive_directory

from . import snapshot_pre
from .snapshot_pre import component_key
from .update_fields import selected_before_values
from .metadata_scope import (MetadataScopeError, selected_records, _file_index, _report_key,
                             _component_paths, _logical_relative)


class DriftState(Enum):
    PRESENT_SAME = "present_same"
    PRESENT_CHANGED = "present_changed"
    ABSENT = "absent"
    RENAMED_UNKNOWN = "renamed_unknown"
    RETRIEVE_FAILED = "retrieve_failed"


class ComponentDrift(NamedTuple):
    type: str
    fullName: str
    state: DriftState
    snapshot_checksum: str | None
    current_checksum: str | None
    raw_problem: str | None


_LITERAL_GLOB = str.maketrans({"*": "%2A", "?": "%3F", "[": "%5B"})


def _observe(snapshot_dir: Path, records: Iterable[dict], target_org: str, *, prefix: str, before: list) -> list[dict]:
    keys = {component_key(entry["type"], entry["fullName"]): (entry["type"], entry["fullName"])
            for entry in records}
    report_only = keys.keys() - {component_key(row["type"], row["fullName"]) for row in before}
    if not keys:
        raise MetadataScopeError("Recovery scope is empty")
    # Never reuse retrieved files from an earlier verification.
    output = exclusive_directory(snapshot_dir, prefix).resolve()
    selectors = [f"{kind}:{name.translate(_LITERAL_GLOB)}" for kind, name in sorted(keys.values())]
    retrieved = snapshot_pre.run_pre_snapshot_retrieve(selectors, target_org, output, timeout_seconds=180)
    if retrieved.status != "Succeeded":
        raise MetadataScopeError("Retrieval did not succeed")
    captured = [{"type": fc.type, "fullName": fc.fullName, "before_state": fc.state,
                 "before_checksum": fc.checksum, "filePath": fc.file_path}
                for fc in retrieved.files]
    index = _file_index({"files": captured}, output)
    by_name = {}
    for fc in retrieved.files:
        by_name.setdefault(component_key(fc.type, fc.fullName), []).append(fc)
    observations = []
    for key, (kind, name) in sorted(keys.items()):
        matching = by_name.get(key)
        if not matching and key in report_only:
            # A new child has no earlier retrieve spelling. Accept just one match.
            candidates = [rows for k, rows in by_name.items() if _report_key(k) == _report_key(key)]
            if len(candidates) == 1:
                matching = candidates[0]
        if not matching or any(fc.state not in {"present", "absent"} for fc in matching):
            raise MetadataScopeError(f"Current state unavailable for {kind}:{name}")
        states = {fc.state for fc in matching}
        if len(states) != 1:
            raise MetadataScopeError(f"Contradictory retrieval for {kind}:{name}")
        state = matching[0].state
        checksum = None
        if state == "present":
            paths = set()
            for fc in matching:
                if not fc.file_path or not fc.checksum:
                    raise MetadataScopeError(f"Current checksum unavailable for {kind}:{name}")
                paths.update(_component_paths({"type": fc.type, "fullName": fc.fullName},
                             Path(fc.file_path), output, index))
            # Include companion files and bundle members, not only the last CLI row.
            content = sorted((_logical_relative(path, output).as_posix(), index[path]) for path in paths)
            checksum = hashlib.sha256(json.dumps(content).encode("utf-8")).hexdigest()
        observations.append({"type": kind, "fullName": name, "state": state, "checksum": checksum})
    return observations


def capture_deployment_state(snapshot_dir: Path, manifest: dict, target_org: str) -> None:
    """Called under the write lease immediately after a successful deployment."""
    records = selected_records(manifest.get("payload", {}), include_absent=True)
    # A summary-only report for a whole kind can leave no confirmed targets.
    payload = manifest["payload"]
    payload["after_state"] = _observe(snapshot_dir, records, target_org, prefix="metadata-after-",
                                      before=payload["files"]) if records else []


def validated_baseline(manifest: dict) -> dict:
    payload = manifest.get("payload", {})
    records = selected_records(payload, include_absent=True)
    new = sum(entry["before_state"] == "absent" for entry in records)
    if new and (new == len(records) or payload.get("recovery_readiness", "captured") != "captured"):
        raise MetadataScopeError("No verified prior versions are ready for recovery.")
    keys = {component_key(entry["type"], entry["fullName"]) for entry in records}
    after = payload.get("after_state")
    if not isinstance(after, list) or not after:
        raise MetadataScopeError("No captured post-deployment state; legacy recovery requires manual review")
    if any(not isinstance(row, dict) or not all(isinstance(row.get(k), str) for k in ("type", "fullName"))
           for row in after):
        raise MetadataScopeError("Post-deployment component identity is incomplete")
    baseline = {component_key(entry["type"], entry["fullName"]): entry for entry in after}
    if set(baseline) != keys or len(baseline) != len(after):
        raise MetadataScopeError("Post-deployment capture does not match the recovery scope")
    for entry in baseline.values():
        if (entry.get("state") not in ("present", "absent") or (new and entry["state"] != "present")
                or (entry["state"] == "present" and (not isinstance(entry.get("checksum"), str)
                    or not re.fullmatch(r"[0-9a-f]{64}", entry["checksum"])))
                or (entry["state"] == "absent" and entry.get("checksum") is not None)):
            raise MetadataScopeError("Post-deployment state is incomplete")
    return baseline


def classify_metadata_drift(snapshot_dir: Path, manifest: dict, target_org: str) -> list[ComponentDrift]:
    try:
        baseline = validated_baseline(manifest)
        current = _observe(snapshot_dir, baseline.values(), target_org, prefix=".drift-",
                           before=manifest["payload"]["files"])
    except Exception as exc:
        return [ComponentDrift("", "", DriftState.RETRIEVE_FAILED, None, None, str(exc))]
    drift = []
    for entry in current:
        expected = baseline[component_key(entry["type"], entry["fullName"])]
        if entry["state"] == expected["state"] and entry["checksum"] == expected["checksum"]:
            state = DriftState.PRESENT_SAME
        elif entry["state"] == "absent":
            state = DriftState.ABSENT
        else:
            state = DriftState.PRESENT_CHANGED
        drift.append(ComponentDrift(entry["type"], entry["fullName"], state,
                                    expected["checksum"], entry["checksum"], None))
    return drift


def is_blocking(drift_list: list[ComponentDrift]) -> bool:
    return not drift_list or any(d.state != DriftState.PRESENT_SAME for d in drift_list)


def is_unknown(drift_list: list[ComponentDrift], *, require_present: bool = False) -> bool:
    return not drift_list or any(d.state in {DriftState.RETRIEVE_FAILED, DriftState.RENAMED_UNKNOWN}
                                or (require_present and d.state == DriftState.ABSENT)
                                for d in drift_list)


def summary(drift_list: list[ComponentDrift]) -> dict[str, int]:
    out = {state.value: 0 for state in DriftState}
    for drift in drift_list:
        out[drift.state.value] += 1
    return out


# Set when somebody opens the record, which the message before a deletion asks for. No edit.
_VIEW_STAMPS = {"lastvieweddate", "lastreferenceddate"}


def creation_digest(row: dict) -> str:
    """Bind the delete wrapper's final read to the row just checked under the lease."""
    fields = {key.lower(): value for key, value in row.items()
              if key.lower() != "attributes" and key.lower() not in _VIEW_STAMPS}
    if isinstance(fields.get("id"), str):
        fields["id"] = fields["id"][:15]  # Both reads already validated the record ID.
    return hashlib.sha256(json.dumps(fields, sort_keys=True).encode("utf-8")).hexdigest()


def record_changes(manifest: dict, target_org: str, *, lease_checks: dict | None = None) -> tuple[bool, str]:
    """Return whether --force can proceed and any reason to stop.

    Compare the fields that would be overwritten, or the whole saved row before
    deleting a creation. Never show field values in a warning."""
    from .wrappers._common import IncompleteSubprocessOutput
    from .wrappers.data_update import _query_record
    payload = manifest["payload"]
    created = manifest.get("operation_type") == "data_record_create"
    after = payload.get("after_row")
    if created:
        after = after or {}
        fields = [k for k in after if k.lower() not in {"id", "attributes"} | _VIEW_STAMPS]
        review = f"Check record {payload['record_id']} in Salesforce before deleting it"
    else:
        selected = selected_before_values(payload, manifest.get("wrapper_command")) or {}
        fields = [field for field, value in selected.items() if value is not None]
    if not isinstance(after, dict):
        return True, ("the record was not read after the update, so a later edit cannot be told apart from it. "
                      f"Compare {', '.join(fields)} in the org yourself")
    def same(a, b):
        return a == b and isinstance(a, bool) == isinstance(b, bool)

    left = {str(k).lower(): v for k, v in after.items()}
    if created and len(left) != len(after):
        return False, f"the saved field names are ambiguous. {review}"
    if any(not same(v, left[str(k).lower()]) for k, v in after.items()):
        return False, "the saved record has duplicate field names with different capitalization"
    unknown = [f for f in fields if f.lower() not in left]
    problems = []
    if unknown:
        problems.append(f"missing from the saved record after the update: {', '.join(unknown)}. "
                        "Check for later edits before undoing")
    try:
        now = _query_record(target_org, payload["object_api_name"], payload["record_id"])
    except IncompleteSubprocessOutput:
        now = None
    if not isinstance(now, dict):
        if created:
            return False, f"the record could not be read now. {review} and retry only after restoring read access"
        return False, ". ".join(["the record could not be read now, so a later edit cannot be ruled out", *problems])
    current = {str(k).lower(): v for k, v in now.items()}
    if created and len(current) != len(now):
        return False, f"the current field names are ambiguous. {review}"
    if any(not same(v, current[str(k).lower()]) for k, v in now.items()):
        return False, "the current record has duplicate field names with different capitalization"
    missing = [f for f in fields if f.lower() not in current]
    if created:
        # Use the read after creation and its automation finished. CreatedDate
        # and CreatedById do not describe what that transaction left behind.
        def has_stamp(row, keys):
            return all(isinstance(row.get(key), str) and row[key].strip() for key in keys)

        stamp = ("systemmodstamp",)
        if not has_stamp(left, stamp):
            stamp = ("lastmodifieddate", "lastmodifiedbyid")
        if missing or (has_stamp(left, stamp) and not has_stamp(current, stamp)):
            return False, f"the current record is missing fields needed to check for later edits. {review}"
        if lease_checks is not None:
            lease_checks["creation_digest"] = creation_digest(now)
        if not has_stamp(left, stamp) or payload.get("after_row_capture_status", "captured") != "captured":
            return True, f"the saved row after creation has no reliable modification reference. {review}"
        newly_filled = any(current[k] not in (None, "") for k in current.keys() - left.keys() - {"id", "attributes"} - _VIEW_STAMPS)
        if newly_filled or any(not same(current[k.lower()], left[k.lower()]) for k in fields):
            return True, f"the record changed since creation. Deleting it would lose those edits. {review}"
        return True, ""
    if missing:
        return False, ". ".join([f"Could not verify current fields: {', '.join(missing)}", *problems])
    # A field that holds its old value again (put back by hand, or by an undo whose answer was lost) is not in the way.
    changed = [f for f in fields if f.lower() in left and not any(
        same(current[f.lower()], saved) for saved in (left[f.lower()], selected[f]))]
    if changed:
        problems.insert(0, f"changed since the update: {', '.join(changed)}. The undo would overwrite the newer value")
    return True, ". ".join(problems)
