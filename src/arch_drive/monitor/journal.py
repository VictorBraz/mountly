"""Follow the mount unit's journal and hand each MESSAGE to a callback."""

from __future__ import annotations

import json
import os
import subprocess
from collections.abc import Callable

from arch_drive.core.constants import MOUNT_UNIT

JOURNAL_ARGV = ["journalctl", "--user", "-u", MOUNT_UNIT, "-f", "-n", "0", "-o", "json",
                "--output-fields=MESSAGE"]


RESTART_MIN_S = 5
RESTART_MAX_S = 300


def parse_journal_line(line: str) -> str | None:
    try:
        msg = json.loads(line).get("MESSAGE")
    except (ValueError, AttributeError):
        return None
    if isinstance(msg, str):
        return msg
    if isinstance(msg, list) and all(isinstance(b, int) and 0 <= b < 256 for b in msg):
        return bytes(msg).decode("utf-8", "replace")
    return None


class JournalFollower:
    def __init__(self, argv: list[str] | None = None) -> None:
        self._argv = argv or JOURNAL_ARGV
        self._proc: subprocess.Popen | None = None
        self._watch = 0
        self._buf = b""
        self._cb: Callable[[str], None] | None = None
        self._backoff = RESTART_MIN_S
        self._timer = 0
        self._stopped = False

    def start(self, on_message: Callable[[str], None]) -> None:
        self._cb = on_message
        self._stopped = False
        self._spawn()

    def _spawn(self) -> None:
        from gi.repository import GLib

        self._proc = subprocess.Popen(self._argv, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self._watch = GLib.io_add_watch(
            self._proc.stdout.fileno(), GLib.PRIORITY_DEFAULT, GLib.IOCondition.IN | GLib.IOCondition.HUP,
            self._readable)

    def _readable(self, fd, _cond) -> bool:
        data = os.read(fd, 65536)
        if not data:
            self._watch = 0
            self._reap()
            self._schedule_restart()
            return False
        self._backoff = RESTART_MIN_S
        self._buf += data
        *lines, self._buf = self._buf.split(b"\n")
        for raw in lines:
            msg = parse_journal_line(raw.decode("utf-8", "replace"))
            if msg is not None and self._cb:
                self._cb(msg)
        return True

    def _reap(self) -> None:
        proc, self._proc = self._proc, None
        self._buf = b""
        if proc is None:
            return
        if proc.stdout:
            proc.stdout.close()
        if proc.poll() is None:
            proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()

    def _schedule_restart(self) -> None:
        from gi.repository import GLib

        if self._stopped:
            return
        delay, self._backoff = self._backoff, min(self._backoff * 2, RESTART_MAX_S)
        self._timer = GLib.timeout_add_seconds(delay, self._restart)

    def _restart(self) -> bool:
        self._timer = 0
        if self._stopped:
            return False
        try:
            self._spawn()
        except OSError:
            self._schedule_restart()
        return False

    def stop(self) -> None:
        from gi.repository import GLib

        self._stopped = True
        for attr in ("_watch", "_timer"):
            if getattr(self, attr):
                GLib.source_remove(getattr(self, attr))
                setattr(self, attr, 0)
        self._reap()
