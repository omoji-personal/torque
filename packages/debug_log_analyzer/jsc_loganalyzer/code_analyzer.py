"""
Salesforce Code Analyzer v5 wrapper — static-analysis → loganalyzer Finding/score shape.

Task B2(a). NOT a slash command (R3-7: must not break A7's command-count==40
assertion). Invokable as a module:

    python3 -m jsc_loganalyzer.code_analyzer --workspace <path>
    python3 -m jsc_loganalyzer.code_analyzer --json-input <captured.json>   # offline

It shells `sf code-analyzer run` (static analysis — NO org needed), reads the v5
JSON, maps each violation's 1-5 severity into the P0/P1/P2 Finding shape
(reusing jsc_loganalyzer.score.Finding), prints a 0-100 health-score report plus
a findings summary, and exits NON-ZERO when any P0/P1 finding is present.

Severity mapping (documented; mirrors the loganalyzer convention where
Finding.severity is 1=P0, 2=P1, 3=P2):

    Code Analyzer sev 1  -> Finding severity 1  (P0)   "Critical"
    Code Analyzer sev 2  -> Finding severity 2  (P1)   "High"
    Code Analyzer sev 3  -> Finding severity 3  (P2)   "Moderate"
    Code Analyzer sev 4  -> Finding severity 3  (P2)   "Low"
    Code Analyzer sev 5  -> Finding severity 3  (P2)   "Info"

Rationale: Code Analyzer's 5-level scale is collapsed to the 3-level Finding scale.
sev1/sev2 are the only levels that should block a ship (they map to the
score-impacting P0/P1 deductions), so sev3-5 all fold into the lowest
band (P2). The CI exit-code gate fires on P0/P1 only — consistent with the
existing ship-gate discipline (0 P0 / 0 P1).

Adopted 2026-06-13 (Phase B2(a)).
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path

from jsc_loganalyzer.score import Finding, Result, score_findings

try:  # the shared launcher finds sf where Windows installs it as a batch file
    from jsc_common.tools import run as run_tool
except ImportError:
    run_tool = subprocess.run

# Subprocess timeout for the `sf code-analyzer run` invocation. Mandatory per
# verify-harness-patterns.md "Subprocess timeouts (mandatory)". Static analysis
# of a large workspace can be slow, so this is generous (10 min) but still
# bounded so a hung CLI can't hang the harness/CI.
ANALYZER_TIMEOUT_SECONDS = 600

# Code Analyzer sev (1-5) -> Finding.severity (1=P0, 2=P1, 3=P2). See the
# module docstring for the rationale.
_SEVERITY_MAP = {1: 1, 2: 2, 3: 3, 4: 3, 5: 3}


def map_severity(ca_severity: int) -> int:
    """Map a Code Analyzer 1-5 severity to a Finding severity (1/2/3).

    Unknown / out-of-range severities fall back to the lowest band (P2) so a
    future Code Analyzer scale change can never silently escalate to a blocking
    finding.
    """
    return _SEVERITY_MAP.get(ca_severity, 3)


def _primary_location(violation: dict) -> dict:
    """Return the violation's primary location dict (or {} if absent)."""
    locations = violation.get("locations") or []
    if not locations:
        return {}
    idx = violation.get("primaryLocationIndex", 0)
    if not isinstance(idx, int) or idx < 0 or idx >= len(locations):
        idx = 0
    loc = locations[idx]
    return loc if isinstance(loc, dict) else {}


def violations_to_findings(report: dict) -> list[Finding]:
    """Convert a parsed v5 Code Analyzer report dict into Findings.

    Each `violations[]` entry (fields: engine, rule, severity, locations[],
    message) becomes one Finding whose `category` encodes the engine+rule and
    whose `context` carries the file:line location.
    """
    findings: list[Finding] = []
    for v in report.get("violations") or []:
        if not isinstance(v, dict):
            continue
        ca_sev = v.get("severity")
        ca_sev = ca_sev if isinstance(ca_sev, int) else 5
        engine = v.get("engine", "unknown")
        rule = v.get("rule", "unknown")
        message = v.get("message", "")
        loc = _primary_location(v)
        file_path = loc.get("file", "")
        start_line = loc.get("startLine", 0)
        line = start_line if isinstance(start_line, int) else 0
        context = f"{file_path}:{line}" if file_path else ""
        findings.append(
            Finding(
                category=f"{engine}:{rule}",
                severity=map_severity(ca_sev),
                message=message,
                line=line,
                context=context,
            )
        )
    return findings


class NotInstalled(RuntimeError):
    """The sf CLI or its code-analyzer plugin is not installed."""


