"""Call-time storage scope shared by the preserved legacy implementations.

The Torque launcher sets TORQUE_WORKSPACE to one selected client directory.
Direct package callers can select the same scope explicitly. No auth is stored
here and importing a module never creates directories.
"""
from __future__ import annotations

import os
import time
from collections.abc import Callable
from pathlib import Path


def retry_rollback(restore: Callable[[], None]) -> None:
    """Retry a brief Windows file hold, including the caller's checks on every attempt."""
    for attempt in range(10):
        try:
            restore()
            return
        except PermissionError as exc:
            if getattr(exc, "winerror", None) not in (5, 32) or attempt == 9:
                raise
            time.sleep(0.01 * (attempt + 1))


def external_ai_disabled() -> bool:
    """A launcher can turn off the three optional model calls in its process tree.

    Unset preserves standalone behavior. An unknown preference disables calls.
    This has no effect on the interactive host or on access permissions.
    """
    return os.environ.get("TORQUE_EXTERNAL_AI", "on").strip().lower() != "on"


def direct_entry(selected: Path, resolved: Path | None = None, parent: Path | None = None) -> bool:
    """A direct file or folder, including the Windows short name for the same entry."""
    if selected.is_symlink():
        return False
    if resolved is None:
        resolved = selected.resolve()
    if parent is None:
        parent = selected.parent.resolve()
    if resolved == parent / selected.name:
        return True
    if resolved.parent != parent or "~" not in selected.name:
        return False
    info = selected.lstat()
    return (not getattr(info, "st_reparse_tag", 0)
            and os.path.samestat(info, resolved.lstat()))


def workspace_root() -> Path:
    value = os.environ.get("TORQUE_WORKSPACE", os.environ.get("JSC_ROOT"))
    if not value or not value.strip():
        raise ValueError("Select a Torque workspace and client, or set TORQUE_WORKSPACE to a private client directory.")
    try:
        selected = Path(value).expanduser()
        root = selected.resolve()
        parent = selected.parent
        if parent.name.casefold() in ("clients", "initiatives"):
            parent = parent.parent.resolve() / parent.name
        else:
            parent = parent.resolve()
        if selected.name not in ("", "..") and not direct_entry(selected, root, parent):
            raise ValueError("Select the workspace or client directly, without a linked directory.")
        return root
    except (OSError, RuntimeError) as exc:
        raise ValueError("Cannot resolve the selected client directory") from exc


def _default_path(area: str, name: str) -> Path:
    root = workspace_root() / area
    path = root / name
    try:
        if (path.is_symlink() or root.is_symlink() or path.resolve() != path
                or not path.is_relative_to(root) or path == root):
            raise ValueError(f"The {area} path is linked or escapes the selected client's {area} directory.")
    except (OSError, RuntimeError) as exc:
        raise ValueError(f"Cannot resolve the client's {area} path") from exc
    return path


def state_dir(name: str, *, legacy_env: str | None = None) -> Path:
    """Return client-private state, ignoring stale legacy paths in Torque scope."""
    if "TORQUE_WORKSPACE" not in os.environ and legacy_env and os.environ.get(legacy_env):
        return Path(os.environ[legacy_env]).expanduser().resolve()
    if not name or any(part in ("", ".", "..") for part in name.split("/")) or name.startswith("/"):
        raise ValueError("state name must be a relative path without traversal")
    return _default_path("state", name)


def private_config(name: str, *, env: str | None = None) -> Path:
    if env and os.environ.get(env):
        return Path(os.environ[env]).expanduser().resolve()
    return _default_path("config", name)
