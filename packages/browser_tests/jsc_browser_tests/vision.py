"""Vision dispatcher for Gemini analysis of browser-tester screenshots.

Used by `qa_orchestrator.dispatch_vision` to surface UI-failure findings
the headless Playwright runner can't catch via DOM-only checks: error
toasts, "missing field" rendering, layout differences across profiles,
cascading-picklist child-not-loaded states, etc.

Architectural constraints (discovered the hard way during v7.15.0 design):

1. **gemini CLI workspace sandbox**: `gemini @<path>` rejects paths outside
   `the selected private client workspace` AND paths matching `.gitignore` patterns.
   Browser tester writes screenshots to `<selected-client>/state/qa-tests/`
   (operator-private, outside workspace) — those paths are unreachable to
   `gemini @file`. Vision staging copies the screenshot into
   `state/vision-staging/` in the selected workspace, invokes gemini,
   then removes that extra copy. Keep this workspace private.

2. **Gemini optional**: per model-orchestration.md `claude_only` env, the
   operator may not have `gemini` installed. dispatcher emits
   GEMINI_UNAVAILABLE with screenshot paths so operator can review manually.

3. **Server-side capacity exhaustion**: a model can return
   500/MODEL_CAPACITY_EXHAUSTED from Google's CodeAssist endpoint (NOT a
   per-user quota). Module walks a fallback chain (jsc_common.models;
   TORQUE_GEMINI_MODELS overrides it) and emits MODELS_EXHAUSTED if every
   model fails. Retry from the source image. The extra staging copy is temporary.

4. **Anti-hallucination**: prompt forbids speculation. Each finding MUST
   cite a coordinate region or visible text. Findings without evidence are
   dropped at parse time.
"""

from __future__ import annotations
from jsc_common.workspace import external_ai_disabled, workspace_root, state_dir
from jsc_common.models import DEFAULT_GEMINI_MODELS, GEMINI_TRUST_MESSAGE, after_others, gemini_models

import hashlib
import os
import re
import shutil
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from torque.workspace import is_link

from .sf_client import read_evidence

try:  # the shared launcher finds gemini where Windows installs it as a batch file
    from jsc_common.tools import run as run_tool, which as which_tool
except ImportError:
    run_tool = subprocess.run
    which_tool = shutil.which


# The models to try come from jsc_common.models (TORQUE_GEMINI_MODELS overrides the default).
DEFAULT_MODEL_CHAIN = DEFAULT_GEMINI_MODELS
DEFAULT_TIMEOUT_S = 90
STAGING_TTL_S = 3600  # Remove stale staging copies after one hour.
SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9._-]")
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"  # codex-R1-P2-04: magic-bytes check before staging
PROMPT_INJECTION_SAFE_RE = re.compile(r"[^A-Za-z0-9._\-]")


@dataclass
class VisionFinding:
    severity: str  # 'P0' | 'P1' | 'P2' | 'INFO'
    category: str  # 'error_toast' | 'missing_field' | 'layout_anomaly' | 'profile_mismatch' | 'other'
    description: str
    evidence: str  # quoted visible text OR coordinate region


@dataclass
class VisionAnalysisResult:
    screenshot_path: str
    status: str  # 'OK' | 'WARN' | 'ERROR' | 'GEMINI_UNAVAILABLE' | 'NOT_TRUSTED' | 'MODELS_EXHAUSTED' | 'PARSE_FAIL' | 'STAGING_FAIL'
    findings: list[VisionFinding] = field(default_factory=list)
    model: str = ""
    duration_seconds: float = 0.0
    raw_response: str = ""
    detail: str = ""  # operator-facing summary

    def to_dict(self) -> dict:
        return {
            "screenshot_path": self.screenshot_path,
            "status": self.status,
            "model": self.model,
            "duration_seconds": round(self.duration_seconds, 2),
            "findings": [
                {
                    "severity": f.severity,
                    "category": f.category,
                    "description": f.description,
                    "evidence": f.evidence,
                }
                for f in self.findings
            ],
            "detail": self.detail,
        }


def gemini_available() -> bool:
    return not external_ai_disabled() and which_tool("gemini") is not None


