"""Google OAuth (installed-app loopback flow with PKCE) using only the standard library.

Error messages never contain tokens, authorization codes, client secrets or response bodies.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Protocol

from .constants import OAUTH_SCOPE
from .secret_store import ClientCredentials

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
ABOUT_URL = "https://www.googleapis.com/drive/v3/about?fields=user(emailAddress),storageQuota(limit,usage)"

_MAX_BODY = 1 << 20
_ERROR_CODE_RE = re.compile(r"[A-Za-z0-9_.-]{1,64}")  # always used with fullmatch()


class OAuthError(Exception):
    """Base error; str() is safe to show and log."""


class OAuthCancelled(OAuthError):
    pass


class OAuthDenied(OAuthError):
    pass


class OAuthStateMismatch(OAuthError):
    pass


class OAuthTimeout(OAuthError):
    pass


class OAuthHttpError(OAuthError):
    def __init__(self, status: int, error: str | None = None):
        text = f"Google returned HTTP {status}" + (f" ({error})" if error else "")
        super().__init__(text)
        self.status = status
        self.error = error


class AuthExpired(OAuthHttpError):
    """The refresh token was rejected (invalid_grant): sign in again."""


class CredentialsFormatError(OAuthError):
    pass


@dataclass(frozen=True)
class TokenSet:
    access_token: str = field(repr=False)
    refresh_token: str = field(repr=False)
    token_type: str
    expiry: datetime  # tz-aware UTC


@dataclass(frozen=True)
class About:
    email: str
    quota_usage: int | None
    quota_limit: int | None  # None = unlimited


class HttpTransport(Protocol):
    def post_form(self, url: str, data: Mapping[str, str]) -> tuple[int, bytes]: ...
    def get(self, url: str, headers: Mapping[str, str]) -> tuple[int, bytes]: ...


class UrllibTransport:
    timeout = 30.0

    def _open(self, req: urllib.request.Request) -> tuple[int, bytes]:
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return resp.status, resp.read(_MAX_BODY)
        except urllib.error.HTTPError as exc:
            try:
                return exc.code, exc.read(_MAX_BODY)
            finally:
                exc.close()
        except (urllib.error.URLError, OSError) as exc:
            raise OAuthError(f"Could not reach Google ({type(exc).__name__}).") from None

    def post_form(self, url: str, data: Mapping[str, str]) -> tuple[int, bytes]:
        body = urllib.parse.urlencode(dict(data)).encode("ascii")
        req = urllib.request.Request(
            url, data=body, method="POST", headers={"Content-Type": "application/x-www-form-urlencoded"}
        )
        return self._open(req)

    def get(self, url: str, headers: Mapping[str, str]) -> tuple[int, bytes]:
        return self._open(urllib.request.Request(url, headers=dict(headers), method="GET"))


# --- client credentials -------------------------------------------------------------------------


def parse_client_json(text: str) -> ClientCredentials:
    try:
        data = json.loads(text)
    except ValueError:
        raise CredentialsFormatError("The file is not valid JSON.") from None
    if not isinstance(data, dict):
        raise CredentialsFormatError("The file is not a Google OAuth client file.")
    if "installed" not in data:
        if "web" in data:
            raise CredentialsFormatError(
                "This is a Web application client. Create an OAuth client of type 'Desktop app' instead."
            )
        raise CredentialsFormatError("The file is not a Google OAuth client file.")
    inner = data["installed"]
    if not isinstance(inner, dict):
        raise CredentialsFormatError("The file is not a Google OAuth client file.")
    client_id, client_secret = inner.get("client_id"), inner.get("client_secret")
    if not isinstance(client_id, str) or not isinstance(client_secret, str):
        raise CredentialsFormatError("The file has no client_id or client_secret.")
    return ClientCredentials(client_id, client_secret)


def validate_client(client: ClientCredentials) -> None:
    def bad(s: str) -> bool:
        return any(c.isspace() or ord(c) < 0x20 or ord(c) == 0x7F for c in s)

    if not client.client_id.endswith(".apps.googleusercontent.com") or bad(client.client_id):
        raise CredentialsFormatError("The client ID must end with .apps.googleusercontent.com and have no spaces.")
    if not client.client_secret or bad(client.client_secret):
        raise CredentialsFormatError("The client secret is empty or contains spaces.")


# --- PKCE + auth URL ----------------------------------------------------------------------------


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def make_pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)  # 64 chars
    challenge = _b64url(hashlib.sha256(verifier.encode("ascii")).digest())
    return verifier, challenge


def build_auth_url(client_id: str, redirect_uri: str, state: str, challenge: str) -> str:
    query = urllib.parse.urlencode(
        [
            ("response_type", "code"),
            ("client_id", client_id),
            ("redirect_uri", redirect_uri),
            ("scope", OAUTH_SCOPE),
            ("state", state),
            ("code_challenge", challenge),
            ("code_challenge_method", "S256"),
            ("access_type", "offline"),
            ("prompt", "consent"),
        ]
    )
    return f"{AUTH_URL}?{query}"


# --- loopback server ----------------------------------------------------------------------------

_PAGE = (
    "<!doctype html><html><head><meta charset=\"utf-8\"><title>Arch Drive</title></head>"
    "<body style=\"font-family:sans-serif;margin:3em\"><h2>Arch Drive</h2><p>{msg}</p></body></html>"
)


class _CallbackHandler(BaseHTTPRequestHandler):
    timeout = 5  # drop idle speculative browser connections instead of blocking the loop
    protocol_version = "HTTP/1.0"

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002 - silence: URLs carry the code
        pass

    def _reply(self, status: int, message: str) -> None:
        body = _PAGE.format(msg=message).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlsplit(self.path)
        if parsed.path != "/":
            self._reply(404, "Not found.")
            return
        query = urllib.parse.parse_qs(parsed.query)
        if "code" not in query and "error" not in query:
            self._reply(400, "Missing parameters.")
            return
        received = query.get("state", [""])[0]
        expected = self.server.expected_state  # type: ignore[attr-defined]
        if not hmac.compare_digest(received.encode("utf-8"), expected.encode("utf-8")):
            # Any local process can hit this port: a request with the wrong state must not end the flow.
            self.server.mismatches += 1  # type: ignore[attr-defined]
            self._reply(400, "This sign-in response does not belong to this request.")
            return
        self.server.callback = {k: v[0] for k, v in query.items() if v}  # type: ignore[attr-defined]
        if "error" in query:
            self._reply(200, "Sign-in was not completed. You can close this tab.")
        else:
            self._reply(200, "You can close this tab and return to Arch Drive.")


def _wait_for_callback(
    server: HTTPServer, state: str, deadline: float, cancel: threading.Event | None
) -> dict[str, str]:
    """Serve until one callback whose state matches. Requests with another state get 400 and are ignored."""
    server.timeout = 0.2
    server.expected_state = state  # type: ignore[attr-defined]
    server.callback = None  # type: ignore[attr-defined]
    server.mismatches = 0  # type: ignore[attr-defined]
    while True:
        if cancel is not None and cancel.is_set():
            raise OAuthCancelled("Sign-in was cancelled.")
        if time.monotonic() >= deadline:
            if server.mismatches:  # type: ignore[attr-defined]
                raise OAuthStateMismatch("Only sign-in responses that did not match this request were received.")
            raise OAuthTimeout("Sign-in timed out.")
        server.handle_request()
        if server.callback is not None:  # type: ignore[attr-defined]
            return server.callback  # type: ignore[attr-defined]


def run_loopback_flow(
    client: ClientCredentials,
    open_browser: Callable[[str], None],
    *,
    transport: HttpTransport | None = None,
    timeout: float = 300.0,
    cancel: threading.Event | None = None,
) -> TokenSet:
    transport = transport or UrllibTransport()
    verifier, challenge = make_pkce()
    state = secrets.token_urlsafe(32)
    deadline = time.monotonic() + timeout
    server = HTTPServer(("127.0.0.1", 0), _CallbackHandler)
    try:
        redirect_uri = f"http://127.0.0.1:{server.server_address[1]}/"
        open_browser(build_auth_url(client.client_id, redirect_uri, state, challenge))
        callback = _wait_for_callback(server, state, deadline, cancel)
    finally:
        server.server_close()
    error = callback.get("error")
    if error is not None:
        if error == "access_denied":
            raise OAuthDenied("Access was denied.")
        raise OAuthError("Google reported an error during sign-in" + (f" ({error})." if _ERROR_CODE_RE.fullmatch(error) else "."))
    code = callback.get("code")
    if not code:
        raise OAuthError("The sign-in response contained no authorization code.")
    return exchange_code(client, code, verifier, redirect_uri, transport)


# --- token endpoint -----------------------------------------------------------------------------


def _json_body(body: bytes) -> dict:
    try:
        data = json.loads(body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _raise_http(status: int, body: bytes) -> None:
    error = _json_body(body).get("error")
    error = error if isinstance(error, str) and _ERROR_CODE_RE.fullmatch(error) else None
    if error == "invalid_grant":
        raise AuthExpired(status, error)
    raise OAuthHttpError(status, error)


def _token_from_response(body: bytes, fallback_refresh: str | None) -> TokenSet:
    data = _json_body(body)
    access = data.get("access_token")
    refresh = data.get("refresh_token") or fallback_refresh
    if not isinstance(access, str) or not access:
        raise OAuthError("Google's response contained no access token.")
    if not isinstance(refresh, str) or not refresh:
        raise OAuthError(
            "Google did not return a refresh token. Remove Arch Drive from your Google account's "
            "third-party access list and sign in again."
        )
    expires_in = data.get("expires_in", 3600)
    if isinstance(expires_in, bool) or not isinstance(expires_in, (int, float)):
        expires_in = 3600
    token_type = data.get("token_type")
    return TokenSet(
        access_token=access,
        refresh_token=refresh,
        token_type=token_type if isinstance(token_type, str) and token_type else "Bearer",
        expiry=datetime.now(timezone.utc) + timedelta(seconds=expires_in),
    )


def exchange_code(
    client: ClientCredentials, code: str, verifier: str, redirect_uri: str, transport: HttpTransport
) -> TokenSet:
    status, body = transport.post_form(
        TOKEN_URL,
        {
            "grant_type": "authorization_code",
            "code": code,
            "client_id": client.client_id,
            "client_secret": client.client_secret,
            "redirect_uri": redirect_uri,
            "code_verifier": verifier,
        },
    )
    if status != 200:
        _raise_http(status, body)
    return _token_from_response(body, None)


def refresh_access_token(
    client: ClientCredentials, refresh_token: str, transport: HttpTransport | None = None
) -> TokenSet:
    transport = transport or UrllibTransport()
    status, body = transport.post_form(
        TOKEN_URL,
        {
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "client_id": client.client_id,
            "client_secret": client.client_secret,
        },
    )
    if status != 200:
        _raise_http(status, body)
    return _token_from_response(body, refresh_token)


def _int_or_none(value: object) -> int | None:
    try:
        return int(value)  # Drive returns quota numbers as strings
    except (TypeError, ValueError):
        return None


def fetch_about(access_token: str, transport: HttpTransport | None = None) -> About:
    transport = transport or UrllibTransport()
    status, body = transport.get(ABOUT_URL, {"Authorization": f"Bearer {access_token}"})
    if status != 200:
        _raise_http(status, body)
    data = _json_body(body)
    user = data.get("user")
    email = user.get("emailAddress") if isinstance(user, dict) else None
    if not isinstance(email, str) or not email:
        raise OAuthError("Google's response contained no account email.")
    quota = data.get("storageQuota")
    quota = quota if isinstance(quota, dict) else {}
    return About(email=email, quota_usage=_int_or_none(quota.get("usage")), quota_limit=_int_or_none(quota.get("limit")))


# --- rclone token JSON --------------------------------------------------------------------------


def token_to_rclone_json(tok: TokenSet) -> str:
    expiry = tok.expiry.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    return json.dumps(
        {
            "access_token": tok.access_token,
            "token_type": tok.token_type or "Bearer",
            "refresh_token": tok.refresh_token,
            "expiry": expiry,
        },
        separators=(",", ":"),
    )


def rclone_json_to_token(text: str) -> TokenSet:
    try:
        data = json.loads(text)
        expiry = datetime.fromisoformat(data["expiry"])
        if expiry.tzinfo is None:
            expiry = expiry.replace(tzinfo=timezone.utc)
        access, refresh = data["access_token"], data["refresh_token"]
        token_type = data.get("token_type") or "Bearer"
        if not isinstance(access, str) or not isinstance(refresh, str) or not isinstance(token_type, str):
            raise TypeError
    except (ValueError, KeyError, TypeError, AttributeError):
        raise OAuthError("The stored Google token is not valid.") from None
    return TokenSet(access, refresh, token_type, expiry.astimezone(timezone.utc))
