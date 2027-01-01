"""harness.py — replay a prompt fixture against an LLM transport + validate JSON output.

Fixture layout (one per regression target):

  fixtures/<name>/
    spec.json         — TargetSpec(s) declaring expected output shape
    prompt.txt        — the prompt template body (with {{INPUT}} placeholder)
    input.txt         — the frozen $Flow.Prompt content to substitute
    [expected.json]   — optional reference output for diff (informational)

Replay flow:
  1. Read spec.json + prompt.txt + input.txt
  2. Substitute {{INPUT}} into the prompt
  3. Run the Gemini CLI in the workspace using the configured model order
  4. safe_parse_json the response
  5. validate_against_spec — emit ValidationResult + ReplayResult

Per .claude/rules/ai-offering-patterns.md, this exercises the "one
Prompt Builder call → strict JSON → local parse" recipe end-to-end
WITHOUT requiring a live Salesforce org (the parse-side validation
catches schema drift offline).
"""

from __future__ import annotations
from jsc_common.workspace import direct_entry, external_ai_disabled, workspace_root, state_dir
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

try:  # the shared launcher finds gemini where Windows installs it as a batch file
    from jsc_common.tools import run as run_tool, which as which_tool
except ImportError:
    run_tool = subprocess.run
    which_tool = shutil.which

from .contracts import (
    TargetSpec,
    ValidationFinding,
    ValidationResult,
    parse_targets,
    strict_json,
    safe_parse_json,
    validate_against_spec,
)


# The models to try come from jsc_common.models (TORQUE_GEMINI_MODELS overrides the default).
DEFAULT_MODEL_CHAIN = DEFAULT_GEMINI_MODELS
DEFAULT_TIMEOUT_S = 90
INPUT_PLACEHOLDER = "{{INPUT}}"

# R1 codex-P1-03: Salesforce Trust Layer ceiling — 65K tokens × ~4 chars/token
# minus output reservation + scaffolding overhead = ~200K char planning ceiling
# per ai-offering-patterns.md. Operator may override via JSC_AI_PROMPT_MAX_CHARS.
DEFAULT_MAX_PROMPT_CHARS = 200_000

# R1 CONSENSUS-2: macOS execve ARG_MAX is ~256KB. Pass prompt via @file rather
# than argv when over this safety threshold. Operator may override via env var.
ARGV_SAFE_THRESHOLD_CHARS = 100_000  # well under ARG_MAX (~256KB on macOS, ~128KB on some BSDs)


def _max_prompt_chars() -> int:
    raw = os.environ.get("JSC_AI_PROMPT_MAX_CHARS")
    if raw and raw.isdigit():
        return int(raw)
    return DEFAULT_MAX_PROMPT_CHARS


def _argv_safe_threshold() -> int:
    raw = os.environ.get("JSC_AI_PROMPT_ARGV_THRESHOLD_CHARS")
    if raw and raw.isdigit():
        return int(raw)
    return ARGV_SAFE_THRESHOLD_CHARS


@dataclass
class Fixture:
    name: str
    fixture_dir: Path
    specs: list[TargetSpec]
    prompt_template: str
    input_text: str


@dataclass
class ReplayResult:
    fixture_name: str
    status: str  # 'PASS' | 'FAIL' | 'PARSE_FAIL' | 'GEMINI_UNAVAILABLE' | 'NOT_TRUSTED' | 'MODELS_EXHAUSTED' | 'FIXTURE_INVALID'
    model: str = ""
    duration_seconds: float = 0.0
    raw_response: str = ""
    validation: ValidationResult | None = None
    detail: str = ""

    def to_dict(self) -> dict:
        return {
            "fixture_name": self.fixture_name,
            "status": self.status,
            "model": self.model,
            "duration_seconds": round(self.duration_seconds, 2),
            "validation": self.validation.to_dict() if self.validation else None,
            "detail": self.detail,
        }


def gemini_available() -> bool:
    return not external_ai_disabled() and which_tool("gemini") is not None


def _linked(path: Path) -> bool:
    # A name that ends in `..` has no entry of its own to compare.
    return path.is_symlink() if path.name == ".." else not direct_entry(path)


def load_fixture(fixture_dir: str | Path) -> Fixture:
    """Load a fixture from disk. Raises ValueError on schema problems."""
    try:
        fd = Path(fixture_dir)
        if _linked(fd) or not fd.is_dir():
            raise ValueError("Missing or linked fixture directory")
        fd = fd.resolve()
        spec_path = fd / "spec.json"
        prompt_path = fd / "prompt.txt"
        input_path = fd / "input.txt"
        if any(_linked(p) or not p.is_file() for p in (spec_path, prompt_path, input_path)):
            raise ValueError("Missing or linked fixture file")
        specs = parse_targets(strict_json(spec_path.read_text(encoding="utf-8-sig")))
        prompt_template = prompt_path.read_text(encoding="utf-8-sig")
        input_text = input_path.read_text(encoding="utf-8-sig")
        if not prompt_template.strip() or "\0" in prompt_template or "\0" in input_text:
            raise ValueError("Empty prompt or invalid fixture text")
    except (OSError, ValueError, TypeError, AttributeError, RuntimeError, OverflowError) as exc:
        raise ValueError(f"invalid or unreadable fixture ({type(exc).__name__})") from exc

    return Fixture(
        name=fd.name,
        fixture_dir=fd,
        specs=specs,
        prompt_template=prompt_template,
        input_text=input_text,
    )


