"""contracts.py — JSON-shape validators mirroring JsonExtractor + CMDT.

Maps directly to `Example_Extraction_Target__mdt` (see
`AI and Package Resources/ai-offering/extractor/CMDT-spec.md`):

- `Mode__c=Fields`: extracts dot-notation paths from JSON. Validator asserts
  every required path resolves to a non-null scalar (per Field_Paths__c).
- `Mode__c=Records`: extracts a list at a given Base_Path. Validator asserts
  the path resolves to a list AND every entry has every mapped JSON key
  (per Field_Mappings__c).

Validation is OFFLINE — no Salesforce API call. The harness consumes this
to assert prompt outputs satisfy the CMDT-declared schema BEFORE deploy.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from typing import Any


_DOTPATH_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*$")
_TRUE_STRINGS = frozenset({"true", "t", "1", "yes", "y", "on"})
_FALSE_STRINGS = frozenset({"false", "f", "0", "no", "n", "off"})


def _coerce_bool(value, *, default: bool, field_name: str) -> bool:
    """Coerce JSON/YAML/CMDT-style boolean values, including string forms.

    Closes codex-R1-P2-05: bool('false') is True; this routes string forms
    through an explicit allow-list instead.
    """
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        v = value.strip().lower()
        if v in _TRUE_STRINGS:
            return True
        if v in _FALSE_STRINGS:
            return False
        if v == "":
            return default
        raise ValueError(f"{field_name}: ambiguous boolean string")
    raise ValueError(f"{field_name}: cannot coerce {type(value).__name__} to bool")


@dataclass
class TargetSpec:
    """One row of Example_Extraction_Target__mdt, in-memory."""
    target_name: str
    configuration_set: str
    mode: str  # 'Fields' | 'Records'
    base_path: str = ""
    sobject_type: str = ""
    field_paths: list[str] = field(default_factory=list)  # for Fields mode
    field_mappings: dict[str, str] = field(default_factory=dict)  # jsonKey → SF field, for Records mode
    parent_field: str = ""
    enforce_fls: bool = True
    single_object: bool = False
    description: str = ""
    active: bool = True
    strict_keys: bool = False  # When True, validator flags any payload key not declared in the spec (R1 CONSENSUS-5)
    allow_null_required: bool = False  # When True, null required values are P2 not P1 (R1 codex-P1-05)


@dataclass
class ValidationFinding:
    severity: str  # 'P0' | 'P1' | 'P2' | 'INFO'
    target_name: str
    path: str
    message: str
    private_path: bool = False


@dataclass
class ValidationResult:
    status: str  # 'PASS' | 'FAIL' | 'PARSE_FAIL'
    findings: list[ValidationFinding] = field(default_factory=list)
    parsed_payload: Any = None  # the JSON dict if parsing succeeded

    def is_ok(self) -> bool:
        return self.status == "PASS" and not any(
            f.severity in ("P0", "P1") for f in self.findings
        )

    def to_dict(self) -> dict:
        return {
            "status": self.status,
            "findings": [
                {"severity": f.severity, "target_name": f.target_name,
                 "path": "[undeclared key]" if f.private_path else f.path, "message": f.message}
                for f in self.findings
            ],
        }


def _resolve_dotpath(payload: Any, dotpath: str) -> tuple[bool, Any]:
    """Walk a dot-notation path. Returns (found, value)."""
    if not dotpath:
        return True, payload
    cur = payload
    for segment in dotpath.split("."):
        if not isinstance(cur, dict):
            return False, None
        if segment not in cur:
            return False, None
        cur = cur[segment]
    return True, cur


def parse_target_spec_yaml(raw: dict) -> TargetSpec:
    """Build a TargetSpec from a YAML/JSON-like dict (CMDT row mirror).

    Accepts either CMDT field API names (e.g., `Target_Name__c`) or short
    snake_case keys (e.g., `target_name`) — operators write specs in YAML
    using the friendlier shape.
    """
    def get(*keys):
        values = [raw[k] for k in keys if k in raw]
        if any(type(v) is not type(values[0]) or v != values[0] for v in values[1:]):
            raise ValueError(f"conflicting aliases for {keys[0]}")
        return values[0] if values else None

    name = get("target_name", "Target_Name__c")
    if not name:
        raise ValueError("target_name (or Target_Name__c) is required")
    config_set = get("configuration_set", "Configuration_Set__c") or ""
    mode = get("mode", "Mode__c")
    if not isinstance(mode, str) or mode.strip() not in ("Fields", "Records"):
        raise ValueError("mode must be 'Fields' or 'Records'")
    mode = mode.strip()
    base = get("base_path", "Base_Path__c")
    if base is not None and (not isinstance(base, str) or base and not _DOTPATH_RE.fullmatch(base)):
        raise ValueError("invalid base path")

    spec = TargetSpec(
        target_name=str(name),
        configuration_set=str(config_set),
        mode=mode,
        base_path=base or "",
        sobject_type=str(get("sobject_type", "SObject_Type__c") or ""),
        parent_field=str(get("parent_field", "Parent_Field__c") or ""),
        enforce_fls=_coerce_bool(get("enforce_fls", "Enforce_FLS__c"), default=True, field_name="enforce_fls"),
        single_object=_coerce_bool(get("single_object", "Single_Object__c"), default=False, field_name="single_object"),
        description=str(get("description", "Description__c") or ""),
        active=_coerce_bool(get("active", "Active__c"), default=True, field_name="active"),
        strict_keys=_coerce_bool(get("strict_keys", "Strict_Keys__c"), default=False, field_name="strict_keys"),
        allow_null_required=_coerce_bool(get("allow_null_required", "Allow_Null_Required__c"), default=False, field_name="allow_null_required"),
    )

    if mode == "Fields":
        raw_paths = get("field_paths", "Field_Paths__c") or []
        if isinstance(raw_paths, str):
            raw_paths = [p.strip() for p in re.split(r"[,\n]", raw_paths) if p.strip()]
        if not isinstance(raw_paths, list) or not all(isinstance(p, str) and _DOTPATH_RE.fullmatch(p)
                                                      for p in raw_paths):
            raise ValueError("invalid dotpath in field_paths")
        spec.field_paths = list(raw_paths)
        if not spec.field_paths:
            raise ValueError("Fields mode requires field_paths")
    else:  # Records
        raw_map = get("field_mappings", "Field_Mappings__c") or {}
        if isinstance(raw_map, str):
            parsed = {}
            for line in raw_map.splitlines():
                line = line.strip()
                if not line:
                    continue
                if "=>" in line:
                    j, sf = line.split("=>", 1)
                elif "JSON Field:" in line and "Salesforce Field:" in line:
                    # "JSON Field: foo | Salesforce Field: bar__c"
                    parts = line.split("|")
                    if (len(parts) != 2 or not parts[0].startswith("JSON Field:")
                            or not parts[1].strip().startswith("Salesforce Field:")):
                        raise ValueError("unparseable field_mapping line")
                    j = parts[0].split(":", 1)[1]
                    sf = parts[1].split(":", 1)[1]
                else:
                    raise ValueError("unparseable field_mapping line")
                if j.strip() in parsed:
                    raise ValueError("duplicate JSON field mapping")
                parsed[j.strip()] = sf.strip()
            raw_map = parsed
        if not isinstance(raw_map, dict) or not raw_map:
            raise ValueError("Records mode requires field_mappings (dict or text)")
        if not all(isinstance(k, str) and all(part.strip() for part in k.split("."))
                   and isinstance(v, str) and _DOTPATH_RE.fullmatch(v) for k, v in raw_map.items()):
            raise ValueError("invalid field mapping")
        spec.field_mappings = dict(raw_map)
        if not spec.sobject_type:
            raise ValueError("Records mode requires sobject_type")

    return spec


def parse_targets(data) -> list[TargetSpec]:
    """Use the same target requirements for a saved response and a replay."""
    rows = data.get("specs", [data]) if isinstance(data, dict) else data
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise ValueError("expected a list of target objects")
    for row in rows:
        name = row.get("target_name", row.get("Target_Name__c"))
        paths = row.get("field_paths", row.get("Field_Paths__c", []))
        if not isinstance(name, str) or not name.strip():
            raise ValueError("invalid target name or field paths")
        if row.get("mode", row.get("Mode__c")) == "Fields" and not isinstance(paths, str):
            if not isinstance(paths, list) or not all(isinstance(p, str) for p in paths):
                raise ValueError("invalid target name or field paths")
    specs = [parse_target_spec_yaml(row) for row in rows]
    if not any(s.active for s in specs):
        raise ValueError("at least one active target is required")
    return specs


def _extra_keys(spec: TargetSpec, row: dict, paths, prefix: str = "") -> list[ValidationFinding]:
    """Check each declared object, including the parents of dotted field names."""
    allowed = {}
    for path in paths:
        parent = ""
        for key in path.split("."):
            allowed.setdefault(parent, set()).add(key)
            parent = f"{parent}.{key}" if parent else key
    findings = []
    for parent, keys in allowed.items():
        found, obj = _resolve_dotpath(row, parent)
        if found and isinstance(obj, dict):
            for key in obj:
                if key not in keys:
                    path = ".".join(part for part in (prefix, parent, key) if part)
                    findings.append(ValidationFinding(
                        "P1", spec.target_name, path,
                        "strict_keys: response contains an undeclared key", private_path=True,
                    ))
    return findings


def validate_against_spec(
    payload: Any,
    specs: list[TargetSpec],
) -> ValidationResult:
    """Validate a parsed JSON payload against one or more TargetSpec rows.

    Each spec runs independently; findings are aggregated. PASS = zero
    P0/P1 findings across all specs.
    """
    findings: list[ValidationFinding] = []

    if not isinstance(payload, dict):
        findings.append(ValidationFinding(
            "P0", "<root>", "",
            f"top-level payload must be a dict (got {type(payload).__name__})",
        ))
        return ValidationResult(status="FAIL", findings=findings, parsed_payload=payload)

    for spec in specs:
        if not spec.active:
            continue
        # Resolve base_path
        found, scoped = _resolve_dotpath(payload, spec.base_path)
        if not found:
            findings.append(ValidationFinding(
                "P0", spec.target_name, spec.base_path,
                f"base_path {spec.base_path!r} not found in payload",
            ))
            continue

        if spec.mode == "Fields":
            if not isinstance(scoped, dict):
                findings.append(ValidationFinding(
                    "P0", spec.target_name, spec.base_path,
                    f"Fields-mode base_path resolved to {type(scoped).__name__}, expected dict",
                ))
                continue
            if spec.strict_keys:
                findings.extend(_extra_keys(spec, scoped, spec.field_paths))
            for fp in spec.field_paths:
                ok, val = _resolve_dotpath(scoped, fp)
                if not ok:
                    findings.append(ValidationFinding(
                        "P1", spec.target_name, fp,
                        f"required field_path {fp!r} missing from base_path {spec.base_path!r}",
                    ))
                    continue
                # R1 codex-P1-05: null required values default to P1; allow_null_required override drops to P2
                if val is None:
                    sev = "P2" if spec.allow_null_required else "P1"
                    findings.append(ValidationFinding(
                        sev, spec.target_name, fp,
                        f"field_path {fp!r} present but null",
                    ))
                    continue
                # R1 codex-P1-05: required Fields-mode values must be scalar (not dict/list)
                if isinstance(val, (dict, list)):
                    findings.append(ValidationFinding(
                        "P1", spec.target_name, fp,
                        f"field_path {fp!r} is {type(val).__name__}, expected scalar",
                    ))
        else:  # Records
            if spec.single_object and isinstance(scoped, dict):
                items = [scoped]
            elif not isinstance(scoped, list):
                findings.append(ValidationFinding(
                    "P0", spec.target_name, spec.base_path,
                    f"Records-mode base_path resolved to {type(scoped).__name__}, expected list",
                ))
                continue
            else:
                items = scoped
            for idx, item in enumerate(items):
                if not isinstance(item, dict):
                    findings.append(ValidationFinding(
                        "P1", spec.target_name, f"{spec.base_path}[{idx}]",
                        f"records-mode item {idx} is {type(item).__name__}, expected dict",
                    ))
                    continue
                if spec.strict_keys:
                    findings.extend(_extra_keys(spec, item, spec.field_mappings, f"{spec.base_path}[{idx}]"))
                for json_key in spec.field_mappings.keys():
                    ok, val = _resolve_dotpath(item, json_key)
                    if not ok:
                        findings.append(ValidationFinding(
                            "P1", spec.target_name, f"{spec.base_path}[{idx}].{json_key}",
                            f"required mapped key {json_key!r} missing from records-mode item",
                        ))

    has_blocking = any(f.severity in ("P0", "P1") for f in findings)
    return ValidationResult(
        status="FAIL" if has_blocking else "PASS",
        findings=findings,
        parsed_payload=payload,
    )


def strict_json(text: str):
    """A single JSON document. Do not accept duplicate keys or non-finite constants."""
    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError
        return result

    def invalid(_):
        raise ValueError

    def finite(value):
        number = float(value)
        if not math.isfinite(number):
            raise ValueError
        return number

    return json.loads(text, object_pairs_hook=unique,
                      parse_constant=invalid, parse_float=finite)


_FENCE_RE = re.compile(r"^[ \t]*```(?:json)?[ \t]*\r?\n(.*?)^[ \t]*```[ \t]*$",
                       re.DOTALL | re.MULTILINE | re.IGNORECASE)


def _strip_fences(raw: str) -> str:
    """Remove a Markdown wrapper, leaving backticks inside JSON values alone."""
    match = _FENCE_RE.search(raw)
    return match[1] if match else raw


def _find_first_balanced_json(text: str) -> tuple[int, int] | None:
    """Find the FIRST balanced `{...}` block in `text` using a brace-depth
    state machine that respects string literals (with backslash escapes).
    Returns (start, end_inclusive) or None if no balanced block exists.

    Closes R1 CONSENSUS-5 (a): greedy `find("{")` + `rfind("}")` corrupts
    JSON when the model emits prose containing `{...}` after the payload.
    """
    n = len(text)
    i = 0
    while i < n:
        if text[i] == "{":
            depth = 0
            in_string = False
            escape = False
            for j in range(i, n):
                c = text[j]
                if escape:
                    escape = False
                    continue
                if c == "\\" and in_string:
                    escape = True
                    continue
                if c == '"':
                    in_string = not in_string
                    continue
                if in_string:
                    continue
                if c == "{":
                    depth += 1
                elif c == "}":
                    depth -= 1
                    if depth == 0:
                        return i, j
            return None  # An inner object cannot stand in for the missing end of its parent.
        i += 1
    return None


def safe_parse_json(raw: str) -> tuple[Any, str]:
    """Best-effort JSON parse with banner-prefix + code-fence tolerance.

    Strategy:
      1. Strip ```json ... ``` code fences if present.
      2. Find the FIRST balanced `{...}` block via brace-depth state machine
         that respects string literals.
      3. json.loads it.

    Returns (parsed_or_None, error_detail). On success error_detail is empty.
    """
    if not raw or not raw.strip():
        return None, "empty response"
    # Keep the text outside a fence in view so a second answer cannot be hidden.
    candidate_text = raw
    bounds = _find_first_balanced_json(candidate_text)
    if bounds is None:
        return None, "no balanced JSON object found in response"
    start, end = bounds
    # Balanced banner tags are fine. A candidate still inside an array is
    # only one part of the response. Ignore brackets in quoted values.
    depth = 0
    for token in re.finditer(r'"(?:[^"\\]|\\.)*"|\[|\]', candidate_text[:start]):
        if token[0] == "[":
            depth += 1
        elif token[0] == "]" and depth:
            depth -= 1
    if depth:
        return None, "expected a JSON object, found an array"
    tail = candidate_text[end + 1:]
    # Allow prose references like "{section 4}", but no second answer or unmatched closer.
    if re.search(r'[{}]', re.sub(r'\{[A-Za-z][^{}"\n:]*\}', '', tail)) or tail.lstrip().startswith(("[", "]")):
        return None, "multiple or incomplete JSON values"
    candidate = candidate_text[start : end + 1]
    try:
        return strict_json(candidate), ""
    except (ValueError, RecursionError) as e:
        return None, f"json decode error: {e}"
