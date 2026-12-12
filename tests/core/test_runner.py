import errno
import io
import json
import os
import socket
import stat
import tempfile
import unittest
from unittest import mock

from arch_drive.core import runner
from arch_drive.core.config import default_config, save_config
from arch_drive.core.constants import EXIT_MESSAGES, ExitCode
from arch_drive.core.mountinfo import MountEntry
from arch_drive.core.paths import default_paths
from arch_drive.core.rclone import build_env, build_mount_argv
from arch_drive.core.secret_store import (
    ClientCredentials,
    KeyringUnavailable,
    MemoryStore,
    SecretKind,
    StoredCredentials,
)
from tests import fakes

CLIENT_ID = "cid.apps.googleusercontent.com"
SECRETS = ("SUPERSECRET-CLIENT", "TOKENVALUE-ACCESS", "TOKENVALUE-REFRESH")
TOKEN_JSON = '{"access_token":"TOKENVALUE-ACCESS","refresh_token":"TOKENVALUE-REFRESH","token_type":"Bearer"}'


class LockedStore:
    def get(self, kind):
        raise KeyringUnavailable("locked")


class RunnerBase(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.tmp = os.path.realpath(td.name)
        self.env = fakes.make_env(self.tmp)
        self.paths = default_paths(self.env)
        self.cfg = default_config(self.paths)
        self.execs: list = []
        self.run = fakes.FakeRun()
        self.out, self.err = io.StringIO(), io.StringIO()
        self.mounts: list[MountEntry] = []
        self.store = MemoryStore({
            SecretKind.CLIENT_ID: CLIENT_ID,
            SecretKind.CLIENT_SECRET: "SUPERSECRET-CLIENT",
            SecretKind.TOKEN: TOKEN_JSON,
        })
        self.which = lambda name: "/usr/bin/" + name
        self.probe = fakes.FakeRun()  # 'rclone version' probe; empty output = version unreadable = accepted

    def save(self):
        save_config(self.paths, self.cfg)

    def deps(self, **over):
        d = runner.Deps(
            env=self.env,
            store_factory=lambda: self.store,
            which=self.which,
            execve=lambda path, argv, env: self.execs.append((path, argv, env)),
            read_mounts=lambda: list(self.mounts),
            run=self.run,
            probe=self.probe,
            stdout=self.out,
            stderr=self.err,
        )
        for k, v in over.items():
            setattr(d, k, v)
        return d

    def go(self, args=(), **over):
        return runner.main(list(args), self.deps(**over))

    def assert_no_secrets(self):
        text = self.out.getvalue() + self.err.getvalue()
        for s in SECRETS:
            self.assertNotIn(s, text)


class ExitCodeTest(RunnerBase):
    def test_no_config_79(self):
        self.assertEqual(self.go(), 79)
        self.assertEqual(self.execs, [])
        self.assert_no_secrets()

    def test_invalid_config_78(self):
        os.makedirs(self.paths.config_dir)
        with open(self.paths.config_file, "w") as fh:
            json.dump({"mount_dir": "/"}, fh)
        self.assertEqual(self.go(), 78)
        with open(self.paths.config_file, "w") as fh:
            fh.write("{broken")
        self.assertEqual(self.go(), 78)
        self.assertEqual(self.execs, [])

    def version(self, text):
        self.probe = fakes.FakeRun([fakes.completed(stdout=text)])

    def test_rclone_too_old_82(self):
        self.save()
        self.version("rclone v1.60.1-DEV\n- os/version: ubuntu 24.04\n")
        self.assertEqual(self.go(), 82)
        self.assertEqual(self.execs, [])
        self.assertEqual(self.probe.calls, [["/usr/bin/rclone", "version"]])
        log = self.err.getvalue()
        self.assertIn("rclone 1.60.1 is too old: need 1.66.0 or newer", log)
        self.assertIn(EXIT_MESSAGES[82], log)
        self.assert_no_secrets()

    def test_rclone_minimum_and_newer_are_accepted(self):
        self.save()
        for text in ("rclone v1.66.0\n", "rclone v1.76.0\n", "rclone v1.68.0-beta.7890.abc\n", "rclone v2.0.0\n"):
            self.version(text)
            self.assertEqual(self.go(), 0, text)

    def test_unreadable_rclone_version_does_not_block(self):
        self.save()
        self.version("something unexpected\n")
        self.assertEqual(self.go(), 0)

    def test_undecodable_version_output_is_not_a_crash(self):
        self.save()
        self.probe = fakes.FakeRun([UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")])
        self.assertEqual(self.go(), 0)

    def test_probe_does_not_inherit_rclone_variables(self):
        self.save()
        self.env["RCLONE_CONFIG_PASS"] = "inherited"
        self.go()
        self.assertFalse([k for k in self.probe.kwargs[0]["env"] if k.startswith("RCLONE_")])

    def test_fusermount3_missing_83(self):
        self.save()
        which = lambda name: None if name == "fusermount3" else "/usr/bin/" + name
        self.assertEqual(self.go(which=which), 83)
        self.assertEqual(self.execs, [])
        self.assertIn("fuse3", self.err.getvalue())

    def test_check_mode_reports_dependency_message(self):
        self.save()
        self.version("rclone v1.60.1\n")
        self.assertEqual(self.go(["--check"]), 82)
        self.assertEqual(self.out.getvalue().strip(), EXIT_MESSAGES[82])

    def test_dependency_checks_come_before_keyring_and_secrets(self):
        self.save()
        self.version("rclone v1.60.1\n")
        self.assertEqual(self.go(store_factory=LockedStore), 82)
        self.store = MemoryStore()
        self.version("rclone v1.60.1\n")
        self.assertEqual(self.go(), 82)

    def test_home_unset_78(self):
        self.assertEqual(self.go(env={}), 78)

    def test_rclone_missing_81(self):
        self.save()
        self.assertEqual(self.go(which=lambda n: None), 81)

    def test_keyring_unavailable_75(self):
        self.save()
        self.assertEqual(self.go(store_factory=LockedStore), 75)

    def test_factory_raising_75(self):
        self.save()

        def factory():
            raise KeyringUnavailable("no service")

        self.assertEqual(self.go(store_factory=factory), 75)

    def test_secret_missing_79(self):
        self.save()
        for kind in SecretKind:
            self.store.set(kind, "x")
            self.store.delete(kind)
            self.assertEqual(self.go(), 79, kind)
            self.store.set(kind, "x")

    def test_non_empty_dir_80(self):
        self.save()
        os.makedirs(self.cfg.mount_dir)
        with open(os.path.join(self.cfg.mount_dir, "file"), "w"):
            pass
        self.assertEqual(self.go(), 80)
        self.assertEqual(self.execs, [])
        self.assertIn(EXIT_MESSAGES[80], self.err.getvalue())

    def test_mount_path_is_file_78(self):
        self.save()
        os.makedirs(os.path.dirname(self.cfg.mount_dir))
        with open(self.cfg.mount_dir, "w"):
            pass
        self.assertEqual(self.go(), 78)  # path validation (not_dir) runs before the mountpoint check

    def test_file_as_parent_of_mount_dir_78(self):
        os.makedirs(self.paths.home, exist_ok=True)
        with open(os.path.join(self.paths.home, "afile"), "w"):
            pass
        os.makedirs(self.paths.config_dir)
        with open(self.paths.config_file, "w") as fh:
            json.dump({"mount_dir": self.paths.home + "/afile/sub"}, fh)
        self.assertEqual(self.go(), 78)
        self.assertEqual(self.execs, [])

    def test_non_normalized_mount_dir_78(self):
        os.makedirs(self.paths.config_dir)
        with open(self.paths.config_file, "w") as fh:
            json.dump({"mount_dir": self.paths.home + "/a/../b"}, fh)
        self.assertEqual(self.go(), 78)
        self.assertEqual(self.execs, [])

    def test_read_mounts_oserror_80(self):
        self.save()

        def boom():
            raise PermissionError(13, "Permission denied")

        for args in ([], ["--check"], ["--dry-run"]):
            self.assertEqual(self.go(args, read_mounts=boom), 80, args)
        self.assertEqual(self.execs, [])

    def test_mount_dir_creation_oserror_80(self):
        self.save()
        for exc in (NotADirectoryError(20, "Not a directory"), PermissionError(13, "Permission denied")):
            with mock.patch("arch_drive.core.runner.ensure_private_dir", side_effect=exc):
                self.assertEqual(self.go(), 80)
        self.assertEqual(self.execs, [])
        self.assertIn("cannot prepare mount folder", self.err.getvalue())

    def test_cache_dir_creation_oserror_78(self):
        self.save()
        os.makedirs(self.cfg.mount_dir)  # mount dir exists: only cache/runtime creation fails
        with mock.patch("arch_drive.core.runner.ensure_private_dir", side_effect=PermissionError(13, "Permission denied")):
            self.assertEqual(self.go(), 78)
        self.assertEqual(self.execs, [])

    @unittest.skipIf(os.geteuid() == 0, "root ignores directory permissions")
    def test_unwritable_parent_end_to_end(self):
        self.save()
        parent = os.path.dirname(self.cfg.mount_dir)
        os.makedirs(parent)
        os.chmod(parent, 0o500)
        self.addCleanup(os.chmod, parent, 0o700)
        self.assertEqual(self.go(), 80)

    def test_foreign_mount_80(self):
        self.save()
        os.makedirs(self.cfg.mount_dir)
        self.mounts = [MountEntry(self.cfg.mount_dir, "ext4", "/dev/sdz1")]
        self.assertEqual(self.go(), 80)
        self.assertEqual(self.run.calls, [])  # never unmount a foreign mount

    def test_check_order_config_before_rclone_before_keyring(self):
        # nothing configured and rclone missing: config wins
        self.assertEqual(self.go(which=lambda n: None, store_factory=LockedStore), 79)
        self.save()
        self.assertEqual(self.go(which=lambda n: None, store_factory=LockedStore), 81)
        self.assertEqual(self.go(store_factory=LockedStore), 75)

    def test_usage_error(self):
        for args in (["--bogus"], ["--check", "--dry-run"], ["x"]):
            self.assertEqual(self.go(args), 2)
            self.assertIn("usage", self.err.getvalue())
        self.assertEqual(self.execs, [])


class StartTest(RunnerBase):
    def test_success_execs_with_builders(self):
        self.save()
        self.assertEqual(self.go(), 0)
        ((path, argv, env),) = self.execs
        creds = StoredCredentials(ClientCredentials(CLIENT_ID, "SUPERSECRET-CLIENT"), TOKEN_JSON)
        self.assertEqual(path, "/usr/bin/rclone")
        self.assertEqual(argv, build_mount_argv("/usr/bin/rclone", self.cfg, self.paths))
        self.assertEqual(env, build_env(self.env, creds))
        for d in (self.cfg.mount_dir, self.cfg.cache_dir, self.paths.runtime_dir):
            self.assertEqual(stat.S_IMODE(os.stat(d).st_mode), 0o700, d)
        self.assertIn("exec /usr/bin/rclone mount archdrive:", self.err.getvalue())
        self.assertTrue(self.err.getvalue().startswith("arch-drive-mount: "))
        self.assert_no_secrets()

    def test_ours_stale_is_unmounted_then_exec(self):
        self.save()
        self.mounts = [MountEntry(self.cfg.mount_dir, "fuse.rclone", "archdrive:")]
        self.deps()  # build once to prove construction has no side effects

        def read_mounts():
            return [] if self.run.calls else list(self.mounts)

        self.assertEqual(self.go(read_mounts=read_mounts), 0)
        self.assertEqual(self.run.calls, [["fusermount3", "-uz", self.cfg.mount_dir]])
        self.assertEqual(len(self.execs), 1)

    def test_ours_still_mounted_after_unmount_80(self):
        self.save()
        self.mounts = [MountEntry(self.cfg.mount_dir, "fuse.rclone", "archdrive:")]
        self.assertEqual(self.go(), 80)
        self.assertEqual(self.execs, [])

    def test_stale_socket_removed_only_if_socket(self):
        self.save()
        os.makedirs(self.paths.runtime_dir, mode=0o700)
        sock = socket.socket(socket.AF_UNIX)
        sock.bind(self.paths.rc_socket)
        sock.close()
        self.assertTrue(stat.S_ISSOCK(os.lstat(self.paths.rc_socket).st_mode))
        self.assertEqual(self.go(), 0)
        self.assertFalse(os.path.lexists(self.paths.rc_socket))

    def test_regular_file_at_socket_path_left_alone(self):
        self.save()
        os.makedirs(self.paths.runtime_dir, mode=0o700)
        with open(self.paths.rc_socket, "w") as fh:
            fh.write("keep")
        self.assertEqual(self.go(), 0)
        self.assertEqual(len(self.execs), 1)
        with open(self.paths.rc_socket) as fh:
            self.assertEqual(fh.read(), "keep")

    def test_no_runtime_dir_no_rc_flags(self):
        self.save()
        env = {k: v for k, v in self.env.items() if k != "XDG_RUNTIME_DIR"}
        self.assertEqual(self.go(env=env), 0)
        self.assertFalse([a for a in self.execs[0][1] if a.startswith("--rc")])

    def test_execve_enoent_81(self):
        self.save()

        def boom(path, argv, env):
            raise FileNotFoundError(errno.ENOENT, "No such file or directory")

        self.assertEqual(self.go(execve=boom), 81)
        self.assert_no_secrets()

    def test_execve_other_errors_are_retryable(self):
        self.save()
        for code in (errno.EAGAIN, errno.ENOMEM, errno.EACCES, errno.ENOEXEC):
            self.err.truncate(0)
            self.err.seek(0)

            def boom(path, argv, env, code=code):
                raise OSError(code, os.strerror(code))

            rc = self.go(execve=boom)
            self.assertEqual(rc, 1, errno.errorcode[code])
            self.assertNotIn(rc, (78, 79, 80, 81))
            self.assertIn(errno.errorcode[code], self.err.getvalue())
        self.assert_no_secrets()


class ModesTest(RunnerBase):
    def snapshot(self):
        return sorted(
            os.path.join(dp, n) for dp, dn, fn in os.walk(self.tmp) for n in dn + fn
        )

    def test_check_mutates_nothing(self):
        self.save()
        before = self.snapshot()
        self.assertEqual(self.go(["--check"]), 0)
        self.assertEqual(self.snapshot(), before)
        self.assertFalse(os.path.exists(self.cfg.mount_dir))
        self.assertEqual(self.execs, [])
        self.assertEqual(self.run.calls, [])
        self.assertIn("Ready", self.out.getvalue())

    def test_check_with_stale_ours_does_not_unmount(self):
        self.save()
        self.mounts = [MountEntry(self.cfg.mount_dir, "fuse.rclone", "archdrive:")]
        self.assertEqual(self.go(["--check"]), 0)
        self.assertEqual(self.run.calls, [])

    def test_check_failure_prints_message(self):
        self.assertEqual(self.go(["--check"]), 79)
        self.assertIn(EXIT_MESSAGES[79], self.out.getvalue())
        code, message = runner.check(self.deps())
        self.assertEqual((code, message), (ExitCode.NOT_CONFIGURED, EXIT_MESSAGES[79]))
        self.save()
        self.assertEqual(runner.check(self.deps()), (ExitCode.OK, "Ready"))
        self.assert_no_secrets()

    def test_dry_run(self):
        self.save()
        before = self.snapshot()
        self.assertEqual(self.go(["--dry-run"]), 0)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.execs, [])
        data = json.loads(self.out.getvalue())
        self.assertEqual(data["argv"], build_mount_argv("/usr/bin/rclone", self.cfg, self.paths))
        self.assertEqual(data["env"]["RCLONE_CONFIG_ARCHDRIVE_CLIENT_SECRET"], "<redacted>")
        self.assertEqual(data["env"]["RCLONE_CONFIG_ARCHDRIVE_TOKEN"], "<redacted>")
        self.assertEqual(data["env"]["RCLONE_CONFIG_ARCHDRIVE_TYPE"], "drive")
        self.assertEqual(list(data["env"]), sorted(data["env"]))
        self.assertTrue(all(k.startswith("RCLONE_") for k in data["env"]))
        self.assert_no_secrets()

    def test_unmount_stale_missing_config_is_zero(self):
        self.assertEqual(self.go(["--unmount-stale"]), 0)
        self.assertEqual(self.run.calls, [])
        self.assertEqual(self.err.getvalue(), "")

    def test_unmount_stale_ours_and_foreign(self):
        self.save()
        self.mounts = [MountEntry(self.cfg.mount_dir, "fuse.rclone", "archdrive:")]
        self.assertEqual(self.go(["--unmount-stale"]), 0)
        self.assertEqual(self.run.calls, [["fusermount3", "-uz", self.cfg.mount_dir]])
        self.run.calls.clear()
        self.mounts = [MountEntry(self.cfg.mount_dir, "ext4", "/dev/x")]
        self.assertEqual(self.go(["--unmount-stale"]), 0)
        self.assertEqual(self.run.calls, [])

    def test_unmount_stale_swallows_errors(self):
        self.save()

        def boom():
            raise RuntimeError("x")

        self.assertEqual(self.go(["--unmount-stale"], read_mounts=boom), 0)

    def test_no_secrets_in_any_path(self):
        self.save()
        os.makedirs(self.cfg.mount_dir)
        with open(os.path.join(self.cfg.mount_dir, "f"), "w"):
            pass
        for args, over in (([], {}), (["--check"], {}), (["--dry-run"], {}), (["--unmount-stale"], {}),
                           ([], {"store_factory": LockedStore}), ([], {"which": lambda n: None})):
            self.go(args, **over)
        self.assertEqual(self.execs, [])
        self.assert_no_secrets()


if __name__ == "__main__":
    unittest.main()
