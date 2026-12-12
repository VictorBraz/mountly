"""Settings: account, credentials, locations, cache, startup and rclone tuning."""

from __future__ import annotations

import dataclasses
import threading

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk  # noqa: E402

from mountly.core.config import CHUNK_SIZES, Config, ConfigError, RcloneOptions  # noqa: E402
from mountly.core.oauth import OAuthCancelled  # noqa: E402
from mountly.core.secret_store import ClientCredentials  # noqa: E402
from mountly.gui.async_util import run_async  # noqa: E402
from mountly.gui.controller import AccountMismatch, SaveResult, describe_error  # noqa: E402

# (field, title, subtitle) for the plain-text rclone options, grouped by section.
CACHE_FIELDS = (
    ("vfs_cache_max_size", "Maximum Size", "For example 20G, or off. Soft limit; open files are kept."),
    ("vfs_cache_max_age", "Maximum Age", "For example 168h or 7d. Older files are evicted."),
    ("vfs_cache_min_free_space", "Minimum Free Disk Space", "For example 5G, or off. Hard stop for the cache."),
)
STREAM_FIELDS = (
    ("vfs_read_ahead", "Read-ahead", "For example 128M. Data fetched ahead while reading a file."),
    ("buffer_size", "Buffer Size", "For example 32M. Memory per open file."),
    ("dir_cache_time", "Folder Listing Cache", "For example 24h. How long listings are trusted."),
    ("poll_interval", "Change Check Interval", "For example 1m. At least 10s."),
)


def _entry(title: str, text: str, subtitle: str = "") -> Adw.EntryRow:
    row = Adw.EntryRow(title=title, text=text)
    if subtitle:
        row.set_tooltip_text(subtitle)
    return row


def _spin(title: str, value: int, low: int, high: int) -> Adw.SpinRow:
    return Adw.SpinRow(title=title, adjustment=Gtk.Adjustment(value=value, lower=low, upper=high, step_increment=1, page_increment=4))


