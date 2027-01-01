"""post_deploy_polling.py — background polling for async sf operations.

Phase I.4-extended-2 (v7.17.0). Some sf operations are async (bulk jobs,
multi-hour deploys, package installs). The wrapper records `deploy_id` /
`bulk_job_id` in the snapshot manifest at submission time, but the post-finalize
phase can only run if the operator waits synchronously. This module provides:

1. **Queue model**: a JSON queue at $JSC_REVERT_DIR/_polling_queue/ that holds
   "this snapshot is waiting on this job id" entries.
2. **Poll worker**: a daemonizable poller that iterates the queue, runs
   `sf project deploy report --job-id <id> --json` (or its bulk or package
   equivalent, rebuilt by report_command() and never read from the queue),
   updates the snapshot manifest with terminal status when the job completes,
   removes from queue, and writes a synthesis line to the audit log.
3. **Operator-friendly invocations**:
   - `jsc post-deploy poll` — one-shot pass; exits 0 when queue is empty
   - `jsc post-deploy daemon` — loops until SIGINT/SIGTERM; useful with
     `launchd` / `systemd` / `nohup`

Out of scope (operator may set this up themselves):
- launchd plist for macOS auto-start
- systemd unit file for Linux
- CI / cron registration

Design notes:
- Queue entries are append-only JSONL; consumed entries are tombstoned (not
  deleted) so a restart can replay safely
- Locking: a per-queue-file lockfile prevents two daemons from racing
- Backoff: per-entry retry counter + exponential delay (60s → 5min → 30min);
  giving up after MAX_RETRIES marks the snapshot as `polling_exhausted`
"""

from __future__ import annotations
from jsc_common.workspace import state_dir

import argparse
from contextlib import ExitStack, contextmanager
import json
import os
import re
import signal
import sys
import time
import uuid
from pathlib import Path
from typing import Any

from .org_sequence import _lock_exclusive, _unlock
from . import bundle, evidence_json, manifest as mf
from .job_outcomes import bulk_outcome, deploy_outcome, deployed_components, package_response

# ── Defaults (operator override via env) ─────────────────────────────────────
DEFAULT_QUEUE_DIR = None

def _queue_dir():
    return state_dir("revert", legacy_env="JSC_REVERT_DIR") / "_polling_queue"
DEFAULT_POLL_INTERVAL_S = int(os.environ.get("JSC_REVERT_POLL_INTERVAL_S", "60"))
DEFAULT_MAX_RETRIES = int(os.environ.get("JSC_REVERT_POLL_MAX_RETRIES", "20"))
DEFAULT_DAEMON_TIMEOUT_S = int(os.environ.get("JSC_REVERT_POLL_DAEMON_TIMEOUT_S", "0"))  # 0 = forever

# ── Queue entry shape ────────────────────────────────────────────────────────
# {
#   "queue_entry_id": "<uuid>",
#   "snapshot_id": "<short_hash>",
#   "org_id_short": "00DPP0000004XYZ",
#   "alias": "sample-prod",
#   "operation_type": "data_bulk_update" | "deploy_metadata" | "package_install",
#   "job_id": "750ABC0000XYZ",
#   "submitted_at": "2026-05-15T23:00:00Z",
#   "retry_count": 0,
#   "next_poll_at": "2026-05-15T23:01:00Z",
#   "status": "pending" | "complete" | "failed" | "polling_exhausted" | "tombstoned"
# }

# What asks for each kind of job, and the option its ID follows. Every other kind that has a wrapper is a deployment.
_REPORTS = {"data_bulk_import": ("data", "import", "resume", "--job-id"),
            "data_bulk_update": ("data", "update", "resume", "--job-id"),
            "data_bulk_upsert": ("data", "upsert", "resume", "--job-id"),
            "data_bulk_delete": ("data", "delete", "resume", "--job-id"),
            "package_install": ("package", "install", "report", "--request-id"),
            "package_uninstall": ("package", "uninstall", "report", "--request-id"),
            **dict.fromkeys(("deploy_metadata", "deploy_quick_promote", "deploy_resume", "revert"),
                            ("project", "deploy", "report", "--job-id"))}