def _build_prompt(template: str, input_text: str) -> str:
    """Substitute {{INPUT}} into the prompt template."""
    if INPUT_PLACEHOLDER in template:
        return template.replace(INPUT_PLACEHOLDER, input_text)
    # Tolerate templates that don't have a placeholder; append input
    return template.rstrip() + "\n\n" + input_text


def _stage_prompt_to_workspace(prompt: str) -> Path:
    """Write the rendered prompt to a private workspace tempfile so gemini's
    @file syntax can read it. Caller is responsible for cleanup.

    Closes R1 CONSENSUS-2 / codex-R1-P1-04: argv length limited; large prompts
    via @file avoid OSError [Errno 7] Argument list too long.
    """
    state_dir("prompt-staging").mkdir(parents=True, exist_ok=True, mode=0o700)
    name = f"prompt-{uuid.uuid4().hex[:16]}.txt"
    path = state_dir("prompt-staging") / name
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(prompt.encode("utf-8"))
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    return path


def _invoke_gemini(
    prompt: str, *, model: str, timeout_s: int,
) -> tuple[int, str, str, str]:
    """Invoke gemini CLI. Returns (exit_code, stdout, stderr, error_class).

    error_class is one of:
        '' (no specific class, success or generic non-zero)
        'TIMEOUT' (subprocess.TimeoutExpired)
        'NOT_FOUND' (gemini binary missing)
        'ARGV_TOO_LONG' (OSError E2BIG before exec — caught structurally)
        'PROMPT_TOO_LARGE' (gemini stderr matches "Prompt size exceeds")
        'NOT_TRUSTED' (the Gemini program refuses the workspace folder)
        'AUTH_FAILED' (gemini stderr matches auth-failure signatures)
        'CAPACITY' (gemini stderr matches capacity-exhausted signatures)

    Closes R1 codex-R1-P2-01/02: distinct error classes instead of conflating
    everything as MODELS_EXHAUSTED.
    """
    if external_ai_disabled():
        return 1, "", "", "DISABLED"
    staged_path: Path | None = None
    try:
        threshold = _argv_safe_threshold()
        if os.name == "nt":
            threshold = min(threshold, 7000)
        argument = prompt
        if len(prompt.encode("utf-8")) > threshold:
            staged_path = _stage_prompt_to_workspace(prompt)
            argument = "@" + staged_path.relative_to(workspace_root()).as_posix()
        cmd = ["gemini", "-m", model, "-p", argument]
        try:
            p = run_tool(
                cmd,
                cwd=str(workspace_root()),
                capture_output=True,
                text=True,
                timeout=timeout_s,
                input="",
            )
        except FileNotFoundError:
            return 127, "", "gemini binary not found", "NOT_FOUND"
        except OSError as e:
            if getattr(e, "errno", None) == 7:  # E2BIG
                return 1, "", str(e)[:200], "ARGV_TOO_LONG"
            return 1, "", str(e)[:200], "OS_ERROR"

        err_class = ""
        stderr_low = (p.stderr or "").lower()
        if p.returncode == 55 or "not running in a trusted directory" in stderr_low:
            err_class = "NOT_TRUSTED"
        elif p.returncode != 0:
            if "prompt size exceeds" in stderr_low or "context length" in stderr_low:
                err_class = "PROMPT_TOO_LARGE"
            elif "auth" in stderr_low or "unauthorized" in stderr_low or "401" in stderr_low or "403" in stderr_low:
                err_class = "AUTH_FAILED"
            elif "model_capacity_exhausted" in stderr_low or "capacity" in stderr_low or "rate limit" in stderr_low or "quota" in stderr_low or "500" in stderr_low or "503" in stderr_low:
                err_class = "CAPACITY"
        return p.returncode, p.stdout, p.stderr, err_class
    except subprocess.TimeoutExpired:
        return 124, "", f"timeout after {timeout_s}s", "TIMEOUT"
    except (OSError, ValueError, RuntimeError, OverflowError):
        return 1, "", "", "OS_ERROR"
    finally:
        if staged_path:
            try:
                staged_path.unlink(missing_ok=True)
            except OSError:
                print("Review the temporary copy in state/prompt-staging. Cleanup failed.", file=sys.stderr)


