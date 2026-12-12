import dataclasses
import json
import os
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from mountly.core.cache import CacheBusy, DirtyCache
from mountly.core.deps import DependencyReport
from mountly.core.config import ConfigError, default_config, load_config, save_config
from mountly.core.constants import EXIT_MESSAGES, MONITOR_UNIT, MOUNT_UNIT, ExitCode
from mountly.core.mountinfo import MountEntry
from mountly.core.oauth import AuthExpired, OAuthError, CredentialsFormatError, TokenSet, token_to_rclone_json
from mountly.core.paths import default_paths
from mountly.core.rc import VfsStats
from mountly.core.secret_store import ClientCredentials, KeyringUnavailable, MemoryStore, SecretKind
from mountly.core.state import load_state, update_state
from mountly.core.status import ConnectionStatus
from mountly.core.systemctl import Systemctl
from mountly.gui.controller import (
    AccountMismatch,
    AppController,
    ConnectError,
    RCLONE_INSTALLER,
    Services,
    UnknownCacheOwner,
    describe_error,
    format_bytes,
    format_quota,
    format_relative_time,
)
from tests.fakes import FakeRun, FakeTransport, completed, make_env

CLIENT = ClientCredentials("abc.apps.googleusercontent.com", "s3cret")
ABOUT = {"user": {"emailAddress": "me@example.com"}, "storageQuota": {"usage": "1000", "limit": "15000"}}


def show(load="loaded", active="inactive", sub="dead", status="0"):
    return completed(stdout=f"LoadState={load}\nActiveState={active}\nSubState={sub}\nResult=success\n"
                            f"ExecMainStatus={status}\nActiveEnterTimestamp=\n")


class UnitRun(FakeRun):
    """FakeRun answering 'systemctl show' from a mutable script."""

    def __init__(self):
        super().__init__()
        self.shows = [show()]
        self.show_fails = False

    def __call__(self, argv, *a, **kw):
        self.calls.append(list(argv))
        if "show" in argv:
            if self.show_fails:
                return completed(argv, 1, stderr="Failed to connect to bus")
            return self.shows.pop(0) if len(self.shows) > 1 else self.shows[0]
        return completed(argv)

    def verbs(self):
        return [c[2] for c in self.calls if len(c) > 2]


class FakeRc:
    def __init__(self, stats):
        self._stats = stats

    def vfs_stats(self):
        return self._stats


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = os.path.realpath(tmp.name)
        self.env = make_env(self.tmp)
        self.paths = default_paths(self.env)
        self.store = MemoryStore()
        self.run = UnitRun()
        self.transport = FakeTransport(handler=lambda kind, url, payload: (200, ABOUT))
        self.now = 1_800_000_000.0
        self.mounts = []
        self.check = (ExitCode.OK, "Ready")
        self.rc_stats = None
        self.svc = Services(
            paths=self.paths, store=self.store, systemctl=Systemctl(self.run), transport=self.transport,
            read_mounts=lambda: self.mounts, runner_check=lambda: self.check,
            rc_factory=lambda sock: FakeRc(self.rc_stats), now=lambda: self.now,
        )
        self.c = AppController(self.svc)

    def configure(self, email="me@example.com"):
        self.store.set(SecretKind.CLIENT_ID, CLIENT.client_id)
        self.store.set(SecretKind.CLIENT_SECRET, CLIENT.client_secret)
        self.store.set(SecretKind.TOKEN, token_json())
        save_config(self.paths, dataclasses.replace(default_config(self.paths), account_email=email))

    def bookmarks(self):
        try:
            with open(self.paths.gtk_bookmarks, encoding="utf-8") as fh:
                return fh.read()
        except FileNotFoundError:
            return ""

    def make_dirty(self, cache_dir=None):
        cache_dir = cache_dir or self.c.config().cache_dir
        meta = os.path.join(cache_dir, "vfsMeta", "mountly")
        os.makedirs(meta)
        with open(os.path.join(meta, "a.txt"), "w") as fh:
            json.dump({"Dirty": True, "Size": 1}, fh)


def token_json(refresh="r-token"):
    exp = datetime(2026, 12, 12, tzinfo=timezone.utc) + timedelta(hours=1)
    return token_to_rclone_json(TokenSet("a-token", refresh, "Bearer", exp))


