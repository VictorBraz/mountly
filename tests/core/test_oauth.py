import base64
import hashlib
import json
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

from arch_drive.core import oauth
from arch_drive.core.oauth import (
    AuthExpired,
    CredentialsFormatError,
    OAuthCancelled,
    OAuthDenied,
    OAuthError,
    OAuthHttpError,
    OAuthStateMismatch,
    OAuthTimeout,
    TokenSet,
)
from arch_drive.core.secret_store import ClientCredentials
from tests.fakes import FakeTransport

CLIENT = ClientCredentials("cid123.apps.googleusercontent.com", "CLIENT-SECRET-XYZ")
TOKEN_OK = (200, {"access_token": "ACCESS-AAA", "refresh_token": "REFRESH-RRR", "expires_in": 3599, "token_type": "Bearer"})
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def b64url_sha256(text: str) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(text.encode()).digest()).rstrip(b"=").decode()


class FakeBrowser:
    """Called with the auth URL; hits the loopback redirect from a thread like a real browser would."""

    def __init__(self, mutate=None, pre_paths=()):
        self.mutate = mutate or (lambda q, state: {"code": "AUTHCODE-123", "state": state})
        self.pre_paths = pre_paths
        self.url = None
        self.statuses: list[int] = []
        self.thread = None

    def __call__(self, url):
        self.url = url
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
        redirect, state = q["redirect_uri"][0], q["state"][0]

        def go():
            for p in self.pre_paths:
                try:
                    OPENER.open(redirect + p, timeout=5).read()
                except urllib.error.HTTPError as exc:
                    self.statuses.append(exc.code)
                    exc.close()
            params = self.mutate(q, state)
            if params is not None:
                try:
                    OPENER.open(redirect + "?" + urllib.parse.urlencode(params), timeout=5).read()
                except urllib.error.HTTPError as exc:  # rejected forged/mismatched requests answer 400
                    self.statuses.append(exc.code)
                    exc.close()

        self.thread = threading.Thread(target=go, daemon=True)
        self.thread.start()


class PkceTest(unittest.TestCase):
    def test_pkce(self):
        verifier, challenge = oauth.make_pkce()
        self.assertEqual(len(verifier), 64)
        self.assertEqual(challenge, b64url_sha256(verifier))
        self.assertNotIn("=", challenge)
        self.assertNotEqual(oauth.make_pkce()[0], verifier)

    def test_auth_url(self):
        url = oauth.build_auth_url("cid", "http://127.0.0.1:5/", "STATE", "CHAL")
        parts = urllib.parse.urlsplit(url)
        self.assertEqual(f"{parts.scheme}://{parts.netloc}{parts.path}", oauth.AUTH_URL)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(parts.query).items()}
        self.assertEqual(q, {
            "response_type": "code", "client_id": "cid", "redirect_uri": "http://127.0.0.1:5/",
            "scope": "https://www.googleapis.com/auth/drive", "state": "STATE", "code_challenge": "CHAL",
            "code_challenge_method": "S256", "access_type": "offline", "prompt": "consent",
        })


