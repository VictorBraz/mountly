"""Dashboard: connection status, storage, local cache, and the Connect/Disconnect action."""

from __future__ import annotations

import time

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango  # noqa: E402

from mountly.core.status import ConnectionStatus  # noqa: E402
from mountly.gui.async_util import run_async  # noqa: E402
from mountly.gui.controller import (  # noqa: E402
    DashboardSnapshot,
    describe_error,
    format_bytes,
    format_quota,
    format_relative_time,
)

REFRESH_SECONDS = 2
QUOTA_SECONDS = 600
QUOTA_RETRY_SECONDS = 60
FILES_SECONDS = 10

STATUS_ICONS = {
    ConnectionStatus.NOT_CONFIGURED: "dialog-question-symbolic",
    ConnectionStatus.DISCONNECTED: "media-eject-symbolic",
    ConnectionStatus.CONNECTING: "content-loading-symbolic",
    ConnectionStatus.CONNECTED: "object-select-symbolic",
    ConnectionStatus.OFFLINE: "network-offline-symbolic",
    ConnectionStatus.AUTH_ERROR: "dialog-password-symbolic",
    ConnectionStatus.ERROR: "dialog-error-symbolic",
}
STATUS_HINTS = {
    ConnectionStatus.NOT_CONFIGURED: "Finish setting up Mountly.",
    ConnectionStatus.DISCONNECTED: "Google Drive is not mounted.",
    ConnectionStatus.CONNECTING: "Starting the mount…",
    ConnectionStatus.CONNECTED: "Google Drive is available in Files.",
    ConnectionStatus.OFFLINE: "No network. Cached files stay available.",
    ConnectionStatus.AUTH_ERROR: "Google sign-in expired.",
    ConnectionStatus.ERROR: "The mount stopped unexpectedly.",
}
RUNNING = (ConnectionStatus.CONNECTING, ConnectionStatus.CONNECTED, ConnectionStatus.OFFLINE)
BADGE_COLORS = {
    ConnectionStatus.CONNECTED: "success",
    ConnectionStatus.OFFLINE: "warning",
    ConnectionStatus.AUTH_ERROR: "warning",
    ConnectionStatus.CONNECTING: "accent",
    ConnectionStatus.ERROR: "error",
}
CSS = """
.status-badge { min-width: 40px; min-height: 40px; border-radius: 999px; background-color: alpha(currentColor, 0.1); }
.status-badge.success { color: @success_color; background-color: alpha(@success_color, 0.18); }
.status-badge.warning { color: @warning_color; background-color: alpha(@warning_color, 0.18); }
.status-badge.error { color: @error_color; background-color: alpha(@error_color, 0.18); }
.compact-row > box.header { min-height: 36px; }
.status-badge.accent { color: @accent_color; background-color: alpha(@accent_color, 0.18); }
"""
_css_installed = False