_JOB_ID = re.compile(r"[A-Za-z0-9]{15}(?:[A-Za-z0-9]{3})?")
_ALIAS = re.compile(r"[^\s\x00-\x1f-][^\x00-\x1f]*")


def report_command(entry: dict) -> list[str] | None:
    """The status command for this entry's job, or None when it names no plain job.

    The queue is an ordinary file in the client's folder. A command stored there would run with the consultant's org
    sign-ins, unseen by the gate, so none is stored and one left by an earlier version is ignored.
    """
    kind, job_id, alias = (entry.get(key) for key in ("operation_type", "job_id", "alias"))
    if not all(isinstance(value, str) for value in (kind, job_id, alias)):
        return None
    if kind not in _REPORTS or not _JOB_ID.fullmatch(job_id) or not _ALIAS.fullmatch(alias):
        return None
    *words, option = _REPORTS[kind]
    return ["sf", *words, "--target-org", alias, option, job_id, "--json"]


_TOMBSTONE_STATUSES = ("complete", "applied_partial", "failed", "polling_exhausted", "tombstoned")


def enqueue(snapshot_id: str, org_id_short: str, alias: str,
            operation_type: str, job_id: str,
            queue_dir: Path | None = None) -> str:
    """Add an entry to the polling queue. Returns queue_entry_id."""
    qd = queue_dir or _queue_dir()
    qd.mkdir(parents=True, exist_ok=True, mode=0o700)
    queue_file = qd / "queue.jsonl"
    entry = {
        "queue_entry_id": uuid.uuid4().hex[:16],
        "snapshot_id": snapshot_id,
        "org_id_short": org_id_short,
        "alias": alias,
        "operation_type": operation_type,
        "job_id": job_id,
        "submitted_at": _iso_now(),
        "retry_count": 0,
        "next_poll_at": _iso_now(offset_s=DEFAULT_POLL_INTERVAL_S),
        "status": "pending",
    }
    with _queue_lock(qd):
        if queue_file.is_symlink():
            raise ValueError("The polling queue must be a local file.")
        with open(queue_file, "a+b", opener=lambda path, flags: os.open(path, flags, 0o600)) as f:
            separator = b""
            if f.tell():
                f.seek(-1, os.SEEK_END)
                if f.read(1) != b"\n":
                    separator = b"\n"
            f.write(separator + json.dumps(entry).encode("utf-8") + b"\n")
    return entry["queue_entry_id"]


def poll_once(queue_dir: Path | None = None, target_org: str | None = None) -> dict:
    """Run one pass of the queue, or of one org's entries in it. Returns {polled, completed, failed, deferred}."""
    qd = queue_dir or _queue_dir()
    queue_file = qd / "queue.jsonl"
    try:
        queue_file.lstat()
    except FileNotFoundError:
        return {"polled": 0, "completed": 0, "partial": 0, "failed": 0, "deferred": 0, "exhausted": 0}

    stats = {"polled": 0, "completed": 0, "partial": 0, "failed": 0, "deferred": 0, "exhausted": 0}

    with _queue_lock(qd):
        entries = _load_entries(queue_file)
        now = _iso_now()
        for e in entries:
            # Leave incomplete rows intact for review. They cannot be polled or finalized.
            if (not isinstance(e, dict) or not {"alias", "operation_type", "job_id", "status"} <= e.keys()
                    or any(not isinstance(e.get(k), str) or not e[k]
                           for k in ("queue_entry_id", "org_id_short", "snapshot_id", "next_poll_at"))
                    or not isinstance(e.get("observation_paths", []), list)
                    or type(e.get("retry_count")) is not int or e["retry_count"] < 0):
                continue
            if e.get("status") != "pending" or (target_org is not None and e.get("alias") != target_org):
                continue
            stats["polled"] += 1
            if e["next_poll_at"] > now:
                stats["deferred"] += 1
                continue
            outcome = _poll_one(e)
            terminal = {"complete": "completed", "applied_partial": "partial", "failed": "failed"}
            if outcome in terminal:
                if _update_snapshot_manifest(e, outcome) is False:
                    stats["deferred"] += 1
                    continue
                e["status"] = outcome
                stats[terminal[outcome]] += 1
            elif outcome == "deferred":
                stats["deferred"] += 1
            elif outcome == "pending":
                e["retry_count"] += 1
                if e["retry_count"] >= DEFAULT_MAX_RETRIES:
                    if _update_snapshot_manifest(e, "polling_exhausted") is False:
                        stats["deferred"] += 1
                        continue
                    e["status"] = "polling_exhausted"
                    stats["exhausted"] += 1
                else:
                    delay = _exp_backoff(e["retry_count"])
                    e["next_poll_at"] = _iso_now(offset_s=delay)

        # Atomic rewrite of queue.jsonl with updated entries
        _rewrite_queue(queue_file, entries)

    return stats