class MigrateLegacyTest(Base):
    def test_runs_the_migration_with_service_fakes(self):
        old_cfg = os.path.join(self.env["XDG_CONFIG_HOME"], "arch-drive")
        os.makedirs(old_cfg)
        with open(os.path.join(old_cfg, "config.json"), "w") as fh:
            json.dump({"mount_dir": os.path.join(self.env["HOME"], "Cloud", "GoogleDrive"),
                       "cache_dir": os.path.join(self.env["HOME"], ".cache", "arch-drive")}, fh)
        legacy = MemoryStore({SecretKind.TOKEN: "old-token"})
        self.svc.legacy_store = legacy
        result = self.c.migrate_legacy()
        self.assertTrue(os.path.exists(self.paths.config_file))
        self.assertEqual(self.store.get(SecretKind.TOKEN), "old-token")
        self.assertIsNone(legacy.get(SecretKind.TOKEN))
        self.assertEqual(result.notices, [])

    def test_nothing_to_do_on_fresh_install(self):
        self.assertEqual(self.c.migrate_legacy().done, [])
        self.assertEqual(self.run.calls, [])


class SetupTest(Base):
    def test_is_configured(self):
        self.assertFalse(self.c.is_configured())
        self.configure()
        self.assertTrue(self.c.is_configured())
        self.store.delete(SecretKind.TOKEN)
        self.assertFalse(self.c.is_configured())

    def test_config_defaults_when_missing(self):
        self.assertEqual(self.c.config(), default_config(self.paths))

    def test_import_client_json(self):
        good = json.dumps({"installed": {"client_id": CLIENT.client_id, "client_secret": "x"}})
        self.assertEqual(self.c.import_client_json(good).client_id, CLIENT.client_id)
        with self.assertRaises(CredentialsFormatError) as cm:
            self.c.import_client_json(json.dumps({"web": {}}))
        self.assertIn("Desktop app", str(cm.exception))

    def test_set_client_clears_token(self):
        self.configure()
        self.c.set_client(ClientCredentials("new.apps.googleusercontent.com", "n"))
        self.assertIsNone(self.store.get(SecretKind.TOKEN))
        self.assertEqual(self.store.get(SecretKind.CLIENT_ID), "new.apps.googleusercontent.com")
        self.assertFalse(self.c.is_configured())

    def test_set_client_rejects_invalid(self):
        with self.assertRaises(Exception):
            self.c.set_client(ClientCredentials("nope", "x"))
        self.assertIsNone(self.store.get(SecretKind.CLIENT_ID))

    def _flow(self):
        exp = datetime(2026, 12, 12, tzinfo=timezone.utc)
        return mock.patch("mountly.gui.controller.run_loopback_flow",
                          return_value=TokenSet("a", "r", "Bearer", exp))

    def test_sign_in_stores_token_email_and_clears_auth_error(self):
        self.store.set(SecretKind.CLIENT_ID, CLIENT.client_id)
        self.store.set(SecretKind.CLIENT_SECRET, CLIENT.client_secret)
        update_state(self.paths, auth_error_at=5.0)
        with self._flow():
            email = self.c.sign_in(lambda url: None, threading.Event())
        self.assertEqual(email, "me@example.com")
        self.assertIn("r", self.store.get(SecretKind.TOKEN))
        self.assertEqual(load_config(self.paths).account_email, "me@example.com")
        self.assertIsNone(load_state(self.paths).auth_error_at)
        self.assertTrue(self.c.is_configured())

    def test_sign_in_other_account_with_dirty_cache_is_refused(self):
        self.configure(email="old@example.com")
        self.make_dirty()
        before = self.store.get(SecretKind.TOKEN)
        with self._flow(), self.assertRaises(DirtyCache):
            self.c.sign_in(lambda url: None, threading.Event())
        self.assertEqual(self.store.get(SecretKind.TOKEN), before)
        self.assertEqual(load_config(self.paths).account_email, "old@example.com")

    def test_sign_in_other_account_clean_cache_needs_confirmation(self):
        self.configure(email="old@example.com")
        before = self.store.get(SecretKind.TOKEN)
        with self._flow():
            with self.assertRaises(AccountMismatch) as cm:
                self.c.sign_in(lambda url: None, threading.Event())
            self.assertEqual((cm.exception.current, cm.exception.new), ("old@example.com", "me@example.com"))
            self.assertEqual(self.store.get(SecretKind.TOKEN), before)
            self.assertEqual(load_config(self.paths).account_email, "old@example.com")
        self.assertEqual(self.c.confirm_account_switch(), "me@example.com")  # no second browser flow
        self.assertEqual(load_config(self.paths).account_email, "me@example.com")
        self.assertIn("r", self.store.get(SecretKind.TOKEN))
        with self.assertRaises(OAuthError):  # the held sign-in is single use
            self.c.confirm_account_switch()

    def test_confirm_switch_rechecks_pending_uploads(self):
        self.configure(email="old@example.com")
        with self._flow(), self.assertRaises(AccountMismatch):
            self.c.sign_in(lambda url: None, threading.Event())
        self.make_dirty()  # uploads appear while the dialog is open
        before = self.store.get(SecretKind.TOKEN)
        with self.assertRaises(DirtyCache):
            self.c.confirm_account_switch()
        self.assertEqual(self.store.get(SecretKind.TOKEN), before)
        self.assertEqual(load_config(self.paths).account_email, "old@example.com")

    def test_confirm_switch_expires(self):
        self.configure(email="old@example.com")
        with self._flow(), self.assertRaises(AccountMismatch):
            self.c.sign_in(lambda url: None, threading.Event())
        self.now += 301
        with self.assertRaises(OAuthError):
            self.c.confirm_account_switch()


    def _about_email(self, email):
        about = {"user": {"emailAddress": email}, "storageQuota": {}}
        self.transport._handler = lambda kind, url, payload: (200, about)

    def _remove_with_pending_uploads(self):
        """Signed in as me@example.com, then Remove Account while uploads are pending."""
        self.store.set(SecretKind.CLIENT_ID, CLIENT.client_id)
        self.store.set(SecretKind.CLIENT_SECRET, CLIENT.client_secret)
        with self._flow():
            self.c.sign_in(lambda url: None, threading.Event())
        self.make_dirty()
        self.c.remove_account()
        self.assertIsNone(self.c.config().account_email)
        self.store.set(SecretKind.CLIENT_ID, CLIENT.client_id)
        self.store.set(SecretKind.CLIENT_SECRET, CLIENT.client_secret)

    def test_after_remove_account_other_account_cannot_adopt_pending_uploads(self):
        self._remove_with_pending_uploads()
        self._about_email("other@example.com")
        with self._flow(), self.assertRaises(DirtyCache) as cm:
            self.c.sign_in(lambda url: None, threading.Event())
        self.assertNotIsInstance(cm.exception, UnknownCacheOwner)
        self.assertIsNone(self.store.get(SecretKind.TOKEN))

    def test_after_remove_account_same_account_can_sign_in_again(self):
        self._remove_with_pending_uploads()
        with self._flow():
            self.assertEqual(self.c.sign_in(lambda url: None, threading.Event()), "me@example.com")
        self.assertIsNotNone(self.store.get(SecretKind.TOKEN))
        self.assertEqual(load_config(self.paths).account_email, "me@example.com")

    def test_unknown_cache_owner_with_pending_uploads_is_refused_with_folder(self):
        self.store.set(SecretKind.CLIENT_ID, CLIENT.client_id)
        self.store.set(SecretKind.CLIENT_SECRET, CLIENT.client_secret)
        self.make_dirty()  # no owner file, no saved account
        with self._flow(), self.assertRaises(UnknownCacheOwner) as cm:
            self.c.sign_in(lambda url: None, threading.Event())
        self.assertIn("vfsMeta", describe_error(cm.exception))
        self.assertIsNone(self.store.get(SecretKind.TOKEN))

    def test_owner_file_is_private_and_survives_clear_cache(self):
        self.store.set(SecretKind.CLIENT_ID, CLIENT.client_id)
        self.store.set(SecretKind.CLIENT_SECRET, CLIENT.client_secret)
        with self._flow():
            self.c.sign_in(lambda url: None, threading.Event())
        path = os.path.join(self.c.config().cache_dir, "owner.json")
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
        self.c.clear_cache()
        self.assertTrue(os.path.exists(path))

    def test_sign_in_refuses_to_overwrite_unreadable_config(self):
        self.store.set(SecretKind.CLIENT_ID, CLIENT.client_id)
        self.store.set(SecretKind.CLIENT_SECRET, CLIENT.client_secret)
        write_corrupt(self.paths)
        with self._flow(), self.assertRaises(ConfigError):
            self.c.sign_in(lambda url: None, threading.Event())
        self.assertIsNone(self.store.get(SecretKind.TOKEN))
        self.assertEqual(read(self.paths.config_file), "{not json")


