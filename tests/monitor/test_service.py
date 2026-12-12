import unittest

from arch_drive.monitor.service import ConnectedWriteGate


class GateTest(unittest.TestCase):
    def test_throttle_and_reconnect(self):
        g = ConnectedWriteGate(every=300)
        self.assertTrue(g.should_write(True, 0))
        self.assertFalse(g.should_write(True, 15))
        self.assertFalse(g.should_write(True, 299))
        self.assertTrue(g.should_write(True, 300))
        g.observe(False)  # disconnect seen by unit/network/log handlers
        self.assertTrue(g.should_write(True, 320))  # reconnect writes at once
        self.assertFalse(g.should_write(False, 400))


if __name__ == "__main__":
    unittest.main()