def staging_gc() -> int:
    """Remove staged .png files older than STAGING_TTL_S. Returns count."""
    try:
        folder = state_dir("vision-staging")
        if not folder.is_dir() or folder != workspace_root() / "state" / "vision-staging":
            return 0
        files = list(folder.glob("*.png"))
    except (ValueError, OSError, RuntimeError):
        return 0
    now = time.time()
    removed = 0
    # Every version's names: up to alpha 24 a copy was named after its flow, profile and step.
    for png in files:
        if png.is_symlink() or not re.fullmatch(
            r"(?:frame-[a-f0-9]{32}|[A-Za-z0-9._-]{1,80}-[a-f0-9]{12})\.png", png.name
        ):
            continue
        try:
            if now - png.stat().st_mtime > STAGING_TTL_S:
                png.unlink()
                removed += 1
        except OSError:
            pass
    return removed


def _safe_stem(*parts: str) -> str:
    """Build a safe filename stem from arbitrary input.

    Collapses unsafe characters AND any consecutive dots (`..`) to `_` —
    not because `..` would actually traverse (the staged path is built via
    `Path` concat, not string-join), but to keep audit logs tidy.
    """
    raw = "-".join(p for p in parts if p)
    cleaned = SAFE_NAME_RE.sub("_", raw)
    cleaned = re.sub(r"\.{2,}", "_", cleaned)
    return cleaned[:80] or "screenshot"


def _sanitize_for_prompt(value: str, *, max_len: int = 80) -> str:
    """Sanitize a string before interpolating it into the gemini prompt.

    Closes R1 gemini-R1-P1-08: flow_name / profile / step_name come from
    operator slash-command args (trustworthy) AND screenshot filenames
    (indirect operator control). Reject any character not in the safe set
    so a malicious filename can't inject "ignore previous instructions"
    into the audit prompt body.
    """
    if not value:
        return "unknown"
    return PROMPT_INJECTION_SAFE_RE.sub("_", value)[:max_len] or "unknown"


def _is_real_png(path: Path) -> bool:
    """Check the first 8 bytes match the PNG magic header.

    Closes R1 codex-R1-P2-04: staging accepts ANY readable file with .png
    extension — confirmed in audit by staging plain-text content as fake.png.
    Magic-bytes check rejects mis-typed inputs (and symlinks resolving to
    non-PNG content) before they're sent to Gemini.
    """
    try:
        with open(path, "rb") as f:
            return f.read(len(PNG_MAGIC)) == PNG_MAGIC
    except OSError:
        return False


