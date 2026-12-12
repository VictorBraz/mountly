import os
import tempfile
import unittest
from dataclasses import replace

from arch_drive.core.config import default_config
from arch_drive.core.paths import default_paths
from arch_drive.core.rclone import SECRET_ENV_KEYS, build_env, build_mount_argv, find_rclone, redact_env
from arch_drive.core.secret_store import ClientCredentials, StoredCredentials
from tests import fakes

CREDS = StoredCredentials(ClientCredentials("cid.apps.googleusercontent.com", "CLIENTSECRET-9"), '{"access_token":"ACC-1"}')


class RcloneTest(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.paths = default_paths(fakes.make_env(os.path.realpath(td.name)))
        self.cfg = default_config(self.paths)

    def test_argv_exact(self):
        argv = build_mount_argv("/usr/bin/rclone", self.cfg, self.paths)
        self.assertEqual(
            argv,
            [
                "/usr/bin/rclone", "mount", "archdrive:", self.cfg.mount_dir,
                "--config", "",
                "--cache-dir=" + self.cfg.cache_dir,
                "--vfs-cache-mode=full",
                "--vfs-cache-max-size=20G",
                "--vfs-cache-max-age=168h",
                "--vfs-cache-min-free-space=5G",
                "--vfs-read-ahead=128M",
                "--buffer-size=32M",
                "--vfs-write-back=5s",
                "--dir-cache-time=24h",
                "--poll-interval=1m",
                "--transfers=4",
                "--checkers=8",
                "--drive-chunk-size=64M",
                "--drive-use-trash=true",
                "--umask=077",
                "--log-systemd",
                "--log-level=INFO",
                "--rc",
                "--rc-addr=" + self.paths.rc_socket,
            ],
        )

    def test_options_flow_through(self):
        cfg = replace(self.cfg, rclone=replace(self.cfg.rclone, transfers=2, vfs_write_back="1m", drive_chunk_size="8M"))
        argv = build_mount_argv("rclone", cfg, self.paths)
        for want in ("--transfers=2", "--vfs-write-back=1m", "--drive-chunk-size=8M"):
            self.assertIn(want, argv)

    def test_no_rc_flags_without_socket(self):
        paths = replace(self.paths, rc_socket=None, runtime_dir=None)
        argv = build_mount_argv("rclone", self.cfg, paths)
        self.assertFalse([a for a in argv if a.startswith("--rc")])
        self.assertEqual(argv[-1], "--log-level=INFO")

    def test_no_secret_in_argv(self):
        argv = build_mount_argv("rclone", self.cfg, self.paths)
        for item in argv:
            self.assertNotIn("CLIENTSECRET-9", item)
            self.assertNotIn("ACC-1", item)

    def test_env(self):
        base = {
            "PATH": "/usr/bin",
            "HOME": "/h",
            "RCLONE_DRIVE_USE_TRASH": "false",
            "RCLONE_ALLOW_OTHER": "true",
            "RCLONE_CONFIG_ARCHDRIVE_TYPE": "local",
            "RCLONE_CONFIG_PASS": "x",
        }
        env = build_env(base, CREDS)
        self.assertEqual(base["RCLONE_ALLOW_OTHER"], "true")  # input untouched
        self.assertEqual(env["PATH"], "/usr/bin")
        self.assertEqual(env["HOME"], "/h")
        self.assertEqual(sorted(k for k in env if k.startswith("RCLONE_")), [
            "RCLONE_CONFIG_ARCHDRIVE_CLIENT_ID",
            "RCLONE_CONFIG_ARCHDRIVE_CLIENT_SECRET",
            "RCLONE_CONFIG_ARCHDRIVE_SCOPE",
            "RCLONE_CONFIG_ARCHDRIVE_TOKEN",
            "RCLONE_CONFIG_ARCHDRIVE_TYPE",
        ])
        self.assertEqual(env["RCLONE_CONFIG_ARCHDRIVE_TYPE"], "drive")
        self.assertEqual(env["RCLONE_CONFIG_ARCHDRIVE_SCOPE"], "drive")
        self.assertEqual(env["RCLONE_CONFIG_ARCHDRIVE_CLIENT_ID"], CREDS.client.client_id)
        self.assertEqual(env["RCLONE_CONFIG_ARCHDRIVE_CLIENT_SECRET"], "CLIENTSECRET-9")
        self.assertEqual(env["RCLONE_CONFIG_ARCHDRIVE_TOKEN"], CREDS.token_json)

    def test_redact_env(self):
        env = build_env({}, CREDS)
        red = redact_env(env)
        for key in SECRET_ENV_KEYS:
            self.assertEqual(red[key], "<redacted>")
        self.assertEqual(red["RCLONE_CONFIG_ARCHDRIVE_TYPE"], "drive")
        self.assertNotIn("CLIENTSECRET-9", str(red))
        self.assertNotIn("ACC-1", str(red))
        self.assertEqual(env["RCLONE_CONFIG_ARCHDRIVE_CLIENT_SECRET"], "CLIENTSECRET-9")  # input untouched

    def test_find_rclone(self):
        self.assertEqual(find_rclone(lambda n: "/x/" + n), "/x/rclone")
        self.assertIsNone(find_rclone(lambda n: None))


if __name__ == "__main__":
    unittest.main()
