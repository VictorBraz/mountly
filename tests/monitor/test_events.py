import unittest

from arch_drive.monitor.events import LogEventKind, classify_journal_message


class EventsTest(unittest.TestCase):
    def test_auth(self):
        for m in ('Failed to create file system: couldn\'t login: oauth2: "invalid_grant" x',
                  'oauth2: cannot fetch token: 400 Bad Request Response: {"error":"invalid_grant"}',
                  "couldn't fetch token: Token has been expired or revoked."):
            self.assertIs(classify_journal_message(m), LogEventKind.AUTH_EXPIRED)

    def test_ordinary(self):
        for m in ("INFO  : a/b.txt: Copied (new)", "Started Arch Drive", "", "INFO  : invalid_grant.txt: Copied (new)",
                  "Token has been expired or revoked.txt: Copied (new)"):
            self.assertIsNone(classify_journal_message(m))


if __name__ == "__main__":
    unittest.main()
