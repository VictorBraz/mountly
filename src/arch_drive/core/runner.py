"""arch-drive-mount: validate everything, then exec rclone mount as the systemd main process."""

from __future__ import annotations

import errno
import json
import logging
import os
import shlex
import shutil
import stat
import subprocess
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import NoReturn, TextIO

from .config import ConfigError, ConfigMissing, load_config, validate_config
from .constants import EXIT_MESSAGES, MIN_RCLONE, ExitCode
from .deps import check_dependencies, format_version
from .fsutil import ensure_private_dir
from .mountinfo import MountEntry, unmount_stale
from .mountinfo import read_mounts as _read_mounts
from .paths import MountpointState, default_paths, mountpoint_state
from .rclone import build_env, build_mount_argv, redact_env
from .secret_store import KeyringUnavailable, LibsecretStore, SecretStore, load_credentials


@dataclass
class Deps:
    env: Mapping[str, str] = field(default_factory=lambda: os.environ)
    store_factory: Callable[[], SecretStore] = LibsecretStore
    which: Callable[[str], str | None] = shutil.which
    probe: Callable = subprocess.run  # runs 'rclone version'; separate from run so tests can tell them apart
    execve: Callable[[str, list[str], dict[str, str]], NoReturn] = os.execve
    read_mounts: Callable[[], list[MountEntry]] = _read_mounts
    run: Callable = subprocess.run
    stdout: TextIO = field(default_factory=lambda: sys.stdout)
    stderr: TextIO = field(default_factory=lambda: sys.stderr)


@dataclass
class _Plan:
    argv: list[str]
    env: dict[str, str]
    mount_dir: str
    cache_dir: str
    runtime_dir: str | None
    rc_socket: str | None
    mount_state: MountpointState


def _evaluate(deps: Deps, log: logging.Logger) -> tuple[ExitCode, _Plan | None]:
    """Run every check in contract order. Mutates nothing."""
    try:
        paths = default_paths(deps.env)
    except ValueError:
        log.error("HOME is not set to an absolute path")
        return ExitCode.CONFIG_INVALID, None
    try:
        cfg = load_config(paths)
    except ConfigMissing:
        log.error("no settings file at %s", paths.config_file)
        return ExitCode.NOT_CONFIGURED, None
    except ConfigError as exc:
        log.error("settings file unreadable: %s", exc.message)
        return ExitCode.CONFIG_INVALID, None
    try:
        validate_config(cfg, paths)
    except ConfigError as exc:
        log.error("settings invalid (%s): %s", exc.field or "-", exc.message)
        return ExitCode.CONFIG_INVALID, None
    report = check_dependencies(deps.which, deps.probe, deps.env)
    rclone_path = report.rclone_path
    if rclone_path is None:
        log.error("rclone not found on PATH")
        return ExitCode.RCLONE_MISSING, None
    if report.rclone_too_old:
        log.error(
            "rclone %s is too old: need %s or newer (install a newer rclone, see https://rclone.org/install/)",
            format_version(report.rclone_version), format_version(MIN_RCLONE),
        )
        return ExitCode.RCLONE_TOO_OLD, None
    if report.fusermount3_path is None:
        log.error("fusermount3 not found on PATH (install the fuse3 package)")
        return ExitCode.FUSERMOUNT_MISSING, None
    try:
        creds = load_credentials(deps.store_factory())
    except KeyringUnavailable as exc:
        log.error("keyring unavailable: %s", exc)
        return ExitCode.TEMPFAIL, None
    if creds is None:
        log.error("Google credentials are missing from the keyring")
        return ExitCode.NOT_CONFIGURED, None
    try:
        state = mountpoint_state(cfg.mount_dir, deps.read_mounts())
    except OSError as exc:
        log.error("cannot read the mount table: %s", exc.strerror)
        return ExitCode.MOUNT_BUSY, None
    if state in (MountpointState.NOT_EMPTY, MountpointState.NOT_DIR, MountpointState.FOREIGN):
        log.error("mount folder %s is unusable (%s)", cfg.mount_dir, state.value)
        return ExitCode.MOUNT_BUSY, None
    plan = _Plan(
        argv=build_mount_argv(rclone_path, cfg, paths),
        env=build_env(dict(deps.env), creds),
        mount_dir=cfg.mount_dir,
        cache_dir=cfg.cache_dir,
        runtime_dir=paths.runtime_dir,
        rc_socket=paths.rc_socket,
        mount_state=state,
    )
    return ExitCode.OK, plan


def _remove_stale_socket(path: str, log: logging.Logger) -> None:
    try:
        st = os.lstat(path)
    except OSError:
        return
    if stat.S_ISSOCK(st.st_mode) and st.st_uid == os.getuid():
        try:
            os.unlink(path)
        except OSError as exc:
            log.warning("could not remove stale %s: %s", path, exc.strerror)


