import os
import subprocess
import tempfile
import unittest
from unittest import mock

from arch_drive.core.constants import MIN_RCLONE, ExitCode
from arch_drive.core.deps import (
    DependencyReport,
    check_dependencies,
    distro_family,
    parse_rclone_version,
    read_os_release,
)
from tests.fakes import FakeRun, completed


class ParseVersionTest(unittest.TestCase):
    def test_formats(self):
        cases = {
            "rclone v1.76.0\n- os/version: arch\n": (1, 76, 0),
            "rclone v1.60.1-DEV\n- os/version: ubuntu 24.04 (64 bit)": (1, 60, 1),
            "rclone v1.65.2-DEV": (1, 65, 2),
            "rclone v1.68.0-beta.7890.abcdef1\n": (1, 68, 0),
            "rclone v1.66.0-1ubuntu1": (1, 66, 0),
            "\n\nrclone v1.70.2\n": (1, 70, 2),
            "rclone 1.62": (1, 62, 0),
            "RCLONE V1.62.1": (1, 62, 1),
        }
        for text, expected in cases.items():
            self.assertEqual(parse_rclone_version(text), expected, text)

    def test_unparseable(self):
        for text in ("", None, "   \n", "command not found", "fusermount v3.14", "rclone vX.Y"):
            self.assertIsNone(parse_rclone_version(text), text)


class CheckDependenciesTest(unittest.TestCase):
    def which(self, missing=()):
        return lambda name: None if name in missing else "/usr/bin/" + name

    def test_ok(self):
        run = FakeRun([completed(stdout="rclone v1.76.0\n")])
        rep = check_dependencies(self.which(), run)
        self.assertEqual((rep.rclone_path, rep.rclone_version, rep.ok), ("/usr/bin/rclone", (1, 76, 0), True))
        self.assertEqual(run.calls, [["/usr/bin/rclone", "version"]])  # argv list, no shell
        self.assertGreater(run.kwargs[0]["timeout"], 0)
        self.assertEqual(rep.problems(), [])

    def test_minimum_is_inclusive(self):
        rep = check_dependencies(self.which(), FakeRun([completed(stdout="rclone v%d.%d.%d\n" % MIN_RCLONE)]))
        self.assertTrue(rep.ok)
        below = check_dependencies(self.which(), FakeRun([completed(stdout="rclone v1.65.9\n")]))
        self.assertTrue(below.rclone_too_old)

    def test_too_old(self):
        rep = check_dependencies(self.which(), FakeRun([completed(stdout="rclone v1.60.1-DEV\n")]))
        self.assertEqual(rep.exit_code, ExitCode.RCLONE_TOO_OLD)
        self.assertEqual(rep.problems(), ["Found rclone 1.60.1; Arch Drive needs 1.66.0 or newer."])

    def test_missing_rclone_skips_probe(self):
        run = FakeRun()
        rep = check_dependencies(self.which(missing=("rclone",)), run)
        self.assertEqual(rep.exit_code, ExitCode.RCLONE_MISSING)
        self.assertEqual(run.calls, [])

    def test_missing_fusermount3(self):
        rep = check_dependencies(self.which(missing=("fusermount3",)), FakeRun([completed(stdout="rclone v1.70.0\n")]))
        self.assertEqual(rep.exit_code, ExitCode.FUSERMOUNT_MISSING)
        self.assertIn("fuse3", rep.problems()[0])

    def test_both_problems_listed_first_code_reported(self):
        rep = DependencyReport("/usr/bin/rclone", (1, 60, 1), None)
        self.assertEqual(rep.exit_code, ExitCode.RCLONE_TOO_OLD)
        self.assertEqual(len(rep.problems()), 2)

    def test_probe_environment_and_stdin(self):
        run = FakeRun([completed(stdout="rclone v1.76.0\n")])
        env = {"PATH": "/usr/bin", "HOME": "/h", "RCLONE_CONFIG": "/x", "RCLONE_CONFIG_ARCHDRIVE_TOKEN": "t", "RCLONE_VERBOSE": "9"}
        check_dependencies(self.which(), run, env)
        kw = run.kwargs[0]
        self.assertEqual(kw["env"], {"PATH": "/usr/bin", "HOME": "/h"})
        self.assertIs(kw["stdin"], subprocess.DEVNULL)
        self.assertEqual(kw["errors"], "replace")
        self.assertTrue(kw["text"])

    def test_default_environment_is_stripped_too(self):
        run = FakeRun([completed(stdout="rclone v1.76.0\n")])
        with mock.patch.dict(os.environ, {"RCLONE_LOG_LEVEL": "DEBUG"}):
            check_dependencies(self.which(), run)
        self.assertFalse([k for k in run.kwargs[0]["env"] if k.startswith("RCLONE_")])

    def test_undecodable_output_does_not_block(self):
        err = UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")
        rep = check_dependencies(self.which(), FakeRun([err]))
        self.assertIsNone(rep.rclone_version)
        self.assertTrue(rep.ok)

    def test_probe_failures_do_not_block(self):
        for err in (subprocess.TimeoutExpired("rclone", 10), PermissionError("nope"), FileNotFoundError(), ValueError("x")):
            rep = check_dependencies(self.which(), FakeRun([err]))
            self.assertIsNone(rep.rclone_version)
            self.assertTrue(rep.ok, err)


class OsReleaseTest(unittest.TestCase):
    def read(self, text):
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "os-release")
            with open(path, "w") as fh:
                fh.write(text)
            return read_os_release(path)

    def test_parse(self):
        info = self.read('# comment\nNAME="Ubuntu"\nID=ubuntu\nID_LIKE=debian\nVERSION_ID="24.04"\n\nbad line\n')
        self.assertEqual((info["ID"], info["ID_LIKE"], info["VERSION_ID"], info["NAME"]), ("ubuntu", "debian", "24.04", "Ubuntu"))

    def test_missing_file(self):
        self.assertEqual(read_os_release("/nonexistent/os-release"), {})

    def test_families(self):
        cases = [
            ({"ID": "ubuntu", "ID_LIKE": "debian"}, "debian"),
            ({"ID": "debian"}, "debian"),
            ({"ID": "linuxmint", "ID_LIKE": "ubuntu debian"}, "debian"),
            ({"ID": "fedora"}, "fedora"),
            ({"ID": "rocky", "ID_LIKE": "rhel centos fedora"}, "fedora"),
            ({"ID": "arch"}, "arch"),
            ({"ID": "endeavouros", "ID_LIKE": "arch"}, "arch"),
            ({"ID": "opensuse-tumbleweed", "ID_LIKE": "opensuse suse"}, "suse"),
            ({"ID": "somethingnew", "ID_LIKE": "arch"}, "arch"),
            ({"ID": "nixos"}, "other"),
            ({}, "other"),
        ]
        for info, expected in cases:
            self.assertEqual(distro_family(info), expected, info)


if __name__ == "__main__":
    unittest.main()
