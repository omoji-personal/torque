"""qa_skip_token.py — JSC_QA_SKIP_TOKEN_PATH validation.

Mirrors revert TTL token pattern (per design-v4 Closure 6 + Codex-R1-P2-1).
SEPARATE namespace from JSC_REVERT_TOKEN_PATH — different authorities
(skipping verification ≠ bypassing snapshot).

Operator mints via `/qa-token grant`. Single-use atomic consume per validation.
"""

from __future__ import annotations
from jsc_common.workspace import state_dir

import json
import os
import stat
from . import evidence
import time
from datetime import datetime
from pathlib import Path

if os.name != "nt":
    import pwd


DEFAULT_TOKEN_PATH = None  # legacy helper, never consulted by normal operations

def _token_path():
    return state_dir("legacy-tokens") / ".qa_skip_token.json"
TOKEN_SCHEMA_VERSION = 1

# TTL caps per operation_type (per design-v4)
MAX_TTL_BY_OP_TYPE = {
    "skip_one_off": 900,        # 15 min
    "skip_change_type": 3600,   # 60 min
    "skip_surface": 86400,      # 24 hours
}


def _current_user_name() -> str:
    """Windows has neither getuid() nor pwd; USERNAME is the best available
    signal there (see jsc_revert.intent_marker._current_user_name)."""
    if os.name == "nt":
        return os.environ.get("USERNAME") or os.environ.get("USER") or "unknown"
    return pwd.getpwuid(os.getuid()).pw_name


def _iso_to_epoch(iso: str) -> float | None:
    try:
        s = iso.replace("Z", "+00:00") if iso.endswith("Z") else iso
        return datetime.fromisoformat(s).timestamp()
    except (ValueError, TypeError, AttributeError, OSError, OverflowError):
        return None


def mint(
    operation_type: str,
    org_id_18: str,
    skip_target: str,
    reason: str,
    expiry_seconds: int | None = None,
    operator: str | None = None,
    target_path: Path | None = None,
) -> Path:
    """Mint a QA skip token. Mirrors intent_marker.mint() pattern.

    Args:
        operation_type: 'skip_one_off' | 'skip_change_type' | 'skip_surface'
        org_id_18: 18-char Salesforce org id
        skip_target: change_type id (e.g., 'A3') OR surface name (e.g., 'Vision')
                     OR command_fingerprint for skip_one_off
        reason: structured reason (per qa-orchestration.md discipline)
        expiry_seconds: TTL; capped at MAX_TTL_BY_OP_TYPE[operation_type]
        operator: defaults to kernel uid name
        target_path: optional override (testing)
    """
    if operation_type not in MAX_TTL_BY_OP_TYPE:
        raise ValueError(
            f"unsupported operation_type: {operation_type!r} "
            f"(valid: {list(MAX_TTL_BY_OP_TYPE)})"
        )
    max_ttl = MAX_TTL_BY_OP_TYPE[operation_type]
    if expiry_seconds is None:
        expiry_seconds = max_ttl
    if expiry_seconds > max_ttl:
        raise ValueError(
            f"expiry_seconds {expiry_seconds} exceeds max {max_ttl} "
            f"for operation_type {operation_type!r}"
        )
    if expiry_seconds <= 0:
        raise ValueError(f"expiry_seconds must be positive (got {expiry_seconds})")
    if not isinstance(skip_target, str) or not skip_target.strip():
        raise ValueError(f"skip_target required (non-empty string)")
    if not reason or not isinstance(reason, str) or len(reason.strip()) < 10:
        raise ValueError(f"reason required (≥10 chars after strip)")

    operator = operator if operator is not None else _current_user_name()
    now = time.time()
    issued_iso = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(now))
    expiry_iso = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(now + expiry_seconds))

    token = {
        "schema_version": TOKEN_SCHEMA_VERSION,
        "operation_type": operation_type,
        "org_id_18": org_id_18,
        "skip_target": skip_target,
        "reason": reason,
        "expiry_iso": expiry_iso,
        "issued_at_iso": issued_iso,
        "operator": operator,
    }

    from torque.workspace import _atomic_replace_text
    target_path = _selected(target_path)
    target_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with _lock(target_path):
        show(target_path)  # Never overwrite a different or damaged file.
        _atomic_replace_text(target_path, json.dumps(token), private=True)
    return target_path


def _selected(path):
    override = None if "TORQUE_WORKSPACE" in os.environ else os.environ.get("JSC_QA_SKIP_TOKEN_PATH")
    return path or (Path(override) if override else _token_path())


def _lock(path):
    from torque.workspace import _file_lock
    return _file_lock(path.with_name(path.name + ".consume-lock"))


def revoke(target_path: Path | None = None) -> bool:
    path = _selected(target_path)
    try:
        with _lock(path):
            if show(path) is None:
                return False
            path.unlink()
            return True
    except FileNotFoundError:
        return False