def write_corrupt(paths):
    os.makedirs(paths.config_dir, exist_ok=True)
    with open(paths.config_file, "w", encoding="utf-8") as fh:
        fh.write("{not json")


def read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


class ConnectTest(Base):
    def test_connect_check_failure_never_starts(self):
        self.configure()
        self.check = (ExitCode.NOT_CONFIGURED, EXIT_MESSAGES[79])
        with self.assertRaises(ConnectError) as cm:
            self.c.connect()
        self.assertEqual(str(cm.exception), EXIT_MESSAGES[79])
        self.assertNotIn("start", self.run.verbs())

    def test_connect_unit_missing_reloads_then_fails(self):
        self.configure()
        self.run.shows = [show(load="not-found")]
        with self.assertRaises(ConnectError) as cm:
            self.c.connect()
        self.assertIn("INSTALL.md", str(cm.exception))
        self.assertIn(["systemctl", "--user", "daemon-reload"], self.run.calls)
        self.assertNotIn("start", self.run.verbs())

    def test_connect_unit_found_after_reload(self):
        self.configure()
        self.run.shows = [show(load="not-found"), show()]
        self.c.connect()
        self.assertIn(["systemctl", "--user", "daemon-reload"], self.run.calls)
        self.assertIn(["systemctl", "--user", "start", MOUNT_UNIT], self.run.calls)

    def test_connect_success_writes_bookmark_and_starts(self):
        self.configure()
        self.c.connect()
        self.assertIn("Google Drive", self.bookmarks())
        self.assertIn(self.c.config().mount_dir.rsplit("/", 1)[-1], self.bookmarks())
        self.assertEqual(self.run.calls[-1], ["systemctl", "--user", "start", MOUNT_UNIT])

    def test_connect_saves_default_config_when_missing(self):
        self.c.connect()
        self.assertTrue(os.path.exists(self.paths.config_file))

    def test_set_automount_requires_configuration(self):
        with self.assertRaises(ConnectError):
            self.c.set_automount(True)
        self.assertEqual(self.run.calls, [])
        self.configure()
        self.c.set_automount(True)
        self.assertEqual(self.run.calls[-1], ["systemctl", "--user", "enable", MOUNT_UNIT, MONITOR_UNIT])
        self.c.set_automount(False)
        self.assertEqual(self.run.calls[-1], ["systemctl", "--user", "disable", MOUNT_UNIT, MONITOR_UNIT])

    def test_disconnect_counts_dirty_files_when_rc_is_unreachable(self):
        self.configure()
        self.make_dirty()
        self.rc_stats = None
        self.assertEqual(self.c.pending_uploads(), 1)
        self.assertEqual(self.c.disconnect(), 1)

    def test_disconnect_reports_pending_uploads(self):
        self.rc_stats = VfsStats(0, 0, 1, 2, 0, False)
        self.assertEqual(self.c.disconnect(), 3)
        self.assertEqual(self.run.calls[-1], ["systemctl", "--user", "stop", MOUNT_UNIT])
        self.rc_stats = None
        self.assertEqual(self.c.disconnect(), 0)