def _prepare(deps: Deps, plan: _Plan, log: logging.Logger) -> ExitCode:
    """Apply the mutations for a real start. Never raises OSError: failures map to non-restarting exit codes."""
    try:
        if plan.mount_state is MountpointState.OURS:
            mounts = deps.read_mounts()
            unmount_stale(plan.mount_dir, mounts=mounts, run=deps.run, which=deps.which)
            if mountpoint_state(plan.mount_dir, deps.read_mounts()) not in (
                MountpointState.MISSING,
                MountpointState.EMPTY,
            ):
                log.error("stale mount at %s could not be removed", plan.mount_dir)
                return ExitCode.MOUNT_BUSY
        if not os.path.lexists(plan.mount_dir):
            ensure_private_dir(plan.mount_dir)
    except OSError as exc:
        log.error("cannot prepare mount folder %s: %s", plan.mount_dir, exc.strerror)
        return ExitCode.MOUNT_BUSY
    try:
        ensure_private_dir(plan.cache_dir)
        if plan.runtime_dir is not None:
            ensure_private_dir(plan.runtime_dir)
    except OSError as exc:
        log.error("cannot prepare cache or runtime folder: %s", exc.strerror)
        return ExitCode.CONFIG_INVALID
    if plan.rc_socket is not None:
        _remove_stale_socket(plan.rc_socket, log)
    return ExitCode.OK


def check(deps: Deps | None = None) -> tuple[ExitCode, str]:
    deps = deps or Deps()
    log = _make_logger(deps.stderr, quiet=True)
    code, _ = _evaluate(deps, log)
    return code, EXIT_MESSAGES.get(int(code), "Ready")


def _make_logger(stream: TextIO, quiet: bool = False) -> logging.Logger:
    log = logging.getLogger("arch_drive.runner")
    log.handlers.clear()
    log.propagate = False
    handler = logging.StreamHandler(stream)
    handler.setFormatter(logging.Formatter("arch-drive-mount: %(message)s"))
    log.addHandler(handler)
    log.setLevel(logging.CRITICAL if quiet else logging.INFO)
    return log


def _unmount_only(deps: Deps) -> int:
    try:
        paths = default_paths(deps.env)
        cfg = load_config(paths)
        unmount_stale(cfg.mount_dir, mounts=deps.read_mounts(), run=deps.run, which=deps.which)
    except Exception:  # best effort cleanup hook: never fail the unit
        pass
    return 0


def main(argv: list[str] | None = None, deps: Deps | None = None) -> int:
    deps = deps or Deps()
    args = list(sys.argv[1:] if argv is None else argv)
    if args not in ([], ["--check"], ["--dry-run"], ["--unmount-stale"]):
        print("usage: arch-drive-mount [--check | --dry-run | --unmount-stale]", file=deps.stderr)
        return int(ExitCode.USAGE)
    if args == ["--unmount-stale"]:
        return _unmount_only(deps)

    log = _make_logger(deps.stderr)
    code, plan = _evaluate(deps, log)
    if plan is None:
        message = EXIT_MESSAGES.get(int(code), "")
        if args == ["--check"]:
            print(message, file=deps.stdout)
        elif message:
            log.error("%s", message)
        return int(code)

    if args == ["--check"]:
        print("Ready", file=deps.stdout)
        return int(ExitCode.OK)
    if args == ["--dry-run"]:
        rclone_env = redact_env({k: v for k, v in plan.env.items() if k.startswith("RCLONE_")})
        print(
            json.dumps({"argv": plan.argv, "env": dict(sorted(rclone_env.items()))}, indent=2),
            file=deps.stdout,
        )
        return int(ExitCode.OK)

    prepared = _prepare(deps, plan, log)
    if prepared is not ExitCode.OK:
        log.error("%s", EXIT_MESSAGES[int(prepared)])
        return int(prepared)
    log.info("exec %s", shlex.join(plan.argv))
    for stream in (deps.stdout, deps.stderr):
        try:
            stream.flush()
        except (OSError, ValueError):
            pass
    try:
        deps.execve(plan.argv[0], plan.argv, plan.env)
    except OSError as exc:
        name = errno.errorcode.get(exc.errno or 0, "unknown")
        log.error("could not execute rclone: %s (%s)", exc.strerror, name)
        if exc.errno == errno.ENOENT:
            return int(ExitCode.RCLONE_MISSING)
        return 1  # not in RestartPreventExitStatus: systemd retries (EAGAIN, ENOMEM, ...)
    return int(ExitCode.OK)  # only reached when execve is replaced by a test double


if __name__ == "__main__":
    raise SystemExit(main())
