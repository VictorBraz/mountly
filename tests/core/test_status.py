import unittest

from arch_drive.core.status import STATUS_LABELS, ConnectionStatus as S, compute_status
from arch_drive.core.systemctl import UnitState


def unit(active, sub="running", load="loaded"):
    return UnitState(load, active, sub, "success", 0, None)


class StatusTest(unittest.TestCase):
    def test_table(self):
        loaded = lambda a, s="running": unit(a, s)
        cases = [
            # configured, unit, network, auth_error -> expected
            (False, loaded("active"), True, False, S.NOT_CONFIGURED),
            (False, None, True, True, S.NOT_CONFIGURED),  # not configured beats auth error
            (True, loaded("active"), True, True, S.AUTH_ERROR),
            (True, None, True, True, S.AUTH_ERROR),
            (True, None, True, False, S.DISCONNECTED),
            (True, unit("inactive", "dead", load="not-found"), True, False, S.DISCONNECTED),
            (True, unit("failed", "failed", load="not-found"), True, False, S.DISCONNECTED),
            (True, loaded("failed", "failed"), True, False, S.ERROR),
            (True, loaded("failed", "failed"), False, False, S.ERROR),
            (True, loaded("activating", "start"), True, False, S.CONNECTING),
            (True, loaded("activating", "auto-restart"), False, False, S.CONNECTING),
            (True, loaded("active"), False, False, S.OFFLINE),
            (True, loaded("active"), True, False, S.CONNECTED),
            (True, loaded("inactive", "dead"), True, False, S.DISCONNECTED),
            (True, loaded("deactivating", "stop-sigterm"), True, False, S.DISCONNECTED),
            (True, loaded("reloading"), True, False, S.DISCONNECTED),
        ]
        for configured, u, net, auth, want in cases:
            with self.subTest(configured=configured, unit=u, net=net, auth=auth):
                got = compute_status(configured=configured, unit=u, network_available=net, auth_error=auth)
                self.assertEqual(got, want)

    def test_all_statuses_reachable_and_labelled(self):
        self.assertEqual(set(STATUS_LABELS), set(S))
        self.assertEqual(STATUS_LABELS[S.CONNECTING], "Connecting…")
        self.assertEqual(STATUS_LABELS[S.NOT_CONFIGURED], "Not set up")
        self.assertEqual(STATUS_LABELS[S.AUTH_ERROR], "Sign-in expired")


if __name__ == "__main__":
    unittest.main()
