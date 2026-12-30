"""object_registry.py — the authoritative per-object metadata for the suite.

The committed config/object-registry.yaml is a baseline snapshot; generate_registry()
regenerates it from a live describe (Phase-0/refresh). load_registry() reads the YAML.
"""
from __future__ import annotations
import os
import re

from dataclasses import dataclass
from pathlib import Path
import yaml

_REGISTRY_PATH = Path(__file__).resolve().parents[1] / "config" / "object-registry.yaml"


@dataclass
class ObjectEntry:
    api_name: str
    label: str
    crud_applicable: bool
    test_record_carrier: bool       # has Test_Record__c field
    parent_join_field: str | None   # lookup used by teardown for run-scoping
    seed_dependencies: list
    exclusion_reason: str | None


def load_registry(path: Path | None = None) -> dict[str, ObjectEntry]:
    selected = path or (Path(os.environ["TORQUE_BROWSER_REGISTRY"]) if os.environ.get("TORQUE_BROWSER_REGISTRY") else _REGISTRY_PATH)
    class RegistryLoader(yaml.SafeLoader):
        def construct_mapping(self, node, deep=False):
            result = super().construct_mapping(node, deep)
            if len(result) != len(node.value):
                raise ValueError("Duplicate browser registry key")
            return result

    try:
        data = yaml.load(selected.read_text(encoding="utf-8"), Loader=RegistryLoader)
    except yaml.YAMLError as exc:
        raise ValueError("Unreadable browser registry") from exc
    if not isinstance(data, dict) or not isinstance(data.get("objects"), dict):
        raise ValueError("Missing browser registry objects")
    out = {}
    for api, row in data["objects"].items():
        if (not isinstance(api, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", api)
                or not isinstance(row, dict)
                or any(not isinstance(row[k], bool) for k in ("crud_applicable", "test_record_carrier") if k in row)
                or (row.get("parent_join_field") is not None and not isinstance(row["parent_join_field"], str))):
            raise ValueError("Invalid browser registry object or flags")
        out[api] = ObjectEntry(
            api_name=api,
            label=row.get("label", api),
            crud_applicable=bool(row.get("crud_applicable", True)),
            test_record_carrier=bool(row.get("test_record_carrier", False)),
            parent_join_field=row.get("parent_join_field"),
            seed_dependencies=row.get("seed_dependencies", []),
            exclusion_reason=row.get("exclusion_reason"),
        )
    return out


def generate_registry(sf_client, object_names: list[str], *, test_record_field: str = "Test_Record__c") -> dict:
    """Describe explicitly selected objects; caller supplies domain relationships.

    No product-specific carrier or parent assumptions are inferred. Registry files
    may provide parent_join_field/seed_dependencies for client-specific teardown.
    """
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", test_record_field):
        raise ValueError("Invalid test-record field")
    objects = {}
    for api in object_names:
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", api):
            raise ValueError("Invalid object API name")
        rows = sf_client.query(f"SELECT QualifiedApiName FROM FieldDefinition WHERE EntityDefinition.QualifiedApiName='{api}'")
        fields = {r.get("QualifiedApiName") for r in rows}
        objects[api] = dict(label=api, crud_applicable=True, test_record_carrier=test_record_field in fields,
                            parent_join_field=None, seed_dependencies=[], exclusion_reason=None)
    return {"objects": objects}


