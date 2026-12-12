"""GTK file-chooser / Files sidebar bookmarks (~/.config/gtk-3.0/bookmarks)."""

from __future__ import annotations

import os
import stat
from pathlib import Path

from .constants import BOOKMARK_LABEL
from .fsutil import atomic_write


def _read(path: str) -> tuple[bytes, int]:
    try:
        with open(path, "rb") as fh:
            return fh.read(), stat.S_IMODE(os.fstat(fh.fileno()).st_mode)
    except FileNotFoundError:
        return b"", 0o600


def _uri(mount_dir: str) -> bytes:
    return Path(mount_dir).as_uri().encode("utf-8")


def _first_token(line: bytes) -> bytes:
    return line.split(b" ", 1)[0]


def add_bookmark(bookmarks_file: str, mount_dir: str, label: str = BOOKMARK_LABEL) -> bool:
    uri = _uri(mount_dir)
    data, mode = _read(bookmarks_file)
    if any(_first_token(line) == uri for line in data.split(b"\n")):
        return False
    if data and not data.endswith(b"\n"):
        data += b"\n"
    data += uri + b" " + label.encode("utf-8") + b"\n"
    os.makedirs(os.path.dirname(bookmarks_file), exist_ok=True)
    atomic_write(bookmarks_file, data, mode)
    return True


def relabel_bookmark(bookmarks_file: str, mount_dir: str, old_label: str, new_label: str = BOOKMARK_LABEL) -> bool:
    """Give the entry for mount_dir the new label if it currently has exactly old_label. True if changed."""
    uri = _uri(mount_dir)
    old_line = uri + b" " + old_label.encode("utf-8")
    data, mode = _read(bookmarks_file)
    lines = data.split(b"\n")
    if old_line not in lines or old_label == new_label:
        return False
    new_line = uri + b" " + new_label.encode("utf-8")
    atomic_write(bookmarks_file, b"\n".join(new_line if line == old_line else line for line in lines), mode)
    return True


def remove_bookmark(bookmarks_file: str, mount_dir: str) -> bool:
    uri = _uri(mount_dir)
    data, mode = _read(bookmarks_file)
    lines = data.split(b"\n")
    kept = [line for line in lines if _first_token(line) != uri]
    if len(kept) == len(lines):
        return False
    atomic_write(bookmarks_file, b"\n".join(kept), mode)
    return True
