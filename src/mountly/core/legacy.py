"""One-time migration from the app's previous name ("Arch Drive") to Mountly.

Runs at GUI start on a worker thread. Every step is idempotent, looks only at local state (nothing remote),
and never deletes user data: the old config file is left in place, the old cache folders are renamed, and old
keyring items are cleared only after the copy was written and read back.
"""

from __future__ import annotations

import json
import logging
import os
import re
from collections.abc import Callable
from dataclasses import dataclass, field

from .bookmarks import relabel_bookmark
from .cache import META_DIR, VFS_DIR, dirty_files
from .config import Config, ConfigError, load_config
from .constants import FUSE_FSTYPE, MONITOR_UNIT, MOUNT_UNIT, REMOTE_NAME
from .fsutil import atomic_write, ensure_private_dir
from .mountinfo import MountEntry, find_mount, read_mounts
from .paths import AppPaths
from .secret_store import KeyringUnavailable, SecretKind, SecretStore
from .systemctl import Systemctl, SystemctlError

log = logging.getLogger("mountly.legacy")

LEGACY_DIR_NAME = "arch-drive"  # config and default cache folder name
LEGACY_REMOTE_NAME = "archdrive"  # rclone remote name, hence the cache subfolder name
LEGACY_KEYRING_SCHEMA = "io.github.archdrive.ArchDrive"
LEGACY_KEYRING_APP_ATTR = "arch-drive"
LEGACY_MOUNT_UNIT = "arch-drive.service"
LEGACY_MONITOR_UNIT = "arch-drive-monitor.service"
LEGACY_BOOKMARK_LABEL = "Arch Drive"
MARKER_NAME = "config.json.migrated"

_UNIT_MAP = {LEGACY_MOUNT_UNIT: MOUNT_UNIT, LEGACY_MONITOR_UNIT: MONITOR_UNIT}
_RUNNING = ("active", "activating", "reloading", "deactivating")
_SOURCE = re.compile(rf"({LEGACY_REMOTE_NAME}|{REMOTE_NAME})(\{{[A-Za-z0-9_-]+\}})?:")

MOUNTED_NOTICE = "Disconnect the old Arch Drive mount to finish moving."


@dataclass
class MigrationResult:
    done: list[str] = field(default_factory=list)  # what changed; also logged
    notices: list[str] = field(default_factory=list)  # for the user

    def did(self, message: str) -> None:
        log.info("%s", message)
        self.done.append(message)

    def notify(self, message: str) -> None:
        log.warning("%s", message)
        self.notices.append(message)


def migrate_legacy(
    paths: AppPaths,
    *,
    store: SecretStore,
    legacy_store: SecretStore | None,
    systemctl: Systemctl,
    mounts: Callable[[], list[MountEntry]] = read_mounts,
) -> MigrationResult:
    """Run every step; a failing step is logged and retried at the next start, it never blocks the others."""
    result = MigrationResult()

    def step(name: str, fn: Callable[[], object]) -> None:
        try:
            fn()
        except (OSError, ValueError, ConfigError, KeyringUnavailable, SystemctlError) as exc:
            log.warning("Migration step %s failed: %s", name, type(exc).__name__)

    step("config", lambda: _migrate_config(paths, result))
    if legacy_store is not None:
        step("keyring", lambda: _migrate_keyring(legacy_store, store, result))
    cfg = _load_config(paths)
    # The old service is stopped before the cache move so an idle old install finishes in one start.
    old_running = [False]
    if _has_footprint(paths, cfg):  # a fresh install never asks systemd about the old units
        step("old service", lambda: old_running.__setitem__(0, _stop_old_service(cfg, systemctl, result)))
    step("cache", lambda: _move_cache(cfg, old_running[0], mounts, result))
    step("units", lambda: _migrate_units(paths, systemctl, result))
    step("bookmark", lambda: _migrate_bookmark(paths, cfg, result))
    return result


def _load_config(paths: AppPaths) -> Config | None:
    try:
        return load_config(paths)
    except ConfigError:
        return None


def _config_home(paths: AppPaths) -> str:
    return os.path.dirname(paths.config_dir)


def _legacy_links(paths: AppPaths) -> list[tuple[str, str]]:
    """(path, new unit name) of enable symlinks the old install made in ~/.config/systemd/user/*.wants."""
    unit_dir = os.path.join(_config_home(paths), "systemd", "user")
    try:
        wants = sorted(e for e in os.listdir(unit_dir) if e.endswith(".wants"))
    except FileNotFoundError:
        return []
    return [
        (path, new)
        for wants_dir in wants
        for legacy, new in _UNIT_MAP.items()
        if os.path.islink(path := os.path.join(unit_dir, wants_dir, legacy))
    ]


def _has_footprint(paths: AppPaths, cfg: Config | None) -> bool:
    if os.path.isdir(os.path.join(_config_home(paths), LEGACY_DIR_NAME)) or _legacy_links(paths):
        return True
    return cfg is not None and any(
        _real_dir(os.path.join(cfg.cache_dir, top, LEGACY_REMOTE_NAME)) for top in (VFS_DIR, META_DIR)
    )


# ---- 1. config -------------------------------------------------------------------------------