def show(target_path: Path | None = None) -> dict | None:
    path = _selected(target_path)
    try:
        if not stat.S_ISREG(path.lstat().st_mode):
            raise ValueError("Expected a regular QA record")
        token = evidence.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    fields = ("operation_type", "org_id_18", "skip_target", "reason", "expiry_iso", "issued_at_iso", "operator")
    if (not isinstance(token, dict) or type(token.get("schema_version")) is not int
            or token["schema_version"] != TOKEN_SCHEMA_VERSION
            or any(not isinstance(token.get(k), str) or not token[k].strip() for k in fields)
            or token["operation_type"] not in MAX_TTL_BY_OP_TYPE
            or any(_iso_to_epoch(token[k]) is None for k in ("issued_at_iso", "expiry_iso"))):
        raise ValueError("Invalid QA record or operation_type")
    return token


def validate_for_skip(
    org_id_18: str,
    skip_target: str,
    target_path: Path | None = None,
) -> tuple[bool, str]:
    """Validate token for a specific skip request. Returns (is_valid, detail).

    Validates: file mode, ownership, schema, required fields, timing,
    operator match, org match, skip_target match.
    """
    try:
        path = _selected(target_path)
        with _lock(path):
            return _validate_locked(path, org_id_18, skip_target)
    except FileNotFoundError:
        return False, "no token present"
    except (OSError, ValueError):
        return False, "unreadable QA record or invalid operation_type"


def _validate_locked(path, org_id_18, skip_target):
    st = path.lstat()
    # Windows has no POSIX mode bits or getuid(); this hardening is POSIX-only.
    if os.name != "nt":
        if (st.st_mode & 0o777) != 0o600:
            return False, f"token file mode is {oct(st.st_mode & 0o777)}, required 0o600"
        if st.st_uid != os.getuid():
            return False, f"token file owned by uid {st.st_uid}, current uid is {os.getuid()}"

    token = show(path)
    if token is None:
        return False, "no token present"
    op_type = token["operation_type"]

    # Timing
    now = time.time()
    expiry = _iso_to_epoch(token["expiry_iso"])
    issued = _iso_to_epoch(token["issued_at_iso"])
    if expiry is None or issued is None:
        return False, "unparseable expiry_iso or issued_at_iso"
    if expiry <= issued or expiry <= now:
        return False, f"token expired at {token['expiry_iso']}"
    if issued > now + 60:
        return False, f"issued_at_iso is in the future"
    # TTL cap per operation_type (QA-SKIP-TTL-UNCAPPED, full-repo TAA 2026-05-31).
    # mint() caps TTL at issuance, but a hand-edited token with a 30-day window
    # would otherwise validate as long as it had not yet expired.
    max_ttl = MAX_TTL_BY_OP_TYPE[op_type]
    if (expiry - issued) > max_ttl + 60:  # 60s issuance-jitter slack
        return False, (
            f"TTL {int(expiry - issued)}s exceeds max {max_ttl}s "
            f"for operation_type {op_type!r}"
        )

    # Operator
    current_user = _current_user_name()
    if token["operator"] != current_user:
        return False, f"token operator {token['operator']!r} != current user {current_user!r}"

    # Org
    if token["org_id_18"] != org_id_18:
        return False, f"token bound to org {token['org_id_18']}, request is for {org_id_18}"

    # Skip target. op_type is already allowlist-validated above, so every
    # reachable value has an explicit branch; the trailing else is a
    # belt-and-suspenders guard should the allowlist + branch set ever drift.
    if op_type == "skip_one_off":
        # exact match required (command_fingerprint)
        if token["skip_target"] != skip_target:
            return False, f"token skip_target {token['skip_target']!r} != requested {skip_target!r}"
    elif op_type == "skip_surface":
        # token covers a specific surface; request must specify same surface
        if token["skip_target"] != skip_target:
            return False, f"token covers surface {token['skip_target']!r}, request is for {skip_target!r}"
    elif op_type == "skip_change_type":
        # token covers change_type; request must specify same change_type id
        if token["skip_target"] != skip_target:
            return False, f"token covers change_type {token['skip_target']!r}, request is for {skip_target!r}"
    else:
        return False, f"unsupported operation_type: {op_type!r}"

    # Other Torque writers share the lock. Also notice an external replacement during the read.
    latest = path.lstat()
    if (not os.path.samestat(st, latest) or st.st_mtime_ns != latest.st_mtime_ns or st.st_size != latest.st_size):
        return False, "QA record changed during validation"
    sentinel = path.with_name(f"{path.name}.consumed.{os.getpid()}.{time.monotonic_ns()}")
    os.rename(path, sentinel)
    try:
        sentinel.unlink()
    except OSError:
        pass  # sentinel cleanup is best-effort; we are already the sole consumer

    return True, f"valid {op_type} token (consumed)"
