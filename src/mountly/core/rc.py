"""Client for rclone's remote-control API over a unix socket (allowlisted read-only methods)."""

from __future__ import annotations

import http.client
import json
import socket
from dataclasses import dataclass

from .constants import RC_ALLOWED_METHODS

_MAX_BODY = 4 << 20


class RcUnavailable(Exception):
    """Socket missing, refused or timed out."""


class RcError(Exception):
    """Non-200 reply or unparseable body."""


@dataclass(frozen=True)
class VfsStats:
    bytes_used: int
    files: int
    uploads_in_progress: int
    uploads_queued: int
    errored_files: int
    out_of_space: bool


@dataclass(frozen=True)
class CoreStats:
    errors: int
    transfers: int
    bytes: int


class _UnixConnection(http.client.HTTPConnection):
    def __init__(self, socket_path: str, timeout: float):
        super().__init__("localhost", timeout=timeout)
        self._socket_path = socket_path

    def connect(self) -> None:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        try:
            sock.connect(self._socket_path)
        except BaseException:
            sock.close()
            raise
        self.sock = sock


def _int(value: object) -> int:
    return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0


class RcClient:
    def __init__(self, socket_path: str, timeout: float = 2.0):
        self.socket_path = socket_path
        self.timeout = timeout

    def call(self, method: str, params: dict | None = None) -> dict:
        if method not in RC_ALLOWED_METHODS:
            raise ValueError(f"rc method not allowed: {method}")
        body = json.dumps(params or {}).encode("utf-8")
        conn = _UnixConnection(self.socket_path, self.timeout)
        try:
            conn.request("POST", "/" + method, body, {"Content-Type": "application/json"})
            resp = conn.getresponse()
            raw = resp.read(_MAX_BODY)
            status = resp.status
        except (OSError, http.client.HTTPException) as exc:
            raise RcUnavailable(f"rc socket not reachable ({type(exc).__name__})") from None
        finally:
            conn.close()
        if status != 200:
            raise RcError(f"rc returned HTTP {status}")
        try:
            data = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise RcError("rc returned invalid JSON") from None
        if not isinstance(data, dict):
            raise RcError("rc returned an unexpected reply")
        return data

    def vfs_stats(self) -> VfsStats | None:
        try:
            disk = self.call("vfs/stats").get("diskCache")
        except (RcUnavailable, RcError):
            return None
        if not isinstance(disk, dict):
            return None
        return VfsStats(
            bytes_used=_int(disk.get("bytesUsed")),
            files=_int(disk.get("files")),
            uploads_in_progress=_int(disk.get("uploadsInProgress")),
            uploads_queued=_int(disk.get("uploadsQueued")),
            errored_files=_int(disk.get("erroredFiles")),
            out_of_space=disk.get("outOfSpace") is True,
        )

    def core_stats(self) -> CoreStats | None:
        try:
            data = self.call("core/stats")
        except (RcUnavailable, RcError):
            return None
        return CoreStats(errors=_int(data.get("errors")), transfers=_int(data.get("transfers")), bytes=_int(data.get("bytes")))
