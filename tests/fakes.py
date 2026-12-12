"""Test doubles shared by all unit tests. Nothing here touches the network, keyring or real HOME."""

from __future__ import annotations

import json
import os
import subprocess
from collections.abc import Callable, Mapping


def completed(argv=(), returncode: int = 0, stdout: str = "", stderr: str = "") -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(list(argv), returncode, stdout, stderr)


class FakeRun:
    """Records argv lists; returns scripted results (CompletedProcess, exception, or callable(argv))."""

    def __init__(self, results: list | None = None):
        self.calls: list[list[str]] = []
        self.kwargs: list[dict] = []
        self._results = list(results or [])

    def __call__(self, argv, *args, **kwargs):
        self.calls.append(list(argv))
        self.kwargs.append(kwargs)
        if self._results:
            result = self._results.pop(0)
            if callable(result):
                result = result(argv)
            if isinstance(result, BaseException):
                raise result
            return result
        return completed(argv)


def make_env(tmp: str) -> dict[str, str]:
    """HOME and XDG_* under tmp. tmp should be a realpath."""
    home = os.path.join(tmp, "home")
    run = os.path.join(tmp, "run")
    os.makedirs(home, mode=0o700, exist_ok=True)
    os.makedirs(run, mode=0o700, exist_ok=True)
    return {
        "HOME": home,
        "XDG_CONFIG_HOME": os.path.join(home, ".config"),
        "XDG_CACHE_HOME": os.path.join(home, ".cache"),
        "XDG_STATE_HOME": os.path.join(home, ".local", "state"),
        "XDG_RUNTIME_DIR": run,
        "PATH": "/usr/bin:/bin",
    }


class FakeTransport:
    """Scripted HttpTransport. Responses: (status, bytes|str|dict) consumed in order, or handler(kind, url, payload)."""

    def __init__(self, responses: list | None = None, handler: Callable | None = None):
        self._responses = list(responses or [])
        self._handler = handler
        self.requests: list[dict] = []

    def _next(self, kind: str, url: str, payload: Mapping[str, str]) -> tuple[int, bytes]:
        self.requests.append({"kind": kind, "url": url, "payload": dict(payload)})
        resp = self._handler(kind, url, payload) if self._handler else self._responses.pop(0)
        status, body = resp
        if isinstance(body, dict):
            body = json.dumps(body)
        if isinstance(body, str):
            body = body.encode("utf-8")
        return status, body

    def post_form(self, url: str, data: Mapping[str, str]) -> tuple[int, bytes]:
        return self._next("post", url, data)

    def get(self, url: str, headers: Mapping[str, str]) -> tuple[int, bytes]:
        return self._next("get", url, headers)