INSTALL_HINT = ("install the Salesforce CLI, then `sf plugins install code-analyzer` "
                "(the flow engine also needs Python 3.10+ on PATH)")
_MISSING_PLUGIN = ("is not a sf command", "command code-analyzer", "not found: code-analyzer",
                   "code-analyzer:run not found")


def run_code_analyzer(workspace: str | None, output_file: str, *, targets=(), rule_selectors=(),
                      cwd: str | None = None, env: dict | None = None) -> dict:
    """Shell `sf code-analyzer run` and return the parsed v5 JSON report.

    Static analysis: NO target org. Honors a bounded subprocess timeout per
    verify-harness-patterns.md. Raises NotInstalled when sf or the plugin is
    missing and RuntimeError on any other failure to invoke or parse, so the
    caller can surface an actionable message.

    targets: files or folders inside the workspace (`--target`, repeated).
    rule_selectors: `--rule-selector` values, repeated; their union runs. The
    default run is "Recommended", which leaves out the flow engine's
    MissingFaultHandler, MissingDescription, UnreachableElement and
    UnusedResource rules; add "flow" to include every flow rule.
    cwd: where the analyzer runs, so a project's code-analyzer.yml applies.
    """
    cmd = [
        "sf", "code-analyzer", "run",
        "--output-file", output_file,
        "--view", "detail",
    ]
    if workspace:
        cmd += ["--workspace", workspace]
    for selector in rule_selectors:
        cmd += ["--rule-selector", selector]
    for target in targets:
        cmd += ["--target", target]
    # Run in a private sibling directory. Only a validated report can take
    # the requested name, and a competing writer cannot be overwritten.
    out_path = (Path(cwd or ".") / output_file).absolute()
    try:
        from torque.workspace import publish_new, temporary_directory
        with temporary_directory(out_path.parent, "tmp") as folder:
            staged = folder / "report.json"
            cmd[cmd.index("--output-file") + 1] = str(staged)
            report = _run_report(cmd, staged, cwd, env)
            publish_new(staged, out_path)
            return report
    except FileExistsError as exc:
        raise RuntimeError("Report already exists. Choose a new --output-file.") from exc
    except (OSError, UnicodeError) as exc:
        raise RuntimeError(f"Could not run the analyzer or save the report ({type(exc).__name__})") from exc


def _run_report(cmd, out_path, cwd, env) -> dict:
    try:
        proc = run_tool(
            cmd,
            capture_output=True,
            text=True,
            timeout=ANALYZER_TIMEOUT_SECONDS,
            check=False,
            **({"cwd": cwd} if cwd else {}),
            **({"env": env} if env is not None else {}),
        )
    except subprocess.TimeoutExpired:
        raise RuntimeError(
            f"sf code-analyzer run exceeded {ANALYZER_TIMEOUT_SECONDS}s timeout; "
            f"narrow the --workspace to a smaller dir/file and retry."
        )
    except FileNotFoundError:
        raise NotInstalled(f"sf CLI not found on PATH; {INSTALL_HINT}.")
    if not out_path.exists() and any(m in (proc.stderr or "") + (proc.stdout or "") for m in _MISSING_PLUGIN):
        raise NotInstalled(f"the code-analyzer plugin is not installed; {INSTALL_HINT}.")
    if proc.returncode or out_path.is_symlink() or not out_path.is_file() or not out_path.stat().st_size:
        raise RuntimeError(f"sf code-analyzer run did not complete with a report (exit {proc.returncode})")
    try:
        return load_report(str(out_path))
    except (OSError, ValueError, RecursionError) as exc:
        raise RuntimeError("Could not read a valid Code Analyzer JSON report") from exc


def load_report(json_input: str) -> dict:
    """Load a captured v5 Code Analyzer JSON report from a file (offline path)."""
    report = json.loads(Path(json_input).read_text(encoding="utf-8-sig"))
    if not isinstance(report, dict) or not isinstance(report.get("violations"), list):
        raise ValueError("expected a Code Analyzer report with a violations list")
    violations = report["violations"]
    if any(not isinstance(row, dict) or type(row.get("severity")) is not int for row in violations):
        raise ValueError("a violation is missing its severity")
    if any(row["severity"] not in _SEVERITY_MAP for row in violations):
        raise ValueError("invalid analyzer severity")
    if not isinstance(report.get("versions", {}), dict):
        raise ValueError("invalid analyzer versions")
    for row in violations:
        locations = row.get("locations", [])
        index = row.get("primaryLocationIndex", 0)
        if (not isinstance(locations, list) or any(not isinstance(loc, dict) for loc in locations)
                or type(index) is not int or not 0 <= index < max(1, len(locations))):
            raise ValueError("invalid analyzer violation locations")
    counts = report.get("violationCounts", {})
    actual = {"total": len(violations)}
    for severity in range(1, 6):
        actual[f"sev{severity}"] = sum(row["severity"] == severity for row in violations)
    if not isinstance(counts, dict) or any(
        key in counts and (type(counts[key]) is not int or counts[key] != value)
        for key, value in actual.items()
    ):
        raise ValueError("the reported violation counts do not match the listed violations")
    return report