def _stage_screenshot(src_abs: Path, *, flow_name: str, profile: str, step_name: str) -> Path | None:
    """Copy screenshot into workspace-local staging dir. Returns staged path or None.

    Validates that src is a real PNG (not a symlinked secret-file with .png
    suffix) and uses a collision-resistant filename (uuid suffix instead of
    1-second timestamp).
    """
    try:
        resolved = src_abs.resolve(strict=True)
    except (OSError, RuntimeError):
        return None
    if not resolved.is_file():
        return None
    # codex-R1-P2-04: magic-bytes check
    if not _is_real_png(resolved):
        return None
    try:
        folder = state_dir("vision-staging")
        if folder != workspace_root() / "state" / "vision-staging":
            return None
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        dst = folder / f"frame-{uuid.uuid4().hex}.png"
        fd = os.open(dst, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
    except (OSError, ValueError, RuntimeError):
        return None
    try:
        with os.fdopen(fd, "wb") as out, resolved.open("rb") as source:
            shutil.copyfileobj(source, out)
    except OSError:
        _remove_staged(dst)
        return None
    return dst


def _remove_staged(staged: Path) -> None:
    try:
        staged.unlink(missing_ok=True)
    except OSError:
        print("Review the temporary copy in state/vision-staging. Cleanup failed.", file=sys.stderr)


def _build_prompt(*, flow_name: str, profile: str, step_name: str, staged_rel: str) -> str:
    """Construct the vision-analysis prompt with anti-hallucination guards.

    All caller-supplied strings (flow_name, profile, step_name) are sanitized
    via _sanitize_for_prompt to prevent prompt-injection from malicious
    screenshot filenames (R1 gemini-R1-P1-08).
    """
    safe_flow = _sanitize_for_prompt(flow_name)
    safe_profile = _sanitize_for_prompt(profile)
    safe_step = _sanitize_for_prompt(step_name)
    return f"""You are a Salesforce Lightning UI auditor. Analyze the screenshot at @{staged_rel}.

CONTEXT:
- Flow: {safe_flow}
- Profile: {safe_profile}
- Step: {safe_step}

OUTPUT RULES (STRICT):
- Output ONLY valid JSON. No markdown, no code fences, no commentary.
- Output MUST start with {{ and end with }}.
- Use ONLY these exact keys: status, findings.
- Each finding MUST include severity (P0|P1|P2|INFO), category, description, evidence.
- evidence MUST quote VISIBLE TEXT from the screenshot OR cite a coordinate region.
- DO NOT speculate. If you cannot identify a specific issue with quoted evidence, omit the finding.
- Empty findings array is correct when the page renders cleanly.

WHAT TO FLAG:
- P0: error toasts/banners (red), 500 pages, "Insufficient Privileges", "Page Not Found"
- P1: empty required fields with red asterisk + no value, broken layout (overlapping elements), missing buttons that should be present per Salesforce Lightning conventions
- P2: cosmetic issues (truncated labels, overflow), minor alignment
- INFO: informational notes worth recording

WHAT TO IGNORE:
- Normal Salesforce chrome (App Launcher, global search, profile menu)
- Empty optional fields
- Default Lightning theme colors

REQUIRED JSON SCHEMA:
{{
  "status": "OK" | "WARN" | "ERROR",
  "findings": [
    {{"severity": "P0", "category": "error_toast", "description": "...", "evidence": "..."}}
  ]
}}
"""


def _invoke_gemini(
    prompt: str, *, model: str, timeout_s: int,
) -> tuple[int, str, str, str]:
    """Invoke gemini CLI. Returns (exit_code, stdout, stderr, error_class).

    error_class is one of:
        '' (success or generic non-zero)
        'TIMEOUT', 'NOT_FOUND', 'NOT_TRUSTED', 'AUTH_FAILED', 'CAPACITY'

    Closes R1 codex-R1-P2-02: distinguish auth/capacity/timeout from each
    other instead of conflating all non-zero exits as MODELS_EXHAUSTED.
    """
    if external_ai_disabled():
        return 1, "", "", "DISABLED"
    cmd = ["gemini", "-m", model, "-p", prompt]
    try:
        p = run_tool(
            cmd,
            cwd=str(workspace_root()),
            capture_output=True,
            text=True, encoding="utf-8", errors="strict",
            timeout=timeout_s,
            input="",
        )
        err_class = ""
        stderr_low = (p.stderr or "").lower()
        if p.returncode == 55 or "not running in a trusted directory" in stderr_low:
            err_class = "NOT_TRUSTED"
        elif p.returncode != 0:
            if "auth" in stderr_low or "unauthorized" in stderr_low or "401" in stderr_low or "403" in stderr_low:
                err_class = "AUTH_FAILED"
            elif "model_capacity_exhausted" in stderr_low or "capacity" in stderr_low or "rate limit" in stderr_low or "quota" in stderr_low or "500" in stderr_low or "503" in stderr_low:
                err_class = "CAPACITY"
        return p.returncode, p.stdout, p.stderr, err_class
    except UnicodeDecodeError:
        return 1, "", "Output was not valid UTF-8; operation incomplete", "INVALID_OUTPUT"
    except subprocess.TimeoutExpired:
        return 124, "", f"timeout after {timeout_s}s", "TIMEOUT"
    except FileNotFoundError:
        return 127, "", "gemini binary not found", "NOT_FOUND"


def _parse_response(raw: str) -> tuple[str, list[VisionFinding], str]:
    """Parse gemini response. Returns (status, findings, parse_detail)."""
    if not raw or not raw.strip():
        return "ERROR", [], "empty response"

    # Find first { ... } JSON block (gemini sometimes prepends a banner line)
    start = raw.find("{")
    end = raw.rfind("}")
    if start == -1 or end == -1 or end <= start:
        return "PARSE_FAIL", [], f"no JSON object in response (got {len(raw)} chars)"

    if raw[:start].rstrip().endswith("[") or raw[end + 1:].strip() not in ("", "```"):
        return "PARSE_FAIL", [], "expected one JSON object"
    candidate = raw[start : end + 1]
    try:
        payload = read_evidence(candidate)
    except ValueError:
        return "PARSE_FAIL", [], "invalid or ambiguous JSON response"

    # The prompt requires an object with a status and a findings list. A response
    # without them is not a review: it must not count as one with nothing found.
    if not isinstance(payload, dict):
        return "PARSE_FAIL", [], "response is not a JSON object"
    status = payload.get("status")
    status = status.upper() if isinstance(status, str) else ""
    if status not in ("OK", "WARN", "ERROR"):
        return "PARSE_FAIL", [], "response has no valid status (OK, WARN or ERROR)"
    if "findings" not in payload:
        return "PARSE_FAIL", [], "response has no findings list"
    raw_findings = payload["findings"]
    if not isinstance(raw_findings, list):
        return "PARSE_FAIL", [], "findings is not a list"

    parsed: list[VisionFinding] = []
    discarded = 0
    for f in raw_findings:
        if not isinstance(f, dict):
            discarded += 1
            continue
        sev = str(f.get("severity", "")).upper()
        if sev not in ("P0", "P1", "P2", "INFO"):
            discarded += 1
            continue
        cat = str(f.get("category", "other")).strip() or "other"
        desc = f["description"].strip() if isinstance(f.get("description"), str) else ""
        evid = f["evidence"].strip() if isinstance(f.get("evidence"), str) else ""
        if not desc or not evid:
            # Anti-hallucination: drop findings without description AND evidence
            discarded += 1
            continue
        parsed.append(
            VisionFinding(severity=sev, category=cat, description=desc, evidence=evid)
        )
    if discarded:
        # Something was reported that could not be used. The usable findings are kept,
        # but the review is incomplete, not clean.
        return "PARSE_FAIL", parsed, f"{discarded} finding(s) were malformed and discarded"

    if any(f.severity == "P0" for f in parsed):
        status = "ERROR"
    elif status == "OK" and any(f.severity in ("P1", "P2") for f in parsed):
        status = "WARN"
    return status, parsed, "ok"


def analyze_screenshot(
    screenshot_path: str | Path,
    *,
    flow_name: str = "unknown",
    profile: str = "admin",
    step_name: str = "unknown",
    models: tuple[str, ...] | None = None,
    timeout_s: int = DEFAULT_TIMEOUT_S,
) -> VisionAnalysisResult:
    """Stage a screenshot + invoke gemini vision + parse findings.

    On success returns status OK/WARN/ERROR with parsed findings. On
    gemini absence returns GEMINI_UNAVAILABLE. On all-models-500 returns
    MODELS_EXHAUSTED. On JSON parse failure returns PARSE_FAIL with raw
    response retained in result.raw_response for operator inspection.
    """
    if external_ai_disabled():
        return VisionAnalysisResult(screenshot_path="", status="GEMINI_UNAVAILABLE",
                                    detail="External analysis disabled. No screenshot staged.")
    src = Path(screenshot_path).resolve()
    started = time.monotonic()

    # Best-effort GC of stale staged files
    staging_gc()

    if not gemini_available():
        return VisionAnalysisResult(
            screenshot_path=str(src),
            status="GEMINI_UNAVAILABLE",
            detail=(
                "Gemini CLI not installed. Vision analysis is OPTIONAL. "
                "Operator may review screenshot manually "
                f"at {src}."
            ),
        )

    models = models or gemini_models()
    staged = _stage_screenshot(src, flow_name=flow_name, profile=profile, step_name=step_name)
    if staged is None:
        return VisionAnalysisResult(
            screenshot_path=str(src),
            status="STAGING_FAIL",
            detail=f"could not stage screenshot from {src} (file missing or not readable)",
        )

    try:
        return _analyze_staged(src, staged, flow_name, profile, step_name, models, timeout_s, started)
    finally:
        _remove_staged(staged)


def _analyze_staged(src, staged, flow_name, profile, step_name, models, timeout_s, started):
    # Path passed to gemini @file syntax must be relative to workspace cwd
    staged_rel = staged.relative_to(workspace_root()).as_posix()
    prompt = _build_prompt(
        flow_name=flow_name, profile=profile, step_name=step_name, staged_rel=staged_rel
    )

    used_model = ""
    raw_stdout = ""
    last_err_class = ""
    for attempt, model in enumerate(models):
        rc, stdout, _stderr, err_class = _invoke_gemini(prompt, model=model, timeout_s=timeout_s)
        used_model = model
        raw_stdout = stdout
        last_err_class = err_class
        if err_class == "NOT_TRUSTED":
            return VisionAnalysisResult(
                screenshot_path=str(src),
                status=err_class,
                model=model,
                duration_seconds=time.monotonic() - started,
                detail=GEMINI_TRUST_MESSAGE,
            )
        if rc == 0 and stdout.strip():
            status, findings, parse_detail = _parse_response(stdout)
            duration = time.monotonic() - started
            return VisionAnalysisResult(
                screenshot_path=str(src),
                status=status,
                findings=findings,
                model=model,
                duration_seconds=duration,
                raw_response=stdout[:8192],
                detail=" ".join(filter(None, (parse_detail, after_others(attempt, models)))),
            )
        if err_class == "NOT_FOUND":
            # gemini disappeared between availability check and invocation
            return VisionAnalysisResult(
                screenshot_path=str(src),
                status="GEMINI_UNAVAILABLE",
                detail="gemini binary missing at invocation",
            )
        # R1 codex-R1-P2-02: deterministic non-capacity failures (e.g. auth)
        # should NOT be treated as exhaustion — fail fast on first model
        if err_class == "AUTH_FAILED":
            return VisionAnalysisResult(
                screenshot_path=str(src),
                status="AUTH_FAILED",
                model=model,
                duration_seconds=time.monotonic() - started,
                raw_response=raw_stdout[:2048],
                detail="AUTH_FAILED. Provider error text withheld.",
            )
        # CAPACITY / TIMEOUT / generic non-zero → walk fallback chain

    # All models exhausted. Only the original is needed to retry.
    duration = time.monotonic() - started
    return VisionAnalysisResult(
        screenshot_path=str(src),
        status="MODELS_EXHAUSTED",
        model=used_model,
        duration_seconds=duration,
        raw_response=raw_stdout[:2048],
        detail=(
            f"All gemini models exhausted ({', '.join(models)}). Last err_class="
            f"{last_err_class or 'unknown'}. Retry with the original screenshot."
        ),
    )


_FILENAME_PROFILE_RE = re.compile(r"^smoke_(?P<profile>[a-z0-9_-]+)_home$", re.IGNORECASE)


def _profile_from_filename(stem: str, default: str) -> str:
    """Extract profile name from filename per smoke_<profile>_home.png convention.

    Closes R1 codex-R1-P2-08 (escalated to P1): dispatch_vision was hardcoding
    profile='admin' even for multiprofile runs. Browser tester writes
    `smoke_<profile>_home.png` — parse the profile slot when present.
    """
    m = _FILENAME_PROFILE_RE.match(stem)
    if m:
        return m.group("profile")
    return default


def analyze_run_screenshots(
    run_dir: str | Path,
    *,
    flow_name: str,
    profile: str = "admin",
    models: tuple[str, ...] | None = None,
    timeout_s: int = DEFAULT_TIMEOUT_S,
) -> list[VisionAnalysisResult]:
    """Walk a runner output dir; analyze every .png screenshot.

    `profile` is the DEFAULT used when a screenshot's filename doesn't match
    the smoke_<profile>_home.png convention. Per-screenshot profile is read
    from the filename when available (closes R1 codex-R1-P2-08).
    """
    rd = Path(run_dir)
    if is_link(rd) or not rd.is_dir():
        return []
    # The short command saves the manifest one level above the run folder.
    # Only derive a child from a run ID, never follow paths from a saved report.
    from .diagnostics import artifact_child
    profiles = {}
    manifest = rd / "manifest.json"
    if not is_link(manifest) and manifest.is_file():
        try:
            data = read_evidence(manifest.read_text(encoding="utf-8-sig"))
            if isinstance(data, dict):
                cells = data.get("cells")
                if isinstance(cells, list):
                    profiles = {c["artifact_dir"]: c["profile"] for c in cells
                                if isinstance(c, dict) and isinstance(c.get("artifact_dir"), str)
                                and isinstance(c.get("profile"), str) and c["profile"].strip()}
                runid = data.get("runid")
                if isinstance(runid, str) and runid:
                    nested = artifact_child(rd, runid)
                    if not is_link(nested) and nested.is_dir():
                        rd = nested
        except (OSError, ValueError, RuntimeError):
            pass  # Older runs can still be reviewed from the supplied folder.
    results: list[VisionAnalysisResult] = []
    folders = [rd, *(p for p in rd.iterdir() if re.fullmatch(r"c[0-9]+", p.name) and not is_link(p) and p.is_dir())]
    shots = (p for folder in folders for p in folder.iterdir()
             if p.suffix.lower() == ".png" and not is_link(p) and p.is_file())
    for png in sorted(shots, key=lambda p: p.relative_to(rd).as_posix()):
        step = png.stem
        per_shot_profile = profiles.get(png.parent.name) or _profile_from_filename(step, default=profile)
        results.append(
            analyze_screenshot(
                png,
                flow_name=flow_name,
                profile=per_shot_profile,
                step_name=step,
                models=models,
                timeout_s=timeout_s,
            )
        )
    return results