def run_daemon(queue_dir: Path | None = None,
               poll_interval_s: int = DEFAULT_POLL_INTERVAL_S,
               timeout_s: int = DEFAULT_DAEMON_TIMEOUT_S, target_org: str | None = None) -> int:
    """Loop poll_once until SIGINT/SIGTERM or timeout. Returns exit code."""
    qd = queue_dir or _queue_dir()
    qd.mkdir(parents=True, exist_ok=True, mode=0o700)

    stop = {"flag": False}
    def _handler(signum, frame):
        stop["flag"] = True

    with ExitStack() as handlers:
        for number in (signal.SIGINT, signal.SIGTERM):
            previous = signal.signal(number, _handler)
            handlers.callback(signal.signal, number, signal.SIG_DFL if previous is None else previous)

        deadline = time.monotonic() + timeout_s if timeout_s else None
        while not stop["flag"]:
            if deadline is not None and time.monotonic() >= deadline:
                print("[post-deploy-poll] timeout reached, exiting", flush=True)
                break
            stats = poll_once(qd, target_org)
            if stats["polled"] > 0 or stats["completed"] + stats["failed"] + stats["exhausted"] > 0:
                print(f"[post-deploy-poll] {stats}", flush=True)
            # Finish an active poll, but never sleep past the deadline or start a late poll.
            for _ in range(poll_interval_s):
                wait = 1 if deadline is None else min(1, deadline - time.monotonic())
                if stop["flag"] or wait <= 0:
                    break
                time.sleep(wait)

    return 0


# ── Internals ────────────────────────────────────────────────────────────────


def _iso_now(offset_s: int = 0) -> str:
    from datetime import datetime, timedelta, timezone
    return (datetime.now(timezone.utc) + timedelta(seconds=offset_s)).strftime("%Y-%m-%dT%H:%M:%SZ")


@contextmanager
def _queue_lock(queue_dir: Path):
    """Context manager for per-queue-dir advisory lock to prevent two daemons racing."""
    fd = os.open(queue_dir / ".lock", os.O_CREAT | os.O_RDWR, 0o600)
    try:
        _lock_exclusive(fd)
        try:
            yield
        finally:
            _unlock(fd)
    finally:
        os.close(fd)


def _load_entries(queue_file: Path) -> list:
    entries = []
    if queue_file.is_symlink():
        raise ValueError("The polling queue must be a local file.")
    try:
        stream = queue_file.open("rb")
    except FileNotFoundError:
        return entries
    with stream as f:
        for number, line in enumerate(f, 1):
            if not line.strip():
                continue
            try:
                entries.append(evidence_json.loads(line.decode("utf-8-sig")))
            except (ValueError, RecursionError):
                print(f"warning: kept unreadable queue line {number} for review", file=sys.stderr)
                entries.append(line)
    return entries


def _rewrite_queue(queue_file: Path, entries: list):
    content = b"".join(e if isinstance(e, bytes) else (json.dumps(e) + "\n").encode("utf-8") for e in entries)
    bundle.atomic_write_bytes(queue_file, content)


def _same_job(left, right) -> bool:
    """Use the same case-sensitive 15 characters as the deploy and bulk reports."""
    return (all(isinstance(value, str) and _JOB_ID.fullmatch(value) for value in (left, right))
            and left[:15] == right[:15])


