import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from dataclasses import replace
from unittest import mock

from arch_drive.core.config import (
    Config,
    ConfigError,
    ConfigMissing,
    RcloneOptions,
    config_from_dict,
    config_to_dict,
    default_config,
    load_config,
    parse_duration,
    parse_size,
    save_config,
    validate_config,
)
from arch_drive.core.paths import default_paths
from tests import fakes


class ConfigTest(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.tmp = os.path.realpath(td.name)
        self.paths = default_paths(fakes.make_env(self.tmp))
        self.cfg = default_config(self.paths)

    def with_opts(self, **kw):
        return replace(self.cfg, rclone=replace(self.cfg.rclone, **kw))

    def bad(self, cfg, field):
        with self.assertRaises(ConfigError) as cm:
            validate_config(cfg, self.paths)
        self.assertEqual(cm.exception.field, field)

    def test_defaults_from_home(self):
        self.assertEqual(self.cfg.mount_dir, os.path.join(self.paths.home, "Cloud/GoogleDrive"))
        self.assertEqual(self.cfg.cache_dir, os.path.join(self.paths.home, ".cache/arch-drive"))
        self.assertEqual(self.cfg.rclone, RcloneOptions())
        validate_config(self.cfg, self.paths)

    def test_dict_round_trip(self):
        cfg = replace(self.with_opts(transfers=6, vfs_write_back="30s"), account_email="a@b.c")
        d = config_to_dict(cfg)
        self.assertEqual(d["version"], 1)
        self.assertEqual(config_from_dict(json.loads(json.dumps(d)), self.paths), cfg)

    def test_unknown_keys_ignored_and_missing_defaulted(self):
        cfg = config_from_dict({"extra": 1, "rclone": {"nope": 2, "transfers": 7}}, self.paths)
        self.assertEqual(cfg.rclone.transfers, 7)
        self.assertEqual(cfg.mount_dir, self.paths.default_mount_dir)

    def test_wrong_types(self):
        for d in ({"mount_dir": 3}, {"rclone": []}, {"rclone": {"transfers": "4"}}, {"rclone": {"transfers": True}},
                  {"rclone": {"buffer_size": 5}}, {"allow_outside_home": "yes"}, {"account_email": 4}, {"version": 2}):
            with self.assertRaises(ConfigError, msg=str(d)):
                config_from_dict(d, self.paths)

    def test_load_missing_and_bad_json(self):
        with self.assertRaises(ConfigMissing):
            load_config(self.paths)
        os.makedirs(self.paths.config_dir)
        with open(self.paths.config_file, "w") as fh:
            fh.write("{not json")
        with self.assertRaises(ConfigError) as cm:
            load_config(self.paths)
        self.assertNotIsInstance(cm.exception, ConfigMissing)
        with open(self.paths.config_file, "w") as fh:
            fh.write("[1]")
        with self.assertRaises(ConfigError):
            load_config(self.paths)

    def test_invalid_options(self):
        self.bad(self.with_opts(vfs_read_ahead="abc"), "vfs_read_ahead")
        self.bad(self.with_opts(buffer_size="--foo"), "buffer_size")
        self.bad(self.with_opts(vfs_cache_max_size="--foo"), "vfs_cache_max_size")
        self.bad(self.with_opts(vfs_cache_min_free_space="5G\n"), "vfs_cache_min_free_space")
        self.bad(self.with_opts(vfs_write_back="5"), "vfs_write_back")
        self.bad(self.with_opts(vfs_cache_max_age="1w"), "vfs_cache_max_age")
        self.bad(self.with_opts(dir_cache_time="--x"), "dir_cache_time")
        self.bad(self.with_opts(poll_interval="5s"), "poll_interval")
        self.bad(self.with_opts(transfers=0), "transfers")
        self.bad(self.with_opts(transfers=17), "transfers")
        self.bad(self.with_opts(checkers=33), "checkers")
        self.bad(self.with_opts(drive_chunk_size="100M"), "drive_chunk_size")
        self.bad(replace(self.cfg, mount_dir="/"), "mount_dir")
        self.bad(replace(self.cfg, cache_dir=os.path.join(self.cfg.mount_dir, "c")), "cache_dir")
        self.bad(replace(self.cfg, cache_dir="relative"), "cache_dir")

    def test_non_normalized_paths_rejected(self):
        h = self.paths.home
        for bad in (h + "/a/../b", h + "/./x", h + "/x/", h + "//x", h + "/a/..", h + "/x/."):
            self.bad(replace(self.cfg, mount_dir=bad), "mount_dir")
            self.bad(replace(self.cfg, cache_dir=bad), "cache_dir")

    def test_dotdot_through_symlink_rejected(self):
        # ~/a -> elsewhere; "~/a/../b" normalizes to "~/b" (passes path checks) but the OS resolves it beside "elsewhere".
        elsewhere = os.path.join(self.tmp, "elsewhere", "deep")
        os.makedirs(elsewhere)
        os.symlink(elsewhere, os.path.join(self.paths.home, "a"))
        cfg = replace(self.cfg, mount_dir=self.paths.home + "/a/../b")
        self.bad(cfg, "mount_dir")
        with self.assertRaises(ConfigError):
            save_config(self.paths, cfg)
        self.assertFalse(os.path.exists(self.paths.config_file))

    def test_valid_edge_options(self):
        validate_config(self.with_opts(vfs_cache_max_size="off", vfs_cache_min_free_space="off", poll_interval="10s",
                                       transfers=16, checkers=32, drive_chunk_size="256M", vfs_read_ahead="1.5G"), self.paths)

    def test_parse_size_duration(self):
        self.assertEqual(parse_size("20G"), 20 * 1024**3)
        self.assertEqual(parse_size("1.5M"), int(1.5 * 1024**2))
        self.assertEqual(parse_size("100"), 100)
        self.assertIsNone(parse_size("off"))
        with self.assertRaises(ValueError):
            parse_size("1X")
        self.assertEqual(parse_duration("1m30s"), 90)
        self.assertEqual(parse_duration("168h"), 168 * 3600)
        self.assertEqual(parse_duration("500ms"), 0.5)
        with self.assertRaises(ValueError):
            parse_duration("5")

    def test_save_modes_and_reload(self):
        save_config(self.paths, self.cfg)
        self.assertEqual(stat.S_IMODE(os.stat(self.paths.config_file).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(self.paths.config_dir).st_mode), 0o700)
        self.assertEqual(load_config(self.paths), self.cfg)

    def test_save_refuses_invalid(self):
        with self.assertRaises(ConfigError):
            save_config(self.paths, replace(self.cfg, mount_dir="/"))
        self.assertFalse(os.path.exists(self.paths.config_file))

    def test_atomic_write_keeps_old_file_on_failure(self):
        save_config(self.paths, self.cfg)
        before = Path(self.paths.config_file).read_text()
        with mock.patch("arch_drive.core.fsutil.os.replace", side_effect=OSError("boom")):
            with self.assertRaises(OSError):
                save_config(self.paths, self.with_opts(transfers=9))
        self.assertEqual(Path(self.paths.config_file).read_text(), before)
        self.assertEqual(os.listdir(self.paths.config_dir), ["config.json"])


if __name__ == "__main__":
    unittest.main()
