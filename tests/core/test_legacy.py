"""Migration from the old app name. Everything runs under a tmp HOME with fakes; no real config, keyring or systemd."""

import json
import os
import stat
import tempfile
import unittest

from mountly.core.config import load_config
from mountly.core.constants import MONITOR_UNIT, MOUNT_UNIT
from mountly.core.legacy import (
    LEGACY_MONITOR_UNIT,
    LEGACY_MOUNT_UNIT,
    MARKER_NAME,
    MOUNTED_NOTICE,
    migrate_legacy,
)
from mountly.core.mountinfo import MountEntry
from mountly.core.paths import default_paths
from mountly.core.secret_store import KeyringUnavailable, MemoryStore, SecretKind
from mountly.core.systemctl import Systemctl
from tests.fakes import FakeRun, completed, make_env


class UnitFake(FakeRun):
    """Answers 'systemctl --user show' from self.active and records stop/enable/daemon-reload."""

    def __init__(self, active=()):
        super().__init__()
        self.active = set(active)
        self.fail_enable = False

    def __call__(self, argv, *a, **kw):
        self.calls.append(list(argv))
        verb = argv[2]
        if verb == "show":
            unit = argv[-1]
            state = "active" if unit in self.active else "inactive"
            return completed(argv, stdout=f"LoadState=loaded\nActiveState={state}\nSubState=x\nResult=success\n"
                                          "ExecMainStatus=0\nActiveEnterTimestamp=\n")
        if verb == "stop":
            self.active.difference_update(argv[3:])
        if verb == "enable" and self.fail_enable:
            return completed(argv, 1, stderr="Unit file not found")
        return completed(argv)

    def verbs(self):
        return [c[2:] for c in self.calls if c[2] != "show"]


def read(path):
    with open(path) as fh:
        return fh.read()


class FlakyStore(MemoryStore):
    """set() silently drops the value: readback fails."""

    def set(self, kind, value):
        pass


class LockedStore(MemoryStore):
    def get(self, kind):
        raise KeyringUnavailable("locked")


