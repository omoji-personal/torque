"""dispatcher.py — invoke verification surfaces.

Each surface gets a dispatcher function that:
  - Knows the invocation pattern (slash command, hook, manual)
  - Returns a structured DispatchResult
  - Honors target-org parameterization + timeouts (per Codex-R1-P3-1)

Production-status surfaces (per qa-router.yaml): MetaAPI, Side-Eff, Parity,
Funct-Pl, Funct-MCP, Multi-Prof, Adv-Probe, Hook-Gate, TAA, Hostile-QA,
Vision. Phase-2-WIP / deferred: AI-Prompt (scaffolding parked pending
unified JsonExtractor maturation), a11y, Visual-Reg.

Ship history:
- Funct-Pl + Multi-Prof: production 2026-05-14 (v7.14.0)
- Vision: production 2026-05-15 (v7.15.0)
- Adv-Probe: production 2026-05-15 (v7.16.0 — jsc_probes static synthesis)
- AI-Prompt: scaffolding-only 2026-05-15 (v7.15.1, parked phase_2_wip)
"""

from __future__ import annotations
from jsc_common.workspace import direct_entry, external_ai_disabled, workspace_root, state_dir
from torque.workspace import is_link
import sys

import json
import os
import re
import subprocess
from dataclasses import dataclass, field
from typing import Any

from . import evidence

# B1: consolidated production/sandbox classification. Benign sys.path bootstrap
# so a bare `PYTHONPATH=packages/qa_orchestrator` invocation still finds
# packages/jsc_common (run-all-tests.sh + install-packages.sh also put it on
# path). QA consumers may keep this best-effort try/except; the two STRING-ONLY
# hooks must NOT (they fail loudly per spec).
try:
    from jsc_common.org_classify import is_production_target
except ImportError:  # pragma: no cover - bootstrap for bare PYTHONPATH
    import sys as _sys
    _common = os.path.join(
        os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
        "jsc_common",
    )
    if _common not in _sys.path:
        _sys.path.insert(0, _common)
    from jsc_common.org_classify import is_production_target

try:  # the shared launcher finds sf where Windows installs it as a batch file
    from jsc_common.tools import run as run_tool
except ImportError:
    run_tool = subprocess.run


@dataclass
class DispatchResult:
    """Result of invoking a single verification surface against a change."""
    surface: str
    status: str  # 'PASS' | 'FAIL' | 'MANUAL_REQUIRED' | 'DEFERRED' | 'SKIP_VIA_TOKEN' | 'ERROR'
    detail: str
    duration_seconds: float = 0.0
    invocation_command: str = ""
    raw_output: str = ""
    metadata: dict = field(default_factory=dict)


# Subprocess timeouts per Codex-R1-P3-1
TIMEOUT_FAST = 30      # SOQL query
TIMEOUT_MEDIUM = 180   # deploy retrieve, log analysis
TIMEOUT_LONG = 600     # full flow walkthrough


_DEPLOY_JOB_ID_RE = re.compile(
    r"0Af[A-Za-z0-9]{12}(?:[A-Z0-5]{3})?", re.ASCII
)
_ORG_ID_RE = re.compile(r"00D[A-Za-z0-9]{12}(?:[A-Z0-5]{3})?")
_SALESFORCE_ID_CHECKSUM_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZ012345"


def _canonical_deploy_job_id(value: Any) -> str | None:
    """Validate a DeployRequest ID and return its case-sensitive 15 characters.

    Salesforce may return the 18-character representation of a submitted
    15-character ID. Never truncate an 18-character value before checking its
    suffix against the capitalization of all three five-character blocks.
    """
    return _canonical_id(value, _DEPLOY_JOB_ID_RE)


def _canonical_id(value, pattern):
    if not isinstance(value, str) or not pattern.fullmatch(value):
        return None
    base = value[:15]
    if len(value) == 18:
        suffix = "".join(
            _SALESFORCE_ID_CHECKSUM_ALPHABET[
                sum(1 << bit for bit, character in enumerate(base[start:start + 5])
                    if "A" <= character <= "Z")
            ]
            for start in (0, 5, 10)
        )
        if value[15:] != suffix:
            return None
    return base


_META_API_REPORT_API_VERSION = "65.0"
_META_API_PENDING_STATUSES = {
    "pending", "queued", "inprogress", "in_progress", "canceling",
}
_META_API_FAILURE_STATUSES = {
    "failed", "canceled", "cancelled", "error",
}
_COMPONENT_TYPE_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")
_MANIFEST_API_VERSION_RE = re.compile(r"^[0-9]+(?:\.[0-9]+)?$")


def _parse_expected_components(
    deploy_components: list[str] | tuple[str, ...],
) -> tuple[set[tuple[str, str]], str | None]:
    """Parse repeatable TYPE:FULL_NAME values into an exact, de-duplicated set."""
    if not isinstance(deploy_components, (list, tuple)):
        return set(), "deploy components must be supplied as a repeatable list"

    parsed: set[tuple[str, str]] = set()
    for index, raw_component in enumerate(deploy_components, start=1):
        if not isinstance(raw_component, str):
            return set(), f"deploy component #{index} must be a string"
        component_type, separator, full_name = raw_component.partition(":")
        component_type = component_type.strip()
        full_name = full_name.strip()
        if (
            not separator
            or not component_type
            or not full_name
            or "*" in full_name
            or not _COMPONENT_TYPE_RE.fullmatch(component_type)
            or any(character in "\r\n\t" for character in raw_component)
        ):
            return set(), (
                f"deploy component #{index} must use TYPE:FULL_NAME with a "
                "Salesforce metadata type and non-empty full name"
            )
        parsed.add((component_type, full_name))
    return parsed, None


def _parse_deploy_manifest(
    deploy_manifest: str,
) -> tuple[set[tuple[str, str]], str | None, str | None]:
    """Parse a local package.xml into exact pairs and its byte SHA-256."""
    import hashlib
    from pathlib import Path
    import xml.etree.ElementTree as ElementTree

    if not isinstance(deploy_manifest, str) or not deploy_manifest.strip():
        return set(), None, "deploy manifest path must be a non-empty string"

    try:
        manifest_path = Path(deploy_manifest).expanduser()
        manifest_bytes = manifest_path.read_bytes()
    except (OSError, RuntimeError, ValueError) as exc:
        return set(), None, (
            f"deploy manifest could not be read ({type(exc).__name__})"
        )
    if not manifest_bytes:
        return set(), None, "deploy manifest is empty"
    if b"<!DOCTYPE" in manifest_bytes.upper():
        return set(), None, "deploy manifest must not contain a DOCTYPE"

    digest = "sha256:" + hashlib.sha256(manifest_bytes).hexdigest()
    try:
        root = ElementTree.fromstring(manifest_bytes)
    except (ElementTree.ParseError, LookupError, ValueError) as exc:
        return set(), None, f"deploy manifest XML is malformed ({exc})"

    def local_name(tag: Any) -> str:
        return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""

    namespace = "{http://soap.sforce.com/2006/04/metadata}"
    if root.tag not in ("Package", namespace + "Package"):
        return set(), None, "unrecognized deploy manifest root or namespace"
    prefix = namespace if root.tag.startswith(namespace) else ""
    if any(node.tag != prefix + local_name(node.tag) for node in root.iter()):
        return set(), None, "mixed deploy manifest namespaces"

    children = list(root)
    version_nodes = [node for node in children if local_name(node.tag) == "version"]
    if (
        len(version_nodes) != 1 or len(version_nodes[0])
        or not isinstance(version_nodes[0].text, str)
        or not _MANIFEST_API_VERSION_RE.fullmatch(version_nodes[0].text.strip())
    ):
        return set(), None, "deploy manifest must contain one numeric version"

    parsed: set[tuple[str, str]] = set()
    type_nodes = [node for node in children if local_name(node.tag) == "types"]
    for index, type_node in enumerate(type_nodes, start=1):
        type_children = list(type_node)
        if any(len(node) or local_name(node.tag) not in ("name", "members") for node in type_children):
            return set(), None, "malformed deploy manifest type or member"
        name_nodes = [
            node for node in type_children if local_name(node.tag) == "name"
        ]
        member_nodes = [
            node for node in type_children if local_name(node.tag) == "members"
        ]
        if (
            len(name_nodes) != 1
            or not isinstance(name_nodes[0].text, str)
            or not _COMPONENT_TYPE_RE.fullmatch(name_nodes[0].text.strip())
        ):
            return set(), None, (
                f"deploy manifest types block #{index} has an invalid name"
            )
        if not member_nodes:
            return set(), None, (
                f"deploy manifest types block #{index} has no members"
            )

        component_type = name_nodes[0].text.strip()
        for member_index, member_node in enumerate(member_nodes, start=1):
            full_name = (
                member_node.text.strip()
                if isinstance(member_node.text, str)
                else ""
            )
            if (
                not full_name
                or "*" in full_name
                or any(character in "\r\n\t" for character in full_name)
            ):
                return set(), None, (
                    f"deploy manifest types block #{index} member "
                    f"#{member_index} is empty, wildcarded, or malformed"
                )
            parsed.add((component_type, full_name))

    if not parsed:
        return set(), None, "deploy manifest contains no exact components"
    return parsed, digest, None


def _is_package_xml_component(entry: dict[str, Any]) -> bool:
    """Identify the package.xml pseudo-entry emitted in componentSuccesses."""
    for key in ("fullName", "fileName"):
        value = entry.get(key)
        if isinstance(value, str):
            basename = value.replace("\\", "/").rsplit("/", 1)[-1]
            if basename.casefold() == "package.xml":
                return True
    return False


def _extract_reported_components(
    result: dict[str, Any],
) -> tuple[
    set[tuple[str, str]] | None,
    set[tuple[str, str]] | None,
    set[tuple[str, str]] | None,
    int,
    str | None,
]:
    """Extract exact component evidence from a successful deploy report.

    Returns all reported components, successful components, unsuccessful
    components, excluded package.xml count, and an error string. Component
    names are kept internal; callers expose only sanitized counts.
    """
    details = result.get("details")
    if not isinstance(details, dict):
        return None, None, None, 0, "result.details is missing or malformed"
    entries = details.get("componentSuccesses")
    if not isinstance(entries, list):
        return None, None, None, 0, (
            "result.details.componentSuccesses is missing or malformed"
        )

    reported: set[tuple[str, str]] = set()
    successful: set[tuple[str, str]] = set()
    unsuccessful: set[tuple[str, str]] = set()
    excluded_package_entries = 0
    for index, entry in enumerate(entries):
        if not isinstance(entry, dict):
            return None, None, None, excluded_package_entries, (
                f"componentSuccesses[{index}] is not an object"
            )
        if _is_package_xml_component(entry):
            excluded_package_entries += 1
            continue

        component_type = entry.get("componentType")
        full_name = entry.get("fullName")
        component_success = entry.get("success")
        if (
            not isinstance(component_type, str)
            or not component_type
            or not isinstance(full_name, str)
            or not full_name
            or not isinstance(component_success, bool)
        ):
            return None, None, None, excluded_package_entries, (
                f"componentSuccesses[{index}] lacks typed componentType, "
                "fullName, or success evidence"
            )

        component = (component_type, full_name)
        reported.add(component)
        if component_success:
            successful.add(component)
        else:
            unsuccessful.add(component)

    if not reported:
        return None, None, None, excluded_package_entries, (
            "componentSuccesses contained no deploy component evidence after "
            "excluding package.xml"
        )
    return reported, successful, unsuccessful, excluded_package_entries, None


