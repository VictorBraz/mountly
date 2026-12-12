"""Builds the real widgets against fake services. Skipped without gi or a usable display.

Windows are constructed but never presented, so nothing appears on screen.
"""

import dataclasses
import os
import tempfile
import time
import unittest
import warnings

from arch_drive.core.cache import DirtyCache
from arch_drive.core.deps import DependencyReport
from arch_drive.core.config import default_config, save_config
from arch_drive.core.constants import ExitCode
from arch_drive.core.paths import default_paths
from arch_drive.core.secret_store import MemoryStore, SecretKind
from arch_drive.core.systemctl import Systemctl
from tests.fakes import FakeTransport, make_env
from tests.gui.test_controller import UnitRun, show, token_json

try:
    import gi

    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Adw, Gdk, GLib, Gtk

    # Gtk.init_check() can report success without a display (CI containers); a default display is the real test.
    HAVE_DISPLAY = bool(Gtk.init_check()) and Gdk.Display.get_default() is not None
except (ImportError, ValueError):
    HAVE_DISPLAY = False


GOOD_DEPS = DependencyReport("/usr/bin/rclone", (1, 76, 0), "/usr/bin/fusermount3")
OLD_DEPS = DependencyReport("/usr/bin/rclone", (1, 60, 1), None)


def pump(until=lambda: False, timeout=5.0):
    ctx = GLib.MainContext.default()
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        while ctx.iteration(False):
            pass
        if until():
            return True
        time.sleep(0.01)
    return until()


def walk(widget):
    yield widget
    child = widget.get_first_child()
    while child is not None:
        yield from walk(child)
        child = child.get_next_sibling()


