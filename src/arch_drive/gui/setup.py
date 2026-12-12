"""First-run wizard: welcome, Google Cloud guide, credentials, sign in, mount folder, done."""

from __future__ import annotations

import dataclasses
import threading

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gtk  # noqa: E402

from arch_drive.core.constants import APP_ID, APP_NAME  # noqa: E402
from arch_drive.core.oauth import OAuthCancelled  # noqa: E402
from arch_drive.core.secret_store import ClientCredentials  # noqa: E402
from arch_drive.gui.async_util import run_async  # noqa: E402
from arch_drive.gui.controller import describe_error  # noqa: E402

CONSOLE = "https://console.cloud.google.com"
OAUTH_DOC = "https://github.com/archdrive/arch-drive/blob/main/docs/OAUTH.md#testing-mode-and-the-7-day-limit"

GUIDE_STEPS = (
    ("Create a Google Cloud project", "Any name works. Skip this if you already have a project.",
     f"{CONSOLE}/projectcreate"),
    ("Enable the Google Drive API", "Open the Drive API page and press Enable.",
     f"{CONSOLE}/apis/library/drive.googleapis.com"),
    ("Set up the Google Auth Platform", "Branding: enter an app name and your email. Press Get started if asked.",
     f"{CONSOLE}/auth/branding"),
    ("Choose the audience", "Pick External, then add your own Google account under Test users.",
     f"{CONSOLE}/auth/audience"),
    ("Add the Drive scope", "Data access: Add or remove scopes, then add https://www.googleapis.com/auth/drive.",
     f"{CONSOLE}/auth/scopes"),
    ("Create an OAuth client", "Clients: Create client, type Desktop app. Download the JSON or copy the ID and secret.",
     f"{CONSOLE}/auth/clients"),
)


def _scrolled(child: Gtk.Widget) -> Gtk.ScrolledWindow:
    clamp = Adw.Clamp(maximum_size=520, tightening_threshold=400, child=child)
    return Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, vexpand=True, child=clamp)


def _column() -> Gtk.Box:
    return Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18, margin_top=12, margin_bottom=24, margin_start=12, margin_end=12)


def _pill(label: str, suggested: bool = True) -> Gtk.Button:
    button = Gtk.Button(label=label, halign=Gtk.Align.CENTER)
    button.add_css_class("pill")
    if suggested:
        button.add_css_class("suggested-action")
    return button


def _error_label() -> Gtk.Label:
    label = Gtk.Label(wrap=True, xalign=0, visible=False, selectable=True)
    label.add_css_class("error")
    return label


def _show_error(label: Gtk.Label, text: str | None) -> None:
    label.set_label(text or "")
    label.set_visible(bool(text))


def _plain_row(title: str, subtitle: str = "") -> Adw.ActionRow:
    row = Adw.ActionRow()
    row.set_use_markup(False)  # before the text is set: paths may contain & or <
    row.set_title(title)
    row.set_subtitle(subtitle)
    return row