def _meta_api_target_mismatch(
    payload: dict[str, Any], result: dict[str, Any], target_org: str, *extra: dict[str, Any],
) -> tuple[str, str | None] | None:
    """Return an explicit target mismatch when the report exposes comparable data.

    The report is fetched directly from the selected org's REST endpoint;
    unlike project deploy report, this transport does not choose a cached org.
    When the response also exposes an alias, username, or org ID, compare
    like-for-like and reject contradictory evidence.
    """
    is_org = target_org.startswith("00D") and len(target_org) in (15, 18)
    if is_org:
        keys = ("targetOrgId", "orgId")
    elif "@" in target_org:
        keys = ("targetUsername", "username")
    else:
        keys = ("targetOrgAlias", "targetAlias")
    for container in (payload, result, *extra):
        for key in keys:
            if key not in container:
                continue
            value = container[key]
            if not isinstance(value, str):
                return key, None
            if is_org:
                identity = _canonical_id(value, _ORG_ID_RE)
                if identity is None or identity != _canonical_id(target_org, _ORG_ID_RE):
                    return key, value
            elif value.casefold() != target_org.casefold():
                return key, value
    return None


def _consistent_totals(result):
    details = result["details"]
    tests = details.get("runTestResult")
    if tests is None:
        # A deploy that ran no tests can say null. One that says it ran some cannot.
        if any(result.get(key) not in (None, 0) for key in ("numberTestsCompleted", "numberTestsTotal")):
            return False
        tests = {}
    if (details.get("componentFailures", []) != [] or not isinstance(tests, dict)
            or tests.get("failures", []) != [] or type(tests.get("numFailures", 0)) is not int
            or tests.get("numFailures", 0) != 0):
        return False
    for done, total in (("numberComponentsDeployed", "numberComponentsTotal"),
                        ("numberTestsCompleted", "numberTestsTotal")):
        if done in result or total in result:
            if (type(result.get(done)) is not int or type(result.get(total)) is not int
                    or result[done] < 0 or result[done] != result[total]):
                return False
    return True


