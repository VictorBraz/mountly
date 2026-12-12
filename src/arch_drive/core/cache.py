"""Inspect and clear the rclone VFS cache. Layout verified against rclone 1.76.0:
<cache>/vfs/archdrive/<path> holds data, <cache>/vfsMeta/archdrive/<path> holds JSON with a "Dirty" flag.
clear_cache deletes only those two archdrive subfolders.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
from dataclasses import dataclass

from .constants import REMOTE_NAME

VFS_DIR = "vfs"
META_DIR = "vfsMeta"


class CacheError(Exception):
    pass


class CacheBusy(CacheError):
    """The mount unit is active."""


class DirtyCache(CacheError):
    """Files with pending uploads exist."""

    def __init__(self, count: int):
        super().__init__(f"{count} file(s) have not been uploaded yet.")
        self.count = count


class CacheUnsafe(CacheError):
    """A cache subfolder is a symlink or not a folder; refusing to delete through it."""


@dataclass(frozen=True)
class CacheUsage:
    bytes_on_disk: int
    files: int


@dataclass(frozen=True)
class CachedFile:
    rel_path: str
    bytes_on_disk: int
    atime: float


def _real_dir(path: str) -> bool:
    try:
        return stat.S_ISDIR(os.lstat(path).st_mode)
    except OSError:
        return False


def _walk_files(root: str):
    """Yield (full_path, lstat) for regular files below root; never follows symlinks."""
    if not _real_dir(root):
        return
    for dirpath, _dirs, names in os.walk(root, followlinks=False):
        for name in names:
            full = os.path.join(dirpath, name)
            try:
                st = os.lstat(full)
            except OSError:
                continue
            if stat.S_ISREG(st.st_mode):
                yield full, st


def _display_rel(root: str, full: str) -> str:
    rel = os.path.relpath(full, root)
    head, sep, rest = rel.partition(os.sep)
    return rest if sep and head == REMOTE_NAME else rel


def cache_usage(cache_dir: str) -> CacheUsage:
    total = files = 0
    for _full, st in _walk_files(os.path.join(cache_dir, VFS_DIR)):
        total += st.st_blocks * 512  # cache files are sparse; st_size would overcount
        files += 1
    return CacheUsage(total, files)


def dirty_files(cache_dir: str) -> list[str]:
    """Relative paths with a pending upload. Unreadable or unparseable metadata counts as dirty."""
    root = os.path.join(cache_dir, META_DIR)
    out: list[str] = []
    if not _real_dir(root):
        return out
    unreadable: list[str] = []
    for dirpath, _dirs, names in os.walk(root, followlinks=False, onerror=lambda e: unreadable.append(str(e.filename))):
        for name in names:
            full = os.path.join(dirpath, name)
            try:
                if not stat.S_ISREG(os.lstat(full).st_mode):
                    continue
                with open(full, encoding="utf-8") as fh:
                    meta = json.load(fh)
                dirty = not isinstance(meta, dict) or meta.get("Dirty") is True
            except (OSError, ValueError):
                dirty = True
            if dirty:
                out.append(_display_rel(root, full))
    out.extend(_display_rel(root, p) for p in unreadable)
    return sorted(out)


def list_cached_files(cache_dir: str, limit: int = 50) -> list[CachedFile]:
    root = os.path.join(cache_dir, VFS_DIR)
    items = [
        CachedFile(_display_rel(root, full), st.st_blocks * 512, st.st_atime) for full, st in _walk_files(root)
    ]
    items.sort(key=lambda f: (-f.atime, f.rel_path))
    return items[: max(limit, 0)]


def clear_cache(cache_dir: str, *, unit_active: bool) -> None:
    if unit_active:
        raise CacheBusy("Disconnect Google Drive before clearing the cache.")
    pending = dirty_files(cache_dir)
    if pending:
        raise DirtyCache(len(pending))
    # Only rclone's per-remote subfolders are ours; the user may point cache_dir at a shared folder.
    targets = []
    for top in (VFS_DIR, META_DIR):
        path = cache_dir
        for part in (top, REMOTE_NAME):
            path = os.path.join(path, part)
            try:
                mode = os.lstat(path).st_mode
            except FileNotFoundError:
                path = None
                break
            if not stat.S_ISDIR(mode):
                raise CacheUnsafe(f"{part} in the cache folder is not a regular folder.")
        if path is not None:
            targets.append(path)
    for path in targets:
        shutil.rmtree(path)
        try:
            os.rmdir(os.path.dirname(path))  # tidy vfs/ or vfsMeta/ only when nothing else lives there
        except OSError:
            pass
