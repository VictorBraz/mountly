"""Classification of journal lines. Only Google's literal error codes are matched."""

from __future__ import annotations

from enum import StrEnum


class LogEventKind(StrEnum):
    AUTH_EXPIRED = "auth_expired"


_AUTH_MARKERS = ("invalid_grant", "Token has been expired or revoked")
# Google's error code must come with the token-fetch context, so a file that happens
# to be named invalid_grant.txt in an ordinary transfer line does not match.
_TOKEN_CONTEXT = ("fetch token", "oauth2")


def classify_journal_message(msg: str) -> LogEventKind | None:
    if any(m in msg for m in _AUTH_MARKERS) and any(c in msg for c in _TOKEN_CONTEXT):
        return LogEventKind.AUTH_EXPIRED
    return None