def dispatch_meta_api(
    target_org: str,
    change_description: str,
    *,
    deploy_job_id: str | None = None,
    deploy_components: list[str] | tuple[str, ...] | None = None,
    deploy_manifest: str | None = None,
) -> DispatchResult:
    """Verify one exact Metadata API deploy or validation request.

    PASS is deliberately narrow: the operator must supply a Salesforce deploy
    request ID and at least one expected artifact, supplied explicitly and/or
    through a local package.xml. The report must echo the same valid ID (either
    its 15- or checksum-verified 18-character representation), include
    every expected artifact, and be terminal and successful. This surface never
    falls back to a cached "most recent" deployment because that can certify an
    unrelated change.
    """
    import shlex
    import time

    t0 = time.monotonic()
    if (
        not isinstance(target_org, str)
        or not target_org
        or target_org != target_org.strip()
        or any(character.isspace() for character in target_org)
    ):
        return DispatchResult(
            surface="MetaAPI", status="ERROR",
            detail=(
                f"Invalid target org {target_org!r}; supply one non-empty "
                "Salesforce alias, username, or org ID without whitespace."
            ),
            duration_seconds=time.monotonic() - t0,
            invocation_command="(invalid target org)",
            metadata={"target_org": target_org, "requested_job_id": deploy_job_id},
        )

    explicit_components_missing = (
        deploy_components is None
        or deploy_components == []
        or deploy_components == ()
    )
    manifest_missing = deploy_manifest is None or deploy_manifest == ""

    explicit_components: set[tuple[str, str]] = set()
    if not explicit_components_missing:
        explicit_components, component_input_error = _parse_expected_components(
            deploy_components
        )
        if component_input_error:
            return DispatchResult(
                surface="MetaAPI", status="ERROR",
                detail=(
                    "Invalid expected deploy component evidence: "
                    f"{component_input_error}."
                ),
                duration_seconds=time.monotonic() - t0,
                invocation_command="(invalid deploy component evidence)",
                metadata={
                    "target_org": target_org,
                    "requested_job_id": deploy_job_id,
                    "explicit_component_count": 0,
                    "manifest_component_count": 0,
                    "expected_component_count": 0,
                    "expected_components": [],
                    "reported_component_count": None,
                    "deploy_manifest_sha256": None,
                },
            )

    manifest_components: set[tuple[str, str]] = set()
    manifest_sha256 = None
    if not manifest_missing:
        (
            manifest_components,
            manifest_sha256,
            manifest_input_error,
        ) = _parse_deploy_manifest(deploy_manifest)
        if manifest_input_error:
            return DispatchResult(
                surface="MetaAPI", status="ERROR",
                detail=(
                    "Invalid deploy manifest evidence: "
                    f"{manifest_input_error}."
                ),
                duration_seconds=time.monotonic() - t0,
                invocation_command="(invalid deploy manifest evidence)",
                metadata={
                    "target_org": target_org,
                    "requested_job_id": deploy_job_id,
                    "explicit_component_count": len(explicit_components),
                    "manifest_component_count": 0,
                    "expected_component_count": len(explicit_components),
                    "expected_components": sorted(f"{kind}:{name}" for kind, name in explicit_components),
                    "reported_component_count": None,
                    "deploy_manifest_sha256": None,
                },
            )

    expected_components = explicit_components | manifest_components
    manifest_hash_detail = (
        f", manifest_sha256={manifest_sha256}" if manifest_sha256 else ""
    )
    missing_requirements = []
    if deploy_job_id is None or deploy_job_id == "":
        missing_requirements.append("--deploy-job-id <0Af...>")
    if explicit_components_missing and manifest_missing:
        missing_requirements.append(
            "at least one --deploy-component TYPE:FULL_NAME or "
            "--deploy-manifest package.xml"
        )
    if missing_requirements:
        return DispatchResult(
            surface="MetaAPI", status="MANUAL_REQUIRED",
            detail=(
                "Exact deploy and artifact evidence is required; missing: "
                + ", ".join(missing_requirements)
                + ". MetaAPI will not inspect the most recent deployment or "
                "infer its artifact scope."
            ),
            duration_seconds=time.monotonic() - t0,
            invocation_command="(awaiting exact deploy evidence)",
            metadata={
                "target_org": target_org,
                "requested_job_id": deploy_job_id or None,
                "explicit_component_count": len(explicit_components),
                "manifest_component_count": len(manifest_components),
                "expected_component_count": len(expected_components),
                "expected_components": sorted(f"{kind}:{name}" for kind, name in expected_components),
                "reported_component_count": None,
                "deploy_manifest_sha256": manifest_sha256,
            },
        )

    requested_job_identity = _canonical_deploy_job_id(deploy_job_id)
    if requested_job_identity is None:
        return DispatchResult(
            surface="MetaAPI", status="ERROR",
            detail=(
                "Invalid deploy job ID. Expected a 15- or "
                "18-character ASCII Salesforce DeployRequest ID beginning with '0Af'; "
                "18-character IDs must have a valid uppercase checksum suffix."
            ),
            duration_seconds=time.monotonic() - t0,
            invocation_command="(invalid deploy job ID)",
            metadata={
                "target_org": target_org,
                "requested_job_id": deploy_job_id,
                "explicit_component_count": len(explicit_components),
                "manifest_component_count": len(manifest_components),
                "expected_component_count": len(expected_components),
                "expected_components": sorted(f"{kind}:{name}" for kind, name in expected_components),
                "reported_component_count": None,
                "deploy_manifest_sha256": manifest_sha256,
            },
        )

    cmd = [
        "sf", "api", "request", "rest",
        f"/services/data/v{_META_API_REPORT_API_VERSION}/metadata/"
        f"deployRequest/{deploy_job_id}?includeDetails=true",
        "--method", "GET",
        "--target-org", target_org,
        "--json",
    ]
    invocation = shlex.join(cmd)
    base_metadata = {
        "target_org": target_org,
        "requested_job_id": deploy_job_id,
        "explicit_component_count": len(explicit_components),
        "manifest_component_count": len(manifest_components),
        "expected_component_count": len(expected_components),
        "expected_components": sorted(f"{kind}:{name}" for kind, name in expected_components),
        "reported_component_count": None,
        "deploy_manifest_sha256": manifest_sha256,
        # The direct REST command uses the explicit org, with no deployment
        # cache fallback. The existing evidence schema remains unchanged.
        "target_evidence": "sf_target_org_scope",
        "report_transport": "sf_api_request_rest",
        "report_api_version": _META_API_REPORT_API_VERSION,
    }
    try:
        proc = run_tool(cmd, capture_output=True, text=True, timeout=TIMEOUT_MEDIUM)
    except (subprocess.TimeoutExpired, OSError, UnicodeError):
        return DispatchResult(
            surface="MetaAPI", status="ERROR",
            detail="Could not collect exact deploy report evidence.",
            duration_seconds=time.monotonic() - t0,
            invocation_command=invocation,
            metadata=base_metadata,
        )

    stdout = proc.stdout if isinstance(proc.stdout, str) else ""
    # Only normalized deploy evidence is retained. The REST transport envelope
    # can contain response headers/cookies and must never be persisted here.
    raw_output = ""
    try:
        payload = evidence.loads(stdout)
    except ValueError as e:
        return DispatchResult(
            surface="MetaAPI", status="ERROR",
            detail=(
                f"Exact deploy report returned invalid JSON (exit "
                f"{proc.returncode}): {e}"
            ),
            duration_seconds=time.monotonic() - t0,
            invocation_command=invocation,
            raw_output=raw_output,
            metadata=base_metadata,
        )

    if not isinstance(payload, dict) or not isinstance(payload.get("result"), dict):
        return DispatchResult(
            surface="MetaAPI", status="ERROR",
            detail=(
                f"Exact deploy report did not contain a structured result "
                f"(exit {proc.returncode})."
            ),
            duration_seconds=time.monotonic() - t0,
            invocation_command=invocation,
            raw_output=raw_output,
            metadata=base_metadata,
        )

    response = payload["result"]
    http_status = response.get("statusCode")
    envelope_status = payload.get("status")
    safe_envelope_status = envelope_status if type(envelope_status) is int else None
    body = response.get("body")
    base_metadata["report_http_status"] = (
        http_status if type(http_status) is int else None
    )
    if (
        proc.returncode != 0
        or type(payload.get("status")) is not int
        or payload.get("status") != 0
        or type(http_status) is not int
        or http_status != 200
        or not isinstance(body, dict)
        or not isinstance(body.get("deployResult"), dict)
    ):
        return DispatchResult(
            surface="MetaAPI", status="ERROR",
            detail=(
                "Exact deploy report transport was not conclusive: "
                f"exit={proc.returncode}, "
                f"envelope_status={safe_envelope_status!r}, "
                f"http_status={base_metadata['report_http_status']!r}; "
                "expected an HTTP 200 JSON deployResult."
            ),
            duration_seconds=time.monotonic() - t0,
            invocation_command=invocation,
            raw_output=raw_output,
            metadata=base_metadata,
        )

    # Preserve the previous private receipt schema, including the full exact
    # deployment result. Never retain transport headers or unrelated fields.
    target_mismatch = _meta_api_target_mismatch(payload, response, target_org, body, body["deployResult"])
    payload = {"status": 0, "result": body["deployResult"]}
    raw_output = json.dumps(payload)
    result = payload["result"]
    reported_job_id = result.get("id")
    evidence_metadata = {
        **base_metadata,
        "reported_job_id": reported_job_id,
        "reported_status": result.get("status"),
        "check_only": result.get("checkOnly"),
    }

    reported_job_identity = _canonical_deploy_job_id(reported_job_id)
    if reported_job_identity is None or reported_job_identity != requested_job_identity:
        return DispatchResult(
            surface="MetaAPI", status="ERROR",
            detail=(
                f"Deploy report evidence mismatch: requested job "
                f"{deploy_job_id!r} could not be confirmed."
            ),
            duration_seconds=time.monotonic() - t0,
            invocation_command=invocation,
            raw_output=raw_output,
            metadata=evidence_metadata,
        )

    if target_mismatch:
        field_name, reported_target = target_mismatch
        return DispatchResult(
            surface="MetaAPI", status="ERROR",
            detail=(
                f"Deploy report target mismatch: requested {target_org!r}, "
                f"but {field_name} did not match."
            ),
            duration_seconds=time.monotonic() - t0,
            invocation_command=invocation,
            raw_output=raw_output,
            metadata={
                **evidence_metadata,
                "reported_target_field": field_name,
                "reported_target": reported_target,
            },
        )

    reported_status = result.get("status")
    normalized_status = (
        reported_status.replace(" ", "").casefold()
        if isinstance(reported_status, str) else ""
    )
    done = result.get("done")
    success = result.get("success")
    check_only = result.get("checkOnly")

    if normalized_status in _META_API_FAILURE_STATUSES or (done is True and success is False):
        return DispatchResult(
            surface="MetaAPI", status="FAIL",
            detail=(
                f"Exact {'validation' if check_only is True else 'deploy'} "
                f"{deploy_job_id} failed."
            ),
            duration_seconds=time.monotonic() - t0,
            invocation_command=invocation,
            raw_output=raw_output,
            metadata=evidence_metadata,
        )

    if done is False or normalized_status in _META_API_PENDING_STATUSES:
        return DispatchResult(
            surface="MetaAPI", status="MANUAL_REQUIRED",
            detail=(
                f"Exact deploy job {deploy_job_id} is not terminal "
                "yet. Rerun this QA check after it completes."
            ),
            duration_seconds=time.monotonic() - t0,
            invocation_command=invocation,
            raw_output=raw_output,
            metadata=evidence_metadata,
        )

    if (
        proc.returncode != 0
        or type(payload.get("status")) is not int
        or payload.get("status") != 0
        or reported_status != "Succeeded"
        or done is not True
        or success is not True
        or not isinstance(check_only, bool)
    ):
        return DispatchResult(
            surface="MetaAPI", status="ERROR",
            detail=(
                "Exact deploy report was not conclusive success evidence: "
                f"exit={proc.returncode}, envelope_status={payload.get('status')!r}, "
                "inspect the status, done, success and checkOnly fields."
            ),
            duration_seconds=time.monotonic() - t0,
            invocation_command=invocation,
            raw_output=raw_output,
            metadata=evidence_metadata,
        )

    (
        reported_components,
        successful_components,
        unsuccessful_components,
        excluded_package_entries,
        component_evidence_error,
    ) = _extract_reported_components(result)
    if component_evidence_error:
        return DispatchResult(
            surface="MetaAPI", status="ERROR",
            detail=(
                "Exact deploy report lacked usable artifact evidence "
                f"(expected={len(expected_components)}, reported=unavailable"
                f"{manifest_hash_detail}): "
                f"{component_evidence_error}."
            ),
            duration_seconds=time.monotonic() - t0,
            invocation_command=invocation,
            raw_output=raw_output,
            metadata={
                **evidence_metadata,
                "reported_component_count": None,
                "matched_component_count": None,
                "missing_component_count": None,
                "excluded_package_xml_count": excluded_package_entries,
            },
        )

    # The helper's non-error contract guarantees these sets are present.
    assert reported_components is not None
    assert successful_components is not None
    assert unsuccessful_components is not None
    matched_components = expected_components & successful_components
    missing_components = expected_components - successful_components
    component_metadata = {
        **evidence_metadata,
        "reported_component_count": len(reported_components),
        "reported_components": sorted(f"{kind}:{name}" for kind, name in reported_components),
        "successful_components": sorted(f"{kind}:{name}" for kind, name in successful_components),
        "missing_components": sorted(f"{kind}:{name}" for kind, name in missing_components),
        "unsuccessful_components": sorted(f"{kind}:{name}" for kind, name in unsuccessful_components),
        "successful_reported_component_count": len(successful_components),
        "unsuccessful_reported_component_count": len(unsuccessful_components),
        "matched_component_count": len(matched_components),
        "missing_component_count": len(missing_components),
        "excluded_package_xml_count": excluded_package_entries,
    }
    if missing_components or unsuccessful_components:
        return DispatchResult(
            surface="MetaAPI", status="FAIL",
            detail=(
                f"Exact deploy job {deploy_job_id} artifact scope did not match "
                f"successful evidence: expected={len(expected_components)}, "
                f"reported={len(reported_components)}, "
                f"matched={len(matched_components)}, "
                f"missing={len(missing_components)}, "
                f"unsuccessful={len(unsuccessful_components)}"
                f"{manifest_hash_detail}."
            ),
            duration_seconds=time.monotonic() - t0,
            invocation_command=invocation,
            raw_output=raw_output,
            metadata=component_metadata,
        )

    component_errors = result.get("numberComponentErrors")
    test_errors = result.get("numberTestErrors")
    if (
        type(component_errors) is not int
        or component_errors < 0
        or type(test_errors) is not int
        or test_errors < 0
    ):
        return DispatchResult(
            surface="MetaAPI", status="ERROR",
            detail=(
                f"Exact deploy job {deploy_job_id} returned malformed error "
                "counts."
            ),
            duration_seconds=time.monotonic() - t0,
            invocation_command=invocation,
            raw_output=raw_output,
            metadata=component_metadata,
        )
    if (
        component_errors > 0
        or test_errors > 0
    ):
        return DispatchResult(
            surface="MetaAPI", status="FAIL",
            detail=(
                f"Exact deploy job {deploy_job_id} reported Succeeded but also "
                f"reported component_errors={component_errors!r}, "
                f"test_errors={test_errors!r}; refusing contradictory PASS evidence."
            ),
            duration_seconds=time.monotonic() - t0,
            invocation_command=invocation,
            raw_output=raw_output,
            metadata=component_metadata,
        )

    if not _consistent_totals(result):
        return DispatchResult(
            surface="MetaAPI", status="ERROR",
            detail="The failure details or totals contradict a completed deployment.",
            duration_seconds=time.monotonic() - t0, invocation_command=invocation,
            raw_output=raw_output, metadata=component_metadata,
        )
    operation = "validation" if check_only else "deployment"
    return DispatchResult(
        surface="MetaAPI", status="PASS",
        detail=(
            f"Exact {operation} {deploy_job_id} reported Succeeded for target "
            f"context {target_org!r}; expected={len(expected_components)}, "
            f"reported={len(reported_components)}, "
            f"matched={len(matched_components)}"
            f"{manifest_hash_detail}."
        ),
        duration_seconds=time.monotonic() - t0,
        invocation_command=invocation,
        raw_output=raw_output,
        metadata={**component_metadata, "operation": operation},
    )


def _run_python(cmd, *, timeout, env=None):
    """The child and the reader of its private pipes must agree even on an ANSI console."""
    child_env = dict(os.environ if env is None else env, PYTHONIOENCODING="utf-8")
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", timeout=timeout, env=child_env)