class SettingsTest(Base):
    def test_invalid_path_rejected_and_nothing_saved(self):
        self.configure()
        old = self.c.config()
        with self.assertRaises(ConfigError) as cm:
            self.c.save_settings(dataclasses.replace(old, mount_dir="/etc/foo"))
        self.assertEqual(cm.exception.field, "mount_dir")
        self.assertEqual(load_config(self.paths), old)

    def test_bad_option_reports_field(self):
        self.configure()
        old = self.c.config()
        bad = dataclasses.replace(old, rclone=dataclasses.replace(old.rclone, vfs_read_ahead="lots"))
        with self.assertRaises(ConfigError) as cm:
            self.c.save_settings(bad)
        self.assertEqual(cm.exception.field, "vfs_read_ahead")

    def test_cache_dir_change_blocked_by_dirty_files(self):
        self.configure()
        self.make_dirty()
        old = self.c.config()
        new_cache = os.path.join(self.env["HOME"], "other-cache")
        with self.assertRaises(DirtyCache):
            self.c.save_settings(dataclasses.replace(old, cache_dir=new_cache))
        self.assertEqual(load_config(self.paths).cache_dir, old.cache_dir)

    def test_mount_change_moves_bookmark(self):
        self.configure()
        self.c.connect()
        old = self.c.config()
        new_mount = os.path.join(self.env["HOME"], "Drive2")
        self.c.save_settings(dataclasses.replace(old, mount_dir=new_mount))
        text = self.bookmarks()
        self.assertIn("Drive2", text)
        self.assertNotIn("GoogleDrive", text)

    def test_needs_restart_only_when_active_and_changed(self):
        self.configure()
        old = self.c.config()
        changed = dataclasses.replace(old, rclone=dataclasses.replace(old.rclone, transfers=8))
        self.run.shows = [show(active="active", sub="running")]
        self.assertFalse(self.c.save_settings(old).needs_restart)  # unchanged
        self.assertTrue(self.c.save_settings(changed).needs_restart)
        self.run.shows = [show()]
        self.assertFalse(self.c.save_settings(dataclasses.replace(changed, rclone=old.rclone)).needs_restart)

    def test_clear_cache_busy_when_active(self):
        self.configure()
        self.run.shows = [show(active="active")]
        with self.assertRaises(CacheBusy):
            self.c.clear_cache()

    def test_clear_cache_busy_when_mounted_even_if_unit_inactive(self):
        self.configure()
        os.makedirs(os.path.join(self.c.config().cache_dir, "vfs"))
        self.mounts = [MountEntry(self.c.config().mount_dir, "fuse.rclone", "mountly:")]
        with self.assertRaises(CacheBusy):
            self.c.clear_cache()
        self.assertTrue(os.path.isdir(os.path.join(self.c.config().cache_dir, "vfs")))

    def test_cache_dir_switch_refuses_foreign_pending_uploads(self):
        self.configure()
        new_cache = os.path.join(self.env["HOME"], "other-cache")
        self.make_dirty(new_cache)
        with self.assertRaises(UnknownCacheOwner):
            self.c.save_settings(dataclasses.replace(self.c.config(), cache_dir=new_cache))
        AppController._write_cache_owner(new_cache, "other@example.com")
        with self.assertRaises(DirtyCache):
            self.c.save_settings(dataclasses.replace(self.c.config(), cache_dir=new_cache))
        self.assertNotEqual(self.c.config().cache_dir, new_cache)

    def test_cache_dir_switch_never_overwrites_other_owner(self):
        self.configure()
        new_cache = os.path.join(self.env["HOME"], "other-cache")
        AppController._write_cache_owner(new_cache, "other@example.com")
        with self.assertRaises(ConfigError):
            self.c.save_settings(dataclasses.replace(self.c.config(), cache_dir=new_cache))
        self.assertEqual(self.c._owner_file(new_cache), "other@example.com")
        self.assertNotEqual(self.c.config().cache_dir, new_cache)

    def test_cache_dir_switch_same_owner_ok(self):
        self.configure()
        new_cache = os.path.join(self.env["HOME"], "other-cache")
        AppController._write_cache_owner(new_cache, "me@example.com")
        self.make_dirty(new_cache)
        self.c.save_settings(dataclasses.replace(self.c.config(), cache_dir=new_cache))
        self.assertEqual(self.c.config().cache_dir, new_cache)

    def test_unknown_unit_state_is_not_treated_as_inactive(self):
        self.configure()
        old = self.c.config()
        os.makedirs(os.path.join(old.cache_dir, "vfs"))
        self.run.show_fails = True
        with self.assertRaises(CacheBusy):
            self.c.clear_cache()
        self.assertTrue(os.path.isdir(os.path.join(old.cache_dir, "vfs")))
        changed = dataclasses.replace(old, rclone=dataclasses.replace(old.rclone, transfers=8))
        self.assertFalse(self.c.save_settings(changed).needs_restart)

    def test_deactivating_counts_as_active(self):
        self.configure()
        self.run.shows = [show(active="deactivating", sub="stop-sigterm")]
        with self.assertRaises(CacheBusy):
            self.c.clear_cache()

    def test_unreadable_config_is_never_overwritten(self):
        self.configure()
        write_corrupt(self.paths)
        self.assertEqual(self.c.config(), default_config(self.paths))  # display fallback
        with self.assertRaises(ConfigError):
            self.c.save_settings(default_config(self.paths))
        with self.assertRaises(ConfigError):
            self.c.clear_cache()
        with self.assertRaises(ConfigError):
            self.c.connect()
        self.assertEqual(read(self.paths.config_file), "{not json")

    def test_remove_account_with_unreadable_config_still_clears_secrets(self):
        self.configure()
        write_corrupt(self.paths)
        self.c.remove_account()
        for kind in SecretKind:
            self.assertIsNone(self.store.get(kind))
        self.assertEqual(read(self.paths.config_file), "{not json")

    def test_clear_cache_removes_vfs(self):
        self.configure()
        d = os.path.join(self.c.config().cache_dir, "vfs", "mountly")
        os.makedirs(d)
        with open(os.path.join(d, "f"), "w"):
            pass
        self.c.clear_cache()
        self.assertFalse(os.path.exists(os.path.join(self.c.config().cache_dir, "vfs")))

    def test_remove_account(self):
        self.configure()
        self.c.connect()
        cfg = self.c.config()
        os.makedirs(os.path.join(cfg.cache_dir, "vfs"))
        self.run.shows = [show(active="active")]
        self.c.remove_account()
        for kind in SecretKind:
            self.assertIsNone(self.store.get(kind))
        self.assertIn(["systemctl", "--user", "stop", MOUNT_UNIT], self.run.calls)
        self.assertIn(["systemctl", "--user", "disable", MOUNT_UNIT, MONITOR_UNIT], self.run.calls)
        self.assertNotIn("GoogleDrive", self.bookmarks())
        self.assertIsNone(load_config(self.paths).account_email)
        self.assertTrue(os.path.isdir(os.path.join(cfg.cache_dir, "vfs")))  # cache untouched
        self.assertFalse(self.c.is_configured())


