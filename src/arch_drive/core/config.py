"""User configuration: dataclasses, validation, JSON round-trip, atomic save."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, fields

from .fsutil import atomic_write, ensure_private_dir
from .paths import AppPaths, PathError, validate_dir_pair, validate_user_dir

CHUNK_SIZES = ("8M", "16M", "32M", "64M", "128M", "256M")
SIZE_RE = r"^[0-9]+(\.[0-9]+)?[KMGT]?$"
DURATION_RE = r"^([0-9]+(ms|s|m|h|d))+$"
MIN_POLL_INTERVAL_S = 10.0


@dataclass(frozen=True)
class RcloneOptions:
    vfs_cache_max_size: str = "20G"
    vfs_cache_max_age: str = "168h"
    vfs_cache_min_free_space: str = "5G"
    vfs_read_ahead: str = "128M"
    buffer_size: str = "32M"
    vfs_write_back: str = "5s"
    dir_cache_time: str = "24h"
    poll_interval: str = "1m"
    transfers: int = 4
    checkers: int = 8
    drive_chunk_size: str = "64M"


@dataclass(frozen=True)
class Config:
    mount_dir: str
    cache_dir: str
    rclone: RcloneOptions = RcloneOptions()
    account_email: str | None = None
    allow_outside_home: bool = False  # config-file only; not in GUI
    version: int = 1


class ConfigError(Exception):
    def __init__(self, message: str, field: str | None = None):
        super().__init__(message)
        self.message = message
        self.field = field


class ConfigMissing(ConfigError):
    pass


_UNIT = {"": 1, "K": 1024, "M": 1024**2, "G": 1024**3, "T": 1024**4}
_DUR_UNIT = {"ms": 0.001, "s": 1.0, "m": 60.0, "h": 3600.0, "d": 86400.0}


def parse_size(s: str) -> int | None:
    """Bytes (1024-based); "off" -> None. ValueError if malformed."""
    if s == "off":
        return None
    if not isinstance(s, str) or not re.fullmatch(SIZE_RE, s):
        raise ValueError(f"invalid size: {s!r}")
    unit = s[-1] if s[-1] in "KMGT" else ""
    number = float(s[: len(s) - len(unit)])
    return int(number * _UNIT[unit])


def parse_duration(s: str) -> float:
    if not isinstance(s, str) or not re.fullmatch(DURATION_RE, s):
        raise ValueError(f"invalid duration: {s!r}")
    return sum(int(n) * _DUR_UNIT[u] for n, u in re.findall(r"([0-9]+)(ms|s|m|h|d)", s))


def default_config(paths: AppPaths) -> Config:
    return Config(mount_dir=paths.default_mount_dir, cache_dir=paths.default_cache_dir)


def config_to_dict(cfg: Config) -> dict:
    return {
        "version": cfg.version,
        "mount_dir": cfg.mount_dir,
        "cache_dir": cfg.cache_dir,
        "allow_outside_home": cfg.allow_outside_home,
        "account_email": cfg.account_email,
        "rclone": {f.name: getattr(cfg.rclone, f.name) for f in fields(RcloneOptions)},
    }


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def config_from_dict(d: dict, paths: AppPaths) -> Config:
    if not isinstance(d, dict):
        raise ConfigError("Settings file must contain a JSON object.")
    base = default_config(paths)
    version = d.get("version", 1)
    if not _is_int(version) or version != 1:
        raise ConfigError("Unsupported settings version.", "version")

    def get_str(key: str, default: str) -> str:
        value = d.get(key, default)
        if not isinstance(value, str):
            raise ConfigError(f"{key} must be a string.", key)
        return value

    email = d.get("account_email")
    if email is not None and not isinstance(email, str):
        raise ConfigError("account_email must be a string or null.", "account_email")
    outside = d.get("allow_outside_home", False)
    if not isinstance(outside, bool):
        raise ConfigError("allow_outside_home must be true or false.", "allow_outside_home")

    raw = d.get("rclone", {})
    if not isinstance(raw, dict):
        raise ConfigError("rclone must be an object.", "rclone")
    defaults = RcloneOptions()
    values: dict[str, object] = {}
    for f in fields(RcloneOptions):
        value = raw.get(f.name, getattr(defaults, f.name))
        want_int = f.type in ("int", int)
        if want_int and not _is_int(value):
            raise ConfigError(f"{f.name} must be a whole number.", f.name)
        if not want_int and not isinstance(value, str):
            raise ConfigError(f"{f.name} must be a string.", f.name)
        values[f.name] = value
    return Config(
        mount_dir=get_str("mount_dir", base.mount_dir),
        cache_dir=get_str("cache_dir", base.cache_dir),
        rclone=RcloneOptions(**values),
        account_email=email,
        allow_outside_home=outside,
    )


def _check_size(name: str, value: str, *, allow_off: bool) -> None:
    if value == "off" and allow_off:
        return
    if not isinstance(value, str) or not re.fullmatch(SIZE_RE, value):
        raise ConfigError(f"{name} must be a size such as 20G or 128M" + (' (or "off").' if allow_off else "."), name)


def _check_duration(name: str, value: str) -> float:
    if not isinstance(value, str) or not re.fullmatch(DURATION_RE, value):
        raise ConfigError(f"{name} must be a duration such as 5s, 10m or 24h.", name)
    return parse_duration(value)


def _check_range(name: str, value: int, low: int, high: int) -> None:
    if not _is_int(value) or not low <= value <= high:
        raise ConfigError(f"{name} must be between {low} and {high}.", name)


def _check_normalized(name: str, value: str) -> None:
    # validate_user_dir checks the normalized path; consumers (rclone argv, bookmarks) use the raw string,
    # and "a/../b" resolves differently through a symlink "a". Only accept a path that is already normalized.
    if isinstance(value, str) and value and os.path.normpath(value) != value:
        raise ConfigError(
            "The folder path must be written in normal form: no '..', '.', repeated or trailing slashes.", name
        )


def validate_config(cfg: Config, paths: AppPaths) -> None:
    _check_normalized("mount_dir", cfg.mount_dir)
    _check_normalized("cache_dir", cfg.cache_dir)
    try:
        validate_user_dir(cfg.mount_dir, paths, role="mount", allow_outside_home=cfg.allow_outside_home)
    except PathError as exc:
        raise ConfigError(exc.message, "mount_dir") from exc
    try:
        validate_user_dir(cfg.cache_dir, paths, role="cache", allow_outside_home=cfg.allow_outside_home)
    except PathError as exc:
        raise ConfigError(exc.message, "cache_dir") from exc
    try:
        validate_dir_pair(cfg.mount_dir, cfg.cache_dir)
    except PathError as exc:
        raise ConfigError(exc.message, "cache_dir") from exc
    o = cfg.rclone
    _check_size("vfs_cache_max_size", o.vfs_cache_max_size, allow_off=True)
    _check_size("vfs_cache_min_free_space", o.vfs_cache_min_free_space, allow_off=True)
    _check_size("vfs_read_ahead", o.vfs_read_ahead, allow_off=False)
    _check_size("buffer_size", o.buffer_size, allow_off=False)
    _check_duration("vfs_cache_max_age", o.vfs_cache_max_age)
    _check_duration("vfs_write_back", o.vfs_write_back)
    _check_duration("dir_cache_time", o.dir_cache_time)
    if _check_duration("poll_interval", o.poll_interval) < MIN_POLL_INTERVAL_S:
        raise ConfigError("poll_interval must be at least 10s.", "poll_interval")
    _check_range("transfers", o.transfers, 1, 16)
    _check_range("checkers", o.checkers, 1, 32)
    if o.drive_chunk_size not in CHUNK_SIZES:
        raise ConfigError("drive_chunk_size must be one of " + ", ".join(CHUNK_SIZES) + ".", "drive_chunk_size")
    if cfg.account_email is not None and (
        len(cfg.account_email) > 320 or any(ord(c) < 0x20 or ord(c) == 0x7F for c in cfg.account_email)
    ):
        raise ConfigError("account_email is not valid.", "account_email")


def load_config(paths: AppPaths) -> Config:
    try:
        with open(paths.config_file, encoding="utf-8") as fh:
            text = fh.read()
    except FileNotFoundError as exc:
        raise ConfigMissing("Settings file not found.") from exc
    except (OSError, UnicodeDecodeError) as exc:
        raise ConfigError(f"Cannot read settings file: {exc.__class__.__name__}.") from exc
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise ConfigError("Settings file is not valid JSON.") from exc
    return config_from_dict(data, paths)


def save_config(paths: AppPaths, cfg: Config) -> None:
    validate_config(cfg, paths)
    ensure_private_dir(paths.config_dir)
    atomic_write(paths.config_file, json.dumps(config_to_dict(cfg), indent=2) + "\n", 0o600)