def _migrate_config(paths: AppPaths, result: MigrationResult) -> None:
    old_dir = os.path.join(_config_home(paths), LEGACY_DIR_NAME)
    old_file = os.path.join(old_dir, "config.json")
    marker = os.path.join(old_dir, MARKER_NAME)
    if not os.path.isfile(old_file) or os.path.lexists(paths.config_file) or os.path.lexists(marker):
        return
    with open(old_file, encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, dict):
        log.warning("Old config is not a JSON object; not migrated.")
        return
    if "cache_dir" not in data:
        # Missing keys mean "default", and the default moved: pin the old default so the cache stays where it is.
        data["cache_dir"] = os.path.join(os.path.dirname(paths.default_cache_dir), LEGACY_DIR_NAME)
    ensure_private_dir(paths.config_dir)
    atomic_write(paths.config_file, json.dumps(data, indent=2) + "\n", 0o600)
    result.did(f"Copied {old_file} to {paths.config_file} (old file kept).")
    try:
        atomic_write(marker, f"Migrated to {paths.config_file}. This file is no longer used by Mountly.\n", 0o600)
    except OSError as exc:
        log.warning("Could not write %s: %s", marker, type(exc).__name__)


# ---- 2. keyring ------------------------------------------------------------------------------


def _migrate_keyring(old: SecretStore, new: SecretStore, result: MigrationResult) -> None:
    for kind in SecretKind:
        value = old.get(kind)
        if not value:
            continue
        current = new.get(kind)
        if current is None:
            new.set(kind, value)
            current = new.get(kind)
            if current != value:
                log.warning("Keyring copy of %s could not be verified; old item kept.", kind)
                continue
            result.did(f"Copied keyring item {kind} to the Mountly schema.")
        if current == value:
            old.delete(kind)
            result.did(f"Removed old keyring item {kind}.")


# ---- 4a. old service -------------------------------------------------------------------------


def _stop_old_service(cfg: Config | None, systemctl: Systemctl, result: MigrationResult) -> bool:
    """Stop the old mount when no upload is pending. True if it is still running afterwards."""
    if systemctl.state(LEGACY_MOUNT_UNIT).active_state in _RUNNING:
        if cfg is None:
            log.warning("Old service is running but the cache folder is unknown; left running.")
            result.notify(MOUNTED_NOTICE)
            return True
        pending = len(dirty_files(cfg.cache_dir))
        if pending:
            result.notify(f"{pending} file(s) from the old Arch Drive mount are still waiting to upload. {MOUNTED_NOTICE}")
            return True
        systemctl.stop(LEGACY_MOUNT_UNIT)
        result.did(f"Stopped {LEGACY_MOUNT_UNIT} (no pending uploads).")
        result.notify("The old Arch Drive mount was stopped. Press Connect to mount Google Drive with Mountly.")
    if systemctl.state(LEGACY_MONITOR_UNIT).active_state in _RUNNING:
        systemctl.stop(LEGACY_MONITOR_UNIT)
        result.did(f"Stopped {LEGACY_MONITOR_UNIT}.")
    return False


# ---- 3. rclone cache folders -----------------------------------------------------------------


def _real_dir(path: str) -> bool:
    return os.path.isdir(path) and not os.path.islink(path)


def _rclone_mounted(mount_dir: str, mounts: list[MountEntry]) -> bool:
    entry = find_mount(os.path.realpath(mount_dir), mounts)
    return entry is not None and entry.fstype == FUSE_FSTYPE and _SOURCE.fullmatch(entry.source) is not None


def _move_cache(
    cfg: Config | None, old_running: bool, mounts: Callable[[], list[MountEntry]], result: MigrationResult
) -> None:
    if cfg is None:
        return
    todo: list[tuple[str, str]] = []
    for top in (VFS_DIR, META_DIR):
        old = os.path.join(cfg.cache_dir, top, LEGACY_REMOTE_NAME)
        new = os.path.join(cfg.cache_dir, top, REMOTE_NAME)
        if not _real_dir(old):
            continue
        if os.path.lexists(new):
            log.warning("Both %s and %s exist; cache folders left as they are.", old, new)
            return
        todo.append((old, new))
    if not todo:
        return
    if old_running:
        return  # already explained by _stop_old_service; retried at the next start
    if _rclone_mounted(cfg.mount_dir, mounts()):
        result.notify(MOUNTED_NOTICE)
        return
    for old, new in todo:  # same filesystem: rename keeps pending uploads
        os.rename(old, new)
        result.did(f"Renamed {old} to {new}.")


# ---- 4b. user unit enablement ----------------------------------------------------------------


def _migrate_units(paths: AppPaths, systemctl: Systemctl, result: MigrationResult) -> None:
    links = _legacy_links(paths)
    if not links:
        return
    try:
        # Enable first: if it fails the old links stay and the next start retries.
        systemctl.enable(*dict.fromkeys(new for _, new in links))
        for path, _new in links:
            os.unlink(path)  # symlinks only; nothing else in these folders is touched
            result.did(f"Removed old autostart link {path}.")
        systemctl.daemon_reload()
        result.did("Enabled Mountly services.")
    except (OSError, SystemctlError):
        result.notify("Mountly could not take over automatic start at login. Turn on Connect at Login in Settings.")
        raise


# ---- 5. bookmark -----------------------------------------------------------------------------


def _migrate_bookmark(paths: AppPaths, cfg: Config | None, result: MigrationResult) -> None:
    if cfg is not None and relabel_bookmark(paths.gtk_bookmarks, cfg.mount_dir, LEGACY_BOOKMARK_LABEL):
        result.did("Updated the Files sidebar bookmark label.")
