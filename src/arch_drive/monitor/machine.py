"""Pure notification state machine. No I/O; the clock is injected."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum

from arch_drive.core.constants import EXIT_MESSAGES
from arch_drive.core.rc import VfsStats
from arch_drive.core.systemctl import UnitState

from .events import LogEventKind


class NotificationKind(StrEnum):
    AUTH_EXPIRED = "auth_expired"
    MOUNT_FAILED = "mount_failed"
    UPLOAD_FAILED = "upload_failed"
    NETWORK_LOST = "network_lost"
    MOUNT_RESTORED = "mount_restored"


@dataclass(frozen=True)
class Notification:
    kind: NotificationKind
    title: str
    body: str


_RETRYING = "The Google Drive mount stopped unexpectedly. Arch Drive is retrying."


class MonitorState:
    def __init__(self, now: Callable[[], float] = time.time):
        self._now = now
        self._unit_active = False
        self._was_active = False  # active at some point in this incident
        self._network = True
        self._failed_sent = False
        self._network_sent = False
        self._auth_sent = False
        self._auth_error = False
        self._errored = 0

    def connected_now(self) -> bool:
        return self._unit_active and self._network and not self._auth_error

    def on_unit_state(self, s: UnitState) -> list[Notification]:
        out: list[Notification] = []
        was_active_now = self._unit_active
        self._unit_active = s.active_state == "active"
        if was_active_now and not self._unit_active:
            self._auth_sent = False
            self._auth_error = False
            self._errored = 0
        if self._unit_active:
            self._was_active = True
            out += self._maybe_restored()
        elif s.active_state == "failed":
            out += self._mount_failed(s)
        elif s.active_state == "activating" and s.sub_state == "auto-restart" and self._was_active:
            out += self._mount_failed(s)
        elif s.active_state == "inactive" and s.result == "success":
            self._was_active = False
            self._failed_sent = False
            self._network_sent = False
        return out

    def on_network(self, available: bool) -> list[Notification]:
        was = self._network
        self._network = available
        if was and not available and self._unit_active and not self._network_sent:
            self._network_sent = True
            return [Notification(
                NotificationKind.NETWORK_LOST, "Google Drive is offline",
                "No network connection. Files not yet uploaded stay in the local cache.")]
        if available:
            return self._maybe_restored()
        return []

    def on_log(self, kind: LogEventKind) -> list[Notification]:
        if kind is not LogEventKind.AUTH_EXPIRED:
            return []
        self._auth_error = True
        if self._auth_sent:
            return []
        self._auth_sent = True
        return [Notification(
            NotificationKind.AUTH_EXPIRED, "Google sign-in expired",
            "Open Arch Drive and sign in again. Files not yet uploaded stay in the local cache.")]

    def on_vfs_stats(self, v: VfsStats) -> list[Notification]:
        prev, self._errored = self._errored, v.errored_files
        if v.errored_files > prev:
            return [Notification(
                NotificationKind.UPLOAD_FAILED, "Upload failed",
                f"{v.errored_files} file(s) could not be uploaded yet. "
                "They stay in the local cache and are retried.")]
        return []

    def _mount_failed(self, s: UnitState) -> list[Notification]:
        if self._failed_sent:
            return []
        self._failed_sent = True
        body = EXIT_MESSAGES.get(s.exec_main_status, _RETRYING) if s.exec_main_status is not None else _RETRYING
        return [Notification(NotificationKind.MOUNT_FAILED, "Google Drive mount failed", body)]

    def _maybe_restored(self) -> list[Notification]:
        if not (self._unit_active and self._network and (self._failed_sent or self._network_sent)):
            return []
        self._failed_sent = False
        self._network_sent = False
        return [Notification(
            NotificationKind.MOUNT_RESTORED, "Google Drive is connected", "The Google Drive mount is working again.")]