def dispatch_side_eff(target_org: str, change_description: str) -> DispatchResult:
    """Assess findings in the latest available debug log; never infer deployment coverage."""
    import time
    started = time.monotonic()
    cmd = [sys.executable, "-m", "jsc_loganalyzer.cli", "--target-org", target_org, "--json"]
    invocation = " ".join(cmd)
    try:
        proc = _run_python(cmd, timeout=TIMEOUT_MEDIUM)
    except (OSError, UnicodeError, subprocess.TimeoutExpired) as exc:
        return DispatchResult("Side-Eff", "ERROR", f"Log analysis could not run: {type(exc).__name__}.", duration_seconds=time.monotonic()-started, invocation_command=invocation)
    if proc.returncode != 0:
        try:  # the analyzer's own reason, such as a failed ApexLog query
            reason = evidence.loads(proc.stdout)["error"]
        except (ValueError, KeyError, TypeError):
            reason = ""
        reason = (": the ApexLog query failed" if isinstance(reason, str)
                  and "the ApexLog query failed" in reason else "")
        return DispatchResult("Side-Eff", "ERROR", f"Log analysis unavailable (exit {proc.returncode}){reason}; runtime health remains unknown.", duration_seconds=time.monotonic()-started, invocation_command=invocation)
    try:
        data = evidence.loads(proc.stdout)
        findings, summary = data["findings"], data["summary"]
        if not (isinstance(findings, list) and isinstance(summary, dict)): raise ValueError("shape")
        counts = {f"p{i-1}_count": sum(1 for item in findings if isinstance(item, dict) and type(item.get("severity")) is int and item["severity"] == i) for i in (1,2,3)}
        if not all(isinstance(item, dict) and type(item.get("severity")) is int and item["severity"] in (1,2,3) for item in findings): raise ValueError("finding")
        if not all(type(summary.get(key)) is int and summary[key] == value for key, value in counts.items()): raise ValueError("counts")
        if type(summary.get("total")) is not int or summary["total"] != len(findings): raise ValueError("total")
        if type(data.get("logs_analyzed")) is not int or data["logs_analyzed"] < 0: raise ValueError("coverage")
        # Zero coverage counts only as the analyzer's explicit "the query ran and found no log".
        no_logs = data["logs_analyzed"] == 0
        if no_logs and (data.get("analysis_scope") != "no_logs_found" or findings): raise ValueError("coverage")
        if data.get("error"): raise ValueError("error")
        analyzed = data["logs_analyzed"]
        if analyzed and data.get("analysis_scope") not in ("latest_available_log", "recent_available_logs", "available_logs"):
            raise ValueError("scope")
        for key in ("logs_cut_off", "logs_without_events", "logs_unread"):
            n = data.get(key, 0)
            if type(n) is not int or not 0 <= n <= (analyzed if key == "logs_cut_off" else 0):
                raise ValueError("incomplete logs")
        if "coverage" in data:
            coverage = data["coverage"]
            if (not isinstance(coverage, dict) or coverage.get("not_checked", []) != []
                    or any(type(coverage.get(k)) is not int or coverage[k] != analyzed for k in ("logs", "checked"))):
                raise ValueError("inconsistent coverage")
    except (ValueError, KeyError, TypeError, AssertionError):
        return DispatchResult("Side-Eff", "ERROR", "Analyzer evidence is missing, malformed or inconsistent; runtime health remains unknown.", duration_seconds=time.monotonic()-started, invocation_command=invocation)
    if no_logs:
        return DispatchResult(
            "Side-Eff", "MANUAL_REQUIRED",
            f"No debug log was found in {target_org}, so runtime side effects were not checked. Set a debug-log trace flag for the user who runs the change, reproduce it, then rerun QA, or analyze that log with `torque logs --target-org {target_org} --since <a time just before the reproduction>`.",
            duration_seconds=time.monotonic()-started, invocation_command=invocation,
            metadata={"logs_analyzed": 0, "analysis_scope": "no_logs_found", "change_execution_proven": False},
        )
    status = "FAIL" if counts["p0_count"] or counts["p1_count"] else "PASS"
    if status == "PASS" and data.get("logs_cut_off"):
        return DispatchResult(
            "Side-Eff", "MANUAL_REQUIRED",
            f"The debug log from {target_org} is cut off, and the part that is there shows no P0 or P1 finding: the rest was not checked. Lower the log levels of the trace flag, reproduce the change, then rerun QA.",
            duration_seconds=time.monotonic()-started, invocation_command=invocation,
            metadata={"logs_analyzed": data["logs_analyzed"], "logs_cut_off": data["logs_cut_off"], "analysis_scope": data.get("analysis_scope", "available_logs"), "findings_summary": summary, "change_execution_proven": False},
        )
    return DispatchResult(
        "Side-Eff", status,
        f"Analyzed {data['logs_analyzed']} available log(s): P0={counts['p0_count']}, P1={counts['p1_count']}, P2={counts['p2_count']}. This covers the available logs only; it does not prove the change executed or that unlogged effects are absent.",
        duration_seconds=time.monotonic()-started, invocation_command=invocation,
        metadata={"logs_analyzed": data["logs_analyzed"], "analysis_scope": data.get("analysis_scope", "available_logs"), "findings_summary": summary, "change_execution_proven": False},
    )

def dispatch_parity(target_org: str, change_description: str) -> DispatchResult:
    """Run an explicitly supplied client parity adapter and baseline org."""
    import time
    from pathlib import Path
    started = time.monotonic()
    adapter = os.environ.get("TORQUE_PARITY_SCRIPT")
    source_org = os.environ.get("TORQUE_BASELINE_ORG")
    if not adapter or not source_org:
        return DispatchResult("Parity", "MANUAL_REQUIRED", "Configure this client's config/parity.json with script and baseline_org for comparison (direct package callers may set TORQUE_PARITY_SCRIPT and TORQUE_BASELINE_ORG), or compare the stated fields manually.")
    try:
        path = Path(adapter).expanduser().resolve()
        if "TORQUE_WORKSPACE" in os.environ or os.environ.get("JSC_ROOT"):
            config = workspace_root() / "config"
            if not path.is_relative_to(config):
                return DispatchResult("Parity", "ERROR", "Configured parity adapter must remain beneath the selected client's config directory.")
        if not path.is_file():
            return DispatchResult("Parity", "ERROR", "Configured parity adapter does not exist.")
        cmd = [sys.executable, str(path), "--source-org", source_org, "--fresh-org", target_org]
        proc = _run_python(cmd, timeout=TIMEOUT_LONG)
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired):
        return DispatchResult("Parity", "ERROR", "Could not run the configured parity adapter.")
    return DispatchResult("Parity", "PASS" if proc.returncode == 0 else "FAIL", "Configured parity adapter completed; scope is defined by that adapter.", duration_seconds=time.monotonic()-started, invocation_command=" ".join(cmd))


# The client scope every `torque browser` command takes, as the recipes write it.
SCOPE_WORDS = "--workspace <workspace> --client <client>"


def host_tab_steps(target_org: str, change_description: str) -> str:
    """How an agent walks a change in the host's browser tab, whatever the host and its
    browser tool are. The tab is signed in through `torque browser login`: no password,
    and the Salesforce sign-in address never reaches the session."""
    return (
        "For a journey without a flow, drive the host's browser tab turn by turn:\n"
        f"  1. Run `torque browser login --target-org {target_org} {SCOPE_WORDS}`; it prints a local "
        "address and waits\n"
        "  2. Navigate the tab to that address with the host's browser tool (do not fetch it), wait for the "
        "org to load and confirm the signed-in user\n"
        f"  3. Walk through: {change_description[:200]}\n"
        "  4. Take screenshots at key steps; read back side effects with a query."
    )


def _discover_available_flows(browser_tests_dir, library_dir) -> list[str]:
    """Authoritative flow-name discovery for the browser-test library (A3).

    Uses jsc_browser_tests.suite.discover_flows() which recursively imports
    library/ + library/flows/** + library/flows/crud/** and derives names from
    each module's FLOW.spec.name. This catches the 20+ flows nested under
    library/flows/** that a non-recursive top-level `library_dir.glob("*.py")`
    silently misses.

    The browser_tests package dir is inserted on sys.path (R2-7) — NOT
    jsc_common's path; discover_flows lives in jsc_browser_tests.suite.

    Falls back to the OLD top-level glob WITH a logged caveat if the import
    fails (e.g. Playwright deps absent in the current env). The fallback name
    set is a strict subset of the authoritative one, so callers degrade
    gracefully rather than crashing.
    """
    import sys as _sys
    bt = str(browser_tests_dir)
    if bt not in _sys.path:
        _sys.path.insert(0, bt)
    try:
        from jsc_browser_tests.suite import discover_flows
        return sorted(f.spec.name for f in discover_flows())
    except Exception as e:  # ImportError (Playwright absent) or any discovery error
        import logging
        logging.getLogger(__name__).warning(
            "Funct-Pl/Multi-Prof: suite.discover_flows() unavailable (%s); "
            "falling back to non-recursive top-level glob — nested "
            "library/flows/** flows will NOT be discovered.", e,
        )
        return sorted(
            p.stem for p in library_dir.glob("*.py") if p.stem != "__init__"
        )


_IDENTITY_KEYS = ("org_id_18", "org_verified_by", "admin_before", "admin_username", "user_after_login_as",
                  "admin_restored", "restored", "status")


def _browser_status(code, cells, flow, target, multi):
    if code in (3, 4) or any(isinstance(item, dict) and item.get("status") == "FAIL" for item in cells):
        return "FAIL"
    if code or not cells:
        return "ERROR"
    profiles, admins = set(), set()
    for item in cells:
        if not isinstance(item, dict) or item.get("flow") != flow or item.get("target_org") != target:
            return "ERROR"
        if item.get("status") == "NOT_APPLICABLE":
            continue
        profile, steps, identity = item.get("profile"), item.get("steps"), item.get("identity")
        if (not isinstance(profile, str) or not profile.strip() or item.get("status") not in ("PASS", "WARN")
                or not isinstance(steps, list) or not steps or not isinstance(identity, dict)
                or not all(isinstance(s, dict) and s.get("status") in ("PASS", "WARN", "NOT_APPLICABLE") for s in steps)
                or not any(s["status"] in ("PASS", "WARN") for s in steps)):
            return "ERROR"
        org, admin = identity.get("org_id_18"), identity.get("admin_before")
        if (not isinstance(org, str) or not re.fullmatch(r"00D[A-Za-z0-9]{15}", org)
                or not isinstance(admin, str) or not re.fullmatch(r"005[A-Za-z0-9]{12}(?:[A-Za-z0-9]{3})?", admin)
                or identity.get("org_verified_by") != "username"):
            return "ERROR"
        admins.add((org, admin[:15]))
        profiles.add(profile)
        if profile == "admin":
            if identity.get("status") != "OBSERVED":
                return "ERROR"
        else:
            user, restored = identity.get("user_after_login_as"), identity.get("admin_restored")
            if (identity.get("status") != "MATCHED" or identity.get("restored") is not True
                    or not isinstance(user, str) or not re.fullmatch(r"005[A-Za-z0-9]{12}(?:[A-Za-z0-9]{3})?", user)
                    or user[:15] == admin[:15] or not isinstance(restored, str) or restored[:15] != admin[:15]):
                return "ERROR"
    if len(admins) != 1 or "admin" not in profiles or bool(profiles - {"admin"}) != multi:
        return "ERROR"
    return "PASS"


def _browser_evidence(proc, flow, target, multi):
    """Keep the identity report only. Browser steps and errors may contain client data."""
    from jsc_browser_tests.diagnostics import redact
    try:
        cells = evidence.loads(proc.stdout)
    except ValueError:
        cells = None
    if not isinstance(cells, list):
        return [], ["identity: not reported (the browser route printed no results)"], "ERROR"
    identities, lines = [], []
    for item in cells:
        if not isinstance(item, dict):
            continue
        found = item.get("identity") if isinstance(item.get("identity"), dict) else {}
        entry = redact({"flow": item.get("flow"), "profile": item.get("profile"), "cell_status": item.get("status"),
                        **{key: found.get(key) for key in _IDENTITY_KEYS}})
        identities.append(entry)
        verified = " (verified by username)" if entry["org_verified_by"] == "username" else " (not verified)"
        lines.append(
            f"identity {entry['profile']}: org {entry['org_id_18']}{verified}, admin before "
            f"{entry['admin_before']} ({entry['admin_username']}), user after Login As "
            f"{entry['user_after_login_as']}, admin restored {entry['admin_restored']}, "
            f"restored {entry['restored']}, status {entry['status']}")
    status = _browser_status(proc.returncode, cells, flow, target, multi)
    if status == "ERROR":
        lines.append("The browser did not confirm complete results for this flow, org and profile selection.")
    return identities, lines or ["identity: not reported (no browser cells)"], status