class DashboardTest(Base):
    def test_failed_unit_maps_exit_code_message(self):
        self.configure()
        self.run.shows = [show(active="failed", sub="failed", status="80")]
        snap = self.c.snapshot(True)
        self.assertEqual(snap.status, ConnectionStatus.ERROR)
        self.assertEqual(snap.error_message, EXIT_MESSAGES[80])

    def test_auto_restart_shows_message(self):
        self.configure()
        self.run.shows = [show(active="activating", sub="auto-restart", status="75")]
        snap = self.c.snapshot(True)
        self.assertEqual(snap.status, ConnectionStatus.CONNECTING)
        self.assertEqual(snap.error_message, EXIT_MESSAGES[75])

    def test_unconfigured_snapshot(self):
        snap = self.c.snapshot(True)
        self.assertEqual(snap.status, ConnectionStatus.NOT_CONFIGURED)
        self.assertIsNone(snap.vfs)
        self.assertEqual(snap.cache.files, 0)

    def test_connected_uses_rc_stats_and_offline(self):
        self.configure()
        self.run.shows = [show(active="active", sub="running")]
        mount = self.c.config().mount_dir
        self.mounts = [MountEntry(mount, "fuse.rclone", "mountly:")]
        self.rc_stats = VfsStats(4096, 3, 1, 0, 0, False)
        snap = self.c.snapshot(True)
        self.assertEqual((snap.status, snap.mounted, snap.cache.files), (ConnectionStatus.CONNECTED, True, 3))
        self.assertEqual(self.c.snapshot(False).status, ConnectionStatus.OFFLINE)

    def test_snapshot_does_not_touch_keyring_after_first_check(self):
        class Counting(MemoryStore):
            gets = 0

            def get(self, kind):
                Counting.gets += 1
                return super().get(kind)

        self.svc.store = self.store = Counting()
        self.c = AppController(self.svc)
        self.configure()
        self.c.snapshot(True)
        seen = Counting.gets
        for _ in range(3):
            self.now += 120
            self.c.snapshot(True)
        self.assertEqual(Counting.gets, seen)

    def test_snapshot_with_locked_keyring_asks_once(self):
        class Locked(MemoryStore):
            gets = 0

            def get(self, kind):
                Locked.gets += 1
                raise KeyringUnavailable()

        self.svc.store = Locked()
        self.c = AppController(self.svc)
        save_config(self.paths, default_config(self.paths))
        for _ in range(3):
            self.assertNotEqual(self.c.snapshot(True).status, ConnectionStatus.NOT_CONFIGURED)
        self.assertEqual(Locked.gets, 1)

    def test_auth_error_status(self):
        self.configure()
        update_state(self.paths, auth_error_at=1.0)
        snap = self.c.snapshot(True)
        self.assertEqual(snap.status, ConnectionStatus.AUTH_ERROR)
        self.assertIn("Sign in again", snap.error_message)

    def test_cache_usage_cached_for_30s(self):
        self.configure()
        cache_dir = self.c.config().cache_dir
        self.assertEqual(self.c.snapshot(True).cache.files, 0)
        d = os.path.join(cache_dir, "vfs", "mountly")
        os.makedirs(d)
        with open(os.path.join(d, "f"), "w") as fh:
            fh.write("x")
        self.assertEqual(self.c.snapshot(True).cache.files, 0)
        self.now += 31
        self.assertEqual(self.c.snapshot(True).cache.files, 1)

    def test_quota_cached_and_auth_expired(self):
        self.configure()

        def handler(kind, url, payload):
            return (200, {"access_token": "n", "expires_in": 3600, "token_type": "Bearer"}) if kind == "post" else (200, ABOUT)

        self.transport._handler = handler
        about = self.c.quota()
        self.assertEqual((about.quota_usage, about.quota_limit), (1000, 15000))
        n = len(self.transport.requests)
        self.assertIs(self.c.quota(), about)
        self.assertEqual(len(self.transport.requests), n)  # cached
        self.assertEqual(self.c.snapshot(True).quota_limit, 15000)
        self.now += 601
        self.transport._handler = lambda k, u, p: (400, {"error": "invalid_grant"})
        self.assertIsNone(self.c.quota())
        self.assertEqual(load_state(self.paths).auth_error_at, self.now)

    def test_successful_quota_clears_auth_error(self):
        self.configure()
        update_state(self.paths, auth_error_at=5.0)
        self.transport._handler = lambda kind, url, payload: (
            (200, {"access_token": "n", "expires_in": 3600, "token_type": "Bearer"}) if kind == "post" else (200, ABOUT))
        self.assertIsNotNone(self.c.quota())
        self.assertIsNone(load_state(self.paths).auth_error_at)

    def test_quota_keeps_auth_error_flagged_after_it_started(self):
        self.configure()
        flag = self.now + 5

        def handler(kind, url, payload):
            update_state(self.paths, auth_error_at=flag)  # monitor flags during the refresh
            return (200, {"access_token": "n", "expires_in": 3600, "token_type": "Bearer"}) if kind == "post" else (200, ABOUT)

        self.transport._handler = handler
        self.assertIsNotNone(self.c.quota())
        self.assertEqual(load_state(self.paths).auth_error_at, flag)

    def test_cache_dir_switch_without_saved_account_still_checks_pending(self):
        self.configure(email=None)
        new_cache = os.path.join(self.env["HOME"], "other-cache")
        self.make_dirty(new_cache)
        with self.assertRaises(DirtyCache):
            self.c.save_settings(dataclasses.replace(self.c.config(), cache_dir=new_cache))
        self.assertFalse(os.path.exists(os.path.join(new_cache, "owner.json")))

    def test_quota_without_credentials(self):
        self.assertIsNone(self.c.quota())
        self.assertEqual(self.transport.requests, [])