def _check_job(entry: dict, saved: dict) -> None:
    """Check the operation and its submitted ID on each read of the manifest."""
    if "org" in saved and saved["org"].get("alias", entry["alias"]) != entry["alias"]:
        raise ValueError("Queued org alias differs from the snapshot")
    if "operation_type" in saved:
        kind = saved["operation_type"]
        if kind != entry.get("operation_type", kind):
            raise ValueError("Queued operation differs from the snapshot")
        if kind.startswith("data_bulk_"):
            key = "bulk_job_id"
        elif kind in ("package_install", "package_uninstall"):
            key = "install_request_id" if kind == "package_install" else "uninstall_request_id"
        else:
            key = "deploy_id"
        payload = saved.get("payload")
        if not isinstance(payload, dict) or not _same_job(payload.get(key), entry.get("job_id")):
            raise ValueError("Queued job differs from the snapshot")


def _poll_one(entry: dict) -> str:
    """Observe one exact job. Missing evidence remains pending; never resubmit.

    Resume/report may exit nonzero after a partial bulk write, so classification
    uses its structured result. Store each observation beside the private snapshot.
    """
    import subprocess
    from . import tool_launch
    command = report_command(entry)
    if command is None:
        return "pending"  # Nothing to ask an org about.
    try:
        snap_dir, saved = mf.load_by_id(entry["org_id_short"], entry["alias"], entry["snapshot_id"])
        _check_job(entry, saved)
    except (FileNotFoundError, ValueError, KeyError):
        return "pending"  # No private evidence destination: do not launch a report.

    report_cwd = snap_dir
    if entry.get('operation_type') in ('deploy_metadata', 'revert', 'deploy_quick_promote', 'deploy_resume'):
        from . import org_sequence
        lock_path = org_sequence.org_lock_path(entry['org_id_short'])
        if not org_sequence._is_stale(lock_path, org_sequence._try_read_lock(lock_path)):
            return 'deferred'  # The wrapper still owns its report/capture and stage.
        status = saved.get('snapshot_status')
        if status in ('complete', 'failed', 'applied_partial'):
            return status  # The wrapper already finished and may have removed its stage.
        report_cwd = saved.get('payload', {}).get('report_cwd', str(snap_dir))
        if not isinstance(report_cwd, str) or not report_cwd.strip() or "\x00" in report_cwd:
            return "pending"

    def observe(command):
        try:
            proc = tool_launch.run(command, capture_output=True, text=True, encoding="utf-8", errors="strict",
                                  timeout=60, cwd=report_cwd)
        except (subprocess.TimeoutExpired, OSError, UnicodeDecodeError) as exc:
            if isinstance(exc, UnicodeDecodeError):
                bundle.atomic_write_bytes(snap_dir / ("poll-invalid-utf8-" + uuid.uuid4().hex + ".bin"), exc.object)
            if snap_dir:
                artifact = snap_dir / ("poll-" + uuid.uuid4().hex + ".json")
                decode = lambda value: value.decode("utf-8", errors="replace") if isinstance(value, bytes) else value
                bundle.atomic_write_json(artifact, {"command": command, "error": str(exc),
                    "stdout": decode(getattr(exc, "stdout", None)), "stderr": decode(getattr(exc, "stderr", None))})
                entry.setdefault("observation_paths", []).append(str(artifact))
            return None, None
        stdout = proc.stdout
        try:
            parsed = evidence_json.loads(stdout)
            result = parsed.get("result") if isinstance(parsed, dict) else None
            if isinstance(result, dict) and "headers" in result:
                parsed = {**parsed, "result": {key: value for key, value in result.items() if key != "headers"}}
                stdout = json.dumps(parsed)
        except (ValueError, TypeError):
            parsed = None
        if snap_dir:
            artifact = snap_dir / ("poll-" + uuid.uuid4().hex + ".json")
            bundle.atomic_write_json(artifact, {"command": command, "exit_code": proc.returncode,
                                               "stdout": stdout, "stderr": proc.stderr})
            entry.setdefault("observation_paths", []).append(str(artifact))
        return parsed, proc.returncode

    data, code = observe(command)
    if not isinstance(data, dict):
        return "pending"
    op_type = entry.get("operation_type", "")
    if op_type.startswith("data_bulk_"):
        payload = saved.get("payload")
        status, job_id = bulk_outcome(data, code, entry.get("job_id"), payload=payload)
        results_command = ["sf", "data", "bulk", "results",
                           "--target-org", entry["alias"], "--job-id", job_id, "--json"]
        results, results_code = data, code
        # Current CLI errors retain JobComplete but omit counts. Results is a
        # read-only lookup; it writes CSVs only inside the located private bundle.
        if status in ("partial", "pending_finalize_required") and job_id and snap_dir:
            results, results_code = observe(results_command)
            status, _ = bulk_outcome(results, results_code, job_id, payload=payload)
            if status in ("partial", "pending_finalize_required"):
                result_data, result_code = observe(["sf", "api", "request", "rest",
                    f"/services/data/v62.0/jobs/ingest/{job_id}", "--method", "GET",
                    "--target-org", entry["alias"], "--json"])
                status, _ = bulk_outcome(result_data, result_code, job_id, payload=payload)
        if (op_type in ("data_bulk_upsert", "data_bulk_import") and status in ("complete", "applied_partial") and job_id
                and saved.get("snapshot_status") == "pending_finalize_required"):
            from .wrappers import data_bulk_upsert as upsert
            path = snap_dir / "after_success.csv"
            copied = upsert.copy_results(results, results_code, job_id, path)
            if not copied and results is data:  # Resume supplied counts alone.
                copied = upsert.copy_results(*observe(results_command), job_id, path)
            entry["_copied_results"] = copied
    elif op_type in ("package_install", "package_uninstall"):
        result = data.get("result")
        if not isinstance(result, dict):
            return "pending"
        if any(key in result and not _same_job(result[key], entry["job_id"]) for key in ("Id", "id")):
            return "pending"
        _, status = package_response(data, code)
    else:
        status, _ = deploy_outcome(data, code, entry.get("job_id"))
        selectors = saved.get("payload", {}).get("selectors", {})
        if status == "complete" and isinstance(selectors, dict) and not selectors.get("dry_run"):
            entry["_deployed_components"] = deployed_components(data)
    if status in ("complete", "applied_partial", "failed"):
        return status
    return "failed" if status == "abandoned" else "pending"