def dispatch_funct_pl(target_org: str, change_description: str) -> DispatchResult:
    """Funct-Pl surface: invoke browser_tests CLI if a library flow matches; else manual guidance.

    Phase 1B integration: the `change_description` is matched against available
    library flow names (whole names). If exactly one matches, invoke
    `jsc-browser-tests browser <flow> --target-org <org>`. Otherwise emit
    manual guidance with the available flows listed.
    """
    import time
    from pathlib import Path
    t0 = time.monotonic()

    # Find packages/browser_tests/
    repo_root = workspace_root()
    browser_tests_dir = Path(__import__("jsc_browser_tests").__file__).resolve().parent.parent
    if not browser_tests_dir.exists():
        return DispatchResult(
            surface="Funct-Pl", status="MANUAL_REQUIRED",
            detail=(
                "packages/browser_tests/ not found. Manual: walk the affected feature "
                f"on {target_org} in the browser and verify the requested change."
            ),
            invocation_command="(manual)",
        )

    library_dir = browser_tests_dir / "jsc_browser_tests" / "library"
    available_flows = _discover_available_flows(browser_tests_dir, library_dir)

    desc_lower = change_description.lower()
    matched = [f for f in available_flows if re.search(r"(?<![\w-])" + re.escape(f.lower()) + r"(?![\w-])", desc_lower)]

    if len(matched) != 1:
        return DispatchResult(
            surface="Funct-Pl", status="MANUAL_REQUIRED",
            detail=(
                f"No unique library flow matched description "
                f"(matched={matched!r}). Available: {available_flows}.\n"
                f"To run a flow: torque browser browser <flow> --target-org {target_org} {SCOPE_WORDS}\n"
                + host_tab_steps(target_org, change_description)
            ),
            duration_seconds=time.monotonic() - t0,
            invocation_command="(manual)",
            metadata={"available_flows": available_flows, "matched": matched},
        )

    flow_name = matched[0]
    cmd = [
        sys.executable, "-m", "jsc_browser_tests.cli",
        "browser", flow_name, "--target-org", target_org, "--json",
    ]
    env_setup = f"PYTHONPATH={browser_tests_dir} "
    try:
        import os
        env = os.environ.copy()
        env["PYTHONPATH"] = os.pathsep.join(filter(None, (str(browser_tests_dir), env.get("PYTHONPATH"))))
        proc = _run_python(cmd, timeout=TIMEOUT_LONG, env=env)
    except (subprocess.TimeoutExpired, OSError, UnicodeError):
        return DispatchResult(
            surface="Funct-Pl", status="ERROR",
            detail="The browser run could not start or finish.",
            duration_seconds=time.monotonic() - t0,
            invocation_command=env_setup + " ".join(cmd),
        )
    identities, lines, status = _browser_evidence(proc, flow_name, target_org, False)
    return DispatchResult(
        surface="Funct-Pl", status=status,
        detail="\n".join([f"jsc-browser-tests browser {flow_name} exit {proc.returncode}", *lines]),
        duration_seconds=time.monotonic() - t0,
        invocation_command=env_setup + " ".join(cmd),
        metadata={"flow_name": flow_name, "identity": identities},
    )


def dispatch_funct_mcp(target_org: str, change_description: str) -> DispatchResult:
    """Funct-MCP surface: the agent drives the host's browser tab turn by turn, with
    whatever browser tool the host provides. The steps name no host and no tool family."""
    return DispatchResult(
        surface="Funct-MCP", status="MANUAL_REQUIRED",
        detail=host_tab_steps(target_org, change_description),
        invocation_command="(agent-driven host browser tab; sign-in: torque browser login)",
    )


def dispatch_multi_prof(target_org: str, change_description: str) -> DispatchResult:
    """Multi-Prof surface: invoke browser_tests multiprofile if a library flow matches."""
    import time
    from pathlib import Path
    t0 = time.monotonic()

    repo_root = workspace_root()
    browser_tests_dir = Path(__import__("jsc_browser_tests").__file__).resolve().parent.parent
    library_dir = browser_tests_dir / "jsc_browser_tests" / "library"
    if not library_dir.exists():
        return DispatchResult(
            surface="Multi-Prof", status="MANUAL_REQUIRED",
            detail=(
                "packages/browser_tests/ not found. Manual checklist:\n"
                f"  1. Verify test-users.json seed exists: <selected-client>/config/test-users.json\n"
                f"  2. As each intended user: walk the feature, verify field and record access\n"
                f"  3. Confirm the signed-in user in the page before each walk; an unconfirmed user is not coverage\n"
                f"  4. To change user, sign in again; do not click \"Log out as\" (it can end the whole session)"
            ),
            invocation_command="(manual)",
        )

    available_flows = _discover_available_flows(browser_tests_dir, library_dir)
    desc_lower = change_description.lower()
    matched = [f for f in available_flows if re.search(r"(?<![\w-])" + re.escape(f.lower()) + r"(?![\w-])", desc_lower)]
    if len(matched) != 1:
        return DispatchResult(
            surface="Multi-Prof", status="MANUAL_REQUIRED",
            detail=(
                f"No unique library flow matched (matched={matched!r}). "
                f"Available: {available_flows}.\n"
                f"To run a flow as every user in the test-user seed: torque browser multiprofile <flow> "
                f"--target-org {target_org} {SCOPE_WORDS}\n"
                f"For one user in the host's browser tab: torque browser login --target-org {target_org} "
                f"--as-alias <alias authorized as that user> {SCOPE_WORDS} (or --as-user <username> for Log in as); "
                "confirm the signed-in user in the page before the walk."
            ),
            duration_seconds=time.monotonic() - t0,
            invocation_command="(manual)",
            metadata={"available_flows": available_flows, "matched": matched},
        )

    flow_name = matched[0]
    cmd = [
        sys.executable, "-m", "jsc_browser_tests.cli",
        "multiprofile", flow_name, "--target-org", target_org, "--json",
    ]
    env_setup = f"PYTHONPATH={browser_tests_dir} "
    try:
        import os
        env = os.environ.copy()
        env["PYTHONPATH"] = os.pathsep.join(filter(None, (str(browser_tests_dir), env.get("PYTHONPATH"))))
        proc = _run_python(cmd, timeout=TIMEOUT_LONG, env=env)
    except (subprocess.TimeoutExpired, OSError, UnicodeError):
        return DispatchResult(
            surface="Multi-Prof", status="ERROR",
            detail="The browser profile run could not start or finish.",
            duration_seconds=time.monotonic() - t0,
            invocation_command=env_setup + " ".join(cmd),
        )
    identities, lines, status = _browser_evidence(proc, flow_name, target_org, True)
    return DispatchResult(
        surface="Multi-Prof", status=status,
        detail="\n".join([f"jsc-browser-tests multiprofile {flow_name} exit {proc.returncode}", *lines]),
        duration_seconds=time.monotonic() - t0,
        invocation_command=env_setup + " ".join(cmd),
        metadata={"flow_name": flow_name, "identity": identities},
    )


