"""Classification of journal lines. Only Google's literal error codes are matched."""

from __future__ import annotations

import re
from enum import StrEnum


class LogEventKind(StrEnum):
    AUTH_EXPIRED = "auth_expired"


# rclone (1.76 binary checked) wraps refresh failures as "couldn't fetch token: %w"; the wrapped golang.org/x/oauth2
# error reads "oauth2: cannot fetch token: 400 Bad Request\nResponse: {...}", or, when the body parses,
# 'oauth2: "invalid_grant" "Token has been expired or revoked."'. The phrase is matched only where it is
# followed by the error structure, so a Drive file name that merely contains these words does not match.
_AUTH_RE = re.compile(
    r"(?:oauth2: cannot fetch token: \d{3} "
    r"|couldn't fetch token: (?:invalid_grant|Token has been expired or revoked)(?:[:\s\"]|\.(?:\s|$)|$)"
    r"|oauth2: \"invalid_grant\")"
)


def classify_journal_message(msg: str) -> LogEventKind | None:
    if _AUTH_RE.search(msg):
        return LogEventKind.AUTH_EXPIRED
    return None
