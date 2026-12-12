import unittest

from mountly.monitor.events import LogEventKind, classify_journal_message


class EventsTest(unittest.TestCase):
    def test_auth(self):
        for m in ('Failed to create file system: couldn\'t login: oauth2: "invalid_grant" x',
                  'oauth2: cannot fetch token: 400 Bad Request Response: {"error":"invalid_grant"}',
                  "couldn't fetch token: Token has been expired or revoked."):
            self.assertIs(classify_journal_message(m), LogEventKind.AUTH_EXPIRED)

    def test_real_rclone_shapes_at_any_level(self):
        for m in ('2026/12/12 10:00:00 ERROR : Failed to create file system: couldn\'t fetch token: invalid_grant: maybe token expired?',
                  'NOTICE: Failed to ls: couldn\'t fetch token: oauth2: cannot fetch token: 400 Bad Request\nResponse: {}',
                  'INFO  : oauth2: "invalid_grant" "Token has been expired or revoked."'):
            self.assertIs(classify_journal_message(m), LogEventKind.AUTH_EXPIRED)

    def test_ordinary(self):
        for m in ("INFO  : a/b.txt: Copied (new)", "Started Mountly", "", "INFO  : invalid_grant.txt: Copied (new)",
                  "Token has been expired or revoked.txt: Copied (new)",
                  "INFO  : oauth2 invalid_grant.txt: Copied (new)", "ERROR : oauth2 invalid_grant.txt: Failed to copy: x",
                  "INFO  : couldn't fetch token: invalid_grant.txt: Copied (new)",
                  "INFO  : couldn't fetch token: Token has been expired or revoked.txt: Copied (new)",
                  "ERROR : dir/oauth2 fetch token invalid_grant.txt: Failed to copy"):
            self.assertIsNone(classify_journal_message(m))


if __name__ == "__main__":
    unittest.main()