def dispatch_adv_probe(target_org: str, change_description: str) -> DispatchResult:
    """Adv-Probe: jsc_probes adversarial Apex static synthesis.

    Invokes packages/adversarial_probes/jsc_probes apex CLI against any .cls
    paths mentioned in the change_description. .trigger paths are filtered out
    and surfaced as dropped (jsc_probes does not yet support trigger-aware
    synthesis per R1-Codex-007). If no .cls paths matched, emits MANUAL_REQUIRED
    instead of probing the whole repo (which would be expensive).
    """
    import re
    import time
    from pathlib import Path
    t0 = time.monotonic()
    repo_root = workspace_root()
    probes_dir = Path(__import__("jsc_probes").__file__).resolve().parent.parent
    if not probes_dir.exists():
        return DispatchResult(
            surface="Adv-Probe", status="MANUAL_REQUIRED",
            detail="packages/adversarial_probes/ not found.",
            invocation_command="(manual)",
        )

    # Extract any path-like tokens from the change description that look like apex files
    # R1 Codex-007: triggers handled wrong by jsc_probes — filter to .cls only for honesty
    source_path = re.compile(
        r'"([^"\n]+\.(?:cls|trigger))"|'
        r"'([^'\n]+\.(?:cls|trigger))'|"
        r"`([^`\n]+\.(?:cls|trigger))`|"
        r"""([^\s"'`]+\.(?:cls|trigger)\b)""", re.IGNORECASE
    )
    raw_paths = [match[1] or match[2] or match[3] or match[4] for match in source_path.finditer(change_description)]
    trigger_paths_dropped = [p for p in raw_paths if p.lower().endswith(".trigger")]
    raw_paths = [p for p in raw_paths if p.lower().endswith(".cls")]
    # Per audit codex-R3-P1-10: strip Markdown / quote punctuation from token edges
    _STRIP = "`'\"<>()[]{},;:"
    def _clean(p: str) -> str:
        return p.strip(_STRIP)
    def _resolve(p: str) -> Path:
        path = Path(p)
        return path if path.is_absolute() else (repo_root / path)

    cleaned_paths = [_clean(p) for p in raw_paths]
    # R2 claude-P2-2: de-duplicate paths to prevent same-stem collision when
    # operator mentions the same file twice in the change description
    seen_paths: set[str] = set()
    existing_paths: list[str] = []
    for p in cleaned_paths:
        if not p:
            continue
        resolved = _resolve(p)
        if not resolved.exists():
            continue
        rstr = str(resolved.resolve())
        if rstr in seen_paths:
            continue
        seen_paths.add(rstr)
        existing_paths.append(rstr)
    dropped_paths = [p for p in cleaned_paths if not (p and _resolve(p).exists())]
    # Surface trigger-dropped paths so operator sees them
    for tp in trigger_paths_dropped:
        dropped_paths.append(f"{tp} (.trigger not yet supported — jsc_probes treats trigger as class; see R1-Codex-007)")

    if not existing_paths:
        # R2 gemini-P1-03: include --output flag so manual run doesn't write into codebase/
        detail = (
            "No existing .cls paths detected in change description.\n"
            f"  Raw matches: {raw_paths}\n"
            f"  Dropped (not found relative to repo root or as absolute paths): {dropped_paths}\n"
            f"To probe, include paths to existing apex files. Manual run:\n"
            "  torque probes --target-class <path/to/file.cls> --output <private-output-directory>"
        )
        return DispatchResult(
            surface="Adv-Probe", status="MANUAL_REQUIRED",
            detail=detail,
            duration_seconds=time.monotonic() - t0,
            invocation_command="(manual — provide existing apex paths)",
            metadata={"raw_paths": raw_paths, "dropped_paths": dropped_paths},
        )

    # R1 Codex-003: env var coercion — bad value → ERROR, not crash
    def _int_env(name: str, default: int, min_val: int = 1) -> tuple[int | None, str]:
        raw = os.environ.get(name)
        if raw is None or raw == "":
            return default, ""
        try:
            v = int(raw)
        except ValueError:
            return None, f"{name}={raw!r} is not a valid integer"
        if v < min_val:
            return None, f"{name}={v} is below minimum ({min_val}); set to at least {min_val} or unset to use default"
        return v, ""

    MAX_PROBE_FILES, err1 = _int_env("JSC_QA_ADV_PROBE_MAX_FILES", default=10, min_val=1)
    GLOBAL_PROBE_BUDGET_S, err2 = _int_env("JSC_QA_ADV_PROBE_BUDGET_S", default=300, min_val=10)
    if err1 or err2:
        return DispatchResult(
            surface="Adv-Probe", status="ERROR",
            detail=f"env var validation failed: {err1 or ''} {err2 or ''}".strip(),
            duration_seconds=time.monotonic() - t0,
            invocation_command="(env var invalid)",
        )

    total_identified = len(existing_paths)
    if len(existing_paths) > MAX_PROBE_FILES:
        truncated = existing_paths[MAX_PROBE_FILES:]
        for t in truncated:
            dropped_paths.append(f"{t} (over MAX_PROBE_FILES={MAX_PROBE_FILES})")
        existing_paths = existing_paths[:MAX_PROBE_FILES]
    probe_deadline = time.monotonic() + GLOBAL_PROBE_BUDGET_S
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join(filter(None, (str(probes_dir), env.get("PYTHONPATH"))))
    env_setup = f"PYTHONPATH={probes_dir} "

    # Use a fresh default directory; an explicit directory remains the caller's
    # choice. The generator preserves existing edits without legacy source shields.
    import tempfile as _tempfile
    import uuid as _uuid
    operator_out = os.environ.get("JSC_QA_ADV_PROBE_OUT")
    if operator_out:
        requested = Path(operator_out)
        if is_link(requested):
            return DispatchResult("Adv-Probe", "ERROR", "Choose a direct output directory.")
        probe_output_dir = requested.resolve()
        if probe_output_dir.exists() and not probe_output_dir.is_dir():
            return DispatchResult(
                surface="Adv-Probe", status="ERROR",
                detail=f"JSC_QA_ADV_PROBE_OUT={operator_out!r} exists but is not a directory",
                duration_seconds=time.monotonic() - t0,
                invocation_command="(output path is file, not dir)",
            )
    else:
        # Per-dispatch uuid subdir prevents cross-dispatch overwrite (R1-CONSENSUS-1)
        # Windows TEMP may be the 8.3 spelling of an ordinary directory.
        probe_output_dir = Path(_tempfile.gettempdir()).resolve() / f"jsc-probes-out-{_uuid.uuid4().hex[:12]}"
    try:
        probe_output_dir.mkdir(parents=True, exist_ok=bool(operator_out), mode=0o700)
    except OSError as e:
        return DispatchResult(
            surface="Adv-Probe", status="ERROR",
            detail=f"failed to create output dir {probe_output_dir}: {e}",
            duration_seconds=time.monotonic() - t0,
            invocation_command="(mkdir failed)",
        )

    overall_exit = 0
    probed_count = 0
    generated_files: list[str] = []  # closes R1-CONSENSUS-1 reporting gap
    for ap in existing_paths:
        remaining_budget = probe_deadline - time.monotonic()
        if remaining_budget <= 5:
            dropped_paths.append(ap + " (budget exhausted)")
            continue
        per_file_timeout = min(TIMEOUT_MEDIUM, int(remaining_budget))
        # R1-CONSENSUS-1: include per-file source hash in output dir to prevent
        # same-stem collision (e.g. two `Foo.cls` from different paths)
        import hashlib as _hashlib
        per_file_hash = _hashlib.sha256(ap.encode()).hexdigest()[:8]
        per_file_out = probe_output_dir / f"hash-{per_file_hash}"
        try:
            if per_file_out.is_symlink() or per_file_out.resolve() != per_file_out:
                return DispatchResult("Adv-Probe", "ERROR", "Draft directory is linked. Choose a direct output directory.")
            per_file_out.mkdir(parents=True, exist_ok=True, mode=0o700)
            existing = set(per_file_out.iterdir())
        except OSError as e:
            # R2 codex-001: classify as ERROR DispatchResult rather than crash —
            # JSC_QA_ADV_PROBE_OUT may be writable for the parent but read-only
            # for new subdirs (mode 0o500), or filesystem-full, etc.
            return DispatchResult(
                surface="Adv-Probe", status="ERROR",
                detail=(
                    f"per-file output dir mkdir failed for {ap}: {e} "
                    f"(JSC_QA_ADV_PROBE_OUT={probe_output_dir} is not writable for new subdirs)"
                ),
                duration_seconds=time.monotonic() - t0,
                invocation_command="(per-file mkdir failed)",
            )
        cmd = [sys.executable, "-m", "jsc_probes.cli",
               "--target-class", ap,
               "--output", str(per_file_out)]
        try:
            proc = _run_python(cmd, timeout=per_file_timeout, env=env)
            if proc.returncode != 0:
                overall_exit = proc.returncode
            probed_count += 1
            # Track generated files for reporting
            if proc.returncode == 0 and per_file_out.resolve() == per_file_out:
                created = set(per_file_out.iterdir()) - existing
                drafts = [p for p in created if p.name.endswith("AdversarialTest.cls")]
                if len(drafts) == 1:
                    draft = drafts[0]
                    pair = (draft, draft.with_name(draft.name + "-meta.xml"))
                    if all(p in created and not p.is_symlink() and p.is_file() and p.stat().st_size for p in pair):
                        generated_files.append(str(draft))
        except (subprocess.TimeoutExpired, OSError, UnicodeError, RuntimeError):
            return DispatchResult(
                surface="Adv-Probe", status="ERROR",
                detail="Draft generation or its output check could not finish.",
                duration_seconds=time.monotonic() - t0,
                invocation_command=env_setup + " ".join(cmd),
            )

    # R1 Codex-001 + 002: status semantics — probed_count==0 with eligible_paths>0
    # means coverage gap (budget exhausted OR MAX_FILES truncated everything).
    if probed_count == 0 and len(existing_paths) > 0:
        return DispatchResult(
            surface="Adv-Probe", status="ERROR",
            detail=(
                f"Zero files probed despite {len(existing_paths)} eligible — "
                f"likely budget exhaustion (JSC_QA_ADV_PROBE_BUDGET_S={GLOBAL_PROBE_BUDGET_S}) "
                f"or filename truncation. Raise the budget or run jsc_probes.cli manually."
            ),
            duration_seconds=time.monotonic() - t0,
            invocation_command="(coverage gap — zero files probed)",
            metadata={
                "apex_paths": existing_paths,
                "dropped_paths": dropped_paths,
                "probed_count": probed_count,
                "eligible_count": len(existing_paths),
            },
        )

    # Artifact preparation is useful output, not verification. Even complete
    # generation has neither compiled nor executed the generated assertions.
    status = "MANUAL_REQUIRED" if overall_exit == 0 else "FAIL"
    if overall_exit == 0 and (
        len(generated_files) != probed_count
        or any(not Path(path + "-meta.xml").is_file() for path in generated_files)
    ):
        status = "ERROR"
    coverage_str = f"{probed_count} of {len(existing_paths)} eligible (of {total_identified} identified)"
    # R2 gemini-P0: success detail MUST surface "operator must deploy + run" caveat
    # so operator doesn't assume tests ran live in an org.
    # R2 gemini-P1-02: detail MUST include probe_output_dir so operator knows where
    # the generated AdversarialTest.cls files landed.
    detail = (
        f"jsc_probes.cli probed {coverage_str}; aggregate exit {overall_exit}. "
        f"GENERATED ONLY — {len(generated_files)} editable *AdversarialTest.cls "
        f"draft(s) at {probe_output_dir}. Review unsupported cases and replace each DRAFT "
        "assertion with a business expectation, then compile/run only the intended "
        "tests in the explicitly selected authorized org. Nothing was compiled or executed."
    )
    if total_identified > MAX_PROBE_FILES:
        detail += f" — WARNING: only first {MAX_PROBE_FILES} of {total_identified} files probed (raise via JSC_QA_ADV_PROBE_MAX_FILES)"
    if dropped_paths:
        detail += f" — dropped: {dropped_paths}"
    return DispatchResult(
        surface="Adv-Probe", status=status,
        detail=detail,
        duration_seconds=time.monotonic() - t0,
        invocation_command=env_setup + f"python3 -m jsc_probes.cli --target-class <each of {len(existing_paths)} files>",
        metadata={
            "apex_paths": existing_paths,
            "dropped_paths": dropped_paths,
            "probed_count": probed_count,
            "eligible_count": len(existing_paths),
            "probe_output_dir": str(probe_output_dir),
            "generated_files": generated_files,
            "generated": bool(generated_files),
            "compiled": False,
            "executed": False,
            "identified_count": total_identified,
            "generated_count": len(generated_files),
            "dropped_count": len(dropped_paths),
        },
    )


def dispatch_hook_gate(target_org: str, change_description: str) -> DispatchResult:
    """Legacy surface retained without claiming uninstalled hooks executed."""
    return DispatchResult("Hook-Gate", "DEFERRED", "Torque does not install global command hooks. Review the selected workflow's actual checks; this surface is not evidence of validation.")


def dispatch_taa(target_org: str, change_description: str) -> DispatchResult:
    """TAA: emit guidance — operator must explicitly invoke."""
    return DispatchResult(
        surface="TAA", status="MANUAL_REQUIRED",
        detail=(
            "TAA is costly (three model reviews and a synthesis).\n"
            "Reserve it for changes to behavioral rules and for release gates.\n"
            "Torque ships no runner for it: dispatch the reviews by hand when the consultant asks."
        ),
        invocation_command="(operator-explicit)",
    )


def dispatch_hostile_qa(target_org: str, change_description: str) -> DispatchResult:
    """Hostile-QA: emit guidance — operator must explicitly invoke (per Gemini-R1-P0-1)."""
    return DispatchResult(
        surface="Hostile-QA", status="MANUAL_REQUIRED",
        detail=(
            "Hostile-QA is costly (a subagent review). Run it only when the operator asks.\n"
            "Never dispatch it automatically on a QA failure.\n"
            "To invoke: dispatch the hostile-qa-auditor subagent via Agent tool with a "
            "specific brief about the change."
        ),
        invocation_command="(operator-explicit subagent dispatch)",
    )


_TARGET_ORG_RE = __import__("re").compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
# B1: the default prod-detect heuristic + its precedence now live in
# jsc_common.org_classify (policy="dispatcher_alias_first"). The former
# _DEFAULT_PROD_ALIAS_RE (\b(prod|production|live)\b, word-boundary to avoid
# false-positives on sf-nonprod / sf-preprod / sf-prodcopy) moved there.
# Operator overrides remain JSC_PROD_ORG_PATTERN / JSC_PROD_ALIASES per
# hooks-discipline.md; NO hardcoded client aliases in framework code
# (privacy-and-logging.md). Closes R2-CONSENSUS-1.
PROVIDER_NOTE = "\n\nNo model review ran. Use an approved environment for manual review."
CLAUDE_ONLY_CAVEAT = PROVIDER_NOTE  # compatibility for callers importing the earlier name