@unittest.skipUnless(HAVE_DISPLAY, "gi or a display is not available")
class SmokeTest(unittest.TestCase):
    def setUp(self):
        from arch_drive.gui.controller import AppController, Services

        self.enterContext(warnings.catch_warnings())
        warnings.filterwarnings("ignore", category=DeprecationWarning, module=r"gi\.events")
        Adw.init()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.paths = default_paths(make_env(os.path.realpath(tmp.name)))
        self.store = MemoryStore()
        self.run = UnitRun()
        self.services = Services(
            paths=self.paths, store=self.store, systemctl=Systemctl(self.run), transport=FakeTransport(),
            read_mounts=lambda: [], runner_check=lambda: (ExitCode.OK, "Ready"),
            check_dependencies=lambda: GOOD_DEPS, os_release=lambda: {"ID": "ubuntu", "ID_LIKE": "debian"},
            machine=lambda: "x86_64",
        )
        self.controller = AppController(self.services)
        self.windows = []
        self.addCleanup(lambda: [w.destroy() for w in self.windows])

    def window(self):
        from arch_drive.gui.window import MainWindow

        win = MainWindow(None, self.controller)
        self.windows.append(win)
        return win

    def configure(self):
        self.store.set(SecretKind.CLIENT_ID, "x.apps.googleusercontent.com")
        self.store.set(SecretKind.CLIENT_SECRET, "s")
        self.store.set(SecretKind.TOKEN, token_json())
        save_config(self.paths, dataclasses.replace(default_config(self.paths), account_email="me@example.com"))

    def test_imports(self):
        import arch_drive.gui.app  # noqa: F401
        import arch_drive.gui.dashboard  # noqa: F401
        import arch_drive.gui.settings  # noqa: F401
        import arch_drive.gui.setup  # noqa: F401

    def test_unconfigured_shows_wizard(self):
        from arch_drive.gui.setup import SetupWizard

        win = self.window()
        self.assertTrue(pump(lambda: isinstance(win.toasts.get_child(), SetupWizard)))
        wizard = win.toasts.get_child()
        wizard._push("Credentials", wizard._credentials())
        wizard._id_row.set_text("id")
        wizard._secret_row.set_text("secret")
        self.assertTrue(wizard._cred_next.get_sensitive())
        wizard._save_credentials()  # invalid client id -> inline error, nothing stored
        self.assertTrue(pump(lambda: wizard._cred_error.get_visible()))
        self.assertIsNone(self.store.get(SecretKind.CLIENT_ID))
        self.assertTrue(wizard._cred_next.get_sensitive())

    def test_wizard_location_error_is_inline(self):
        from arch_drive.gui.setup import SetupWizard

        win = self.window()
        pump(lambda: isinstance(win.toasts.get_child(), SetupWizard))
        wizard = win.toasts.get_child()
        wizard._email = "me@example.com"
        wizard._location()
        wizard._set_mount_dir("/etc/not-allowed")
        wizard._save_location()
        self.assertTrue(pump(lambda: wizard._loc_error.get_visible()))
        self.assertIn("home", wizard._loc_error.get_label().lower())

    def test_configured_shows_dashboard_and_settings(self):
        from arch_drive.gui.dashboard import DashboardPage
        from arch_drive.gui.settings import SettingsPage

        self.configure()
        win = self.window()
        self.assertTrue(pump(lambda: win._stack is not None))
        dash = win._stack.get_child_by_name("dashboard")
        settings = win._stack.get_child_by_name("settings")
        self.assertIsInstance(dash, DashboardPage)
        self.assertIsInstance(settings, SettingsPage)
        dash.refresh()  # not mapped (window never shown): drive one refresh by hand
        self.assertTrue(pump(lambda: dash.status.get_title() == "Disconnected"))
        self.assertEqual(dash.account_row.get_value(), "me@example.com")
        self.assertEqual(dash.action.get_label(), "Connect")
        win.show_settings()
        self.assertEqual(win._stack.get_visible_child_name(), "settings")
        # settings: pristine form has nothing to apply; an edit enables Apply
        self.assertFalse(settings.apply_btn.get_sensitive())
        settings._entries["vfs_read_ahead"].set_text("256M")
        self.assertTrue(settings.apply_btn.get_sensitive())
        settings._entries["vfs_read_ahead"].set_text("lots")
        settings._apply()
        self.assertTrue(pump(lambda: settings._rows["vfs_read_ahead"].has_css_class("error")))
        settings._entries["vfs_read_ahead"].set_text("256M")
        settings._apply()
        self.assertTrue(pump(lambda: not settings.apply_btn.get_sensitive() and settings._cfg.rclone.vfs_read_ahead == "256M"))

    def test_connect_error_becomes_toast_not_crash(self):
        self.configure()
        self.services.runner_check = lambda: (ExitCode.RCLONE_MISSING, "rclone is not installed.")
        win = self.window()
        toasts = []
        win.toast = lambda message, *args: toasts.append(message)
        pump(lambda: win._stack is not None)
        dash = win._stack.get_child_by_name("dashboard")
        dash.refresh()
        pump(lambda: dash._snapshot is not None)
        dash._on_action()
        self.assertTrue(pump(lambda: toasts))
        self.assertEqual(toasts, ["rclone is not installed."])
        self.assertNotIn("start", self.run.verbs())

    def test_old_rclone_shows_dependency_page_then_check_again_continues(self):
        from arch_drive.gui.deps_page import DependencyPage
        from arch_drive.gui.setup import SetupWizard

        deps = [OLD_DEPS]
        self.services.check_dependencies = lambda: deps[0]
        win = self.window()
        toasts = []
        win.toast = lambda message, *a: toasts.append(message)
        view = lambda: win.toasts.get_child().get_content()
        self.assertTrue(pump(lambda: isinstance(view(), DependencyPage)))
        page = view()
        texts = [w.get_subtitle() for w in walk(page) if isinstance(w, Adw.ActionRow)]
        self.assertTrue(any(t.startswith("cd /tmp && curl -LO https://downloads.rclone.org/rclone-current-linux-amd64.deb && sudo apt install ./rclone-current-linux-amd64.deb") for t in texts), texts)
        self.assertIn("sudo apt install fuse3", texts)
        self.assertEqual(self.run.calls, [])  # nothing is ever run for the user
        # & and | in commands must be displayed literally, not parsed as markup
        shown = [w.get_text() for w in walk(page) if isinstance(w, Gtk.Label)]
        self.assertTrue(any("curl -LO https://downloads.rclone.org/rclone-current-linux-amd64.deb && sudo apt install" in t for t in shown), shown)
        page.check_btn.emit("clicked")  # still old: page is rebuilt, user is told
        self.assertTrue(pump(lambda: toasts and isinstance(view(), DependencyPage) and view() is not page))
        deps[0] = GOOD_DEPS
        view().check_btn.emit("clicked")
        self.assertTrue(pump(lambda: isinstance(win.toasts.get_child(), SetupWizard)))

    def test_paths_with_markup_characters_are_shown_literally(self):
        self.configure()
        cfg = default_config(self.paths)
        weird = os.path.join(self.paths.home, "R&D <1>")
        save_config(self.paths, dataclasses.replace(cfg, mount_dir=weird, account_email="a&b@example.com"))
        win = self.window()
        pump(lambda: win._stack is not None)
        settings = win._stack.get_child_by_name("settings")
        shown = [w.get_text() for w in walk(settings) if isinstance(w, Gtk.Label)]
        self.assertIn(weird, shown)
        self.assertIn("a&b@example.com", shown)

    def test_dependency_page_can_be_dismissed(self):
        from arch_drive.gui.deps_page import DependencyPage
        from arch_drive.gui.setup import SetupWizard

        self.services.check_dependencies = lambda: OLD_DEPS
        win = self.window()
        self.assertTrue(pump(lambda: isinstance(win.toasts.get_child().get_content(), DependencyPage)))
        page = win.toasts.get_child().get_content()
        skip = [w for w in walk(page) if isinstance(w, Gtk.Button) and w.get_label() == "Continue Anyway"][0]
        skip.emit("clicked")
        self.assertTrue(pump(lambda: isinstance(win.toasts.get_child(), SetupWizard)))
        win.reload()  # stays dismissed for the session
        self.assertTrue(pump(lambda: isinstance(win.toasts.get_child(), SetupWizard)))

    def test_probe_failure_does_not_block_startup(self):
        from arch_drive.gui.setup import SetupWizard

        def boom():
            raise RuntimeError("probe broke")

        self.services.check_dependencies = boom
        win = self.window()
        self.assertTrue(pump(lambda: isinstance(win.toasts.get_child(), SetupWizard)))

    def test_back_is_blocked_while_signing_in(self):
        from arch_drive.gui.setup import SetupWizard

        win = self.window()
        pump(lambda: isinstance(win.toasts.get_child(), SetupWizard))
        wizard = win.toasts.get_child()
        wizard._signin_page = wizard._push("Sign In", wizard._sign_in())
        self.assertTrue(wizard._signin_page.get_can_pop())
        wizard._start_sign_in()
        self.assertFalse(wizard._signin_page.get_can_pop())
        wizard._cancel.set()  # real flow is not running here; fail it by hand
        wizard._sign_in_failed(Exception("boom"))
        self.assertTrue(wizard._signin_page.get_can_pop())
        wizard.nav.pop()
        wizard._signed_in("me@example.com")  # late result after leaving the page: ignored
        self.assertIsNot(wizard.nav.get_visible_page(), None)
        self.assertNotEqual(wizard.nav.get_visible_page().get_title(), "Mount Folder")

    def test_every_icon_name_used_exists_in_the_icon_theme(self):
        """A missing icon renders as image-missing; check every *-symbolic literal in gui/."""
        import ast
        import pathlib

        from gi.repository import Gdk

        from arch_drive.gui.dashboard import STATUS_ICONS

        theme = Gtk.IconTheme.get_for_display(Gdk.Display.get_default())
        names = set(STATUS_ICONS.values())
        for path in pathlib.Path(__file__).resolve().parents[2].joinpath("src/arch_drive/gui").glob("*.py"):
            for node in ast.walk(ast.parse(path.read_text())):
                if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value.endswith("-symbolic"):
                    names.add(node.value)
        self.assertGreater(len(names), 8)
        missing = sorted(n for n in names if not theme.has_icon(n))
        self.assertEqual(missing, [])

    def test_dashboard_fits_default_window_without_scrolling(self):
        self.configure()
        win = self.window()  # never presented: measured, not shown
        pump(lambda: win._stack is not None)
        dash = win._stack.get_child_by_name("dashboard")
        dash.refresh()
        pump(lambda: dash._snapshot is not None)
        scrolled = [w for w in walk(dash) if isinstance(w, Gtk.ScrolledWindow)][0]
        content = scrolled.get_child().get_child()
        natural = content.measure(Gtk.Orientation.VERTICAL, 680)[1]
        # 680x520 window minus header bar: 408 px was measured to be visible
        self.assertGreater(natural, 250, natural)  # sanity: the measure saw the rows
        self.assertLessEqual(natural, 408, natural)

    def test_quota_is_fetched_right_after_start(self):
        self.configure()
        win = self.window()
        pump(lambda: win._stack is not None)
        dash = win._stack.get_child_by_name("dashboard")
        self.assertEqual(dash._quota_at, float("-inf"))

    def test_disconnect_asks_when_pending_uploads_unreadable(self):
        self.configure()
        self.run.shows = [show(active="active", sub="running")]
        win = self.window()
        asked = []
        win.confirm = lambda heading, body, label, on_ok, destructive=True: asked.append(body)
        pump(lambda: win._stack is not None)
        dash = win._stack.get_child_by_name("dashboard")
        dash.refresh()
        pump(lambda: dash._snapshot is not None)
        self.make_dirty()
        dash._on_action()
        self.assertTrue(pump(lambda: asked))
        self.assertIn("1 uploads pending", asked[0])
        self.assertNotIn("stop", self.run.verbs())

    def make_dirty(self):
        meta = os.path.join(self.controller.config().cache_dir, "vfsMeta", "archdrive")
        os.makedirs(meta)
        with open(os.path.join(meta, "a.txt"), "w") as fh:
            fh.write('{"Dirty": true, "Size": 1}')

    def test_dirty_cache_error_text(self):
        from arch_drive.gui.controller import describe_error

        self.assertIn("2 file", describe_error(DirtyCache(2)))


if __name__ == "__main__":
    unittest.main()