class SetupWizard(Adw.Bin):
    def __init__(self, host):
        super().__init__()
        self.host = host
        self.controller = host.controller
        self.nav = Adw.NavigationView(pop_on_escape=True)
        self.set_child(self.nav)
        self._cancel: threading.Event | None = None
        self._signin_page: Adw.NavigationPage | None = None
        self._signin_url: str | None = None
        self._email = ""
        self._mount_dir = ""
        self.nav.add(self._welcome())

    def _push(self, title: str, child: Gtk.Widget, back: bool = True) -> Adw.NavigationPage:
        view = Adw.ToolbarView()
        view.add_top_bar(Adw.HeaderBar(show_back_button=back))
        view.set_content(child)
        page = Adw.NavigationPage.new(view, title)
        self.nav.push(page)
        return page

    # ---- 1 welcome ---------------------------------------------------------------------------

    def _welcome(self) -> Adw.NavigationPage:
        icon = APP_ID if Gtk.IconTheme.get_for_display(self.get_display()).has_icon(APP_ID) else "folder-remote-symbolic"
        page = Adw.StatusPage(
            icon_name=icon, title=f"Welcome to {APP_NAME}",
            description="Use your Google Drive like any other folder in Files. "
                        "Files are only downloaded when you open them.",
        )
        start = _pill("Get Started")
        start.connect("clicked", lambda *_: self._push("Google Cloud Setup", self._guide()))
        page.set_child(start)
        view = Adw.ToolbarView()
        view.add_top_bar(Adw.HeaderBar())
        view.set_content(page)
        return Adw.NavigationPage.new(view, APP_NAME)

    # ---- 2 guide -----------------------------------------------------------------------------

    def _guide(self) -> Gtk.Widget:
        col = _column()
        intro = Gtk.Label(
            wrap=True, xalign=0,
            label="Google requires you to create your own free OAuth client. This takes about 5 minutes and is done once.",
        )
        col.append(intro)
        group = Adw.PreferencesGroup()
        for number, (title, detail, uri) in enumerate(GUIDE_STEPS, 1):
            row = _plain_row(f"{number}. {title}", detail)
            row.set_subtitle_lines(0)
            link = Gtk.LinkButton.new_with_label(uri, "Open")
            link.set_valign(Gtk.Align.CENTER)
            row.add_suffix(link)
            group.add(row)
        col.append(group)
        note = Gtk.Label(
            wrap=True, xalign=0, use_markup=True,
            label="While the app is in <b>Testing</b> mode, Google ends your sign-in every 7 days and you sign in again. "
                  f'<a href="{OAUTH_DOC}">How to avoid this</a>',
        )
        note.add_css_class("dim-label")
        col.append(note)
        nxt = _pill("I Have My Client")
        nxt.connect("clicked", lambda *_: self._push("Credentials", self._credentials()))
        col.append(nxt)
        return _scrolled(col)

    # ---- 3 credentials -----------------------------------------------------------------------

    def _credentials(self) -> Gtk.Widget:
        col = _column()
        group = Adw.PreferencesGroup(
            title="OAuth Client",
            description="Copy the values from the Google Cloud console, or import the downloaded JSON file.",
        )
        self._id_row = Adw.EntryRow(title="Client ID")
        self._secret_row = Adw.PasswordEntryRow(title="Client secret")
        group.add(self._id_row)
        group.add(self._secret_row)
        col.append(group)

        import_group = Adw.PreferencesGroup()
        import_row = Adw.ActionRow(title="Import JSON File…", activatable=True)
        import_row.add_suffix(Gtk.Image.new_from_icon_name("document-open-symbolic"))
        import_row.connect("activated", lambda *_: self._import_json())
        import_group.add(import_row)
        col.append(import_group)

        self._cred_error = _error_label()
        col.append(self._cred_error)
        self._cred_next = _pill("Continue")
        self._cred_next.set_sensitive(False)
        self._cred_next.connect("clicked", lambda *_: self._save_credentials())
        col.append(self._cred_next)
        for row in (self._id_row, self._secret_row):
            row.connect("changed", lambda *_: self._cred_changed())
        return _scrolled(col)

    def _cred_changed(self) -> None:
        _show_error(self._cred_error, None)
        self._cred_next.set_sensitive(bool(self._id_row.get_text().strip() and self._secret_row.get_text().strip()))

    def _import_json(self) -> None:
        dialog = Gtk.FileDialog(title="Import Google OAuth Client", modal=True)
        json_filter = Gtk.FileFilter(name="JSON files")
        json_filter.add_suffix("json")
        filters = Gio.ListStore.new(Gtk.FileFilter)
        filters.append(json_filter)
        dialog.set_filters(filters)

        def chosen(dlg, result):
            try:
                path = dlg.open_finish(result).get_path()
            except GLib.Error:
                return

            def load():
                with open(path, encoding="utf-8") as fh:
                    return self.controller.import_client_json(fh.read(100_000))

            run_async(load, self._fill_credentials, lambda exc: _show_error(self._cred_error, describe_error(exc)))

        dialog.open(self.host, None, chosen)

    def _fill_credentials(self, client: ClientCredentials) -> None:
        self._id_row.set_text(client.client_id)
        self._secret_row.set_text(client.client_secret)

    def _save_credentials(self) -> None:
        client = ClientCredentials(self._id_row.get_text().strip(), self._secret_row.get_text().strip())
        self._cred_next.set_sensitive(False)

        def failed(exc: Exception) -> None:
            _show_error(self._cred_error, describe_error(exc))
            self._cred_next.set_sensitive(True)

        def saved(_result) -> None:
            self._secret_row.set_text("")  # the secret now lives only in the keyring
            self._signin_page = self._push("Sign In", self._sign_in())

        run_async(lambda: self.controller.set_client(client), saved, failed)

    # ---- 4 sign in ---------------------------------------------------------------------------

    def _sign_in(self) -> Gtk.Widget:
        page = Adw.StatusPage(
            icon_name="avatar-default-symbolic", title="Sign In with Google",
            description="Your browser opens so you can allow access to your Drive. "
                        "Arch Drive never sees your Google password.",
        )
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, halign=Gtk.Align.CENTER)
        self._signin_btn = _pill("Sign In with Google")
        self._signin_btn.connect("clicked", lambda *_: self._start_sign_in())
        self._waiting = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, visible=False)
        status = Gtk.Box(spacing=12, halign=Gtk.Align.CENTER)
        status.append(Gtk.Spinner(spinning=True))
        status.append(Gtk.Label(label="Waiting for the browser…"))
        self._waiting.append(status)
        buttons = Gtk.Box(spacing=12, halign=Gtk.Align.CENTER)
        copy = Gtk.Button(label="Copy Link")
        copy.connect("clicked", lambda *_: self._copy_link())
        cancel = Gtk.Button(label="Cancel")
        cancel.connect("clicked", lambda *_: self._cancel and self._cancel.set())
        buttons.append(copy)
        buttons.append(cancel)
        self._waiting.append(buttons)
        self._signin_error = _error_label()
        self._signin_error.set_halign(Gtk.Align.CENTER)
        for w in (self._signin_btn, self._waiting, self._signin_error):
            box.append(w)
        page.set_child(box)
        return page

    def _start_sign_in(self) -> None:
        cancel = threading.Event()
        self._cancel = cancel
        self._signin_url = None
        self._signin_btn.set_visible(False)
        self._waiting.set_visible(True)
        self._signin_page.set_can_pop(False)  # leaving now would let the result land on the wrong page
        _show_error(self._signin_error, None)

        def open_browser(url: str) -> None:  # worker thread
            self._signin_url = url
            GLib.idle_add(lambda: self.host.open_uri(url) or GLib.SOURCE_REMOVE)

        run_async(lambda: self.controller.sign_in(open_browser, cancel), self._signed_in, self._sign_in_failed)

    def _copy_link(self) -> None:
        if self._signin_url:
            self.get_display().get_clipboard().set(self._signin_url)
            self.host.toast("Sign-in link copied.")

    def _sign_in_failed(self, exc: Exception) -> None:
        self._waiting.set_visible(False)
        self._signin_btn.set_visible(True)
        self._signin_page.set_can_pop(True)
        if not isinstance(exc, OAuthCancelled):
            _show_error(self._signin_error, describe_error(exc))

    def _signed_in(self, email: str) -> None:
        self._email = email
        if self.nav.get_visible_page() is not self._signin_page:
            return
        self._push("Mount Folder", self._location(), back=False)

    # ---- 5 mount folder ----------------------------------------------------------------------

    def _location(self) -> Gtk.Widget:
        self._mount_dir = self.controller.config().mount_dir
        col = _column()
        col.append(Gtk.Label(label=f"Signed in as {self._email}.", xalign=0, wrap=True, selectable=True))
        group = Adw.PreferencesGroup(
            title="Google Drive Folder",
            description="Your Drive appears here. The folder must be empty or not exist yet.",
        )
        self._mount_row = _plain_row("Folder", self._mount_dir)
        self._mount_row.set_subtitle_selectable(True)
        choose = Gtk.Button(label="Choose…", valign=Gtk.Align.CENTER)
        choose.connect("clicked", lambda *_: self.host.choose_folder(self._mount_dir, self._set_mount_dir))
        self._mount_row.add_suffix(choose)
        group.add(self._mount_row)
        col.append(group)
        self._loc_error = _error_label()
        col.append(self._loc_error)

        startup = Adw.PreferencesGroup()
        self._automount_row = Adw.SwitchRow(
            title="Connect at Login", subtitle="Mount Google Drive automatically when you log in.", active=True
        )
        startup.add(self._automount_row)
        col.append(startup)

        self._loc_next = _pill("Continue")
        self._loc_next.connect("clicked", lambda *_: self._save_location())
        col.append(self._loc_next)
        return _scrolled(col)

    def _set_mount_dir(self, path: str) -> None:
        self._mount_dir = path
        self._mount_row.set_subtitle(path)
        _show_error(self._loc_error, None)

    def _save_location(self) -> None:
        self._loc_next.set_sensitive(False)
        chosen = self._mount_dir

        def save():
            return self.controller.save_settings(dataclasses.replace(self.controller.config(), mount_dir=chosen))

        def failed(exc: Exception) -> None:
            _show_error(self._loc_error, describe_error(exc))
            self._loc_next.set_sensitive(True)

        run_async(save, lambda _: self._push("All Set", self._done(), back=False), failed)

    # ---- 6 done ------------------------------------------------------------------------------

    def _done(self) -> Gtk.Widget:
        self._loc_next.set_sensitive(True)
        page = Adw.StatusPage(
            icon_name="object-select-symbolic", title="You Are All Set",
            description=GLib.markup_escape_text(f"Google Drive will appear in Files at {self._mount_dir}."),
        )
        self._connect_btn = _pill("Connect")
        self._connect_btn.connect("clicked", lambda *_: self._finish())
        page.set_child(self._connect_btn)
        return page

    def _finish(self) -> None:
        self._connect_btn.set_sensitive(False)
        automount = self._automount_row.get_active()

        def work() -> list[str]:
            problems = []
            if automount:
                try:
                    self.controller.set_automount(True)
                except Exception as exc:
                    problems.append(describe_error(exc))
            try:
                self.controller.connect()
            except Exception as exc:
                problems.append(describe_error(exc))
            return problems

        def done(problems: list[str]) -> None:
            self.host.reload()
            for text in problems:
                self.host.toast(text)

        run_async(work, done)
