import unittest

from arch_drive.core.constants import EXIT_MESSAGES
from arch_drive.core.rc import VfsStats
from arch_drive.core.systemctl import UnitState
from arch_drive.monitor.events import LogEventKind
from arch_drive.monitor.machine import MonitorState, NotificationKind as K


def U(active, sub="running", result="success", status=None):
    return UnitState("loaded", active, sub, result, status, None)


def V(errored):
    return VfsStats(bytes_used=0, files=1, uploads_in_progress=0, uploads_queued=0,
                    errored_files=errored, out_of_space=False)


ACTIVE = U("active")
RESTART = U("activating", "auto-restart", "exit-code", 1)
AUTH = LogEventKind.AUTH_EXPIRED


class MachineTest(unittest.TestCase):
    def setUp(self):
        self.m = MonitorState(now=lambda: 0.0)

    def kinds(self, notes):
        return [n.kind for n in notes]

    def test_restart_cycle(self):
        self.assertEqual(self.m.on_unit_state(ACTIVE), [])
        self.assertEqual(self.kinds(self.m.on_unit_state(RESTART)), [K.MOUNT_FAILED])
        self.assertEqual(self.m.on_unit_state(RESTART), [])
        self.assertEqual(self.kinds(self.m.on_unit_state(ACTIVE)), [K.MOUNT_RESTORED])
        self.assertEqual(self.m.on_unit_state(ACTIVE), [])

    def test_failed_with_status(self):
        self.m.on_unit_state(ACTIVE)
        notes = self.m.on_unit_state(U("failed", "failed", "exit-code", 79))
        self.assertEqual(notes[0].body, EXIT_MESSAGES[79])
        for _ in range(3):
            self.assertEqual(self.m.on_unit_state(U("failed", "failed", "exit-code", 79)), [])

    def test_failed_unknown_status(self):
        notes = self.m.on_unit_state(U("failed", "failed", "exit-code", 1))
        self.assertIn("retrying", notes[0].body)

    def test_startup_already_failed(self):
        self.assertEqual(len(self.m.on_unit_state(U("failed", "failed", "exit-code", 79))), 1)

    def test_user_stop(self):
        self.m.on_unit_state(ACTIVE)
        self.assertEqual(self.m.on_unit_state(U("deactivating", "stop-sigterm")), [])
        self.assertEqual(self.m.on_unit_state(U("inactive", "dead")), [])
        self.assertEqual(self.m.on_unit_state(U("activating", "start")), [])

    def test_network_inactive(self):
        self.assertEqual(self.m.on_network(False), [])
        self.assertEqual(self.m.on_network(True), [])

    def test_network_active(self):
        self.m.on_unit_state(ACTIVE)
        self.assertEqual(self.kinds(self.m.on_network(False)), [K.NETWORK_LOST])
        self.assertFalse(self.m.connected_now())
        self.assertEqual(self.m.on_network(False), [])
        self.assertEqual(self.kinds(self.m.on_network(True)), [K.MOUNT_RESTORED])
        self.assertTrue(self.m.connected_now())

    def test_upload_failed(self):
        self.assertEqual(self.m.on_vfs_stats(V(0)), [])
        n = self.m.on_vfs_stats(V(2))
        self.assertEqual(self.kinds(n), [K.UPLOAD_FAILED])
        self.assertIn("2 file(s)", n[0].body)
        self.assertEqual(self.m.on_vfs_stats(V(2)), [])
        self.assertEqual(len(self.m.on_vfs_stats(V(3))), 1)
        self.assertEqual(self.m.on_vfs_stats(V(0)), [])
        self.assertEqual(len(self.m.on_vfs_stats(V(1))), 1)

    def test_upload_rearms_after_restart(self):
        self.m.on_unit_state(ACTIVE)
        self.assertEqual(len(self.m.on_vfs_stats(V(2))), 1)
        self.m.on_unit_state(RESTART)
        self.m.on_unit_state(ACTIVE)
        self.assertEqual(len(self.m.on_vfs_stats(V(2))), 1)

    def test_auth_once_and_rearm(self):
        self.m.on_unit_state(ACTIVE)
        self.assertEqual(self.kinds(self.m.on_log(AUTH)), [K.AUTH_EXPIRED])
        self.assertEqual(self.m.on_log(AUTH), [])
        self.assertFalse(self.m.connected_now())
        self.m.on_unit_state(RESTART)
        self.m.on_unit_state(ACTIVE)
        self.assertTrue(self.m.connected_now())
        self.assertEqual(self.kinds(self.m.on_log(AUTH)), [K.AUTH_EXPIRED])

    def test_bodies_are_fixed(self):
        notes = []
        notes += self.m.on_unit_state(ACTIVE)
        notes += self.m.on_vfs_stats(V(1))
        notes += self.m.on_log(AUTH)
        notes += self.m.on_network(False)
        notes += self.m.on_unit_state(RESTART)
        self.assertGreaterEqual(len(notes), 4)
        for n in notes:
            self.assertNotRegex(n.title + n.body, r"[/\\]")


if __name__ == "__main__":
    unittest.main()