def _validate_target_org(target_org: str) -> str | None:
    """Return error string if target_org is unsafe; None if OK.

    Closes R1 CONSENSUS-4: target_org was interpolated into Path with no
    sanitization — absolute paths and `..` could escape qa_root.
    """
    if not target_org or not isinstance(target_org, str):
        return "target_org must be a non-empty string"
    if not _TARGET_ORG_RE.match(target_org):
        return (
            f"target_org {target_org!r} is not a valid Salesforce alias "
            f"(must match ^[A-Za-z0-9._-]+$)"
        )
    return None


def _live_org_is_production(target_org: str) -> bool | None:
    """Authoritative live classification via org_detect.resolve_org
    (`sf org display`). True=production, False=sandbox, None=unresolvable or
    skipped (JSC_VISION_SKIP_LIVE_ORG_DETECT=1).

    Retained as a module-level seam (B1): the live probe body now lives in
    jsc_common (LAZY import — keeps the STRING-ONLY hooks off jsc_revert), but
    `_is_production_alias` injects THIS function as jsc_common's `live_resolver`
    so it stays cheap to monkeypatch in unit tests.
    """
    if os.environ.get("JSC_VISION_SKIP_LIVE_ORG_DETECT") == "1":
        return None
    try:
        import sys as _sys
        _revert = os.path.join(
            os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
            "revert",
        )
        if _revert not in _sys.path:
            _sys.path.insert(0, _revert)
        from jsc_revert import org_detect as _od  # type: ignore
        info = _od.resolve_org(target_org)
    except Exception:
        return None
    if info is None:
        return None
    if info.detected_org_type == "production":
        return True
    # 'developer' is non-production (added 2026-07-28 with the classifier
    # unification). Omitting it here would fail closed to production severity
    # for every Developer Edition org, which is the bug being fixed.
    if info.detected_org_type in ("sandbox", "developer"):
        return False
    return None


def _is_production_alias(target_org: str) -> bool:
    """Resolve the Vision PII target from authoritative org identity.

    Aliases and legacy trust environment variables cannot prove an org is
    nonproduction. Unknown or incomplete live identity is production-like.
    The policy name is retained for compatibility with the shared classifier.
    """
    return is_production_target(
        target_org,
        policy="dispatcher_alias_first",
        live_resolver=_live_org_is_production,
    )


def _vision_manifest_inventory(target_org: str):
    """Read the newest target-scoped manifest and its explicit screenshots.

    Only the selected client's state is considered. Both the current encoded
    target directory and the original alias directory are supported, but both
    require a manifest that explicitly names the exact requested target. A
    newer empty, invalid, or incomplete run never falls back to older evidence.
    """
    import hashlib
    from pathlib import Path
    from jsc_browser_tests.diagnostics import artifact_child, artifact_component

    qa_base = state_dir("qa-tests").resolve()
    scope = workspace_root().resolve()
    if not qa_base.is_relative_to(scope):
        raise ValueError("Browser evidence path escapes the selected client")
    def unreadable(error):
        raise error

    manifests = []
    run_dirs = set()
    # The writer shortens the folder name when the workspace path is long (Windows).
    names = (artifact_child(qa_base, target_org).name, artifact_component(target_org), target_org)
    for label in dict.fromkeys(names):
        target_root = qa_base / label
        if target_root.is_symlink():
            raise ValueError("Browser target evidence directory must not be a symlink")
        if not target_root.exists():
            continue
        if not target_root.is_dir() or not target_root.resolve().is_relative_to(qa_base):
            raise ValueError("Browser target evidence directory escapes the selected client")
        for directory, dirs, files in os.walk(target_root, followlinks=False, onerror=unreadable):
            current = Path(directory)
            if current == target_root:
                run_dirs.update(current / name for name in dirs)
            if any((current / name).is_symlink() or (current / name).resolve() != current / name for name in dirs):
                raise ValueError("Browser run evidence directory must not be a symlink")
            for filename in ("manifest.json", "run-manifest.json"):
                if filename not in files:
                    continue
                candidate = current / filename
                if candidate.is_symlink() or not candidate.resolve().is_relative_to(target_root.resolve()):
                    raise ValueError("Browser manifest escapes its target directory")
                manifests.append(candidate)
    if not manifests:
        return None, {}, []
    manifest_path = max(manifests, key=lambda path: (path.stat().st_mtime_ns, str(path)))
    finished = manifest_path.stat().st_mtime_ns
    if any(folder.stat().st_mtime_ns >= finished and not any(m.is_relative_to(folder) for m in manifests)
           for folder in run_dirs if not folder.is_relative_to(manifest_path.parent)):
        raise ValueError("A newer browser run lacks a manifest. Complete or repeat the run before review.")
    raw = manifest_path.read_bytes()
    payload = evidence.loads(raw)
    if not isinstance(payload, dict) or payload.get("target_org") != target_org:
        raise ValueError("Latest browser manifest does not identify the exact requested target; rerun browser capture")
    # Current suite schema uses cells; original browser CLI used results.
    cells = payload.get("cells", payload.get("results"))
    if not isinstance(cells, list):
        raise ValueError("Latest browser manifest has no structured cells/results list")
    run_root = manifest_path.parent.resolve()
    screenshots = []
    seen = {}
    for cell in cells:
        if not isinstance(cell, dict):
            raise ValueError("Latest browser manifest contains an invalid cell")
        if cell.get("target_org", target_org) != target_org:
            raise ValueError("Browser manifest mixes target orgs")
        flow = cell.get("flow", cell.get("flow_name"))
        profile = cell.get("profile")
        # A flow can run several variations for one profile; each is its own cell.
        variation = cell.get("variation") if isinstance(cell.get("variation"), str) else ""
        steps = cell.get("steps", [])
        if not isinstance(steps, list):
            raise ValueError("Browser manifest contains invalid steps")
        for step in steps:
            if not isinstance(step, dict):
                raise ValueError("Browser manifest contains an invalid step")
            if "screenshot_path" in step and "screenshot" in step and step["screenshot_path"] != step["screenshot"]:
                raise ValueError("Browser step has contradictory screenshot paths")
            reference = step.get("screenshot_path", step.get("screenshot"))
            if reference is None or reference == "":
                continue
            if not isinstance(reference, str):
                raise ValueError("Browser screenshot reference must be a path")
            if not isinstance(flow, str) or not flow.strip() or not isinstance(profile, str) or not profile.strip():
                raise ValueError("Browser screenshot lacks manifest flow/profile context")
            step_name = step.get("step_name", step.get("step", step.get("name", "unknown")))
            if not isinstance(step_name, str) or not step_name.strip():
                raise ValueError("Browser screenshot step name is invalid")
            source = Path(reference)
            if not source.is_absolute():
                source = run_root / source
            resolved = source.resolve()
            if (source.is_symlink() or not resolved.is_relative_to(run_root)
                    or not resolved.is_relative_to(qa_base)
                    or not resolved.is_file() or resolved.suffix.lower() != ".png"):
                raise ValueError("Browser screenshot is missing or outside its selected run")
            context = (flow, profile, step_name, variation)
            if resolved in seen:
                if seen[resolved] != context:
                    # One file claimed by two cells is one cell's evidence overwritten by
                    # the other's: report it, do not review it as either.
                    raise ValueError("Browser screenshot has conflicting manifest flow/variation/profile/step "
                                     "context: the same file is listed for two cells")
                continue
            seen[resolved] = context
            screenshots.append({"path": str(resolved), "flow": flow, "variation": variation,
                                "profile": profile, "step_name": step_name})
    metadata = {
        "target_org": target_org,
        "manifest_path": str(manifest_path.resolve()),
        "manifest_sha256": hashlib.sha256(raw).hexdigest(),
        "run_dir": str(run_root),
        "runid": payload.get("runid"),
        "screenshot_count": len(screenshots),
        "screenshots": screenshots,
        "browser_cells": [{"flow": cell.get("flow", cell.get("flow_name")),
                           "variation": cell.get("variation"),
                           "profile": cell.get("profile"),
                           "status": cell.get("status", cell.get("overall_status"))}
                          for cell in cells],
    }
    return manifest_path, metadata, screenshots