class SettingsPage(Adw.PreferencesPage):
    def __init__(self, host):
        super().__init__()
        self.host = host
        self.controller = host.controller
        self._cfg: Config = self.controller.config()
        self._mount_dir = self._cfg.mount_dir
        self._cache_dir = self._cfg.cache_dir
        self._rows: dict[str, Gtk.Widget] = {}
        self._entries: dict[str, Adw.EntryRow] = {}
        self._loading = True
        self._cancel: threading.Event | None = None

        self._build_account()
        self._build_credentials()
        self._build_locations()
        self._build_cache()
        self._build_startup()
        self._build_streaming()
        self._build_upload()
        self._build_apply()
        self._loading = False
        self._update_dirty()

        run_async(self.controller.automount_enabled, self._set_automount_state, lambda _e: None)
        run_async(self.controller.client_id, self._set_client_id, lambda _e: None)

    # ---- sections ----------------------------------------------------------------------------

    def _build_account(self) -> None:
        group = Adw.PreferencesGroup(title="Account")
        self.account_row = Adw.ActionRow()
        self.account_row.set_use_markup(False)  # before the text is set: e-mail and paths are data
        self.account_row.set_title("Signed in as")
        self.account_row.set_subtitle(self._cfg.account_email or "Not signed in")
        sign_in = Gtk.Button(label="Sign In Again", valign=Gtk.Align.CENTER)
        sign_in.connect("clicked", lambda *_: self._sign_in_again())
        remove = Gtk.Button(label="Remove Account…", valign=Gtk.Align.CENTER)
        remove.add_css_class("destructive-action")
        remove.connect("clicked", lambda *_: self._confirm_remove())
        self.account_row.add_suffix(sign_in)
        group.add(self.account_row)
        row = Adw.ActionRow(title="Remove Account", subtitle="Forget the Google sign-in and credentials on this computer. Cached files stay.")
        row.add_suffix(remove)
        group.add(row)
        self.add(group)

    def _build_credentials(self) -> None:
        group = Adw.PreferencesGroup(title="Google Credentials", description="The client secret is stored in your keyring and never shown.")
        self.client_row = Adw.ActionRow(title="Client ID", subtitle="…")
        self.client_row.set_use_markup(False)
        self.client_row.set_subtitle_selectable(True)
        change = Gtk.Button(label="Change…", valign=Gtk.Align.CENTER)
        change.connect("clicked", lambda *_: self._change_client())
        self.client_row.add_suffix(change)
        group.add(self.client_row)
        self.add(group)

    def _folder_row(self, key: str, title: str) -> Adw.ActionRow:
        """Row showing self._<key>; Choose… stores the picked path there."""
        row = Adw.ActionRow()
        row.set_use_markup(False)
        row.set_title(title)
        row.set_subtitle(getattr(self, "_" + key))
        row.set_subtitle_selectable(True)

        def picked(path: str) -> None:
            setattr(self, "_" + key, path)
            row.set_subtitle(path)
            self._changed(key)

        button = Gtk.Button(label="Choose…", valign=Gtk.Align.CENTER)
        button.connect("clicked", lambda *_: self.host.choose_folder(getattr(self, "_" + key), picked))
        row.add_suffix(button)
        self._rows[key] = row
        return row

    def _build_locations(self) -> None:
        group = Adw.PreferencesGroup(title="Locations")
        group.add(self._folder_row("mount_dir", "Google Drive Folder"))
        group.add(self._folder_row("cache_dir", "Cache Folder"))
        self.add(group)

    def _text_rows(self, group: Adw.PreferencesGroup, fields) -> None:
        for name, title, hint in fields:
            row = _entry(title, getattr(self._cfg.rclone, name), hint)
            row.connect("changed", lambda _r, n=name: self._changed(n))
            self._entries[name] = row
            self._rows[name] = row
            group.add(row)

    def _build_cache(self) -> None:
        group = Adw.PreferencesGroup(title="Cache", description="Files you open are kept here so they open faster.")
        self._text_rows(group, CACHE_FIELDS)
        clear = Gtk.Button(label="Clear…", valign=Gtk.Align.CENTER)
        clear.add_css_class("destructive-action")
        clear.connect("clicked", lambda *_: self._confirm_clear())
        row = Adw.ActionRow(title="Clear Cache", subtitle="Remove downloaded copies. Only possible while disconnected with no pending uploads.")
        row.add_suffix(clear)
        group.add(row)
        self.add(group)

    def _build_startup(self) -> None:
        group = Adw.PreferencesGroup(title="Startup")
        self.automount_row = Adw.SwitchRow(title="Connect at Login", subtitle="Mount Google Drive automatically when you log in.")
        self.automount_row.connect("notify::active", self._on_automount)
        group.add(self.automount_row)
        self.add(group)

    def _build_streaming(self) -> None:
        group = Adw.PreferencesGroup(title="Streaming", description="Advanced. The defaults suit most connections.")
        self._text_rows(group, STREAM_FIELDS)
        self.add(group)

    def _build_upload(self) -> None:
        o = self._cfg.rclone
        group = Adw.PreferencesGroup(title="Upload", description="Advanced.")
        write_back = _entry("Upload Delay", o.vfs_write_back, "For example 5s. Wait after a file is closed before uploading.")
        write_back.connect("changed", lambda *_: self._changed("vfs_write_back"))
        self._entries["vfs_write_back"] = self._rows["vfs_write_back"] = write_back
        self.transfers = _spin("Parallel Transfers", o.transfers, 1, 16)
        self.checkers = _spin("Parallel Checkers", o.checkers, 1, 32)
        self.chunk = Adw.ComboRow(title="Upload Chunk Size", model=Gtk.StringList.new(list(CHUNK_SIZES)))
        self.chunk.set_selected(CHUNK_SIZES.index(o.drive_chunk_size) if o.drive_chunk_size in CHUNK_SIZES else 3)
        self._rows["transfers"], self._rows["checkers"], self._rows["drive_chunk_size"] = self.transfers, self.checkers, self.chunk
        self.transfers.connect("notify::value", lambda *_: self._changed("transfers"))
        self.checkers.connect("notify::value", lambda *_: self._changed("checkers"))
        self.chunk.connect("notify::selected", lambda *_: self._changed("drive_chunk_size"))
        for row in (write_back, self.transfers, self.checkers, self.chunk):
            group.add(row)
        self.add(group)

    def _build_apply(self) -> None:
        group = Adw.PreferencesGroup()
        self.apply_btn = Gtk.Button(label="Apply Changes", halign=Gtk.Align.CENTER)
        self.apply_btn.add_css_class("pill")
        self.apply_btn.add_css_class("suggested-action")
        self.apply_btn.connect("clicked", lambda *_: self._apply())
        group.add(self.apply_btn)
        self.add(group)

    # ---- form state --------------------------------------------------------------------------

    def _form_config(self) -> Config:
        values = {name: row.get_text().strip() for name, row in self._entries.items()}
        rclone = dataclasses.replace(
            self._cfg.rclone, **values,
            transfers=int(self.transfers.get_value()), checkers=int(self.checkers.get_value()),
            drive_chunk_size=CHUNK_SIZES[self.chunk.get_selected()],
        )
        assert isinstance(rclone, RcloneOptions)
        return dataclasses.replace(self._cfg, mount_dir=self._mount_dir, cache_dir=self._cache_dir, rclone=rclone)

    def _changed(self, field: str) -> None:
        if self._loading:
            return
        row = self._rows.get(field)
        if row is not None:
            row.remove_css_class("error")
        self._update_dirty()

    def _update_dirty(self) -> None:
        self.apply_btn.set_sensitive(self._form_config() != self._cfg)

    def _apply(self) -> None:
        new = self._form_config()
        self.apply_btn.set_sensitive(False)
        run_async(lambda: self.controller.save_settings(new), lambda r: self._saved(new, r), self._save_failed)

    def _saved(self, new: Config, result: SaveResult) -> None:
        self._cfg = new
        self._update_dirty()
        if result.needs_restart:
            self.host.toast("Settings saved. Restart the mount to apply them.", "Restart", self._restart)
        else:
            self.host.toast("Settings saved.")

    def _save_failed(self, exc: Exception) -> None:
        self._update_dirty()
        if isinstance(exc, ConfigError) and exc.field in self._rows:
            self._rows[exc.field].add_css_class("error")
        self.host.toast(describe_error(exc))

    def _restart(self) -> None:
        run_async(self.controller.restart_mount, lambda _r: self.host.toast("Restarting…"), lambda e: self.host.toast(describe_error(e)))

    # ---- startup switch ----------------------------------------------------------------------

    def _set_automount_state(self, enabled: bool) -> None:
        self._loading = True
        self.automount_row.set_active(enabled)
        self._loading = False

    def _on_automount(self, *_args) -> None:
        if self._loading:
            return
        wanted = self.automount_row.get_active()

        def failed(exc: Exception) -> None:
            self.host.toast(describe_error(exc))
            self._set_automount_state(not wanted)

        run_async(lambda: self.controller.set_automount(wanted), None, failed)

    # ---- account and credentials -------------------------------------------------------------

    def _set_client_id(self, client_id: str | None) -> None:
        self.client_row.set_subtitle(client_id or "Not set")

    def _confirm_remove(self) -> None:
        self.host.confirm(
            "Remove Account?",
            "Mountly disconnects and forgets your Google sign-in and credentials. "
            "Files waiting to upload stay in the cache folder.",
            "Remove Account", self._remove,
        )

    def _remove(self) -> None:
        run_async(self.controller.remove_account, lambda _r: self.host.reload(), lambda e: self.host.toast(describe_error(e)))

    def _confirm_clear(self) -> None:
        self.host.confirm(
            "Clear Cache?", "Downloaded copies are deleted from this computer. Your files stay in Google Drive.",
            "Clear Cache", self._clear,
        )

    def _clear(self) -> None:
        run_async(self.controller.clear_cache, lambda _r: self.host.toast("Cache cleared."), lambda e: self.host.toast(describe_error(e)))

    def _sign_in_again(self) -> None:
        dialog = Adw.AlertDialog.new("Sign In with Google", "Finish signing in in your browser.")
        dialog.set_extra_child(Gtk.Spinner(spinning=True, width_request=32, height_request=32))
        dialog.add_response("cancel", "Cancel")
        cancel = threading.Event()
        dialog.connect("response", lambda *_: cancel.set())

        def open_browser(url: str) -> None:
            GLib.idle_add(lambda: self.host.open_uri(url) or GLib.SOURCE_REMOVE)

        def failed(exc: Exception) -> None:  # main thread: run_async delivers through GLib.idle_add
            dialog.force_close()  # close the progress dialog before any follow-up dialog
            self._sign_in_failed(exc)

        def ok(email: str) -> None:
            dialog.force_close()
            self._signed_in(email)

        dialog.present(self.host)
        run_async(lambda: self.controller.sign_in(open_browser, cancel), ok, failed)

    def _signed_in(self, email: str) -> None:
        self.account_row.set_subtitle(email)
        self._cfg = dataclasses.replace(self._cfg, account_email=email)
        self._offer_restart(email)

    def _sign_in_failed(self, exc: Exception) -> None:
        if isinstance(exc, AccountMismatch):
            self._confirm_switch(exc)
        elif not isinstance(exc, OAuthCancelled):
            self.host.toast(describe_error(exc))

    def _confirm_switch(self, exc: AccountMismatch) -> None:
        dialog = Adw.AlertDialog.new(
            f"Switch from {exc.current} to {exc.new}?",
            "Mountly will use the new account from now on. Only continue if you meant to change accounts.",
        )
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("switch", "Switch Account")
        dialog.set_response_appearance("switch", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")

        def on_response(_d, response: str) -> None:
            if response == "switch":  # saves the sign-in already verified; no second browser round trip
                run_async(self.controller.confirm_account_switch, self._signed_in, self._sign_in_failed)

        dialog.connect("response", on_response)
        dialog.present(self.host)

    def _offer_restart(self, email: str) -> None:
        def decide(active: bool) -> None:
            if active:
                self.host.toast(f"Signed in as {email}. Restart the mount to use the new sign-in.", "Restart", self._restart)
            else:
                self.host.toast(f"Signed in as {email}.")

        run_async(self.controller.mount_active, decide, lambda _e: self.host.toast(f"Signed in as {email}."))

    def _change_client(self) -> None:
        group = Adw.PreferencesGroup()
        id_row = Adw.EntryRow(title="Client ID")
        secret_row = Adw.PasswordEntryRow(title="Client secret")
        group.add(id_row)
        group.add(secret_row)
        dialog = Adw.AlertDialog.new("Change Google Credentials", "You will be signed out and asked to sign in again with the new client.")
        dialog.set_extra_child(group)
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("save", "Save and Sign In")
        dialog.set_response_appearance("save", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("save")
        dialog.set_close_response("cancel")

        def on_response(_d, response: str) -> None:
            if response != "save":
                return
            client = ClientCredentials(id_row.get_text().strip(), secret_row.get_text().strip())
            run_async(
                lambda: self.controller.set_client(client),
                lambda _r: (self._set_client_id(client.client_id), self._sign_in_again()),
                lambda e: self.host.toast(describe_error(e)),
            )

        dialog.connect("response", on_response)
        dialog.present(self.host)