class LoopbackTest(unittest.TestCase):
    def run_flow(self, browser, transport=None, **kw):
        transport = transport or FakeTransport([TOKEN_OK])
        try:
            return oauth.run_loopback_flow(CLIENT, browser, transport=transport, **kw), transport
        finally:
            if browser.thread:
                browser.thread.join(5)

    def test_success(self):
        browser = FakeBrowser(pre_paths=("favicon.ico",))
        tok, transport = self.run_flow(browser, timeout=10)
        self.assertEqual(browser.statuses, [404])  # non-root path rejected, flow continued
        self.assertEqual((tok.access_token, tok.refresh_token, tok.token_type), ("ACCESS-AAA", "REFRESH-RRR", "Bearer"))
        self.assertEqual(tok.expiry.tzinfo, timezone.utc)
        self.assertGreater(tok.expiry, datetime.now(timezone.utc) + timedelta(minutes=50))
        (req,) = transport.requests
        self.assertEqual(req["url"], oauth.TOKEN_URL)
        p = req["payload"]
        self.assertEqual(p["grant_type"], "authorization_code")
        self.assertEqual(p["code"], "AUTHCODE-123")
        self.assertEqual(p["client_secret"], CLIENT.client_secret)
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(browser.url).query)
        self.assertEqual(p["redirect_uri"], q["redirect_uri"][0])
        self.assertTrue(p["redirect_uri"].startswith("http://127.0.0.1:"))
        self.assertEqual(b64url_sha256(p["code_verifier"]), q["code_challenge"][0])

    def test_state_mismatch_only_ends_in_state_mismatch_at_deadline(self):
        browser = FakeBrowser(lambda q, s: {"code": "C", "state": "WRONG"})
        with self.assertRaises(OAuthStateMismatch):
            self.run_flow(browser, timeout=0.7)

    def test_state_missing(self):
        browser = FakeBrowser(lambda q, s: {"code": "C"})
        with self.assertRaises(OAuthStateMismatch):
            self.run_flow(browser, timeout=0.7)

    def test_state_mismatch_makes_no_token_request(self):
        transport = FakeTransport([TOKEN_OK])
        with self.assertRaises(OAuthStateMismatch):
            self.run_flow(FakeBrowser(lambda q, s: {"code": "C", "state": "X"}), transport, timeout=0.7)
        self.assertEqual(transport.requests, [])

    def test_forged_request_does_not_end_flow(self):
        """A local process hitting the port with a wrong state or a fake error must not abort sign-in."""
        statuses = []

        def forge(q, s):
            redirect = q["redirect_uri"][0]
            for params in ({"error": "access_denied", "state": "FORGED"}, {"code": "EVIL", "state": "FORGED"},
                           {"error": "access_denied"}):
                try:
                    OPENER.open(redirect + "?" + urllib.parse.urlencode(params), timeout=5).read()
                except urllib.error.HTTPError as exc:
                    statuses.append(exc.code)
                    exc.close()
            return {"code": "AUTHCODE-123", "state": s}

        tok, transport = self.run_flow(FakeBrowser(forge), timeout=10)
        self.assertEqual(statuses, [400, 400, 400])
        self.assertEqual(tok.refresh_token, "REFRESH-RRR")
        self.assertEqual(transport.requests[0]["payload"]["code"], "AUTHCODE-123")

    def test_denied(self):
        browser = FakeBrowser(lambda q, s: {"error": "access_denied", "state": s})
        with self.assertRaises(OAuthDenied):
            self.run_flow(browser, timeout=10)

    def test_other_error_with_newline_not_echoed(self):
        browser = FakeBrowser(lambda q, s: {"error": "bad\nvalue", "state": s})
        with self.assertRaises(OAuthError) as cm:
            self.run_flow(browser, timeout=10)
        self.assertNotIn("bad", str(cm.exception))

    def test_other_error(self):
        browser = FakeBrowser(lambda q, s: {"error": "invalid_scope", "state": s})
        with self.assertRaises(OAuthError) as cm:
            self.run_flow(browser, timeout=10)
        self.assertNotIsInstance(cm.exception, OAuthDenied)

    def test_timeout(self):
        with self.assertRaises(OAuthTimeout):
            self.run_flow(FakeBrowser(lambda q, s: None), timeout=0.5)

    def test_cancel(self):
        cancel = threading.Event()
        threading.Timer(0.3, cancel.set).start()
        with self.assertRaises(OAuthCancelled):
            self.run_flow(FakeBrowser(lambda q, s: None), timeout=20, cancel=cancel)

    def test_no_refresh_token(self):
        transport = FakeTransport([(200, {"access_token": "A", "expires_in": 10})])
        with self.assertRaises(OAuthError) as cm:
            self.run_flow(FakeBrowser(), transport, timeout=10)
        self.assertNotIn("A\n", str(cm.exception))