def dispatch_vision(target_org: str, change_description: str) -> DispatchResult:
    """Review explicit screenshots from the newest selected-client manifest.

    The optional analyzer receives each cell's recorded flow, profile, and step.
    Its result describes screenshot review, not browser execution or user-role
    acceptance; those outcomes remain visible in the browser manifest.
    """
    import time
    from pathlib import Path
    t0 = time.monotonic()

    err = _validate_target_org(target_org)
    if err:
        return DispatchResult("Vision", "ERROR", err,
                              duration_seconds=time.monotonic() - t0,
                              invocation_command="(invalid target_org)")

    if external_ai_disabled():
        return DispatchResult("Vision", "MANUAL_REQUIRED",
                              "External analysis disabled. Review screenshots in an approved environment.",
                              invocation_command="(manual review)")

    # Retain the existing optional provider-disclosure setting for this route.
    if _is_production_alias(target_org) and os.environ.get("JSC_VISION_PROD_OK") != "1":
        return DispatchResult(
            surface="Vision", status="MANUAL_REQUIRED",
            detail=(f"BLOCKED: target_org {target_org!r} appears to be production. "
                    "Vision sends screenshots to the configured Gemini provider. "
                    "Review this run's screenshots and the authorized provider context "
                    "before opting in with JSC_VISION_PROD_OK=1; manual review is available."),
            duration_seconds=time.monotonic() - t0,
            invocation_command="(production-blocked)",
        )
    try:
        from jsc_browser_tests import vision as _vision
    except ImportError:
        return DispatchResult("Vision", "MANUAL_REQUIRED",
                              "Browser vision package is unavailable; review screenshots manually.",
                              duration_seconds=time.monotonic() - t0)

    try:
        manifest_path, metadata, screenshots = _vision_manifest_inventory(target_org)
    except (OSError, RuntimeError, ValueError) as exc:
        return DispatchResult(
            "Vision", "ERROR", f"Browser evidence could not be verified: {exc}",
            duration_seconds=time.monotonic() - t0,
            invocation_command="(invalid browser evidence)",
        )
    if manifest_path is None:
        return DispatchResult(
            "Vision", "MANUAL_REQUIRED",
            f"No browser manifest found for {target_org!r} in the selected client's state. "
            "Run /qa-browser to capture screenshots, then retry Vision or review them manually.",
            duration_seconds=time.monotonic() - t0,
            invocation_command="(awaiting browser run)",
        )
    if not screenshots:
        return DispatchResult(
            "Vision", "MANUAL_REQUIRED",
            "The latest browser manifest contains no screenshots. Older runs were not substituted.",
            duration_seconds=time.monotonic() - t0,
            invocation_command="(no screenshots)", metadata=metadata,
        )
    if not _vision.gemini_available():
        return DispatchResult(
            "Vision", "MANUAL_REQUIRED",
            f"Optional gemini CLI is unavailable. {len(screenshots)} screenshot(s) "
            f"listed by {manifest_path} are available for manual review."
            + PROVIDER_NOTE,
            duration_seconds=time.monotonic() - t0,
            invocation_command="(gemini absent — manual review)", metadata=metadata,
        )
    results = [
        _vision.analyze_screenshot(shot["path"], flow_name=shot["flow"],
                                   profile=shot["profile"], step_name=shot["step_name"])
        for shot in screenshots
    ]
    total = len(results)
    err_statuses = {"ERROR", "MODELS_EXHAUSTED", "STAGING_FAIL", "PARSE_FAIL", "AUTH_FAILED"}
    err_count = sum(r.status in err_statuses for r in results)
    incomplete_count = sum(r.status not in ("OK", "WARN") for r in results)
    warn_count = sum(r.status == "WARN" for r in results)
    p0p1 = sum(f.severity in ("P0", "P1") for r in results for f in r.findings)
    if err_count == total:
        status = "ERROR"
    elif p0p1:
        status = "FAIL"
    elif incomplete_count:
        status = "MANUAL_REQUIRED"
    else:
        status = "PASS"
    detail_lines = [
        f"Reviewed {total} manifest-listed screenshot(s) from {manifest_path.parent.name}.",
        f"Errors: {err_count}; incomplete analyses: {incomplete_count}; warnings: {warn_count}; P0/P1 findings: {p0p1}.",
    ]
    for result in results[:5]:
        detail_lines.append(f"- {Path(result.screenshot_path).name}: {result.status} "
                            f"({len(result.findings)} findings, model={result.model or 'n/a'})")
    # A refused folder stops every run the same way: say once what to do about it.
    detail_lines += {r.detail: None for r in results if r.status == "NOT_TRUSTED"}
    detail_lines.append("Screenshot review does not establish browser execution or user-role acceptance; consult the recorded browser outcomes.")
    return DispatchResult(
        "Vision", status, "\n".join(detail_lines),
        duration_seconds=time.monotonic() - t0,
        invocation_command="(manifest-listed screenshot analysis via jsc_browser_tests.vision.analyze_screenshot)",
        metadata={**metadata, "p0p1_count": p0p1, "results": [r.to_dict() for r in results]},
    )


def dispatch_a11y(target_org: str, change_description: str) -> DispatchResult:
    return DispatchResult(
        surface="a11y", status="DEFERRED",
        detail="Phase 2-N. Not yet implemented (axe-core + Playwright integration planned).",
        invocation_command="(deferred)",
    )


def dispatch_visual_reg(target_org: str, change_description: str) -> DispatchResult:
    return DispatchResult(
        surface="Visual-Reg", status="DEFERRED",
        detail="Phase 2-N. Not yet implemented (screenshot baseline + diff planned).",
        invocation_command="(deferred)",
    )


def dispatch_ai_prompt(target_org: str, change_description: str) -> DispatchResult:
    """Replay explicitly configured client prompt fixtures through the provider harness."""
    error = _validate_target_org(target_org)
    if error:
        return DispatchResult("AI-Prompt", "ERROR", error)
    if external_ai_disabled():
        return DispatchResult("AI-Prompt", "MANUAL_REQUIRED",
                              "External analysis disabled. For a saved response, check its shape locally with "
                              "torque ai-regression check-output SPEC.json RESPONSE.json.",
                              invocation_command="(manual review)")
    if not os.environ.get("TORQUE_AI_FIXTURES"):
        return DispatchResult("AI-Prompt", "MANUAL_REQUIRED", "Configure this client's config/ai-fixtures directory to run prompt regression (direct package callers may set TORQUE_AI_FIXTURES). Bundled synthetic fixtures demonstrate the contract only.")
    try:
        return _dispatch_ai_prompt_active(target_org, change_description)
    except (OSError, ValueError, RuntimeError):
        return DispatchResult("AI-Prompt", "ERROR", "Could not read or run the selected client's prompt fixtures.")


def _dispatch_ai_prompt_active(target_org: str, change_description: str) -> DispatchResult:
    """Run provider fixtures configured for this client; report contract evidence only."""
    import sys
    import time
    from pathlib import Path
    t0 = time.monotonic()

    err = _validate_target_org(target_org)
    if err:
        return DispatchResult(
            surface="AI-Prompt", status="ERROR",
            detail=err,
            duration_seconds=time.monotonic() - t0,
            invocation_command="(invalid target_org)",
        )

    repo_root = workspace_root()
    pkg_dir = Path(__import__("jsc_ai_prompt_regression").__file__).resolve().parent.parent
    configured = Path(os.environ["TORQUE_AI_FIXTURES"]).expanduser()
    fixtures_root = configured.resolve()
    if (not direct_entry(configured, fixtures_root)
            or (configured.is_relative_to(repo_root) and not fixtures_root.is_relative_to(repo_root))
            or (fixtures_root.exists() and not fixtures_root.is_dir())):
        return DispatchResult("AI-Prompt", "ERROR", "Expected a direct prompt fixture directory.")

    if not pkg_dir.exists():
        return DispatchResult(
            surface="AI-Prompt", status="MANUAL_REQUIRED",
            detail="packages/ai_prompt_regression/ not found.",
            duration_seconds=time.monotonic() - t0,
            invocation_command="(manual)",
        )
    if not fixtures_root.exists():
        return DispatchResult(
            surface="AI-Prompt", status="MANUAL_REQUIRED",
            detail=f"No fixtures dir at {fixtures_root}. "
                   f"Add a fixture to enable AI-Prompt dispatch.",
            duration_seconds=time.monotonic() - t0,
            invocation_command="(no fixtures)",
        )

    sys.path.insert(0, str(pkg_dir))
    try:
        from jsc_ai_prompt_regression import harness as _harness
    except ImportError as e:
        return DispatchResult(
            surface="AI-Prompt", status="ERROR",
            detail=f"import failed: {e}",
            duration_seconds=time.monotonic() - t0,
            invocation_command="(import failed)",
        )
    finally:
        if str(pkg_dir) in sys.path:
            sys.path.remove(str(pkg_dir))

    if not _harness.gemini_available():
        fixture_dirs = sorted(p.name for p in fixtures_root.iterdir() if p.is_dir())
        return DispatchResult(
            surface="AI-Prompt", status="MANUAL_REQUIRED",
            detail=(
                f"gemini CLI not installed (the AI-Prompt surface is optional). "
                f"{len(fixture_dirs)} fixture(s) available for manual review: "
                + ", ".join(fixture_dirs[:10])
                + ("…" if len(fixture_dirs) > 10 else "")
                + PROVIDER_NOTE
            ),
            duration_seconds=time.monotonic() - t0,
            invocation_command="(gemini absent — manual review)",
            metadata={"fixtures_root": str(fixtures_root), "fixture_count": len(fixture_dirs)},
        )

    results = _harness.replay_directory(fixtures_root)
    if not results:
        return DispatchResult(
            surface="AI-Prompt", status="MANUAL_REQUIRED",
            detail=f"No fixtures found under {fixtures_root}.",
            duration_seconds=time.monotonic() - t0,
            invocation_command="(no fixtures)",
        )

    total = len(results)
    passed = sum(1 for r in results if r.status == "PASS")
    failed_status = sum(1 for r in results if r.status in ("FAIL", "PARSE_FAIL"))
    unavailable = total - passed - failed_status
    status = "FAIL" if failed_status else "ERROR" if unavailable else "PASS"

    detail_lines = [
        f"Replayed {passed + failed_status} of {total} prompt fixture(s). "
        f"{passed} passed, {failed_status} failed, {unavailable} unavailable.",
    ]
    for r in results[:5]:
        finding_count = len(r.validation.findings) if r.validation else 0
        detail_lines.append(
            f"  - {r.fixture_name}: {r.status} "
            f"({finding_count} validation finding(s), model={r.model or 'n/a'})"
        )
    if len(results) > 5:
        detail_lines.append(f"  …and {len(results) - 5} more")

    detail_lines += {r.detail: None for r in results if r.status == "NOT_TRUSTED"}

    # R1 gemini-R1-P2-04: invocation_command must be runnable shell form
    invocation = f"torque ai-regression replay-all {fixtures_root}"
    return DispatchResult(
        surface="AI-Prompt", status=status,
        detail="\n".join(detail_lines) + "\nFixture contract checks do not prove deployed Salesforce prompt execution.",
        duration_seconds=time.monotonic() - t0,
        invocation_command=invocation,
        metadata={
            "fixtures_root": str(fixtures_root),
            "fixture_count": total,
            "passed": passed,
            "failed": failed_status,
            "unavailable": unavailable,
            "results": [r.to_dict() for r in results],
        },
    )


# Surface dispatcher registry
DISPATCHERS = {
    "MetaAPI": dispatch_meta_api,
    "Side-Eff": dispatch_side_eff,
    "Parity": dispatch_parity,
    "Funct-Pl": dispatch_funct_pl,
    "Funct-MCP": dispatch_funct_mcp,
    "Multi-Prof": dispatch_multi_prof,
    "Adv-Probe": dispatch_adv_probe,
    "Hook-Gate": dispatch_hook_gate,
    "TAA": dispatch_taa,
    "Hostile-QA": dispatch_hostile_qa,
    "Vision": dispatch_vision,
    "AI-Prompt": dispatch_ai_prompt,
    "a11y": dispatch_a11y,
    "Visual-Reg": dispatch_visual_reg,
}


def dispatch_surface(
    surface_name: str,
    target_org: str,
    change_description: str,
    *,
    deploy_job_id: str | None = None,
    deploy_components: list[str] | tuple[str, ...] | None = None,
    deploy_manifest: str | None = None,
) -> DispatchResult:
    """Dispatch a single surface by name. Returns DispatchResult.

    deploy_job_id, deploy_components, and deploy_manifest are consumed only by
    MetaAPI. Keeping them explicit at this boundary lets the CLI bind evidence
    to the deployment under review without changing every other surface's call
    contract.
    """
    fn = DISPATCHERS.get(surface_name)
    if fn is None:
        return DispatchResult(
            surface=surface_name, status="ERROR",
            detail=f"unknown surface: {surface_name!r}",
            invocation_command="(unknown)",
        )
    if surface_name == "MetaAPI":
        return fn(
            target_org,
            change_description,
            deploy_job_id=deploy_job_id,
            deploy_components=deploy_components,
            deploy_manifest=deploy_manifest,
        )
    return fn(target_org, change_description)
