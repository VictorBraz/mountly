import subprocess
import unittest

from arch_drive.core.systemctl import Systemctl, SystemctlError, UnitState
from tests.fakes import FakeRun, completed

PROPS = "LoadState,ActiveState,SubState,Result,ExecMainStatus,ActiveEnterTimestamp"
SHOW = ("LoadState=loaded\nActiveState=active\nSubState=running\nActiveEnterTimestamp=@1797016800\n"
        "Result=success\nExecMainStatus=0\n")


class SystemctlTest(unittest.TestCase):
    def test_verbs(self):
        run = FakeRun()
        sc = Systemctl(run)
        sc.start()
        sc.stop()
        sc.restart("arch-drive-monitor.service")
        sc.enable("arch-drive.service", "arch-drive-monitor.service")
        sc.disable("arch-drive.service")
        sc.daemon_reload()
        self.assertEqual(run.calls, [
            ["systemctl", "--user", "start", "arch-drive.service"],
            ["systemctl", "--user", "stop", "arch-drive.service"],
            ["systemctl", "--user", "restart", "arch-drive-monitor.service"],
            ["systemctl", "--user", "enable", "arch-drive.service", "arch-drive-monitor.service"],
            ["systemctl", "--user", "disable", "arch-drive.service"],
            ["systemctl", "--user", "daemon-reload"],
        ])

    def test_is_enabled(self):
        run = FakeRun([completed(returncode=0, stdout="enabled\n"), completed(returncode=1, stdout="disabled\n")])
        sc = Systemctl(run)
        self.assertTrue(sc.is_enabled())
        self.assertFalse(sc.is_enabled())
        self.assertEqual(run.calls[0], ["systemctl", "--user", "is-enabled", "arch-drive.service"])

    def test_state_parse(self):
        run = FakeRun([completed(stdout=SHOW)])
        st = Systemctl(run).state()
        self.assertEqual(st, UnitState("loaded", "active", "running", "success", 0, 1797016800.0))
        self.assertEqual(run.calls[0], ["systemctl", "--user", "show", "--timestamp=unix", "-p", PROPS, "arch-drive.service"])

    def test_state_empty_timestamp_and_not_found(self):
        out = "LoadState=not-found\nActiveState=inactive\nSubState=dead\nActiveEnterTimestamp=\nResult=success\nExecMainStatus=0\n"
        st = Systemctl(FakeRun([completed(stdout=out)])).state("nope.service")
        self.assertEqual((st.load_state, st.active_enter_ts), ("not-found", None))

    def test_state_failed_with_exit_status(self):
        out = SHOW.replace("active\nSubState=running", "failed\nSubState=failed").replace("Result=success", "Result=exit-code").replace("ExecMainStatus=0", "ExecMainStatus=79")
        st = Systemctl(FakeRun([completed(stdout=out)])).state()
        self.assertEqual((st.active_state, st.result, st.exec_main_status), ("failed", "exit-code", 79))

    def test_state_missing_fields(self):
        st = Systemctl(FakeRun([completed(stdout="LoadState=loaded\n")])).state()
        self.assertEqual((st.exec_main_status, st.active_enter_ts), (None, None))

    def test_error_has_last_stderr_line_only(self):
        run = FakeRun([completed(returncode=1, stderr="warning: noise\nFailed to start arch-drive.service: Unit not found.\n",
                                 stdout="SECRET_ENV=hunter2\n")])
        with self.assertRaises(SystemctlError) as cm:
            Systemctl(run).start()
        msg = str(cm.exception)
        self.assertIn("start", msg)
        self.assertIn("arch-drive.service", msg)
        self.assertIn("Unit not found", msg)
        self.assertNotIn("noise", msg)
        self.assertNotIn("hunter2", msg)

    def test_runner_exceptions_wrapped(self):
        for exc in (FileNotFoundError("systemctl"), subprocess.TimeoutExpired("systemctl", 30)):
            with self.assertRaises(SystemctlError):
                Systemctl(FakeRun([exc])).start()
            with self.assertRaises(SystemctlError):
                Systemctl(FakeRun([exc])).state()

    def test_show_nonzero_raises(self):
        with self.assertRaises(SystemctlError):
            Systemctl(FakeRun([completed(returncode=1, stderr="Failed to connect to bus\n")])).state()


if __name__ == "__main__":
    unittest.main()