class TokenEndpointTest(unittest.TestCase):
    def test_refresh_keeps_refresh_token(self):
        t = FakeTransport([(200, {"access_token": "NEW", "expires_in": 3600, "token_type": "Bearer"})])
        tok = oauth.refresh_access_token(CLIENT, "OLD-REFRESH", t)
        self.assertEqual((tok.access_token, tok.refresh_token), ("NEW", "OLD-REFRESH"))
        p = t.requests[0]["payload"]
        self.assertEqual(p["grant_type"], "refresh_token")
        self.assertEqual(p["refresh_token"], "OLD-REFRESH")

    def test_refresh_replaces_refresh_token_when_present(self):
        t = FakeTransport([(200, {"access_token": "N", "refresh_token": "ROTATED", "expires_in": 5})])
        self.assertEqual(oauth.refresh_access_token(CLIENT, "OLD", t).refresh_token, "ROTATED")

    def test_invalid_grant(self):
        body = {"error": "invalid_grant", "error_description": "Token has been expired or revoked. LEAKME"}
        t = FakeTransport([(400, body)])
        with self.assertRaises(AuthExpired) as cm:
            oauth.refresh_access_token(CLIENT, "OLD-REFRESH", t)
        self.assertEqual((cm.exception.status, cm.exception.error), (400, "invalid_grant"))
        self.assertIsInstance(cm.exception, OAuthHttpError)
        self.assertNotIn("LEAKME", str(cm.exception))

    def test_error_code_with_trailing_newline_is_dropped(self):
        for body in ({"error": "invalid_grant\n"}, {"error": "bad code"}, {"error": "x" * 65}):
            with self.assertRaises(OAuthHttpError) as cm:
                oauth.refresh_access_token(CLIENT, "R", FakeTransport([(400, body)]))
            self.assertIsNone(cm.exception.error)
            self.assertNotIsInstance(cm.exception, AuthExpired)

    def test_other_http_error(self):
        t = FakeTransport([(500, "<html>boom LEAKME</html>")])
        with self.assertRaises(OAuthHttpError) as cm:
            oauth.refresh_access_token(CLIENT, "R", t)
        self.assertNotIsInstance(cm.exception, AuthExpired)
        self.assertEqual(cm.exception.status, 500)
        self.assertIsNone(cm.exception.error)
        self.assertNotIn("LEAKME", str(cm.exception))

    def test_errors_never_leak_secrets(self):
        secrets_ = ("ACCESS-AAA", "REFRESH-RRR", "AUTHCODE-123", "CLIENT-SECRET-XYZ")
        bodies = [
            (400, {"error": "invalid_grant", "access_token": "ACCESS-AAA", "refresh_token": "REFRESH-RRR"}),
            (401, {"error": "invalid_client", "error_description": "CLIENT-SECRET-XYZ AUTHCODE-123"}),
            (200, {"access_token": "ACCESS-AAA"}),
            (200, "not json ACCESS-AAA REFRESH-RRR"),
            (200, {"error": "x", "refresh_token": "REFRESH-RRR"}),
        ]
        for status, body in bodies:
            with self.subTest(body=body):
                with self.assertRaises(OAuthError) as cm:
                    oauth.exchange_code(CLIENT, "AUTHCODE-123", "v", "http://127.0.0.1:1/", FakeTransport([(status, body)]))
                for s in secrets_:
                    self.assertNotIn(s, str(cm.exception))
                    self.assertNotIn(s, repr(cm.exception))

    def test_token_repr_hides_secrets(self):
        tok = TokenSet("ACCESS-AAA", "REFRESH-RRR", "Bearer", datetime.now(timezone.utc))
        self.assertNotIn("ACCESS-AAA", repr(tok))
        self.assertNotIn("REFRESH-RRR", repr(tok))