def replay_fixture(
    fixture: Fixture,
    *,
    models: tuple[str, ...] | None = None,
    timeout_s: int = DEFAULT_TIMEOUT_S,
) -> ReplayResult:
    """Dispatch the fixture against gemini, parse output, validate shape."""
    started = time.monotonic()
    if external_ai_disabled():
        return ReplayResult(fixture_name=fixture.name, status="GEMINI_UNAVAILABLE",
                            detail="External analysis disabled. Use check-output for a saved JSON response.")
    models = models or gemini_models()
    if not gemini_available():
        return ReplayResult(
            fixture_name=fixture.name,
            status="GEMINI_UNAVAILABLE",
            duration_seconds=time.monotonic() - started,
            detail=(
                "gemini CLI not installed. AI prompt regression is OPTIONAL. "
                "Use check-output to validate a saved JSON response from any permitted model."
            ),
        )

    prompt = _build_prompt(fixture.prompt_template, fixture.input_text)

    # R1 codex-P1-03: pre-flight Trust Layer ceiling guard
    max_chars = _max_prompt_chars()
    if len(prompt) > max_chars:
        return ReplayResult(
            fixture_name=fixture.name,
            status="PROMPT_TOO_LARGE",
            duration_seconds=time.monotonic() - started,
            detail=(
                f"Rendered prompt is {len(prompt):,} chars; exceeds "
                f"JSC_AI_PROMPT_MAX_CHARS={max_chars:,} (Salesforce Trust Layer "
                f"~200K char ceiling per ai-offering-patterns.md). Refusing to "
                f"invoke; tighten the data provider OR raise the env var."
            ),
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
            return ReplayResult(
                fixture_name=fixture.name,
                status=err_class,
                model=model,
                duration_seconds=time.monotonic() - started,
                detail=GEMINI_TRUST_MESSAGE,
            )
        if rc == 0 and stdout.strip():
            payload, parse_err = safe_parse_json(stdout)
            if payload is None:
                return ReplayResult(
                    fixture_name=fixture.name,
                    status="PARSE_FAIL",
                    model=model,
                    duration_seconds=time.monotonic() - started,
                    raw_response=stdout[:8192],
                    detail=" ".join(filter(None, (parse_err, after_others(attempt, models)))),
                )
            validation = validate_against_spec(payload, fixture.specs)
            return ReplayResult(
                fixture_name=fixture.name,
                status=validation.status,
                model=model,
                duration_seconds=time.monotonic() - started,
                raw_response=stdout[:8192],
                validation=validation,
                detail=(
                    f"validated {len(fixture.specs)} target spec(s); "
                    f"{len(validation.findings)} findings. {after_others(attempt, models)}".rstrip(". ")
                ),
            )
        if err_class == "NOT_FOUND":
            return ReplayResult(
                fixture_name=fixture.name,
                status="GEMINI_UNAVAILABLE",
                duration_seconds=time.monotonic() - started,
                detail="gemini binary missing at invocation",
            )
        # R1 codex-R1-P2-01: deterministic non-capacity failures should NOT
        # be treated as exhaustion — fail fast on the first model
        if err_class in ("PROMPT_TOO_LARGE", "AUTH_FAILED", "ARGV_TOO_LONG", "OS_ERROR"):
            return ReplayResult(
                fixture_name=fixture.name,
                status=err_class,
                model=model,
                duration_seconds=time.monotonic() - started,
                raw_response=raw_stdout[:2048],
                detail=f"{err_class}. Provider error text withheld.",
            )
        # CAPACITY / TIMEOUT / generic non-zero → walk fallback chain

    # Reaching here = all models exhausted with capacity/timeout/generic errors
    return ReplayResult(
        fixture_name=fixture.name,
        status="MODELS_EXHAUSTED",
        model=used_model,
        duration_seconds=time.monotonic() - started,
        raw_response=raw_stdout[:2048],
        detail=(
            f"All gemini models exhausted ({', '.join(models)}). "
            f"Last err_class={last_err_class or 'unknown'}. Provider error text withheld."
        ),
    )


def replay_directory(
    fixtures_root: str | Path,
    *,
    models: tuple[str, ...] | None = None,
    timeout_s: int = DEFAULT_TIMEOUT_S,
) -> list[ReplayResult]:
    """Walk a directory of fixtures (one per subdir) + replay each."""
    root = Path(fixtures_root)
    try:
        if _linked(root):
            raise ValueError("Linked fixture root")
        if not root.exists():
            return []
        folders = sorted((p for p in root.iterdir() if not p.name.startswith(".") and (_linked(p) or p.is_dir())),
                         key=lambda p: p.name)
    except (OSError, ValueError, RuntimeError):
        return [ReplayResult(root.name, "FIXTURE_INVALID", detail="Cannot read the fixture folder directly.")]
    out: list[ReplayResult] = []
    for fd in folders:
        try:
            fixture = load_fixture(fd)
        except ValueError as e:
            out.append(ReplayResult(
                fixture_name=fd.name,
                status="FIXTURE_INVALID",
                detail=str(e),
            ))
            continue
        out.append(replay_fixture(fixture, models=models, timeout_s=timeout_s))
    return out