class DependencyStatusTest(Base):
    DEB = "cd /tmp && curl -LO https://downloads.rclone.org/rclone-current-linux-amd64.deb && sudo apt install ./rclone-current-linux-amd64.deb"

    def status(self, family_info, rclone="/usr/bin/rclone", version=(1, 76, 0), fuse="/usr/bin/fusermount3", machine="x86_64"):
        self.svc.check_dependencies = lambda: DependencyReport(rclone, version, fuse)
        self.svc.os_release = lambda: family_info
        self.svc.machine = lambda: machine
        return AppController(self.svc).dependency_status()

    def commands(self, st):
        return [s.command for s in st.steps]

    def test_ok_has_no_steps(self):
        st = self.status({"ID": "arch"})
        self.assertTrue(st.ok)
        self.assertEqual((st.problems, st.steps), ([], []))

    def test_ubuntu_old_rclone_gets_official_deb_first_and_fuse_step(self):
        st = self.status({"ID": "ubuntu", "ID_LIKE": "debian"}, version=(1, 60, 1), fuse=None)
        self.assertFalse(st.ok)
        self.assertEqual(st.family, "debian")
        self.assertEqual(self.commands(st), [self.DEB, "sudo apt install fuse3"])
        self.assertNotIn(RCLONE_INSTALLER, self.commands(st))  # would overwrite the dpkg-owned /usr/bin/rclone
        self.assertIn("apt", st.steps[0].note)
        self.assertEqual(RCLONE_INSTALLER, "sudo -v ; curl https://rclone.org/install.sh | sudo bash")
        self.assertIn("Found rclone 1.60.1", st.problems[0])

    def test_repo_distros_get_their_package_command_then_installer(self):
        for info, cmd in (
            ({"ID": "fedora"}, "sudo dnf install rclone fuse3"),
            ({"ID": "arch"}, "sudo pacman -S rclone fuse3"),
            ({"ID": "opensuse-tumbleweed", "ID_LIKE": "opensuse suse"}, "sudo zypper install rclone fuse3"),
        ):
            st = self.status(info, rclone=None, version=None, fuse=None)
            self.assertEqual(self.commands(st), [cmd, RCLONE_INSTALLER], info)

    def test_debian_deb_architecture_follows_the_machine(self):
        for machine, arch in (("x86_64", "amd64"), ("aarch64", "arm64"), ("arm64", "arm64"), ("armv7l", "arm")):
            st = self.status({"ID": "debian"}, version=(1, 60, 1), machine=machine)
            self.assertEqual(self.commands(st), [self.DEB.replace("amd64", arch)], machine)

    def test_debian_on_unknown_architecture_falls_back_to_installer(self):
        st = self.status({"ID": "debian"}, version=(1, 60, 1), machine="riscv64")
        self.assertEqual(self.commands(st), [RCLONE_INSTALLER])

    def test_non_debian_never_gets_the_deb(self):
        for info in ({"ID": "fedora"}, {"ID": "arch"}, {"ID": "nixos"}):
            self.assertFalse(any("apt install ./" in (c or "") for c in self.commands(self.status(info, rclone=None, version=None))), info)

    def test_only_fuse_missing(self):
        self.assertEqual(self.commands(self.status({"ID": "debian"}, fuse=None)), ["sudo apt install fuse3"])
        self.assertEqual(self.commands(self.status({"ID": "fedora"}, fuse=None)), ["sudo dnf install fuse3"])

    def test_unknown_distro_lists_installer_and_every_fuse_command(self):
        st = self.status({"ID": "nixos"}, version=(1, 50, 0), fuse=None)
        self.assertEqual(st.family, "other")
        self.assertEqual(self.commands(st)[0], RCLONE_INSTALLER)
        self.assertEqual(len(st.steps), 5)

    def test_no_step_is_ever_executed(self):
        self.status({"ID": "ubuntu"}, version=(1, 60, 1), fuse=None)
        self.assertEqual(self.run.calls, [])

    def test_exit_codes_82_83_map_to_readable_dashboard_errors(self):
        self.configure()
        for code in (82, 83):
            self.run.shows = [show(active="failed", sub="failed", status=str(code))]
            self.assertEqual(self.c.snapshot(True).error_message, EXIT_MESSAGES[code])
        self.assertIn("1.66", EXIT_MESSAGES[82])
        self.assertIn("fuse3", EXIT_MESSAGES[83])


class HelpersTest(unittest.TestCase):
    def test_describe_error(self):
        self.assertIn("3 file", describe_error(DirtyCache(3)))
        self.assertEqual(describe_error(ConnectError("x")), "x")
        self.assertNotIn("secret", describe_error(RuntimeError("secret")))

    def test_format(self):
        self.assertEqual(format_bytes(0), "0 B")
        self.assertEqual(format_bytes(1_500_000_000), "1.5 GB")
        self.assertEqual(format_quota(1000, None), "1.0 KB used (unlimited)")
        self.assertEqual(format_quota(None, None), "Unknown")
        self.assertEqual(format_relative_time(None, 10), "Never")
        self.assertEqual(format_relative_time(0, 30), "Just now")
        self.assertEqual(format_relative_time(0, 3600 * 3), "3 hours ago")
        self.assertEqual(format_relative_time(0, 60), "1 minute ago")


if __name__ == "__main__":
    unittest.main()
