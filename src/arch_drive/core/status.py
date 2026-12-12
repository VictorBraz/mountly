"""Single place that turns unit state + environment into the status shown to the user."""

from __future__ import annotations

from enum import StrEnum

from .systemctl import UnitState


class ConnectionStatus(StrEnum):
    NOT_CONFIGURED = "not_configured"
    DISCONNECTED = "disconnected"
    CONNECTING = "connecting"
    CONNECTED = "connected"
    OFFLINE = "offline"
    AUTH_ERROR = "auth_error"
    ERROR = "error"


STATUS_LABELS: dict[ConnectionStatus, str] = {
    ConnectionStatus.NOT_CONFIGURED: "Not set up",
    ConnectionStatus.DISCONNECTED: "Disconnected",
    ConnectionStatus.CONNECTING: "Connecting…",
    ConnectionStatus.CONNECTED: "Connected",
    ConnectionStatus.OFFLINE: "Offline",
    ConnectionStatus.AUTH_ERROR: "Sign-in expired",
    ConnectionStatus.ERROR: "Error",
}


def compute_status(
    *, configured: bool, unit: UnitState | None, network_available: bool, auth_error: bool
) -> ConnectionStatus:
    if not configured:
        return ConnectionStatus.NOT_CONFIGURED
    if auth_error:
        return ConnectionStatus.AUTH_ERROR
    if unit is None or unit.load_state != "loaded":
        return ConnectionStatus.DISCONNECTED
    if unit.active_state == "failed":
        return ConnectionStatus.ERROR
    if unit.active_state == "activating":
        return ConnectionStatus.CONNECTING
    if unit.active_state == "active":
        return ConnectionStatus.CONNECTED if network_available else ConnectionStatus.OFFLINE
    return ConnectionStatus.DISCONNECTED
