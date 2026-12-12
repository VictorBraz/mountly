"""Build the rclone mount argv and environment. Exact format: contracts.md section 8."""

from __future__ import annotations

import shutil
from collections.abc import Callable, Mapping

from .config import Config
from .constants import REMOTE, REMOTE_NAME
from .paths import AppPaths
from .secret_store import StoredCredentials

_ENV = "RCLONE_CONFIG_" + REMOTE_NAME.upper() + "_"
SECRET_ENV_KEYS = (_ENV + "CLIENT_SECRET", _ENV + "TOKEN")


def find_rclone(which: Callable[[str], str | None] = shutil.which) -> str | None:
    return which("rclone")


def build_mount_argv(rclone_path: str, cfg: Config, paths: AppPaths) -> list[str]:
    o = cfg.rclone
    argv = [
        rclone_path,
        "mount",
        REMOTE,
        cfg.mount_dir,
        "--config",
        "",
        "--cache-dir=" + cfg.cache_dir,
        "--vfs-cache-mode=full",
        "--vfs-cache-max-size=" + o.vfs_cache_max_size,
        "--vfs-cache-max-age=" + o.vfs_cache_max_age,
        "--vfs-cache-min-free-space=" + o.vfs_cache_min_free_space,
        "--vfs-read-ahead=" + o.vfs_read_ahead,
        "--buffer-size=" + o.buffer_size,
        "--vfs-write-back=" + o.vfs_write_back,
        "--dir-cache-time=" + o.dir_cache_time,
        "--poll-interval=" + o.poll_interval,
        "--transfers=" + str(o.transfers),
        "--checkers=" + str(o.checkers),
        "--drive-chunk-size=" + o.drive_chunk_size,
        "--drive-use-trash=true",
        "--umask=077",
        "--log-systemd",
        "--log-level=INFO",
    ]
    if paths.rc_socket is not None:
        argv += ["--rc", "--rc-addr=" + paths.rc_socket]
    return argv


def build_env(base: Mapping[str, str], creds: StoredCredentials) -> dict[str, str]:
    """Copy of base without any RCLONE_* variable, plus the five archdrive remote variables."""
    env = {k: v for k, v in base.items() if not k.startswith("RCLONE_")}
    env[_ENV + "TYPE"] = "drive"
    env[_ENV + "CLIENT_ID"] = creds.client.client_id
    env[_ENV + "CLIENT_SECRET"] = creds.client.client_secret
    env[_ENV + "SCOPE"] = "drive"
    env[_ENV + "TOKEN"] = creds.token_json
    return env


def redact_env(env: Mapping[str, str]) -> dict[str, str]:
    return {k: ("<redacted>" if k in SECRET_ENV_KEYS else v) for k, v in env.items()}
