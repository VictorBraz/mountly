"""Desktop notifications over org.freedesktop.Notifications."""

from __future__ import annotations

import sys
from typing import Protocol

from arch_drive.core.constants import APP_ID, APP_NAME

from .machine import Notification, NotificationKind

_URGENCY = {
    NotificationKind.AUTH_EXPIRED: 2,
    NotificationKind.MOUNT_FAILED: 2,
    NotificationKind.UPLOAD_FAILED: 1,
    NotificationKind.NETWORK_LOST: 1,
    NotificationKind.MOUNT_RESTORED: 0,
}


class Notifier(Protocol):
    def send(self, n: Notification) -> None: ...


def notify_args(n: Notification, replaces_id: int) -> tuple:
    hints = {"desktop-entry": APP_ID, "urgency": _URGENCY[n.kind]}
    return (APP_NAME, replaces_id, APP_ID, n.title, n.body, [], hints, -1)


class RecordingNotifier:
    def __init__(self) -> None:
        self.sent: list[Notification] = []

    def send(self, n: Notification) -> None:
        self.sent.append(n)


class DBusNotifier:
    """Async D-Bus sender: never blocks the main loop; a failed send is retried once."""

    RETRY_DELAY_S = 5

    def __init__(self) -> None:
        self._proxy = None
        self._connecting = False
        self._ids: dict[NotificationKind, int] = {}
        self._pending: list[tuple[Notification, int]] = []

    def send(self, n: Notification) -> None:
        self._pending.append((n, 0))
        self._pump()

    def _pump(self) -> None:
        from gi.repository import Gio, GLib

        if self._proxy is None:
            if not self._connecting:
                self._connecting = True
                Gio.DBusProxy.new_for_bus(
                    Gio.BusType.SESSION, Gio.DBusProxyFlags.DO_NOT_LOAD_PROPERTIES, None,
                    "org.freedesktop.Notifications", "/org/freedesktop/Notifications",
                    "org.freedesktop.Notifications", None, self._on_proxy)
            return
        pending, self._pending = self._pending, []
        for n, attempt in pending:
            app, rid, icon, title, body, actions, hints, timeout = notify_args(n, self._ids.get(n.kind, 0))
            gh = {"desktop-entry": GLib.Variant("s", hints["desktop-entry"]),
                  "urgency": GLib.Variant("y", hints["urgency"])}
            self._proxy.call(
                "Notify", GLib.Variant("(susssasa{sv}i)", (app, rid, icon, title, body, actions, gh, timeout)),
                Gio.DBusCallFlags.NONE, 5000, None, self._on_reply, (n, attempt))

    def _on_proxy(self, _src, res) -> None:
        from gi.repository import Gio

        self._connecting = False
        try:
            self._proxy = Gio.DBusProxy.new_for_bus_finish(res)
        except Exception as exc:
            print(f"arch-drive-monitor: notification bus unavailable: {type(exc).__name__}", file=sys.stderr)
            pending, self._pending = self._pending, []
            for n, attempt in pending:
                self._retry(n, attempt)
            return
        self._pump()

    def _on_reply(self, proxy, res, data) -> None:
        n, attempt = data
        try:
            self._ids[n.kind] = proxy.call_finish(res).unpack()[0]
        except Exception as exc:
            self._proxy = None
            print(f"arch-drive-monitor: notification failed: {type(exc).__name__}", file=sys.stderr)
            self._retry(n, attempt)

    def _retry(self, n: Notification, attempt: int) -> None:
        from gi.repository import GLib

        if attempt >= 1:
            return

        def again() -> bool:
            self._pending.append((n, attempt + 1))
            self._pump()
            return False

        GLib.timeout_add_seconds(self.RETRY_DELAY_S, again)
