"""XDG paths and validation of user-chosen mount/cache directories."""

from __future__ import annotations

import errno
import os
import stat
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Literal

from .constants import DEFAULT_MOUNT_REL
from .mountinfo import MountEntry, find_mount, is_ours

MAX_PATH_LEN = 4096


@dataclass(frozen=True)
class AppPaths:
    home: str
    config_dir: str
    config_file: str
    default_cache_dir: str
    state_dir: str
    state_file: str
    runtime_dir: str | None
    rc_socket: str | None
    gtk_bookmarks: str
    default_mount_dir: str


def _xdg(env: Mapping[str, str], name: str, fallback: str) -> str:
    value = env.get(name, "")
    if value and os.path.isabs(value):
        return os.path.normpath(value)
    return fallback


def default_paths(env: Mapping[str, str] = os.environ) -> AppPaths:
    home = env.get("HOME", "")
    if not home or not os.path.isabs(home):
        raise ValueError("HOME must be an absolute path")
    home = os.path.normpath(home)
    config_home = _xdg(env, "XDG_CONFIG_HOME", os.path.join(home, ".config"))
    cache_home = _xdg(env, "XDG_CACHE_HOME", os.path.join(home, ".cache"))
    state_home = _xdg(env, "XDG_STATE_HOME", os.path.join(home, ".local", "state"))
    runtime_root = env.get("XDG_RUNTIME_DIR", "")
    runtime_dir = (
        os.path.join(os.path.normpath(runtime_root), "arch-drive")
        if runtime_root and os.path.isabs(runtime_root)
        else None
    )
    config_dir = os.path.join(config_home, "arch-drive")
    state_dir = os.path.join(state_home, "arch-drive")
    return AppPaths(
        home=home,
        config_dir=config_dir,
        config_file=os.path.join(config_dir, "config.json"),
        default_cache_dir=os.path.join(cache_home, "arch-drive"),
        state_dir=state_dir,
        state_file=os.path.join(state_dir, "state.json"),
        runtime_dir=runtime_dir,
        rc_socket=os.path.join(runtime_dir, "rc.sock") if runtime_dir else None,
        gtk_bookmarks=os.path.join(config_home, "gtk-3.0", "bookmarks"),
        default_mount_dir=os.path.join(home, DEFAULT_MOUNT_REL),
    )


PATH_ERROR_CODES = (
    "empty",
    "control_char",
    "too_long",
    "not_absolute",
    "root_or_home",
    "outside_home",
    "symlink",
    "not_dir",
    "not_owned",
    "nested",
    "protected_ancestor",
    "not_empty",
    "foreign_mount",
)


class PathError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


class MountpointState(StrEnum):
    MISSING = "missing"
    EMPTY = "empty"
    NOT_EMPTY = "not_empty"
    NOT_DIR = "not_dir"
    OURS = "ours"
    FOREIGN = "foreign"


def _norm(path: str) -> str:
    p = os.path.normpath(path)
    return "/" + p.lstrip("/") if p.startswith("//") else p


def _is_within(path: str, ancestor: str) -> bool:
    """True if path equals ancestor or lies below it."""
    a = ancestor.rstrip("/")
    return path == ancestor or path.startswith(a + "/")


def validate_user_dir(
    path: str,
    paths: AppPaths,
    *,
    role: Literal["mount", "cache"],
    allow_outside_home: bool = False,
) -> str:
    if not isinstance(path, str) or not path:
        raise PathError("empty", "Choose a folder.")
    if any(ord(c) < 0x20 or ord(c) == 0x7F for c in path):
        raise PathError("control_char", "The folder path contains control characters.")
    if len(path) > MAX_PATH_LEN:
        raise PathError("too_long", "The folder path is too long.")
    if not os.path.isabs(path):
        raise PathError("not_absolute", "The folder path must be absolute.")
    p = _norm(path)
    home = paths.home
    real_home = os.path.realpath(home)
    if p == "/" or p == home or p == real_home:
        raise PathError("root_or_home", "Choose a folder inside your home folder, not the home folder itself.")
    base = None
    for candidate in (home, real_home):
        if p.startswith(candidate.rstrip("/") + "/"):
            base = candidate
            break
    if base is None:
        if not allow_outside_home:
            raise PathError("outside_home", "The folder must be inside your home folder.")
        base = "/"

    cur = base
    final_st: os.stat_result | None = None
    for part in os.path.relpath(p, base).split("/"):
        cur = os.path.join(cur, part)
        try:
            st = os.lstat(cur)
        except FileNotFoundError:
            final_st = None
            break
        except NotADirectoryError as exc:  # an earlier component is a file
            raise PathError("not_dir", f"A parent of the folder is not a folder: {os.path.dirname(cur)}.") from exc
        except OSError as exc:
            if exc.errno in (errno.ENOTCONN, errno.ESTALE) and cur == p:
                final_st = None  # dead mount of ours at the target; runner unmounts it
                break
            raise PathError("not_dir", f"Cannot access {cur}: {exc.strerror}.") from exc
        if stat.S_ISLNK(st.st_mode):
            raise PathError("symlink", f"{cur} is a symbolic link; choose a real folder.")
        final_st = st if cur == p else None
    if final_st is not None:
        if not stat.S_ISDIR(final_st.st_mode):
            raise PathError("not_dir", "The path exists but is not a folder.")
        if final_st.st_uid != os.getuid():
            raise PathError("not_owned", "The folder is not owned by you.")

    if role == "mount":
        protected = (paths.config_dir, paths.state_dir, paths.default_cache_dir, paths.runtime_dir)
        for prot in protected:
            if prot is not None and _is_within(prot, p):
                raise PathError(
                    "protected_ancestor",
                    "The mount folder would cover Arch Drive's own settings, cache or runtime folder.",
                )
    return p


def validate_dir_pair(mount_dir: str, cache_dir: str) -> None:
    m, c = _norm(mount_dir), _norm(cache_dir)
    if _is_within(m, c) or _is_within(c, m):
        raise PathError("nested", "The mount folder and the cache folder must not contain each other.")


def mountpoint_state(path: str, mounts: list[MountEntry]) -> MountpointState:
    target = os.path.realpath(path)
    entry = find_mount(target, mounts)
    if entry is not None:  # checked before stat(): a dead FUSE mount raises ENOTCONN
        return MountpointState.OURS if is_ours(entry) else MountpointState.FOREIGN
    if not os.path.lexists(path):
        return MountpointState.MISSING
    if not os.path.isdir(path):
        return MountpointState.NOT_DIR
    try:
        with os.scandir(path) as it:
            empty = next(it, None) is None
    except OSError:
        return MountpointState.NOT_EMPTY
    return MountpointState.EMPTY if empty else MountpointState.NOT_EMPTY


def mountpoint_error(state: MountpointState) -> PathError | None:
    """PathError for states a mount cannot start from; None for MISSING, EMPTY, OURS."""
    if state is MountpointState.NOT_EMPTY:
        return PathError("not_empty", "The mount folder is not empty.")
    if state is MountpointState.FOREIGN:
        return PathError("foreign_mount", "Another filesystem is already mounted on the mount folder.")
    if state is MountpointState.NOT_DIR:
        return PathError("not_dir", "The mount path exists but is not a folder.")
    return None