class LegacyTest(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = os.path.realpath(td.name)
        self.env = make_env(self.root)
        self.paths = default_paths(self.env)
        self.home = self.env["HOME"]
        self.cfg_home = self.env["XDG_CONFIG_HOME"]
        self.old_cfg_dir = os.path.join(self.cfg_home, "arch-drive")
        self.old_cache = os.path.join(self.home, ".cache", "arch-drive")
        self.mount_dir = os.path.join(self.home, "Cloud", "GoogleDrive")
        self.new = MemoryStore()
        self.old = MemoryStore()
        self.run = UnitFake()
        self.mounts: list[MountEntry] = []

    def migrate(self, legacy_store="default"):
        return migrate_legacy(
            self.paths,
            store=self.new,
            legacy_store=self.old if legacy_store == "default" else legacy_store,
            systemctl=Systemctl(self.run),
            mounts=lambda: list(self.mounts),
        )

    def write_old_config(self, **over):
        data = {"version": 1, "mount_dir": self.mount_dir, "cache_dir": self.old_cache, "account_email": "me@example.com"}
        data.update(over)
        data = {k: v for k, v in data.items() if v is not None}
        os.makedirs(self.old_cfg_dir, exist_ok=True)
        with open(os.path.join(self.old_cfg_dir, "config.json"), "w") as fh:
            json.dump(data, fh)
        return data

    def write_cache(self, cache_dir=None, remote="archdrive", dirty=True):
        cache_dir = cache_dir or self.old_cache
        data = os.path.join(cache_dir, "vfs", remote, "doc.txt")
        meta = os.path.join(cache_dir, "vfsMeta", remote, "doc.txt")
        for path, text in ((data, "payload"), (meta, json.dumps({"Dirty": dirty}))):
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w") as fh:
                fh.write(text)
        return data, meta

    def add_old_links(self, *names):
        wants = os.path.join(self.cfg_home, "systemd", "user", "graphical-session.target.wants")
        os.makedirs(wants)
        for name in names:
            os.symlink(f"/usr/lib/systemd/user/{name}", os.path.join(wants, name))
        return wants


class ConfigStepTest(LegacyTest):
    def test_copies_config_keeping_customised_cache_dir(self):
        custom = os.path.join(self.home, "big-disk", "cache")
        self.write_old_config(cache_dir=custom)
        result = self.migrate()
        cfg = load_config(self.paths)
        self.assertEqual(cfg.cache_dir, custom)
        self.assertEqual(cfg.mount_dir, self.mount_dir)
        self.assertEqual(cfg.account_email, "me@example.com")
        self.assertEqual(stat.S_IMODE(os.stat(self.paths.config_file).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(self.paths.config_dir).st_mode), 0o700)
        self.assertTrue(any("Copied" in m for m in result.done))

    def test_old_default_cache_dir_is_kept_not_moved(self):
        self.write_old_config()
        self.migrate()
        self.assertEqual(load_config(self.paths).cache_dir, self.old_cache)
        self.assertNotEqual(self.old_cache, self.paths.default_cache_dir)

    def test_missing_cache_dir_key_is_pinned_to_old_default(self):
        self.write_old_config(cache_dir=None)
        self.migrate()
        self.assertEqual(load_config(self.paths).cache_dir, self.old_cache)

    def test_old_config_kept_and_marker_left(self):
        self.write_old_config()
        before = read(os.path.join(self.old_cfg_dir, "config.json"))
        self.migrate()
        self.assertEqual(read(os.path.join(self.old_cfg_dir, "config.json")), before)
        self.assertTrue(os.path.isfile(os.path.join(self.old_cfg_dir, MARKER_NAME)))

    def test_idempotent_and_marker_prevents_rerun(self):
        self.write_old_config()
        self.migrate()
        os.remove(self.paths.config_file)  # user deleted the new config on purpose
        result = self.migrate()
        self.assertFalse(os.path.exists(self.paths.config_file))
        self.assertEqual(result.done, [])

    def test_existing_new_config_is_never_overwritten(self):
        self.write_old_config()
        os.makedirs(self.paths.config_dir)
        with open(self.paths.config_file, "w") as fh:
            fh.write('{"mount_dir": "x", "cache_dir": "y"}')
        self.migrate()
        self.assertEqual(read(self.paths.config_file), '{"mount_dir": "x", "cache_dir": "y"}')
        self.assertFalse(os.path.exists(os.path.join(self.old_cfg_dir, MARKER_NAME)))

    def test_unreadable_old_config_is_skipped(self):
        os.makedirs(self.old_cfg_dir)
        with open(os.path.join(self.old_cfg_dir, "config.json"), "w") as fh:
            fh.write("{not json")
        self.migrate()
        self.assertFalse(os.path.exists(self.paths.config_file))

    def test_nothing_to_migrate_changes_nothing(self):
        result = self.migrate()
        self.assertEqual((result.done, result.notices), ([], []))
        self.assertFalse(os.path.exists(self.paths.config_dir))
        self.assertEqual(self.run.calls, [])  # fresh install never asks systemd


class KeyringStepTest(LegacyTest):
    def fill_old(self):
        for kind in SecretKind:
            self.old.set(kind, f"old-{kind}")

    def test_copies_then_clears_old(self):
        self.fill_old()
        self.migrate()
        for kind in SecretKind:
            self.assertEqual(self.new.get(kind), f"old-{kind}")
            self.assertIsNone(self.old.get(kind))

    def test_existing_new_value_is_not_overwritten_and_old_kept(self):
        self.fill_old()
        self.new.set(SecretKind.TOKEN, "fresh")
        self.migrate()
        self.assertEqual(self.new.get(SecretKind.TOKEN), "fresh")
        self.assertEqual(self.old.get(SecretKind.TOKEN), "old-rclone_token")
        self.assertIsNone(self.old.get(SecretKind.CLIENT_ID))

    def test_old_kept_when_readback_fails(self):
        self.fill_old()
        self.new = FlakyStore()
        self.migrate()
        for kind in SecretKind:
            self.assertEqual(self.old.get(kind), f"old-{kind}")

    def test_idempotent(self):
        self.fill_old()
        self.migrate()
        result = self.migrate()
        self.assertEqual(result.done, [])
        self.assertEqual(self.new.get(SecretKind.CLIENT_ID), "old-client_id")

    def test_locked_keyring_does_not_block_other_steps(self):
        self.write_old_config()
        self.migrate(legacy_store=LockedStore())
        self.assertTrue(os.path.exists(self.paths.config_file))

    def test_no_legacy_store_skips_step(self):
        self.fill_old()
        self.migrate(legacy_store=None)
        self.assertIsNone(self.new.get(SecretKind.TOKEN))


class CacheStepTest(LegacyTest):
    def setUp(self):
        super().setUp()
        self.write_old_config()

    def new_dirs(self):
        return [os.path.join(self.old_cache, t, "mountly") for t in ("vfs", "vfsMeta")]

    def test_renames_both_folders_and_keeps_pending_upload(self):
        data, meta = self.write_cache(dirty=True)
        self.migrate()
        self.assertFalse(os.path.exists(os.path.dirname(data)))
        self.assertFalse(os.path.exists(os.path.dirname(meta)))
        self.assertEqual(read(os.path.join(self.new_dirs()[0], "doc.txt")), "payload")
        self.assertTrue(json.loads(read(os.path.join(self.new_dirs()[1], "doc.txt")))["Dirty"])

    def test_owner_file_and_other_content_untouched(self):
        self.write_cache(dirty=False)
        owner = os.path.join(self.old_cache, "owner.json")
        with open(owner, "w") as fh:
            fh.write('{"account_email": "me@example.com"}')
        self.migrate()
        self.assertTrue(os.path.isfile(owner))

    def test_skipped_with_notice_while_old_mount_active(self):
        data, _ = self.write_cache(dirty=False)
        self.mounts = [MountEntry(self.mount_dir, "fuse.rclone", "archdrive{ab12}:")]
        result = self.migrate()
        self.assertTrue(os.path.exists(data))
        self.assertIn(MOUNTED_NOTICE, result.notices)
        self.assertEqual(MOUNTED_NOTICE, "Disconnect the old Arch Drive mount to finish moving.")

    def test_skipped_while_new_mount_active(self):
        data, _ = self.write_cache(dirty=False)
        self.mounts = [MountEntry(self.mount_dir, "fuse.rclone", "mountly:")]
        result = self.migrate()
        self.assertTrue(os.path.exists(data))
        self.assertIn(MOUNTED_NOTICE, result.notices)

    def test_other_mount_on_the_dir_does_not_block(self):
        self.write_cache(dirty=False)
        self.mounts = [MountEntry(self.mount_dir, "fuse.sshfs", "me@host:/")]
        self.migrate()
        self.assertTrue(os.path.isdir(self.new_dirs()[0]))

    def test_retried_after_the_mount_is_gone(self):
        data, _ = self.write_cache(dirty=False)
        self.mounts = [MountEntry(self.mount_dir, "fuse.rclone", "archdrive:")]
        self.migrate()
        self.mounts = []
        result = self.migrate()
        self.assertFalse(os.path.exists(data))
        self.assertEqual(result.notices, [])

    def test_idempotent(self):
        self.write_cache()
        self.migrate()
        result = self.migrate()
        self.assertEqual(result.done, [])

    def test_conflict_leaves_both_alone(self):
        data, _ = self.write_cache()
        self.write_cache(remote="mountly")
        self.migrate()
        self.assertTrue(os.path.exists(data))

    def test_symlinked_old_folder_is_not_touched(self):
        target = os.path.join(self.root, "elsewhere")
        os.makedirs(target)
        os.makedirs(os.path.join(self.old_cache, "vfs"))
        os.symlink(target, os.path.join(self.old_cache, "vfs", "archdrive"))
        self.migrate()
        self.assertTrue(os.path.islink(os.path.join(self.old_cache, "vfs", "archdrive")))


class UnitStepTest(LegacyTest):
    def setUp(self):
        super().setUp()
        self.write_old_config()

    def test_swaps_enable_links_and_reloads(self):
        wants = self.add_old_links(LEGACY_MOUNT_UNIT, LEGACY_MONITOR_UNIT)
        result = self.migrate()
        self.assertEqual(os.listdir(wants), [])
        self.assertIn(["enable", MOUNT_UNIT, MONITOR_UNIT], self.run.verbs())
        self.assertEqual(self.run.verbs()[-1], ["daemon-reload"])
        self.assertEqual(result.notices, [])

    def test_mirrors_only_what_was_enabled(self):
        self.add_old_links(LEGACY_MOUNT_UNIT)
        self.migrate()
        self.assertIn(["enable", MOUNT_UNIT], self.run.verbs())

    def test_removes_only_symlinks_with_the_old_names(self):
        wants = self.add_old_links(LEGACY_MOUNT_UNIT)
        regular = os.path.join(wants, LEGACY_MONITOR_UNIT)
        with open(regular, "w") as fh:
            fh.write("user file")
        other = os.path.join(wants, "other.service")
        os.symlink("/usr/lib/systemd/user/other.service", other)
        unrelated = os.path.join(self.cfg_home, "systemd", "user", "arch-drive.service")
        with open(unrelated, "w") as fh:
            fh.write("[Unit]")
        self.migrate()
        self.assertTrue(os.path.isfile(regular))
        self.assertTrue(os.path.islink(other))
        self.assertTrue(os.path.isfile(unrelated))
        self.assertFalse(os.path.lexists(os.path.join(wants, LEGACY_MOUNT_UNIT)))

    def test_failed_enable_keeps_old_links_and_tells_user(self):
        wants = self.add_old_links(LEGACY_MOUNT_UNIT)
        self.run.fail_enable = True
        result = self.migrate()
        self.assertTrue(os.path.islink(os.path.join(wants, LEGACY_MOUNT_UNIT)))
        self.assertEqual(len(result.notices), 1)
        self.run.fail_enable = False
        self.migrate()  # retried at the next start
        self.assertFalse(os.path.lexists(os.path.join(wants, LEGACY_MOUNT_UNIT)))

    def test_idempotent(self):
        self.add_old_links(LEGACY_MOUNT_UNIT, LEGACY_MONITOR_UNIT)
        self.migrate()
        self.run.calls.clear()
        self.migrate()
        self.assertEqual(self.run.verbs(), [])

    def test_idle_old_unit_is_stopped_then_cache_moves(self):
        data, _ = self.write_cache(dirty=False)
        self.run.active = {LEGACY_MOUNT_UNIT, LEGACY_MONITOR_UNIT}
        result = self.migrate()
        self.assertIn(["stop", LEGACY_MOUNT_UNIT], self.run.verbs())
        self.assertIn(["stop", LEGACY_MONITOR_UNIT], self.run.verbs())
        self.assertFalse(os.path.exists(data))
        self.assertTrue(os.path.isdir(os.path.join(self.old_cache, "vfs", "mountly")))
        self.assertEqual(len(result.notices), 1)
        self.assertIn("Connect", result.notices[0])

    def test_old_unit_with_pending_uploads_is_not_stopped(self):
        data, _ = self.write_cache(dirty=True)
        self.run.active = {LEGACY_MOUNT_UNIT}
        result = self.migrate()
        self.assertNotIn(["stop", LEGACY_MOUNT_UNIT], self.run.verbs())
        self.assertTrue(os.path.exists(data))
        self.assertEqual(len(result.notices), 1)
        self.assertIn("1 file(s)", result.notices[0])
        self.assertIn(MOUNTED_NOTICE, result.notices[0])

    def test_inactive_old_monitor_is_left_alone(self):
        self.write_cache(dirty=False)
        self.migrate()
        self.assertEqual([v for v in self.run.verbs() if v[0] == "stop"], [])


class BookmarkStepTest(LegacyTest):
    def test_old_label_is_replaced_once(self):
        self.write_old_config()
        uri = "file://" + self.mount_dir
        os.makedirs(os.path.dirname(self.paths.gtk_bookmarks))
        with open(self.paths.gtk_bookmarks, "w") as fh:
            fh.write(f"file:///tmp/a A\n{uri} Arch Drive\n")
        result = self.migrate()
        self.assertEqual(read(self.paths.gtk_bookmarks), f"file:///tmp/a A\n{uri} Google Drive\n")
        self.assertTrue(any("bookmark" in m for m in result.done))
        self.assertEqual(self.migrate().done, [])

    def test_current_label_untouched(self):
        self.write_old_config()
        uri = "file://" + self.mount_dir
        os.makedirs(os.path.dirname(self.paths.gtk_bookmarks))
        with open(self.paths.gtk_bookmarks, "w") as fh:
            fh.write(f"{uri} Google Drive\n")
        self.migrate()
        self.assertEqual(read(self.paths.gtk_bookmarks), f"{uri} Google Drive\n")


if __name__ == "__main__":
    unittest.main()
