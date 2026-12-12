"""Main window: routes between the setup wizard and the dashboard/settings pages.

It is also the "host" the pages talk to: toasts, confirmation dialogs, launching URIs and folders.
"""

from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gtk  # noqa: E402

from mountly import __version__  # noqa: E402
from mountly.core.constants import APP_ID, APP_NAME  # noqa: E402
from mountly.gui.async_util import run_async  # noqa: E402
from mountly.gui.controller import AppController, describe_error  # noqa: E402
from mountly.gui.dashboard import DashboardPage  # noqa: E402
from mountly.gui.deps_page import DependencyPage  # noqa: E402
from mountly.gui.settings import SettingsPage  # noqa: E402
from mountly.gui.setup import SetupWizard  # noqa: E402

WEBSITE = "https://github.com/VictorBraz/mountly"


class MainWindow(Adw.ApplicationWindow):
    def __init__(self, app: Adw.Application | None, controller: AppController):
        super().__init__(application=app, title=APP_NAME, default_width=680, default_height=560)
        self.controller = controller
        self._stack: Adw.ViewStack | None = None
        self._deps_dismissed = False
        self.toasts = Adw.ToastOverlay()
        self.set_content(self.toasts)

        about = Gio.SimpleAction.new("about", None)
        about.connect("activate", lambda *_: self._show_about())
        self.add_action(about)

        # Move data from the pre-rename install first, so reload() sees the migrated config and credentials.
        self._show_spinner()
        run_async(self.controller.migrate_legacy, self._after_migration, lambda _exc: self.reload())

    def _after_migration(self, result) -> None:
        for notice in result.notices:
            self.toast(notice)
        self.reload()

    # ---- host API used by the pages ----------------------------------------------------------

    def toast(self, message: str, action: str | None = None, on_action=None) -> None:
        toast = Adw.Toast.new(message)
        toast.set_use_markup(False)
        if action and on_action:
            toast.set_button_label(action)
            toast.connect("button-clicked", lambda *_: on_action())
            toast.set_timeout(10)
        self.toasts.add_toast(toast)

    def confirm(self, heading: str, body: str, label: str, on_ok, destructive: bool = True) -> None:
        dialog = Adw.AlertDialog.new(heading, body)
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("ok", label)
        dialog.set_response_appearance(
            "ok", Adw.ResponseAppearance.DESTRUCTIVE if destructive else Adw.ResponseAppearance.SUGGESTED
        )
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")
        dialog.connect("response", lambda _d, response: on_ok() if response == "ok" else None)
        dialog.present(self)

    def open_uri(self, uri: str) -> None:
        def done(launcher, result):
            try:
                launcher.launch_finish(result)
            except GLib.Error:
                self.toast("Could not open the link. Copy it into your browser instead.")

        Gtk.UriLauncher.new(uri).launch(self, None, done)

    def open_folder(self, path: str) -> None:
        def done(launcher, result):
            try:
                launcher.launch_finish(result)
            except GLib.Error:
                self.toast("Could not open the folder.")

        Gtk.FileLauncher.new(Gio.File.new_for_path(path)).launch(self, None, done)

    def choose_folder(self, current: str | None, on_chosen) -> None:
        dialog = Gtk.FileDialog(title="Choose Folder", modal=True)
        if current:
            dialog.set_initial_folder(Gio.File.new_for_path(current))

        def done(dlg, result):
            try:
                folder = dlg.select_folder_finish(result)
            except GLib.Error:
                return  # dismissed
            if folder is not None and folder.get_path():
                on_chosen(folder.get_path())

        dialog.select_folder(self, None, done)

    def show_settings(self) -> None:
        if self._stack is not None:
            self._stack.set_visible_child_name("settings")

    def reload(self) -> None:
        """Decide again between wizard and main view (after setup or account removal)."""
        self._stack = None
        self._show_spinner()
        if self._deps_dismissed:
            self._continue_route()
        else:
            # A failing probe must never lock the user out: carry on as if everything were present.
            run_async(self.controller.dependency_status, self._after_dependencies, lambda _exc: self._continue_route())

    def _show_spinner(self) -> None:
        spinner = Gtk.Spinner(spinning=True, halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER, width_request=32, height_request=32)
        self._set_page(spinner)

    def _continue_route(self) -> None:
        run_async(self.controller.is_configured, self._route, self._route_failed)

    def _after_dependencies(self, status) -> None:
        if status.ok:
            self._continue_route()
        else:
            self.show_dependencies(status)

    def show_dependencies(self, status) -> None:
        def dismiss() -> None:
            self._deps_dismissed = True
            self.reload()

        def check_again() -> None:
            def done(new) -> None:
                if new.ok:
                    self._continue_route()
                else:
                    self.show_dependencies(new)
                    self.toast("Still missing. Run the commands, then check again.")

            run_async(self.controller.dependency_status, done, lambda _exc: self._continue_route())

        self._set_page(DependencyPage(self, status, check_again, dismiss))

    # ---- routing -----------------------------------------------------------------------------

    def _set_page(self, content: Gtk.Widget) -> None:
        view = Adw.ToolbarView()
        header = Adw.HeaderBar()
        view.add_top_bar(header)
        view.set_content(content)
        self.toasts.set_child(view)

    def _route(self, configured: bool) -> None:
        if configured:
            self.toasts.set_child(self._build_main())
        else:
            self.toasts.set_child(SetupWizard(self))

    def _route_failed(self, exc: Exception) -> None:
        page = Adw.StatusPage(
            icon_name="dialog-warning-symbolic", title="Cannot Read Saved Sign-in",
            description=GLib.markup_escape_text(describe_error(exc)),
        )
        retry = Gtk.Button(label="Try Again", halign=Gtk.Align.CENTER)
        retry.add_css_class("pill")
        retry.add_css_class("suggested-action")
        retry.connect("clicked", lambda *_: self.reload())
        page.set_child(retry)
        self._set_page(page)

    def _build_main(self) -> Gtk.Widget:
        stack = Adw.ViewStack()
        stack.add_titled_with_icon(DashboardPage(self), "dashboard", "Dashboard", "drive-harddisk-symbolic")
        stack.add_titled_with_icon(SettingsPage(self), "settings", "Settings", "emblem-system-symbolic")
        self._stack = stack

        switcher = Adw.ViewSwitcher(policy=Adw.ViewSwitcherPolicy.WIDE, stack=stack)
        bar = Adw.ViewSwitcherBar(stack=stack)
        header = Adw.HeaderBar(title_widget=switcher)
        menu = Gio.Menu()
        menu.append(f"About {APP_NAME}", "win.about")
        header.pack_end(Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu, primary=True, tooltip_text="Main Menu"))

        view = Adw.ToolbarView()
        view.add_top_bar(header)
        view.set_content(stack)
        view.add_bottom_bar(bar)

        # Narrow windows: switch to the bottom bar and hide the header switcher.
        narrow = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 540sp"))
        narrow.add_setter(bar, "reveal", True)
        narrow.add_setter(switcher, "visible", False)
        holder = Adw.BreakpointBin(width_request=360, height_request=480)
        holder.add_breakpoint(narrow)
        holder.set_child(view)
        return holder

    def _show_about(self) -> None:
        dialog = Adw.AboutDialog(
            application_name=APP_NAME, application_icon=APP_ID, version=__version__, website=WEBSITE,
            comments="Use your Google Drive as a folder in Files, with your own Google Cloud OAuth client. "
                     "Not affiliated with Google.",
        )
        dialog.present(self)
