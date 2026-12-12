"""Shared constants. Exact values are frozen in aidlc-docs/construction/plans/contracts.md."""

from __future__ import annotations

from enum import IntEnum

APP_ID = "io.github.archdrive.ArchDrive"
APP_NAME = "Arch Drive"
REMOTE_NAME = "archdrive"  # env prefix RCLONE_CONFIG_ARCHDRIVE_
REMOTE = "archdrive:"  # rclone mount source; mountinfo source field
FUSE_FSTYPE = "fuse.rclone"  # verified against rclone 1.76.0
MOUNT_UNIT = "arch-drive.service"
MONITOR_UNIT = "arch-drive-monitor.service"
BOOKMARK_LABEL = "Google Drive"
DEFAULT_MOUNT_REL = "Cloud/GoogleDrive"  # joined to $HOME
KEYRING_SCHEMA = "io.github.archdrive.ArchDrive"
KEYRING_APP_ATTR = "arch-drive"  # attribute app=<this>
OAUTH_SCOPE = "https://www.googleapis.com/auth/drive"
RC_ALLOWED_METHODS = frozenset({"core/version", "core/stats", "vfs/stats"})


class ExitCode(IntEnum):
    OK = 0
    USAGE = 2
    TEMPFAIL = 75  # keyring locked/unavailable -> systemd retries
    CONFIG_INVALID = 78  # bad/unreadable config or path validation failed
    NOT_CONFIGURED = 79  # config file missing, or any secret missing
    MOUNT_BUSY = 80  # mountpoint non-empty, not a dir, or foreign mount
    RCLONE_MISSING = 81  # rclone not on PATH
    RCLONE_TOO_OLD = 82  # rclone older than MIN_RCLONE
    FUSERMOUNT_MISSING = 83  # fusermount3 (package fuse3) not on PATH


NO_RESTART_EXIT_CODES = (78, 79, 80, 81, 82, 83)  # unit RestartPreventExitStatus
MIN_RCLONE = (1, 66, 0)  # oldest rclone whose flags and rc output Arch Drive was verified against

EXIT_MESSAGES: dict[int, str] = {  # user-facing, used by GUI + monitor
    75: "The login keyring is locked or unavailable. Unlock it; Arch Drive retries automatically.",
    78: "The Arch Drive settings are invalid. Open Arch Drive and check the mount and cache folders.",
    79: "Arch Drive is not signed in to Google. Open Arch Drive and sign in.",
    80: "The mount folder is not empty or is already used by another mount.",
    81: "rclone is not installed. Install the rclone package.",
    82: "rclone is too old. Arch Drive needs rclone 1.66 or newer. Open Arch Drive for update instructions.",
    83: "fusermount3 is missing. Install the fuse3 package.",
}