def render_report(findings: list[Finding], report: dict) -> str:
    """Render a 0-100-style health-score report + findings summary as text."""
    score = score_findings(findings)
    p0 = sum(1 for f in findings if f.severity == 1)
    p1 = sum(1 for f in findings if f.severity == 2)
    p2 = sum(1 for f in findings if f.severity == 3)
    counts = report.get("violationCounts") or {}
    versions = report.get("versions") or {}

    lines: list[str] = []
    lines.append(f"Code Analyzer health score: {score}/100")
    ca_ver = versions.get("code-analyzer", "?")
    lines.append(f"  (Code Analyzer engine bundle: code-analyzer {ca_ver})")
    lines.append(f"  P0 (Critical): {p0}")
    lines.append(f"  P1 (High):     {p1}")
    lines.append(f"  P2 (Moderate/Low/Info): {p2}")
    def reported(key: str) -> str:
        value = counts.get(key) if isinstance(counts, dict) else None
        return str(value) if type(value) is int and value >= 0 else "not reported"

    lines.append("  raw sev counts: " + ", ".join(f"sev{n}={reported(f'sev{n}')}" for n in range(1, 6))
                 + f" (total {reported('total')})")
    lines.append("")
    if findings:
        # P0/P1 first, then P2, preserving input order within each band.
        ordered = sorted(findings, key=lambda f: f.severity)
        shown = ordered[:30]
        for f in shown:
            # Finding.severity 1/2/3 displays as P0/P1/P2.
            plabel = f"P{f.severity - 1}"
            lines.append(f"  [{plabel}] {f.category}: {f.message}")
            if f.context:
                lines.append(f"    at: {f.context}")
        if len(ordered) > len(shown):
            lines.append(f"  ... and {len(ordered) - len(shown)} more")
    else:
        lines.append("  No violations found. Clean.")
    return "\n".join(lines)


def has_blocking(findings: list[Finding]) -> bool:
    """True iff any P0 (sev 1) or P1 (sev 2) finding is present."""
    return any(f.severity in (1, 2) for f in findings)


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Wrapper around Salesforce Code Analyzer v5: shells "
                    "`sf code-analyzer run`, maps violations into Torque "
                    "Finding/score shape, exits non-zero on P0/P1.",
    )
    parser.add_argument(
        "--workspace",
        help="Path passed to `sf code-analyzer run --workspace` (a dir or file "
             "subset of the codebase to analyze). Defaults to the analyzer's "
             "own default (current dir) when omitted.",
    )
    parser.add_argument(
        "--output-file",
        help="New file for the analyzer JSON (default: a temp file). Existing files are kept. "
             "Ignored when --json-input is used.",
    )
    parser.add_argument(
        "--json-input",
        "--from-json",
        dest="json_input",
        metavar="FILE",
        help="Parse a CAPTURED Code Analyzer v5 JSON file OFFLINE without "
             "invoking sf (used by the unit test / replay).",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit machine-readable JSON (the loganalyzer Result shape) instead of text.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv if argv is not None else sys.argv[1:])

    if args.json_input is not None:
        try:
            report = load_report(args.json_input)
        except (OSError, ValueError, RecursionError) as exc:
            print(f"ERROR: could not read --json-input ({type(exc).__name__})", file=sys.stderr)
            return 2
    else:
        try:
            if args.output_file is not None:
                report = run_code_analyzer(args.workspace, args.output_file)
            else:
                with tempfile.TemporaryDirectory() as folder:
                    report = run_code_analyzer(args.workspace, str(Path(folder) / "report.json"))
        except (RuntimeError, OSError) as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 2

    findings = violations_to_findings(report)
    score = score_findings(findings)

    if args.json:
        result = Result(score=score, findings=findings)
        print(json.dumps(result.to_dict(), indent=2))
    else:
        print(render_report(findings, report))

    # Exit non-zero when any P0/P1 finding is present; 0 otherwise.
    return 1 if has_blocking(findings) else 0


if __name__ == "__main__":
    sys.exit(main())