class ClientJsonTest(unittest.TestCase):
    def test_installed(self):
        text = json.dumps({"installed": {"client_id": CLIENT.client_id, "client_secret": CLIENT.client_secret, "x": 1}})
        self.assertEqual(oauth.parse_client_json(text), CLIENT)

    def test_web_rejected(self):
        text = json.dumps({"web": {"client_id": "a", "client_secret": "b"}})
        with self.assertRaises(CredentialsFormatError) as cm:
            oauth.parse_client_json(text)
        self.assertIn("Desktop app", str(cm.exception))

    def test_garbage(self):
        for text in ("nope", "[]", "{}", '{"installed": 3}', '{"installed": {"client_id": "a"}}'):
            with self.assertRaises(CredentialsFormatError, msg=text):
                oauth.parse_client_json(text)

    def test_validate_client(self):
        oauth.validate_client(CLIENT)
        for cid, sec in (("abc", "SECRETVAL"), (CLIENT.client_id, ""), (CLIENT.client_id, "SECRET VAL"),
                         (" " + CLIENT.client_id, "SECRETVAL"), (CLIENT.client_id, "SECRET\nVAL")):
            with self.assertRaises(CredentialsFormatError, msg=(cid, sec)) as cm:
                oauth.validate_client(ClientCredentials(cid, sec))
            self.assertNotIn(sec or "\0", str(cm.exception))


class RcloneJsonTest(unittest.TestCase):
    def test_round_trip(self):
        tok = TokenSet("A", "R", "Bearer", datetime(2026, 12, 12, 10, 0, 0, tzinfo=timezone.utc))
        text = oauth.token_to_rclone_json(tok)
        self.assertEqual(text, '{"access_token":"A","token_type":"Bearer","refresh_token":"R","expiry":"2026-12-12T10:00:00.000000Z"}')
        self.assertEqual(oauth.rclone_json_to_token(text), tok)

    def test_rclone_style_expiry(self):
        text = json.dumps({"access_token": "A", "token_type": "Bearer", "refresh_token": "R",
                           "expiry": "2026-12-12T11:00:00.123456789+01:00"})
        tok = oauth.rclone_json_to_token(text)
        self.assertEqual(tok.expiry.utcoffset(), timedelta(0))
        self.assertEqual((tok.expiry.hour, tok.expiry.minute), (10, 0))

    def test_invalid(self):
        for text in ("x", "{}", '{"access_token":"A","refresh_token":"R","expiry":"never"}', "[]"):
            with self.assertRaises(OAuthError, msg=text):
                oauth.rclone_json_to_token(text)


class AboutTest(unittest.TestCase):
    def test_parse(self):
        t = FakeTransport([(200, {"user": {"emailAddress": "me@example.com"}, "storageQuota": {"limit": "1000", "usage": "250"}})])
        about = oauth.fetch_about("ACCESS-AAA", t)
        self.assertEqual((about.email, about.quota_usage, about.quota_limit), ("me@example.com", 250, 1000))
        self.assertEqual(t.requests[0]["kind"], "get")
        self.assertEqual(t.requests[0]["url"], oauth.ABOUT_URL)
        self.assertEqual(t.requests[0]["payload"]["Authorization"], "Bearer ACCESS-AAA")

    def test_unlimited_quota(self):
        t = FakeTransport([(200, {"user": {"emailAddress": "me@example.com"}, "storageQuota": {"usage": "7"}})])
        about = oauth.fetch_about("A", t)
        self.assertIsNone(about.quota_limit)
        self.assertEqual(about.quota_usage, 7)

    def test_errors(self):
        with self.assertRaises(OAuthHttpError):
            oauth.fetch_about("A", FakeTransport([(401, {"error": {"code": 401, "message": "LEAKME"}})]))
        with self.assertRaises(OAuthError):
            oauth.fetch_about("A", FakeTransport([(200, {"storageQuota": {}})]))


if __name__ == "__main__":
    unittest.main()