def _exp_backoff(retry_count: int) -> int:
    """60s → 120s → 240s → ... capped at 30min."""
    return min(60 * (2 ** (retry_count - 1)), 1800)


def _update_snapshot_manifest(entry: dict, final_status: str):
    """Best-effort: load the snapshot manifest, write atomic terminal state.

    Codex-R1-P2-01 closure: update both `post_deploy_polling` block AND the
    top-level `snapshot_status` field when the job reaches a terminal state.
    """
    from . import org_sequence
    from contextlib import nullcontext
    copied = entry.pop("_copied_results", False)
    components = entry.pop("_deployed_components", None)
    try:
        snap_dir, m = mf.load_by_id(entry["org_id_short"], entry["alias"],
                                     entry["snapshot_id"])
        _check_job(entry, m)
        org = m.get("org", {}).get("org_id_18")
        with org_sequence.idle_org(org[:15]) if org else nullcontext():
            if org and mf.load_by_id(entry["org_id_short"], entry["alias"], entry["snapshot_id"]) != (snap_dir, m):
                return False  # A discard or wrapper save won the race.
            return _save_outcome(snap_dir, m, entry, final_status, copied, components)
    except org_sequence.LockConflictError:
        return False
    except (OSError, ValueError):
        print("warning: could not match the polling result to a readable snapshot", file=sys.stderr)
        return False


