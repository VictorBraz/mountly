import os
import tempfile
import unittest

from arch_drive.core.mountinfo import (
    MountEntry,
    find_mount,
    is_mounted,
    is_ours,
    parse_mountinfo,
    unmount_stale,
)
from tests.fakes import FakeRun

SAMPLE = r"""36 35 98:0 /mnt1 /mnt2 rw,noatime master:1 - ext3 /dev/root rw,errors=continue
64 47 0:53 / /home/u/Cloud/GoogleDrive rw,nosuid,nodev,relatime shared:334 - fuse.rclone archdrive: rw,user_id=1000,group_id=1000
65 47 0:54 / /mnt/My\040Drive rw - fuse.rclone archdrive: rw
66 47 0:55 / /mnt/other rw shared:1 master:2 - fuse.sshfs u@h:/srv rw
garbage line
"""


class MountinfoTest(unittest.TestCase):
    def test_parse(self):
        m = parse_mountinfo(SAMPLE)
        self.assertEqual(len(m), 4)
        self.assertEqual(m[0], MountEntry("/mnt2", "ext3", "/dev/root"))
        self.assertEqual(m[1], MountEntry("/home/u/Cloud/GoogleDrive", "fuse.rclone", "archdrive:"))
        self.assertEqual(m[2].mount_point, "/mnt/My Drive")
        self.assertEqual(m[3], MountEntry("/mnt/other", "fuse.sshfs", "u@h:/srv"))

    def test_is_ours(self):
        m = parse_mountinfo(SAMPLE)
        self.assertEqual([is_ours(e) for e in m], [False, True, True, False])
        self.assertFalse(is_ours(MountEntry("/x", "fuse.rclone", "gdrive:")))
        self.assertFalse(is_ours(MountEntry("/x", "fuse", "archdrive:")))

    def test_is_ours_with_rclone_config_hash(self):
        # Real rclone 1.76 source when backend flags are set: "archdrive{TTn82}:".
        self.assertTrue(is_ours(MountEntry("/x", "fuse.rclone", "archdrive{TTn82}:")))
        self.assertFalse(is_ours(MountEntry("/x", "fuse.rclone", "archdrive{TTn82}:sub")))
        self.assertFalse(is_ours(MountEntry("/x", "fuse.rclone", "archdrivex{TTn82}:")))
        self.assertFalse(is_ours(MountEntry("/x", "fuse.rclone", "gdrive{TTn82}:")))
        self.assertFalse(is_ours(MountEntry("/x", "fuse.rclone", "archdrive{a b}:")))

    def test_find_mount_last_wins(self):
        a = MountEntry("/m", "ext4", "/dev/a")
        b = MountEntry("/m", "fuse.rclone", "archdrive:")
        self.assertIs(find_mount("/m/", [a, b]), b)
        self.assertIsNone(find_mount("/m/sub", [a, b]))

    def test_is_mounted_ours_only(self):
        self.assertTrue(is_mounted("/mnt/My Drive", parse_mountinfo(SAMPLE)))
        self.assertFalse(is_mounted("/mnt/other", parse_mountinfo(SAMPLE)))
        self.assertFalse(is_mounted("/nowhere", parse_mountinfo(SAMPLE)))

    def test_unmount_stale_only_ours(self):
        with tempfile.TemporaryDirectory() as td:
            d = os.path.realpath(td)
            which = lambda name: "/usr/bin/" + name
            run = FakeRun()
            ours = [MountEntry(d, "fuse.rclone", "archdrive:")]
            self.assertTrue(unmount_stale(d, mounts=ours, run=run, which=which))
            self.assertEqual(run.calls, [["fusermount3", "-uz", d]])

            for mounts in ([], [MountEntry(d, "ext4", "/dev/x")], [MountEntry(d, "fuse.rclone", "other:")]):
                run = FakeRun()
                self.assertFalse(unmount_stale(d, mounts=mounts, run=run, which=which))
                self.assertEqual(run.calls, [])

    def test_unmount_stale_without_fusermount(self):
        run = FakeRun()
        ours = [MountEntry("/x", "fuse.rclone", "archdrive:")]
        self.assertFalse(unmount_stale("/x", mounts=ours, run=run, which=lambda n: None))
        self.assertEqual(run.calls, [])


if __name__ == "__main__":
    unittest.main()
