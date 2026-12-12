import unittest

from arch_drive.core.constants import APP_ID
from arch_drive.monitor.machine import Notification, NotificationKind
from arch_drive.monitor.notify import RecordingNotifier, notify_args


class NotifyTest(unittest.TestCase):
    def test_args(self):
        n = Notification(NotificationKind.MOUNT_FAILED, "T", "B")
        a = notify_args(n, 7)
        self.assertEqual(a[:6], ("Arch Drive", 7, APP_ID, "T", "B", []))
        self.assertEqual(a[6]["desktop-entry"], APP_ID)
        self.assertIsInstance(a[6]["urgency"], int)
        self.assertEqual(a[7], -1)
        self.assertEqual(len(a), 8)

    def test_every_kind_has_urgency(self):
        for k in NotificationKind:
            notify_args(Notification(k, "t", "b"), 0)

    def test_recording(self):
        r = RecordingNotifier()
        n = Notification(NotificationKind.NETWORK_LOST, "t", "b")
        r.send(n)
        self.assertEqual(r.sent, [n])


if __name__ == "__main__":
    unittest.main()
