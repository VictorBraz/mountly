"""arch-drive-monitor entry point: GLib main loop wiring MonitorState to its signal sources."""

from __future__ import annotations

import argparse
import sys
import threading
import time

from arch_drive.core.paths import default_paths
from arch_drive.core.rc import RcClient
from arch_drive.core.state import update_state
from arch_drive.core.systemctl import Systemctl, SystemctlError

from .events import classify_journal_message
from .journal import JournalFollower
from .machine import MonitorState, Notification
from .notify import DBusNotifier

UNIT_INTERVAL_S = 5
RC_INTERVAL_S = 15
CONNECTED_WRITE_EVERY_S = 300


class ConnectedWriteGate:
    """Decides when last_connected_at is persisted: on each (re)connect, then every CONNECTED_WRITE_EVERY_S.

    Call observe() on every machine change so a disconnect is seen even though rc only runs while connected.
    """

    def __init__(self, every: float = CONNECTED_WRITE_EVERY_S) -> None:
        self._every = every
        self._at: float | None = None
        self._was_connected = False

    def observe(self, connected: bool) -> None:
        self._was_connected = connected

    def should_write(self, connected: bool, now: float) -> bool:
        write = connected and (not self._was_connected or self._at is None or now - self._at >= self._every)
        if write:
            self._at = now
        self._was_connected = connected
        return write


def _in_thread(work, done) -> None:
    """Run work() off the main loop; deliver its result to done() on the main loop."""
    from gi.repository import GLib

    def run() -> None:
        try:
            result = work()
        except Exception as exc:
            print(f"arch-drive-monitor: probe failed: {type(exc).__name__}", file=sys.stderr)
            result = None
        GLib.idle_add(lambda: done(result) and False)

    threading.Thread(target=run, daemon=True).start()


def main(argv: list[str] | None = None) -> int:
    argparse.ArgumentParser(prog="arch-drive-monitor", description="Arch Drive status notifications").parse_args(argv)
    from gi.repository import Gio, GLib

    paths = default_paths()
    machine = MonitorState()
    notifier = DBusNotifier()
    systemctl = Systemctl()
    rc = RcClient(paths.rc_socket) if paths.rc_socket else None
    loop = GLib.MainLoop()
    busy = {"unit": False, "rc": False}
    gate = ConnectedWriteGate()

    def emit(notes: list[Notification]) -> None:
        for n in notes:
            notifier.send(n)

    def safe_state(**kw) -> None:
        try:
            update_state(paths, **kw)
        except Exception as exc:
            print(f"arch-drive-monitor: state write failed: {type(exc).__name__}", file=sys.stderr)

    def unit_work():
        try:
            return systemctl.state()
        except SystemctlError:
            return None

    def unit_done(s) -> None:
        busy["unit"] = False
        if s is not None:
            emit(machine.on_unit_state(s))
            gate.observe(machine.connected_now())

    def unit_tick() -> bool:
        if not busy["unit"]:
            busy["unit"] = True
            _in_thread(unit_work, unit_done)
        return True

    def rc_done(stats) -> None:
        busy["rc"] = False
        if stats is not None:
            emit(machine.on_vfs_stats(stats))
        now = time.time()
        if gate.should_write(machine.connected_now(), now):
            safe_state(last_connected_at=now)

    def rc_tick() -> bool:
        if rc is not None and machine.connected_now() and not busy["rc"]:
            busy["rc"] = True
            _in_thread(rc.vfs_stats, rc_done)
        return True

    def on_message(msg: str) -> None:
        kind = classify_journal_message(msg)
        if kind is not None:
            notes = machine.on_log(kind)
            if notes:  # first expiry of this run; rclone repeats the line
                safe_state(auth_error_at=time.time())
                emit(notes)
            gate.observe(machine.connected_now())

    def on_network_changed(_m, available) -> None:
        emit(machine.on_network(bool(available)))
        gate.observe(machine.connected_now())

    monitor = Gio.NetworkMonitor.get_default()
    monitor.connect("network-changed", on_network_changed)
    machine.on_network(monitor.get_network_available())

    follower = JournalFollower()
    try:
        follower.start(on_message)
    except OSError as exc:
        print(f"arch-drive-monitor: journalctl unavailable: {type(exc).__name__}", file=sys.stderr)

    GLib.timeout_add_seconds(UNIT_INTERVAL_S, unit_tick)
    GLib.timeout_add_seconds(RC_INTERVAL_S, rc_tick)
    GLib.idle_add(lambda: unit_tick() and False)
    for sig in (2, 15):
        GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, sig, lambda: loop.quit() or False)
    try:
        loop.run()
    finally:
        follower.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
