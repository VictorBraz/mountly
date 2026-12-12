import os
import tempfile
import unittest
from dataclasses import replace
from unittest import mock

from arch_drive.core.mountinfo import MountEntry
from arch_drive.core.paths import (
    PATH_ERROR_CODES,
    MountpointState,
    PathError,
    default_paths,
    mountpoint_error,
    mountpoint_state,
    validate_dir_pair,
    validate_user_dir,
)
from tests import fakes


class PathsTest(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.tmp = os.path.realpath(td.name)
        self.env = fakes.make_env(self.tmp)
        self.paths = default_paths(self.env)
        self.home = self.paths.home

    def code(self, path, **kw):
        kw.setdefault("role", "mount")
        with self.assertRaises(PathError) as cm:
            validate_user_dir(path, self.paths, **kw)
        return cm.exception.code

    def test_xdg_from_env(self):
        p = self.paths
        self.assertEqual(p.config_file, os.path.join(self.home, ".config/arch-drive/config.json"))
        self.assertEqual(p.state_file, os.path.join(self.home, ".local/state/arch-drive/state.json"))
        self.assertEqual(p.default_cache_dir, os.path.join(self.home, ".cache/arch-drive"))
        self.assertEqual(p.rc_socket, os.path.join(self.tmp, "run/arch-drive/rc.sock"))
        self.assertEqual(p.gtk_bookmarks, os.path.join(self.home, ".config/gtk-3.0/bookmarks"))
        self.assertEqual(p.default_mount_dir, os.path.join(self.home, "Cloud/GoogleDrive"))

    def test_xdg_fallback_when_unset_or_relative(self):
        env = {"HOME": self.home, "XDG_CONFIG_HOME": "relative/cfg", "XDG_RUNTIME_DIR": "rel"}
        p = default_paths(env)
        self.assertEqual(p.config_dir, os.path.join(self.home, ".config/arch-drive"))
        self.assertEqual(p.default_cache_dir, os.path.join(self.home, ".cache/arch-drive"))
        self.assertEqual(p.state_dir, os.path.join(self.home, ".local/state/arch-drive"))
        self.assertIsNone(p.runtime_dir)
        self.assertIsNone(p.rc_socket)

    def test_home_must_be_absolute(self):
        for env in ({}, {"HOME": "rel"}):
            with self.assertRaises(ValueError):
                default_paths(env)

    def test_valid_default_accepted(self):
        for role in ("mount", "cache"):
            d = self.paths.default_mount_dir if role == "mount" else self.paths.default_cache_dir
            self.assertEqual(validate_user_dir(d, self.paths, role=role), d)

    def test_error_codes(self):
        seen = set()
        os.makedirs(os.path.join(self.home, "real"))
        os.symlink(os.path.join(self.home, "real"), os.path.join(self.home, "link"))
        with open(os.path.join(self.home, "file"), "w"):
            pass
        h = self.home
        cases = {
            "empty": "",
            "control_char": h + "/a\nb",
            "too_long": h + "/" + "a" * 5000,
            "not_absolute": "relative/dir",
            "root_or_home": h,
            "outside_home": "/etc/arch-drive-test",
            "symlink": h + "/link/sub",
            "not_dir": h + "/file",
            "protected_ancestor": os.path.join(h, ".config"),
        }
        for want, path in cases.items():
            self.assertEqual(self.code(path), want, path[:40])
            seen.add(want)
        self.assertEqual(self.code("/"), "root_or_home")
        self.assertEqual(self.code(h + "/../escape"), "outside_home")
        with mock.patch("arch_drive.core.paths.os.getuid", return_value=os.getuid() + 1):
            self.assertEqual(self.code(h + "/real"), "not_owned")
        seen.add("not_owned")
        with self.assertRaises(PathError) as cm:
            validate_dir_pair(h + "/a", h + "/a/b")
        seen.add(cm.exception.code)
        with self.assertRaises(PathError):
            validate_dir_pair(h + "/a/b", h + "/a")
        seen.update(mountpoint_error(s).code for s in (MountpointState.NOT_EMPTY, MountpointState.FOREIGN))
        self.assertEqual(seen, set(PATH_ERROR_CODES))

    def test_file_as_middle_component_is_not_dir(self):
        with open(os.path.join(self.home, "afile"), "w"):
            pass
        for role in ("mount", "cache"):
            self.assertEqual(self.code(self.home + "/afile/sub", role=role), "not_dir")
            self.assertEqual(self.code(self.home + "/afile/sub/deeper", role=role), "not_dir")

    def test_protected_ancestors_for_mount_role(self):
        for prot in (self.paths.state_dir, self.paths.default_cache_dir, self.paths.config_dir):
            self.assertEqual(self.code(prot), "protected_ancestor")
        # the runtime dir is outside home; only reachable with allow_outside_home
        self.assertEqual(self.code(self.paths.runtime_dir), "outside_home")
        self.assertEqual(self.code(os.path.dirname(self.paths.runtime_dir), allow_outside_home=True), "protected_ancestor")
        # cache role may live in the default cache location
        validate_user_dir(self.paths.default_cache_dir, self.paths, role="cache")

    def test_outside_home_allowed_with_flag(self):
        outside = os.path.join(self.tmp, "elsewhere", "drive")
        self.assertEqual(self.code(outside), "outside_home")
        self.assertEqual(validate_user_dir(outside, self.paths, role="mount", allow_outside_home=True), outside)

    def test_symlink_outside_home_rejected_with_flag(self):
        os.makedirs(os.path.join(self.tmp, "t"))
        os.symlink(os.path.join(self.tmp, "t"), os.path.join(self.tmp, "l"))
        self.assertEqual(self.code(os.path.join(self.tmp, "l", "x"), allow_outside_home=True), "symlink")

    def test_normalizes(self):
        got = validate_user_dir(self.home + "//a/./b/", self.paths, role="cache")
        self.assertEqual(got, self.home + "/a/b")

    def test_mountpoint_state(self):
        d = os.path.join(self.home, "m")
        self.assertEqual(mountpoint_state(d, []), MountpointState.MISSING)
        os.mkdir(d)
        self.assertEqual(mountpoint_state(d, []), MountpointState.EMPTY)
        with open(os.path.join(d, "x"), "w"):
            pass
        self.assertEqual(mountpoint_state(d, []), MountpointState.NOT_EMPTY)
        f = os.path.join(self.home, "f")
        with open(f, "w"):
            pass
        self.assertEqual(mountpoint_state(f, []), MountpointState.NOT_DIR)
        ours = MountEntry(d, "fuse.rclone", "archdrive:")
        self.assertEqual(mountpoint_state(d, [ours]), MountpointState.OURS)
        for foreign in (MountEntry(d, "ext4", "/dev/sda1"), MountEntry(d, "fuse.rclone", "other:")):
            self.assertEqual(mountpoint_state(d, [foreign]), MountpointState.FOREIGN)
        # last entry wins
        self.assertEqual(mountpoint_state(d, [MountEntry(d, "ext4", "/dev/x"), ours]), MountpointState.OURS)

    def test_mountpoint_error(self):
        for ok in (MountpointState.MISSING, MountpointState.EMPTY, MountpointState.OURS):
            self.assertIsNone(mountpoint_error(ok))
        self.assertEqual(mountpoint_error(MountpointState.NOT_DIR).code, "not_dir")


if __name__ == "__main__":
    unittest.main()
