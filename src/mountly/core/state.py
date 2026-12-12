"""Small runtime state shared by the monitor (writer) and the GUI (reader/clearer)."""

from __future__ import annotations

import fcntl
import json
import os
from dataclasses import asdict, dataclass, fields, replace

from .fsutil import atomic_write, ensure_private_dir
from .paths import AppPaths


@dataclass(frozen=True)
class RuntimeState:
    last_connected_at: float | None = None
    auth_error_at: float | None = None


def _number_or_none(value: object) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    return None


def load_state(paths: AppPaths) -> RuntimeState:
    try:
        with open(paths.state_file, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return RuntimeState()
    if not isinstance(data, dict):
        return RuntimeState()
    return RuntimeState(**{f.name: _number_or_none(data.get(f.name)) for f in fields(RuntimeState)})


def clear_auth_error_if_not_after(paths: AppPaths, started: float) -> RuntimeState:
    """Clear auth_error_at unless it was set after `started` (a fresher flag than the check that is clearing it)."""
    ensure_private_dir(paths.state_dir)
    lock_fd = os.open(os.path.join(paths.state_dir, ".lock"), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
        cur = load_state(paths)
        if cur.auth_error_at is None or cur.auth_error_at > started:
            return cur
        new = replace(cur, auth_error_at=None)
        atomic_write(paths.state_file, json.dumps(asdict(new)) + "\n", 0o600)
        return new
    finally:
        os.close(lock_fd)


def update_state(paths: AppPaths, **changes: float | None) -> RuntimeState:
    known = {f.name for f in fields(RuntimeState)}
    unknown = set(changes) - known
    if unknown:
        raise TypeError(f"unknown state key(s): {', '.join(sorted(unknown))}")
    for key, value in changes.items():
        if value is not None and _number_or_none(value) is None:
            raise TypeError(f"state key {key} must be a number or None")
    ensure_private_dir(paths.state_dir)
    lock_fd = os.open(os.path.join(paths.state_dir, ".lock"), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
        new = replace(load_state(paths), **changes)
        atomic_write(paths.state_file, json.dumps(asdict(new)) + "\n", 0o600)
        return new
    finally:
        os.close(lock_fd)  # closing releases the flock
