"""Host requirements: a new enough rclone and fusermount3, plus distro detection for install hints."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from collections.abc import Callable, Mapping
from dataclasses import dataclass

from .constants import MIN_RCLONE, ExitCode

_VERSION_RE = re.compile(r"^rclone\s+v?(\d+)\.(\d+)(?:\.(\d+))?", re.IGNORECASE)
PROBE_TIMEOUT = 10


def parse_rclone_version(text: str | None) -> tuple[int, int, int] | None:
    """Version from the first non-empty line of ''rclone version'': 'rclone v1.60.1-DEV' -> (1, 60, 1)."""
    for line in (text or "").splitlines():
        line = line.strip()
        if not line:
            continue
        m = _VERSION_RE.match(line)
        return (int(m.group(1)), int(m.group(2)), int(m.group(3) or 0)) if m else None
    return None


def format_version(version: tuple[int, ...]) -> str:
    return ".".join(str(n) for n in version)


@dataclass(frozen=True)
class DependencyReport:
    rclone_path: str | None
    rclone_version: tuple[int, int, int] | None  # None: not installed, or the version could not be read
    fusermount3_path: str | None

    @property
    def rclone_too_old(self) -> bool:
        return self.rclone_version is not None and self.rclone_version < MIN_RCLONE

    @property
    def exit_code(self) -> ExitCode:
        if self.rclone_path is None:
            return ExitCode.RCLONE_MISSING
        if self.rclone_too_old:
            return ExitCode.RCLONE_TOO_OLD
        if self.fusermount3_path is None:
            return ExitCode.FUSERMOUNT_MISSING
        return ExitCode.OK

    @property
    def ok(self) -> bool:
        return self.exit_code is ExitCode.OK

    def problems(self) -> list[str]:
        """Every problem, user-facing (the exit code only reports the first)."""
        found = []
        if self.rclone_path is None:
            found.append("rclone is not installed.")
        elif self.rclone_too_old:
            found.append(
                f"Found rclone {format_version(self.rclone_version)}; Arch Drive needs {format_version(MIN_RCLONE)} or newer."
            )
        if self.fusermount3_path is None:
            found.append("fusermount3 is missing (it comes with the fuse3 package).")
        return found


def check_dependencies(
    which: Callable[[str], str | None] = shutil.which,
    run: Callable = subprocess.run,
    env: Mapping[str, str] | None = None,
) -> DependencyReport:
    """Look for rclone and fusermount3. An unreadable rclone version is not treated as too old."""
    rclone = which("rclone")
    version = None
    if rclone is not None:
        # RCLONE_* variables can change rclone's behaviour or output; the probe must not inherit them.
        clean_env = {k: v for k, v in (os.environ if env is None else env).items() if not k.startswith("RCLONE_")}
        try:
            proc = run(
                [rclone, "version"], capture_output=True, text=True, errors="replace", timeout=PROBE_TIMEOUT,
                check=False, stdin=subprocess.DEVNULL, env=clean_env,
            )
            version = parse_rclone_version(proc.stdout if isinstance(proc.stdout, str) else None)
        except (OSError, subprocess.SubprocessError, ValueError):  # ValueError: undecodable output
            version = None
    return DependencyReport(rclone, version, which("fusermount3"))


# ---- distro detection -------------------------------------------------------------------------

_FAMILIES = {
    "debian": {"debian", "ubuntu", "linuxmint", "pop", "raspbian", "neon", "elementary", "zorin"},
    "fedora": {"fedora", "rhel", "centos", "rocky", "almalinux", "nobara", "ol"},
    "arch": {"arch", "archlinux", "manjaro", "endeavouros", "cachyos", "garuda", "artix"},
    "suse": {"opensuse", "opensuse-tumbleweed", "opensuse-leap", "opensuse-slowroll", "suse", "sles", "sled"},
}


def read_os_release(path: str = "/etc/os-release") -> dict[str, str]:
    """KEY=value pairs of os-release (values unquoted). Missing or unreadable file gives {}."""
    info: dict[str, str] = {}
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                key, sep, value = line.strip().partition("=")
                if sep and key and not key.startswith("#"):
                    info[key] = value.strip().strip("\"'")
    except OSError:
        return {}
    return info


def distro_family(info: dict[str, str]) -> str:
    """'debian', 'fedora', 'arch', 'suse' or 'other', from ID first, then each ID_LIKE entry."""
    ids = [info.get("ID", "").lower(), *info.get("ID_LIKE", "").lower().split()]
    for ident in ids:
        for family, members in _FAMILIES.items():
            if ident in members:
                return family
    return "other"
