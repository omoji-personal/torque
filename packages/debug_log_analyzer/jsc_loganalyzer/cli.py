"""
jsc-loganalyzer CLI entry point.

Adopted 2026-05-04 from claudeblazer (Apache-2.0). TAA Phase 5 P2-3.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

from jsc_common.coverage import closing_line
from jsc_loganalyzer.parsers import coverage, run_all_parsers
from jsc_loganalyzer.score import Result, score_findings

try:  # the shared launcher finds sf where Windows installs it as a batch file
    from jsc_common.tools import run as run_tool
except ImportError:
    run_tool = subprocess.run

# Hard cap on how many ApexLogs a single bounded-lookback run will fetch +
# analyze. Bounds both the sf-CLI cost and the analysis time so the run stays
# within the post-deploy hook's ~120s subprocess timeout. (TAA B3.)
MAX_LOOKBACK_LOGS = 10

# Default lookback window for --since-deploy / bare --target-org's bounded path.
# A PostToolUse hook has NO pre-deploy timestamp, so "since deploy" can only be
# approximated by a bounded recent-log window; the hook supplies its own
# --since <iso>, and this is the in-CLI fallback for the back-compat alias.
DEFAULT_LOOKBACK_SECONDS = 600

# Accepted shape for a SOQL StartTime datetime literal (unquoted). Covers the
# ISO-8601 instants the post-deploy hook emits, e.g. 2026-06-13T10:00:00Z or
# 2026-06-13T10:00:00.000+0000 / +00:00.
_DATETIME_LITERAL = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})$"
)

# A query that ran and found no log analyzed nothing: that is missing evidence,
# not a clean result, and it is reported with what to do next.
NO_LOGS_SCOPE = "no_logs_found"
NO_LOGS_NEXT_STEP = ("Set a debug-log trace flag for the user who runs the change, reproduce it, "
                     "then rerun with --since set to a time just before the reproduction.")


NO_EVENTS_SCOPE = "no_log_events"


def _read(path: str) -> str:
    """A log file's text. Windows PowerShell's `>` saves UTF-16."""
    data = Path(path).read_bytes()
    return data.decode("utf-16" if data[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig")


class LogFetchError(RuntimeError):
    """The ApexLog query or the log bodies could not be read. An org with no logs is not this."""


class UnreadLogs(LogFetchError):
    """Some listed logs could not be fetched; `bodies` holds the ones that were, `names` the Ids of the others."""

    def __init__(self, bodies: list[str], unread: int, listed: int, why: str, names: list[str] | None = None):
        super().__init__(f"{unread} of {listed} log(s) could not be fetched ({why})")
        self.bodies, self.unread, self.names = bodies, unread, names or []


class LogText(str):
    """The body of a log that knows its Id, for the closing line."""
    log_id = ""


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Closed-loop debug-log analyzer with 0–100 health score.",
        epilog="Two modes. --log-file analyzes one local log, the strongest evidence when it is the exact one. "
               "--target-org fetches and analyzes a bounded recent set (--since, --limit), not the log of an exact "
               "job or user; --since-deploy is a recent-time approximation. Exit 0 with logs_analyzed: 0 when no log "
               "exists in the window: nothing was checked. Exit 2 when a query or retrieval failed: the logs that "
               "were read are still analyzed, and logs_unread counts the rest. Exit 2 without a score when the file or "
               "the logs hold no debug-log events. logs_cut_off counts logs Salesforce cut at its size limit. The score summarizes the analyzer's "
               "heuristics, not org health.",
    )
    parser.add_argument("--log-file", help="Local path to a debug log to analyze")
    parser.add_argument("--target-org", help="sf CLI alias to fetch logs from")
    parser.add_argument(
        "--since",
        metavar="ISO",
        help="Bounded recent-log analysis: fetch + analyze every ApexLog with "
             "StartTime >= <ISO> (newest first, capped at %d logs) and aggregate "
             "the findings. ISO-8601 UTC, e.g. 2026-06-13T10:00:00Z." % MAX_LOOKBACK_LOGS,
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=MAX_LOOKBACK_LOGS,
        help="Cap on logs analyzed in a --since window (hard-capped at %d)." % MAX_LOOKBACK_LOGS,
    )
    parser.add_argument(
        "--since-deploy",
        action="store_true",
        help="Back-compat alias: enable bounded recent-log analysis using the "
             "default lookback window (now - %ds). It does not know when the "
             "deploy started, so this is a bounded approximation, NOT a "
             "true deploy-start capture. Equivalent to --since <now-%ds>; pass "
             "--since with the deploy's start time instead when you know it." % (
                 DEFAULT_LOOKBACK_SECONDS, DEFAULT_LOOKBACK_SECONDS),
    )
    parser.add_argument("--json", action="store_true", help="Emit JSON output")
    parser.add_argument("--quiet", action="store_true", help="Suppress per-finding output")
    return parser.parse_args(argv)


def _default_since_iso() -> str:
    """ISO-8601 UTC timestamp for `now - DEFAULT_LOOKBACK_SECONDS` (the
    --since-deploy back-compat default)."""
    import datetime

    now = datetime.datetime.now(datetime.timezone.utc)
    since = now - datetime.timedelta(seconds=DEFAULT_LOOKBACK_SECONDS)
    return since.strftime("%Y-%m-%dT%H:%M:%SZ")


def fetch_latest_log(target_org: str) -> str:
    """Fetch the body of the single most recent ApexLog ("" when the org has none)."""
    bodies = fetch_recent_logs(target_org, since_iso=None, limit=1)
    return bodies[0] if bodies else ""


def fetch_recent_logs(target_org: str, since_iso: str | None, limit: int) -> list[str]:
    """Fetch the bodies of up to `limit` recent ApexLogs (newest first).

    If `since_iso` is provided, restrict to logs with StartTime >= since_iso.
    `limit` is hard-capped at MAX_LOOKBACK_LOGS. Returns [] only when the query
    ran and found no log. A query that fails or cannot be read raises
    LogFetchError; listed logs whose bodies cannot be fetched raise UnreadLogs,
    which carries the bodies that were.
    """
    capped = max(1, min(limit, MAX_LOOKBACK_LOGS))
    # StartTime is a SOQL datetime literal (no surrounding quotes). The caller
    # supplies an ISO-8601 instant (the hook computes now - lookback); we sanity-
    # check the shape so a malformed value can't build a broken query.
    query = "SELECT Id, StartTime FROM ApexLog"
    if since_iso is not None:
        if not _DATETIME_LITERAL.fullmatch(since_iso):
            raise LogFetchError("--since must be an ISO-8601 instant, such as 2026-06-13T10:00:00Z")
        query += " WHERE StartTime >= " + since_iso
    query += " ORDER BY StartTime DESC LIMIT %d" % capped

    try:
        list_proc = run_tool(
            ["sf", "data", "query", "--target-org", target_org, "--use-tooling-api",
             "--query", query, "--json"],
            capture_output=True, text=True, encoding="utf-8", errors="strict", timeout=60,
        )
    except (subprocess.TimeoutExpired, OSError, UnicodeError) as exc:
        raise LogFetchError(f"the ApexLog query could not run ({type(exc).__name__})") from exc
    if list_proc.returncode != 0:
        raise LogFetchError(f"the ApexLog query failed (sf exit {list_proc.returncode})")
    try:
        listing = json.loads(list_proc.stdout)
        result = listing["result"]
        records = result["records"]
    except (ValueError, KeyError, TypeError, RecursionError) as exc:
        raise LogFetchError("the ApexLog query result could not be read") from exc
    if not isinstance(records, list) or any(
            not isinstance(row, dict) or not isinstance(row.get("Id"), str) or not row["Id"].strip()
            for row in records):
        raise LogFetchError("the ApexLog query result could not be read")
    log_ids = [row["Id"] for row in records]
    status, total = listing.get("status", 0), result.get("totalSize", len(log_ids))
    if (type(status) is not int or status != 0 or result.get("done", True) is not True
            or type(total) is not int or total != len(log_ids) or len(log_ids) > capped
            or len(set(log_ids)) != len(log_ids)):
        raise LogFetchError("the ApexLog query result was incomplete or inconsistent")
    bodies: list[str] = []
    problems: list[str] = []
    for position, log_id in enumerate(log_ids):
        try:
            body_proc = run_tool(
                ["sf", "apex", "log", "get", "--target-org", target_org, "--log-id", log_id],
                capture_output=True, text=True, encoding="utf-8", errors="strict", timeout=60,
            )
        except (subprocess.TimeoutExpired, OSError, UnicodeError) as exc:
            # Stop: every further fetch could take its full timeout as well.
            problems.append(type(exc).__name__)
            if position + 1 < len(log_ids):
                problems.append(f"{len(log_ids) - position - 1} not attempted")
            break
        if body_proc.returncode != 0:
            problems.append(f"sf exit {body_proc.returncode}")
        elif not body_proc.stdout.strip():
            problems.append("empty body")
        else:
            body = LogText(body_proc.stdout)
            body.log_id = log_id
            bodies.append(body)
    if len(bodies) < len(log_ids):
        fetched = {body.log_id for body in bodies}
        raise UnreadLogs(bodies, len(log_ids) - len(bodies), len(log_ids), ", ".join(dict.fromkeys(problems)),
                         [log_id for log_id in log_ids if log_id not in fetched])
    return bodies


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv if argv is not None else sys.argv[1:])

    # Resolve the lookback window. --since wins; --since-deploy maps to the
    # bounded default; bare --target-org keeps the single-most-recent default.
    since_iso = args.since
    if since_iso is None and args.since_deploy:
        since_iso = _default_since_iso()

    unread, problem, unread_names = 0, "", []
    if args.log_file is not None and args.target_org is not None:
        print("ERROR: select only one of --log-file and --target-org", file=sys.stderr)
        return 2
    if args.log_file is not None:
        try:
            log_texts = [_read(args.log_file)]
        except (OSError, UnicodeError) as exc:
            reason = exc.strerror if isinstance(exc, OSError) else "invalid UTF-8 or UTF-16 text"
            message = f"cannot read {args.log_file}: {reason or type(exc).__name__}"
            if args.json:
                print(json.dumps({"error": message, "score": None, "findings": []}))
            else:
                print(f"ERROR: {message}", file=sys.stderr)
            return 2
    elif args.target_org:
        try:
            if since_iso is not None:
                log_texts = fetch_recent_logs(args.target_org, since_iso, args.limit)
            else:
                single = fetch_latest_log(args.target_org)
                log_texts = [single] if single else []
        except UnreadLogs as exc:
            # Analyze what was read, then report the run as incomplete.
            log_texts, unread, problem, unread_names = exc.bodies, exc.unread, str(exc), exc.names
        except LogFetchError as exc:
            if args.json:
                print(json.dumps({"error": f"could not fetch log: {exc}", "score": None, "findings": []}))
            else:
                print(f"ERROR: could not fetch log(s) from target org: {exc}", file=sys.stderr)
            return 2
        if not log_texts and not unread:
            window = f" since {since_iso}" if since_iso else ""
            if args.json:
                # No score: nothing was analyzed.
                print(json.dumps({**Result(score=0).to_dict(), "score": None, "logs_analyzed": 0,
                                  "analysis_scope": NO_LOGS_SCOPE, "next_step": NO_LOGS_NEXT_STEP}, indent=2))
            else:
                print(f"jsc-loganalyzer: no debug log found in {args.target_org}{window}; nothing was analyzed.")
                print(f"  {NO_LOGS_NEXT_STEP}")
            return 0
    else:
        print("ERROR: provide either --log-file or --target-org", file=sys.stderr)
        return 2

    # A text without log events is no evidence: it gets no score.
    names = [Path(args.log_file).name if args.log_file else getattr(text, "log_id", "") or f"log {n}"
             for n, text in enumerate(log_texts, start=1)]
    looked_at = [(name, text, *coverage(text)) for name, text in zip(names, log_texts)]
    covered = [(text, cut) for _, text, judged, cut in looked_at if judged]
    left = [(name, "no debug-log events") for name, _, judged, _ in looked_at if not judged]
    left += [(name, "could not be fetched") for name in unread_names]
    in_part = [name for name, _, judged, cut in looked_at if judged and cut]
    total = len(covered) + len(left)
    closing = closing_line(total, left, "log", "in this file" if args.log_file else f"from {args.target_org}", "analyzed")
    if in_part:
        closing += f" Cut off, so only read in part: {', '.join(in_part)}."
    without_events, cut_off = len(log_texts) - len(covered), sum(cut for _, cut in covered)
    coverage_report = {"logs": total, "checked": len(covered), "line": closing,
                       "not_checked": [{"name": name, "why": why} for name, why in left]}
    if log_texts and not covered:
        source = args.log_file or f"{len(log_texts)} log(s) from {args.target_org}"
        why = f"no debug-log events in {source}, so nothing was analyzed" + (f"; {problem}" if unread else "")
        if args.json:
            print(json.dumps({**Result(score=0).to_dict(), "score": None, "logs_analyzed": 0,
                              "logs_without_events": without_events, "logs_unread": unread,
                              "coverage": coverage_report, "analysis_scope": NO_EVENTS_SCOPE, "error": why}, indent=2))
        else:
            print(f"ERROR: {why}", file=sys.stderr)
        return 2
    log_texts = [text for text, _ in covered]

    # Aggregate findings across every analyzed log.
    findings = []
    failed = []
    for log_text in log_texts:
        findings.extend(run_all_parsers(log_text, failed=failed))
    if failed:
        error = "Log analysis incomplete. Could not run " + ", ".join(dict.fromkeys(failed))
        if args.json:
            print(json.dumps({**Result(0, findings).to_dict(), "score": None, "error": error}))
        else:
            print(f"ERROR: {error}", file=sys.stderr)
        return 2
    score = score_findings(findings)
    result = Result(score=score, findings=findings)

    if args.json:
        payload = {**result.to_dict(), "logs_analyzed": len(log_texts), "analysis_scope": "provided_file" if args.log_file else ("recent_available_logs" if since_iso else "latest_available_log")}
        payload["coverage"] = coverage_report
        if without_events:
            payload["logs_without_events"] = without_events
            payload["error"] = f"{without_events} log(s) contained no debug-log events"
        if cut_off:
            payload["logs_cut_off"] = cut_off
        if unread:
            payload.update(logs_unread=unread, error=f"could not fetch log: {problem}")
            if not log_texts:
                payload["score"] = None  # nothing was analyzed
        print(json.dumps(payload, indent=2))
    else:
        if log_texts:
            print(f"jsc-loganalyzer health score: {score}/100")
            print(f"  P0: {sum(1 for f in findings if f.severity == 1)}")
            print(f"  P1: {sum(1 for f in findings if f.severity == 2)}")
            print(f"  P2: {sum(1 for f in findings if f.severity == 3)}")
            if cut_off:
                print(f"  {cut_off} of {len(log_texts)} log(s) cut off: the missing part is not in the score. Lower "
                      "the log levels and reproduce it for a whole log.")
            print()
        if findings and not args.quiet:
            for f in findings[:20]:
                # Finding.severity 1/2/3 displays as P0/P1/P2, as in the counts above.
                print(f"  [P{f.severity - 1}] {f.category}: {f.message}")
                if f.context:
                    print(f"    context: {f.context[:120]}")
            if len(findings) > 20:
                print(f"  ... and {len(findings) - 20} more")
        print(closing)
        if unread:
            print(f"ERROR: could not fetch log(s) from target org: {problem}", file=sys.stderr)

    # Logs that were selected but not read leave the analysis incomplete.
    return 2 if unread or without_events else 0


if __name__ == "__main__":
    sys.exit(main())
