"""Thin wrapper over systemctl --user with an injectable runner."""

from __future__ import annotations

import subprocess
from collections.abc import Callable
from dataclasses import dataclass

from .constants import MOUNT_UNIT

_SHOW_PROPS = "LoadState,ActiveState,SubState,Result,ExecMainStatus,ActiveEnterTimestamp"


@dataclass(frozen=True)
class UnitState:
    load_state: str
    active_state: str
    sub_state: str
    result: str
    exec_main_status: int | None
    active_enter_ts: float | None


class SystemctlError(Exception):
    pass


def _default_run(argv: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(argv, capture_output=True, text=True, timeout=30, check=False)


def _last_line(text: str | None) -> str:
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    return lines[-1] if lines else "no error output"


class Systemctl:
    def __init__(self, run: Callable[[list[str]], subprocess.CompletedProcess] | None = None):
        self._run = run or _default_run

    def _exec(self, action: str, argv: list[str]) -> subprocess.CompletedProcess:
        try:
            proc = self._run(argv)
        except (OSError, subprocess.SubprocessError) as exc:
            raise SystemctlError(f"systemctl {action}: {type(exc).__name__}") from None
        return proc

    def _checked(self, verb: str, *units: str) -> subprocess.CompletedProcess:
        proc = self._exec(verb, ["systemctl", "--user", verb, *units])
        if proc.returncode != 0:
            raise SystemctlError(f"systemctl {' '.join((verb, *units))}: {_last_line(proc.stderr)}")
        return proc

    def start(self, unit: str = MOUNT_UNIT) -> None:
        self._checked("start", unit)

    def stop(self, unit: str = MOUNT_UNIT) -> None:
        self._checked("stop", unit)

    def restart(self, unit: str = MOUNT_UNIT) -> None:
        self._checked("restart", unit)

    def enable(self, *units: str) -> None:
        self._checked("enable", *units)

    def disable(self, *units: str) -> None:
        self._checked("disable", *units)

    def daemon_reload(self) -> None:
        self._checked("daemon-reload")

    def is_enabled(self, unit: str = MOUNT_UNIT) -> bool:
        proc = self._exec("is-enabled " + unit, ["systemctl", "--user", "is-enabled", unit])
        return proc.returncode == 0

    def state(self, unit: str = MOUNT_UNIT) -> UnitState:
        argv = ["systemctl", "--user", "show", "--timestamp=unix", "-p", _SHOW_PROPS, unit]
        proc = self._exec("show " + unit, argv)
        if proc.returncode != 0:
            raise SystemctlError(f"systemctl show {unit}: {_last_line(proc.stderr)}")
        props: dict[str, str] = {}
        for line in (proc.stdout or "").splitlines():
            key, sep, value = line.partition("=")
            if sep:
                props[key] = value
        return UnitState(
            load_state=props.get("LoadState", ""),
            active_state=props.get("ActiveState", ""),
            sub_state=props.get("SubState", ""),
            result=props.get("Result", ""),
            exec_main_status=_to_int(props.get("ExecMainStatus", "")),
            active_enter_ts=_to_ts(props.get("ActiveEnterTimestamp", "")),
        )


def _to_int(value: str) -> int | None:
    try:
        return int(value)
    except ValueError:
        return None


def _to_ts(value: str) -> float | None:
    if not value.startswith("@"):
        return None
    try:
        return float(value[1:])
    except ValueError:
        return None
