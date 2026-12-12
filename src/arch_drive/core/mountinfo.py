"""Parse /proc/self/mountinfo and unmount our own stale rclone mount."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import dataclass

from .constants import FUSE_FSTYPE, REMOTE


@dataclass(frozen=True)
class MountEntry:
    mount_point: str  # octal escapes (\040 etc.) decoded
    fstype: str
    source: str


_OCTAL = re.compile(rb"\\([0-7]{3})")


def _unescape(field: str) -> str:
    raw = field.encode("utf-8", "surrogateescape")
    raw = _OCTAL.sub(lambda m: bytes([int(m.group(1), 8) & 0xFF]), raw)
    return raw.decode("utf-8", "surrogateescape")


def parse_mountinfo(text: str) -> list[MountEntry]:
    entries: list[MountEntry] = []
    for line in text.splitlines():
        fields = line.split()
        try:
            sep = fields.index("-")
        except ValueError:
            continue
        if len(fields) < 5 or len(fields) < sep + 3:
            continue
        entries.append(
            MountEntry(
                mount_point=_unescape(fields[4]),
                fstype=fields[sep + 1],
                source=_unescape(fields[sep + 2]),
            )
        )
    return entries


def read_mounts(path: str = "/proc/self/mountinfo") -> list[MountEntry]:
    with open(path, encoding="utf-8", errors="surrogateescape") as fh:
        return parse_mountinfo(fh.read())


def find_mount(path: str, mounts: list[MountEntry]) -> MountEntry | None:
    """Entry whose mount point equals path; the last one wins (it is on top)."""
    target = os.path.normpath(path)
    found = None
    for entry in mounts:
        if os.path.normpath(entry.mount_point) == target:
            found = entry
    return found


# rclone appends a config hash ("archdrive{TTn82}:") when backend flags override the remote's config.
_OUR_SOURCE = re.compile(re.escape(REMOTE[:-1]) + r"(\{[A-Za-z0-9_-]+\})?:")


def is_ours(entry: MountEntry) -> bool:
    return entry.fstype == FUSE_FSTYPE and _OUR_SOURCE.fullmatch(entry.source) is not None


def is_mounted(path: str, mounts: list[MountEntry] | None = None) -> bool:
    if mounts is None:
        mounts = read_mounts()
    entry = find_mount(os.path.realpath(path), mounts)
    return entry is not None and is_ours(entry)


def unmount_stale(
    path: str,
    *,
    mounts: list[MountEntry],
    run: Callable = subprocess.run,
    which: Callable[[str], str | None] = shutil.which,
) -> bool:
    """Lazily unmount path, only if mountinfo shows it is our rclone mount. True if attempted."""
    resolved = os.path.realpath(path)
    entry = find_mount(resolved, mounts)
    if entry is None or not is_ours(entry):
        return False
    if which("fusermount3") is None:
        return False
    try:
        run(["fusermount3", "-uz", resolved], capture_output=True, text=True, timeout=30, check=False)
    except (OSError, subprocess.SubprocessError):
        pass
    return True