def _save_outcome(snap_dir, m, entry, final_status, copied, components=None):
    m.setdefault("post_deploy_polling", {})
    m["post_deploy_polling"].update({
        "queue_entry_id": entry["queue_entry_id"],
        "job_id": entry["job_id"],
        "final_status": final_status,
        "finalized_at": _iso_now(),
        "retry_count": entry["retry_count"],
        "observation_paths": entry.get("observation_paths", []),
    })
    # Codex-R1-P2-01: update snapshot_status atomically. Map polling final_status
    # to manifest VALID_SNAPSHOT_STATUS.
    status_map = {
        "complete": "complete",
        "applied_partial": "applied_partial",
        "failed": "failed",
        "polling_exhausted": "polling_exhausted",
    }
    new_snapshot_status = status_map.get(final_status)
    if new_snapshot_status:
        # Only overwrite if the wrapper left it as pending_finalize_required
        if m.get("snapshot_status") == "pending_finalize_required":
            m["snapshot_status"] = new_snapshot_status
            if new_snapshot_status == "complete" and components is not None and isinstance(m.get("payload"), dict):
                m["payload"]["deployed_components"] = components
            if (new_snapshot_status == "complete" and m.get("operation_type") in ("package_install", "package_uninstall")
                    and m.get("phases", {}).get("post_finalize", {}).get("status") == "deferred"):
                m.update(snapshot_status="partial", mutation_succeeded=True)
                m["phases"]["post_finalize"].update(status="partial", error="Request completed after the original inventory check. Verify installed versions in the org.")
            if (new_snapshot_status == "complete"
                    and m.get("operation_type") in ("deploy_metadata", "data_bulk_update")
                    and m.get("phases", {}).get("pre_snapshot", {}).get("status") in ("failed", "partial")):
                m.update(snapshot_status="partial", mutation_succeeded=True)
            if (new_snapshot_status in ("complete", "applied_partial")
                    and m.get("operation_type") in ("data_bulk_upsert", "data_bulk_import")):
                from .wrappers import data_bulk_import, data_bulk_upsert
                wrapper = data_bulk_upsert if m["operation_type"] == "data_bulk_upsert" else data_bulk_import
                problem = wrapper.check_results(m["payload"], snap_dir / "after_success.csv",
                                                copied, new_snapshot_status == "complete")
                if problem:
                    print(f"warning: {problem}", file=sys.stderr)
                    m.setdefault("phases", {}).setdefault("post_finalize", {}).update(status="partial", error=problem)
                if new_snapshot_status == "complete" and problem:
                    m.update(snapshot_status="partial", mutation_succeeded=True)
            if m.get('operation_type') == 'deploy_metadata' and not m.get('payload', {}).get('after_state'):
                # The wrapper's org lease ended before this observation. A fresh
                # retrieve cannot establish that no intervening write occurred.
                from .revert_capabilities import compute_revertibility
                m.setdefault('payload', {})['recovery_readiness'] = 'unknown'
                m['revert_capabilities'] = compute_revertibility('deploy_metadata', m['payload'])
                m.setdefault('phases', {}).setdefault('post_finalize', {}).update(
                    status='deferred', error='Deployment observed; post-deployment recovery baseline is unknown.')
    mf.save(snap_dir, m)
    from . import deploy_stage
    deploy_stage.cleanup(m)
    return True


# ── CLI ──────────────────────────────────────────────────────────────────────


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Background polling for async sf operations (Phase I.4-extended-2)")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p1 = sub.add_parser("poll", help="run one polling pass")
    p1.add_argument("--queue-dir", default=None)
    p1.add_argument("--target-org", "-o", default=None, help="only this org's jobs")

    p2 = sub.add_parser("daemon", help="loop until SIGINT/SIGTERM")
    p2.add_argument("--queue-dir", default=None)
    p2.add_argument("--target-org", "-o", default=None, help="only this org's jobs")
    p2.add_argument("--interval", type=int, default=DEFAULT_POLL_INTERVAL_S)
    p2.add_argument("--timeout", type=int, default=DEFAULT_DAEMON_TIMEOUT_S)

    p3 = sub.add_parser("show", help="list queue entries")
    p3.add_argument("--queue-dir", default=None)

    args = parser.parse_args(argv)
    qd = Path(args.queue_dir).expanduser() if args.queue_dir else None

    if args.cmd == "poll":
        stats = poll_once(qd, args.target_org)
        print(json.dumps(stats, indent=2))
        return 0
    if args.cmd == "daemon":
        return run_daemon(qd, poll_interval_s=args.interval, timeout_s=args.timeout, target_org=args.target_org)
    if args.cmd == "show":
        qf = (qd or _queue_dir()) / "queue.jsonl"
        try:
            qf.lstat()
        except FileNotFoundError:
            print("(queue empty)")
            return 0
        for e in _load_entries(qf):
            if not isinstance(e, bytes):
                print(json.dumps(e))
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
