"""Adw.Application: one window, built with real services."""

from __future__ import annotations

import sys

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio  # noqa: E402

from arch_drive.core.constants import APP_ID  # noqa: E402
from arch_drive.core.paths import default_paths  # noqa: E402
from arch_drive.core.secret_store import LibsecretStore  # noqa: E402
from arch_drive.core.systemctl import Systemctl  # noqa: E402
from arch_drive.gui.controller import AppController, Services  # noqa: E402
from arch_drive.gui.window import MainWindow  # noqa: E402


def default_services() -> Services:
    return Services(paths=default_paths(), store=LibsecretStore(), systemctl=Systemctl())


class ArchDriveApp(Adw.Application):
    def __init__(self, services: Services | None = None):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.DEFAULT_FLAGS)
        self._services = services

    def do_activate(self) -> None:
        window = self.props.active_window
        if window is None:
            services = self._services or default_services()
            window = MainWindow(self, AppController(services))
        window.present()


def main(argv: list[str] | None = None) -> int:
    return ArchDriveApp().run(sys.argv if argv is None else argv)