def _install_css() -> None:
    global _css_installed
    display = Gdk.Display.get_default()
    if _css_installed or display is None:
        return
    provider = Gtk.CssProvider()
    provider.load_from_string(CSS)
    Gtk.StyleContext.add_provider_for_display(display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
    _css_installed = True


def _row(title: str, subtitle: str = "") -> Adw.ActionRow:
    row = Adw.ActionRow(title=title, subtitle=subtitle)
    row.set_use_markup(False)  # paths and e-mail addresses are data, not markup
    row.set_subtitle_selectable(True)
    return row


class _ValueRow(Adw.ActionRow):
    """One-line row: title on the left, value on the right (about 50px tall; subtitle rows are taller)."""

    def __init__(self, title: str, ellipsize=Pango.EllipsizeMode.END):
        super().__init__(title=title)
        self.set_use_markup(False)
        self.add_css_class("compact-row")
        self._value = Gtk.Label(xalign=1, ellipsize=ellipsize, selectable=True, hexpand=True, valign=Gtk.Align.CENTER)
        self._value.add_css_class("dim-label")
        self.add_suffix(self._value)

    def set_value(self, text: str) -> None:
        self._value.set_label(text)
        self._value.set_tooltip_text(text)

    def get_value(self) -> str:
        return self._value.get_label()


class DashboardPage(Adw.PreferencesPage):
    def __init__(self, host):
        super().__init__()
        self.host = host
        self.controller = host.controller
        self._snapshot: DashboardSnapshot | None = None
        self._busy = False
        self._acting = False
        self._source = 0
        self._quota_at = float("-inf")
        self._quota_failures = 0
        self._files_at = 0.0
        self._file_rows: list[Gtk.Widget] = []
        self._monitor = Gio.NetworkMonitor.get_default()

        _install_css()
        # Compact header: status badge, status text, and the Connect/Disconnect button.
        self.status = Adw.ActionRow(title="Loading…")
        self.status.set_use_markup(False)
        self.status.set_subtitle_lines(2)
        self.badge_icon = Gtk.Image(icon_name=STATUS_ICONS[ConnectionStatus.DISCONNECTED], pixel_size=20,
                                    halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER,
                                    hexpand=True, vexpand=True)
        self.badge = Gtk.Box(valign=Gtk.Align.CENTER, halign=Gtk.Align.CENTER)
        self.badge.set_size_request(40, 40)
        # Stop the icon's expand flags from propagating: the badge must stay a 40px circle.
        self.badge.set_hexpand(False)
        self.badge.set_vexpand(False)
        self.badge.add_css_class("status-badge")
        self.badge.append(self.badge_icon)
        self.status.add_prefix(self.badge)
        self.action = Gtk.Button(valign=Gtk.Align.CENTER, sensitive=False, label="Connect")
        self.action.connect("clicked", lambda *_: self._on_action())
        self.status.add_suffix(self.action)
        head = Adw.PreferencesGroup()
        head.add(self.status)
        self.add(head)

        drive = Adw.PreferencesGroup()
        self.account_row = _ValueRow("Account")
        self.folder_row = _ValueRow("Folder", Pango.EllipsizeMode.MIDDLE)
        self.open_btn = Gtk.Button(label="Open in Files", valign=Gtk.Align.CENTER, sensitive=False)
        self.open_btn.connect("clicked", lambda *_: self._open_folder())
        self.folder_row.add_suffix(self.open_btn)
        self.quota_row = _ValueRow("Drive Storage")
        for row in (self.account_row, self.folder_row, self.quota_row):
            drive.add(row)
        self.add(drive)

        local = Adw.PreferencesGroup()
        self.cache_row = _ValueRow("Local Cache")
        self.uploads_row = _ValueRow("Uploads")
        for row in (self.cache_row, self.uploads_row):
            local.add(row)
        self.files_expander = Adw.ExpanderRow(title="Files Cached on This Computer", subtitle="Most recently used first")
        self.files_expander.connect("notify::expanded", self._on_expanded)
        local.add(self.files_expander)
        self.add(local)

        self.connect("map", lambda *_: self._start())
        self.connect("unmap", lambda *_: self._stop())

    # ---- refresh loop ------------------------------------------------------------------------

    def _start(self) -> None:
        self.refresh()
        if not self._source:
            self._source = GLib.timeout_add_seconds(REFRESH_SECONDS, self._tick)

    def _stop(self) -> None:
        if self._source:
            GLib.source_remove(self._source)
            self._source = 0

    def _tick(self) -> bool:
        self.refresh()
        return GLib.SOURCE_CONTINUE

    def refresh(self) -> None:
        if self._busy:
            return
        self._busy = True
        network = self._monitor.get_network_available()
        run_async(lambda: self.controller.snapshot(network), self._apply, self._refresh_failed)

    def _refresh_failed(self, exc: Exception) -> None:
        self._busy = False
        self.status.set_title("Status unavailable")
        self.status.set_subtitle(describe_error(exc))

    def _apply(self, snap: DashboardSnapshot) -> None:
        self._busy = False
        self._snapshot = snap
        status = snap.status
        self.badge_icon.set_from_icon_name(STATUS_ICONS[status])
        for color in set(BADGE_COLORS.values()):
            self.badge.remove_css_class(color)
        if status in BADGE_COLORS:
            self.badge.add_css_class(BADGE_COLORS[status])
        self.status.set_title(snap.status_label)
        hint = snap.error_message or STATUS_HINTS[status]
        if status not in RUNNING and snap.last_connected_at is not None:
            hint += f" Last connected: {format_relative_time(snap.last_connected_at, time.time())}."
        self.status.set_subtitle(hint)
        self._update_action(status)

        self.account_row.set_value(snap.email or "Not signed in")
        self.folder_row.set_value(snap.mount_dir)
        self.open_btn.set_sensitive(snap.mounted)
        self.quota_row.set_value(format_quota(snap.quota_usage, snap.quota_limit))
        self.cache_row.set_value(
            f"{format_bytes(snap.cache.bytes_on_disk)} in {snap.cache.files} file(s)" if snap.cache else "Unknown"
        )
        vfs = snap.vfs
        if vfs is None:
            self.uploads_row.set_value("Available while connected")
        else:
            text = f"{vfs.uploads_queued} queued · {vfs.uploads_in_progress} in progress · {vfs.errored_files} failed"
            self.uploads_row.set_value(text + (" · Disk full" if vfs.out_of_space else ""))

        now = time.monotonic()
        if status != ConnectionStatus.NOT_CONFIGURED and now - self._quota_at > QUOTA_SECONDS:
            self._quota_at = now
            run_async(self.controller.quota, lambda about: self._quota_done(about), lambda _exc: self._quota_retry())
        if self.files_expander.get_expanded() and now - self._files_at > FILES_SECONDS:
            self._files_at = now
            run_async(self.controller.cached_files, self._apply_files, lambda _exc: None)

    def _quota_done(self, about) -> None:
        if about is None:
            self._quota_retry()
        elif self._snapshot is not None:
            self._quota_failures = 0
            self.quota_row.set_value(format_quota(about.quota_usage, about.quota_limit))

    def _quota_retry(self) -> None:
        # Exponential backoff (60s, 120s, ... capped at QUOTA_SECONDS): a persistent AUTH_ERROR must not hammer Google.
        delay = min(QUOTA_RETRY_SECONDS * 2**self._quota_failures, QUOTA_SECONDS)
        self._quota_failures = min(self._quota_failures + 1, 10)
        self._quota_at = time.monotonic() - QUOTA_SECONDS + delay

    # ---- cached files ------------------------------------------------------------------------

    def _on_expanded(self, *_args) -> None:
        if self.files_expander.get_expanded():
            self._files_at = 0.0
            self.refresh()

    def _apply_files(self, files) -> None:
        for row in self._file_rows:
            self.files_expander.remove(row)
        self._file_rows = []
        if not files:
            files_rows = [_row("No files cached yet")]
        else:
            files_rows = []
            for f in files:
                directory, _, name = f.rel_path.rpartition("/")
                row = _row(name or f.rel_path, f"{directory + ' · ' if directory else ''}{format_bytes(f.bytes_on_disk)}")
                files_rows.append(row)
        for row in files_rows:
            self.files_expander.add_row(row)
        self._file_rows = files_rows

    # ---- actions -----------------------------------------------------------------------------

    def _update_action(self, status: ConnectionStatus) -> None:
        for css in ("suggested-action", "destructive-action"):
            self.action.remove_css_class(css)
        if status in RUNNING:
            self.action.set_label("Disconnect")
            self.action.add_css_class("destructive-action")
        elif status == ConnectionStatus.AUTH_ERROR:
            self.action.set_label("Sign In Again")
            self.action.add_css_class("suggested-action")
        elif status == ConnectionStatus.NOT_CONFIGURED:
            self.action.set_label("Set Up")
            self.action.add_css_class("suggested-action")
        else:
            self.action.set_label("Connect")
            self.action.add_css_class("suggested-action")
        self.action.set_sensitive(not self._acting)

    def _on_action(self) -> None:
        snap = self._snapshot
        if snap is None:
            return
        if snap.status in RUNNING:
            self._acting = True
            self.action.set_sensitive(False)
            run_async(self.controller.pending_uploads, self._confirm_disconnect, lambda _exc: self._confirm_disconnect(None))
        elif snap.status == ConnectionStatus.AUTH_ERROR:
            self.host.show_settings()
        elif snap.status == ConnectionStatus.NOT_CONFIGURED:
            self.host.reload()
        else:
            self._run_action(self.controller.connect, "Connecting…")

    def _confirm_disconnect(self, pending: int | None) -> None:
        """pending is None when the count could not be read (then ask, to be safe)."""
        self._acting = False
        if pending == 0:
            self._disconnect()
            return
        self.action.set_sensitive(True)
        body = (
            f"{pending} uploads pending. They resume next time you connect."
            if pending else "Pending uploads could not be checked. Unsent files stay in the cache and resume next time you connect."
        )
        self.host.confirm("Disconnect Google Drive?", body, "Disconnect", self._disconnect)

    def _disconnect(self) -> None:
        self._run_action(self.controller.disconnect, None)

    def _run_action(self, fn, message: str | None) -> None:
        self._acting = True
        self.action.set_sensitive(False)

        def finished() -> None:
            self._acting = False
            self.refresh()

        def ok(_result) -> None:
            if message:
                self.host.toast(message)
            finished()

        def failed(exc: Exception) -> None:
            self.host.toast(describe_error(exc))
            finished()

        run_async(fn, ok, failed)

    def _open_folder(self) -> None:
        if self._snapshot is not None:
            self.host.open_folder(self._snapshot.mount_dir)
