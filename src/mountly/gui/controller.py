"""GUI-independent application logic. No gi imports; every side effect is injected via Services.

Methods block (disk, keyring, systemctl, network). The GUI must call them off the main loop
(see async_util.run_async), except config(), which only reads one small file.
"""

from __future__ import annotations

import dataclasses
import json
import os
import platform
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from mountly.core import runner
from mountly.core.bookmarks import add_bookmark, remove_bookmark
from mountly.core.cache import (
    CacheBusy,
    CachedFile,
    CacheError,
    CacheUnsafe,
    CacheUsage,
    DirtyCache,
    cache_usage,
    clear_cache,
    dirty_files,
    list_cached_files,
)
from mountly.core.config import (
    Config,
    ConfigError,
    ConfigMissing,
    default_config,
    load_config,
    save_config,
    validate_config,
)
from mountly.core.deps import DependencyReport, check_dependencies, distro_family, read_os_release
from mountly.core.fsutil import atomic_write, ensure_private_dir
from mountly.core.constants import EXIT_MESSAGES, MONITOR_UNIT, MOUNT_UNIT, ExitCode
from mountly.core.legacy import MigrationResult, migrate_legacy
from mountly.core.mountinfo import MountEntry, is_mounted, read_mounts
from mountly.core.oauth import (
    About,
    AuthExpired,
    CredentialsFormatError,
    HttpTransport,
    OAuthCancelled,
    OAuthError,
    fetch_about,
    parse_client_json,
    refresh_access_token,
    rclone_json_to_token,
    run_loopback_flow,
    token_to_rclone_json,
    validate_client,
)
from mountly.core.paths import AppPaths, PathError
from mountly.core.rc import RcClient, VfsStats
from mountly.core.secret_store import (
    ClientCredentials,
    KeyringUnavailable,
    SecretKind,
    SecretStore,
    clear_all,
    load_client,
    load_credentials,
    save_client,
    save_token,
)
from mountly.core.state import clear_auth_error_if_not_after, load_state, update_state
from mountly.core.status import STATUS_LABELS, ConnectionStatus, compute_status
from mountly.core.systemctl import Systemctl, SystemctlError, UnitState

PENDING_SIGNIN_TTL = 300.0  # how long a verified sign-in waits for the user to confirm an account switch
QUOTA_TTL = 600.0
CACHE_USAGE_TTL = 30.0
OWNER_FILE = "owner.json"  # in the cache dir, outside vfs/ and vfsMeta/ (so Clear Cache keeps it)
ACTIVE_STATES = ("active", "activating", "reloading", "deactivating")


class ConnectError(Exception):
    """Connect/automount cannot proceed; str() is user-facing."""


class AccountMismatch(Exception):
    """The browser sign-in returned a different account than the saved one; needs explicit confirmation."""

    def __init__(self, current: str, new: str):
        super().__init__(f"Switch from {current} to {new}?")
        self.current = current
        self.new = new


class UnknownCacheOwner(DirtyCache):
    """Pending uploads exist but the account they belong to is not recorded."""

    def __init__(self, count: int, folder: str):
        super().__init__(count)
        self.folder = folder


@dataclass
class Services:
    paths: AppPaths
    store: SecretStore
    systemctl: Systemctl
    transport: HttpTransport | None = None
    read_mounts: Callable[[], list[MountEntry]] = read_mounts
    runner_check: Callable[[], tuple[ExitCode, str]] = runner.check
    rc_factory: Callable[[str], RcClient] = RcClient
    now: Callable[[], float] = time.time
    check_dependencies: Callable[[], DependencyReport] = check_dependencies
    os_release: Callable[[], dict[str, str]] = read_os_release
    machine: Callable[[], str] = platform.machine
    legacy_store: SecretStore | None = None  # keyring of the pre-rename install; None skips that step


@dataclass(frozen=True)
class DashboardSnapshot:
    status: ConnectionStatus
    status_label: str
    email: str | None
    mount_dir: str
    mounted: bool
    cache: CacheUsage | None
    vfs: VfsStats | None
    quota_usage: int | None
    quota_limit: int | None
    last_connected_at: float | None
    error_message: str | None


@dataclass(frozen=True)
class FixStep:
    title: str
    command: str | None = None  # shown for copying; the app never runs it
    note: str | None = None


@dataclass(frozen=True)
class DependencyStatus:
    report: DependencyReport
    family: str
    problems: list[str]
    steps: list[FixStep]

    @property
    def ok(self) -> bool:
        return self.report.ok


@dataclass(frozen=True)
class SaveResult:
    needs_restart: bool


@dataclass
class _Cached:
    value: object = None
    at: float = field(default=float("-inf"))


class AppController:
    def __init__(self, services: Services):
        self.s = services
        self._lock = threading.Lock()
        self._about = _Cached()
        self._cache_usage = _Cached()
        self._pending_signin: tuple[object, About, float] | None = None  # memory only, never logged or written
        self._configured: bool | None = None  # set by explicit actions; snapshot never re-reads the keyring

    def migrate_legacy(self) -> MigrationResult:
        """One-time move from the old app name. Blocking: call from a worker thread."""
        return migrate_legacy(
            self.s.paths, store=self.s.store, legacy_store=self.s.legacy_store,
            systemctl=self.s.systemctl, mounts=self.s.read_mounts,
        )

    # ---- setup state -------------------------------------------------------------------------

    def is_configured(self) -> bool:
        ok = os.path.exists(self.s.paths.config_file) and load_credentials(self.s.store) is not None
        self._remember_configured(ok)
        return ok

    def config(self) -> Config:
        """For display only: unreadable settings fall back to defaults. Anything that writes uses _config_strict."""
        try:
            return load_config(self.s.paths)
        except ConfigError:  # includes ConfigMissing
            return default_config(self.s.paths)

    def _config_strict(self) -> Config:
        """The saved config, or defaults if none exists yet. Unreadable settings raise instead of being overwritten."""
        try:
            return load_config(self.s.paths)
        except ConfigMissing:
            return default_config(self.s.paths)
        except ConfigError as exc:
            raise ConfigError(
                f"{exc} Fix or remove {self.s.paths.config_file} and try again.", getattr(exc, "field", None)
            ) from exc

    def client_id(self) -> str | None:
        client = load_client(self.s.store)
        return client.client_id if client else None

    def import_client_json(self, text: str) -> ClientCredentials:
        client = parse_client_json(text)
        validate_client(client)
        return client

    def set_client(self, client: ClientCredentials) -> None:
        validate_client(client)
        save_client(self.s.store, client)
        self.s.store.delete(SecretKind.TOKEN)  # a token is bound to the client that issued it
        self._remember_configured(False)
        with self._lock:
            self._about = _Cached()

    def sign_in(self, open_browser: Callable[[str], None], cancel: threading.Event) -> str:
        client = load_client(self.s.store)
        if client is None:
            raise OAuthError("Enter your Google credentials first.")
        tok = run_loopback_flow(client, open_browser, transport=self.s.transport, cancel=cancel)
        about = fetch_about(tok.access_token, self.s.transport)
        with self._lock:
            self._pending_signin = None
        cfg = self._config_strict()
        self._check_pending_uploads(cfg.cache_dir, self._cache_owner(cfg), about.email)
        if cfg.account_email and cfg.account_email != about.email:
            with self._lock:
                self._pending_signin = (tok, about, self.s.now())
            raise AccountMismatch(cfg.account_email, about.email)
        return self._commit_sign_in(tok, about)

    def confirm_account_switch(self) -> str:
        """Save the sign-in that raised AccountMismatch. The cache checks run again, so no path skips them."""
        with self._lock:
            pending, self._pending_signin = self._pending_signin, None
        if pending is None or self.s.now() - pending[2] > PENDING_SIGNIN_TTL:
            raise OAuthError("The sign-in expired. Sign in again.")
        return self._commit_sign_in(pending[0], pending[1])  # type: ignore[arg-type]

    def _commit_sign_in(self, tok, about: About) -> str:
        cfg = self._config_strict()
        self._check_pending_uploads(cfg.cache_dir, self._cache_owner(cfg), about.email)
        self._write_cache_owner(cfg.cache_dir, about.email)
        save_token(self.s.store, token_to_rclone_json(tok))
        save_config(self.s.paths, dataclasses.replace(cfg, account_email=about.email))
        update_state(self.s.paths, auth_error_at=None)
        self._remember_configured(True)
        with self._lock:
            self._about = _Cached(about, self.s.now())
        return about.email

    # ---- mount lifecycle ---------------------------------------------------------------------

    def connect(self) -> None:
        if not os.path.exists(self.s.paths.config_file):
            save_config(self.s.paths, default_config(self.s.paths))
        code, msg = self.s.runner_check()
        if code != ExitCode.OK:
            raise ConnectError(msg)
        if self.s.systemctl.state().load_state == "not-found":
            self.s.systemctl.daemon_reload()
            if self.s.systemctl.state().load_state == "not-found":
                raise ConnectError("The Mountly service is not installed. See INSTALL.md.")
        add_bookmark(self.s.paths.gtk_bookmarks, self._config_strict().mount_dir)
        self.s.systemctl.start()

    def dependency_status(self) -> DependencyStatus:
        report = self.s.check_dependencies()
        family = distro_family(self.s.os_release())
        return DependencyStatus(report, family, report.problems(), fix_steps(report, family, self.s.machine()))

    def mount_active(self) -> bool:
        return self.s.systemctl.state().active_state in ACTIVE_STATES

    def pending_uploads(self) -> int:
        """Uploads not finished yet: from rclone while it answers, else dirty files in the cache."""
        vfs = self._vfs_stats()
        if vfs is not None:
            return vfs.uploads_queued + vfs.uploads_in_progress
        return len(dirty_files(self.config().cache_dir))

    def disconnect(self) -> int:
        pending = self.pending_uploads()
        self.s.systemctl.stop()
        return pending

    def restart_mount(self) -> None:
        self.s.systemctl.restart()

    def set_automount(self, on: bool) -> None:
        if on:
            if not self.is_configured():
                raise ConnectError("Sign in to Google first.")
            self.s.systemctl.enable(MOUNT_UNIT, MONITOR_UNIT)
        else:
            self.s.systemctl.disable(MOUNT_UNIT, MONITOR_UNIT)

    def automount_enabled(self) -> bool:
        return self.s.systemctl.is_enabled(MOUNT_UNIT)

    # ---- settings ----------------------------------------------------------------------------

    def save_settings(self, new: Config) -> SaveResult:
        old = self._config_strict()
        validate_config(new, self.s.paths)
        account = old.account_email
        if new.cache_dir != old.cache_dir:
            pending = dirty_files(old.cache_dir)
            if pending:
                raise DirtyCache(len(pending))
            self._check_cache_adoptable(new.cache_dir, account)
        save_config(self.s.paths, new)
        if new.cache_dir != old.cache_dir and account:  # no saved account: sign-in stamps the owner later
            self._write_cache_owner(new.cache_dir, account)
        if new.mount_dir != old.mount_dir:
            remove_bookmark(self.s.paths.gtk_bookmarks, old.mount_dir)
            add_bookmark(self.s.paths.gtk_bookmarks, new.mount_dir)
        unit = self._unit_state()
        return SaveResult(needs_restart=new != old and unit is not None and unit.active_state in ACTIVE_STATES)

    def clear_cache(self) -> None:
        cfg = self._config_strict()
        cache_dir = cfg.cache_dir
        unit = self._unit_state()
        if unit is None:
            raise CacheBusy("Cannot tell whether Google Drive is connected, so the cache was not cleared.")
        if is_mounted(cfg.mount_dir, self.s.read_mounts()):
            raise CacheBusy("Google Drive is still mounted, so the cache was not cleared.")
        clear_cache(cache_dir, unit_active=unit.active_state in ACTIVE_STATES)

    def remove_account(self) -> None:
        try:
            cfg: Config | None = self._config_strict()
        except ConfigError:
            cfg = None  # unreadable settings are left untouched; the credentials are still removed
        if self._unit_loaded():
            self.s.systemctl.stop()
            self.s.systemctl.disable(MOUNT_UNIT, MONITOR_UNIT)
        clear_all(self.s.store)
        with self._lock:
            self._pending_signin = None
        if cfg is not None:
            if os.path.exists(self.s.paths.config_file):
                save_config(self.s.paths, dataclasses.replace(cfg, account_email=None))
            remove_bookmark(self.s.paths.gtk_bookmarks, cfg.mount_dir)
        self._remember_configured(False)
        with self._lock:
            self._about = _Cached()

    # ---- dashboard ---------------------------------------------------------------------------

    def snapshot(self, network_available: bool) -> DashboardSnapshot:
        cfg = self.config()
        configured = self._configured_cached()
        unit = self._unit_state()
        st = load_state(self.s.paths)
        status = compute_status(
            configured=configured, unit=unit, network_available=network_available,
            auth_error=st.auth_error_at is not None,
        )
        mounted = is_mounted(cfg.mount_dir, self.s.read_mounts())
        vfs = self._vfs_stats() if mounted else None
        cache = CacheUsage(vfs.bytes_used, vfs.files) if vfs else self._cache_usage_cached(cfg.cache_dir)
        with self._lock:
            about: About | None = self._about.value  # type: ignore[assignment]
        return DashboardSnapshot(
            status=status,
            status_label=STATUS_LABELS[status],
            email=cfg.account_email,
            mount_dir=cfg.mount_dir,
            mounted=mounted,
            cache=cache,
            vfs=vfs,
            quota_usage=about.quota_usage if about else None,
            quota_limit=about.quota_limit if about else None,
            last_connected_at=st.last_connected_at,
            error_message=self._error_message(status, unit),
        )

    def quota(self) -> About | None:
        now = self.s.now()  # also marks the start of this check, for clearing auth_error_at
        with self._lock:
            if self._about.value is not None and now - self._about.at < QUOTA_TTL:
                return self._about.value  # type: ignore[return-value]
        creds = load_credentials(self.s.store)
        if creds is None:
            return None
        try:
            tok = refresh_access_token(
                creds.client, rclone_json_to_token(creds.token_json).refresh_token, self.s.transport
            )
            about = fetch_about(tok.access_token, self.s.transport)
        except AuthExpired:
            update_state(self.s.paths, auth_error_at=now)
            return None
        clear_auth_error_if_not_after(self.s.paths, now)  # a working refresh proves the sign-in; keep a fresher flag
        with self._lock:
            self._about = _Cached(about, now)
        return about

    def cached_files(self) -> list[CachedFile]:
        return list_cached_files(self.config().cache_dir, 50)

    # ---- helpers -----------------------------------------------------------------------------

    @staticmethod
    def _owner_file(cache_dir: str) -> str | None:
        try:
            with open(os.path.join(cache_dir, OWNER_FILE), encoding="utf-8") as fh:
                email = json.load(fh).get("account_email")
            if isinstance(email, str) and email:
                return email
        except (OSError, ValueError, AttributeError):
            pass
        return None

    def _cache_owner(self, cfg: Config) -> str | None:
        """Account that last signed in with this cache: owner file, else the saved account (older caches)."""
        return self._owner_file(cfg.cache_dir) or cfg.account_email

    @staticmethod
    def _check_pending_uploads(cache_dir: str, owner: str | None, account: str | None) -> None:
        """Pending uploads belong to the account that wrote them; never let another account adopt them."""
        if owner is not None and owner == account:
            return
        pending = dirty_files(cache_dir)
        if pending and owner is None:
            raise UnknownCacheOwner(len(pending), os.path.join(cache_dir, "vfsMeta"))
        if pending:
            raise DirtyCache(len(pending))

    def _check_cache_adoptable(self, cache_dir: str, account: str | None) -> None:
        """A cache dir switched to must not hand another account's pending uploads or ownership to `account`."""
        owner = self._owner_file(cache_dir)
        self._check_pending_uploads(cache_dir, owner, account)
        if account and owner is not None and owner != account:
            raise ConfigError(
                f"That cache folder belongs to {owner}. Choose another folder or sign in as that account first.",
                "cache_dir",
            )

    @staticmethod
    def _write_cache_owner(cache_dir: str, email: str) -> None:
        ensure_private_dir(cache_dir)
        atomic_write(os.path.join(cache_dir, OWNER_FILE), json.dumps({"account_email": email}))

    def _unit_state(self) -> UnitState | None:
        try:
            return self.s.systemctl.state()
        except SystemctlError:
            return None

    def _unit_loaded(self) -> bool:
        unit = self._unit_state()
        return unit is None or unit.load_state == "loaded"  # unknown: try to stop; a failure surfaces to the user

    def _vfs_stats(self) -> VfsStats | None:
        socket_path = self.s.paths.rc_socket
        if socket_path is None:
            return None
        return self.s.rc_factory(socket_path).vfs_stats()

    def _remember_configured(self, value: bool) -> None:
        with self._lock:
            self._configured = value

    def _configured_cached(self) -> bool:
        """Dashboard polling must not touch the keyring: a locked keyring would prompt every time."""
        with self._lock:
            known = self._configured
        if known is not None:
            return known
        try:
            return self.is_configured()
        except KeyringUnavailable:
            guess = os.path.exists(self.s.paths.config_file)
            self._remember_configured(guess)
            return guess

    def _cache_usage_cached(self, cache_dir: str) -> CacheUsage:
        now = self.s.now()
        with self._lock:
            if now - self._cache_usage.at < CACHE_USAGE_TTL and self._cache_usage.value[0] == cache_dir:  # type: ignore[index]
                return self._cache_usage.value[1]  # type: ignore[index]
        usage = cache_usage(cache_dir)
        with self._lock:
            self._cache_usage = _Cached((cache_dir, usage), now)
        return usage

    @staticmethod
    def _error_message(status: ConnectionStatus, unit: UnitState | None) -> str | None:
        if status == ConnectionStatus.AUTH_ERROR:
            return "Google sign-in expired. Sign in again in Settings."
        if unit is None:
            return None
        failing = unit.active_state == "failed" or unit.sub_state == "auto-restart"
        if not failing:
            return None
        code = unit.exec_main_status
        if code in EXIT_MESSAGES:
            return EXIT_MESSAGES[code]
        if status == ConnectionStatus.ERROR:
            return "The mount stopped unexpectedly. Check: journalctl --user -u mountly.service"
        return None


# ---- pure helpers shared with the widgets ----------------------------------------------------

RCLONE_INSTALLER = "sudo -v ; curl https://rclone.org/install.sh | sudo bash"
REPO_INSTALL = {
    "fedora": "sudo dnf install rclone fuse3",
    "arch": "sudo pacman -S rclone fuse3",
    "suse": "sudo zypper install rclone fuse3",
}
FUSE_INSTALL = {
    "debian": "sudo apt install fuse3",
    "fedora": "sudo dnf install fuse3",
    "arch": "sudo pacman -S fuse3",
    "suse": "sudo zypper install fuse3",
}
# platform.machine() -> architecture name in rclone's .deb file names
DEB_ARCH = {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64", "armv7l": "arm", "armv6l": "arm"}
DISTRO_NAMES = {"debian": "Ubuntu / Debian", "fedora": "Fedora", "arch": "Arch Linux", "suse": "openSUSE"}


def rclone_deb_command(machine: str) -> str | None:
    arch = DEB_ARCH.get(machine.lower())
    if arch is None:
        return None
    deb = f"rclone-current-linux-{arch}.deb"
    return f"cd /tmp && curl -LO https://downloads.rclone.org/{deb} && sudo apt install ./{deb}"


def fix_steps(report: DependencyReport, family: str, machine: str = "") -> list[FixStep]:
    """Install instructions for what is wrong, the user's distribution first. Commands are only displayed."""
    rclone_bad = report.rclone_path is None or report.rclone_too_old
    fuse_bad = report.fusermount3_path is None
    steps: list[FixStep] = []
    installer = FixStep(
        "Install the current rclone with the official installer", RCLONE_INSTALLER,
        "Works on any distribution and installs the latest rclone.",
    )
    if rclone_bad:
        deb_command = rclone_deb_command(machine or platform.machine()) if family == "debian" else None
        if deb_command:
            # The .deb keeps /usr/bin/rclone owned by dpkg; the install script would overwrite it behind apt's back.
            steps.append(FixStep(
                "Install the current rclone from the official .deb", deb_command,
                "The rclone in Ubuntu and Debian packages is too old. Installing the .deb lets apt keep track of it.",
            ))
        elif family == "debian":
            steps.append(dataclasses.replace(installer, note="The rclone in Ubuntu and Debian packages is too old."))
        elif family in REPO_INSTALL:
            steps.append(FixStep(f"Install from the {DISTRO_NAMES[family]} packages", REPO_INSTALL[family]))
            steps.append(dataclasses.replace(installer, note="Use this if the packaged rclone is still older than 1.66."))
        else:
            steps.append(installer)
    if fuse_bad and not (rclone_bad and family in REPO_INSTALL):
        if family in FUSE_INSTALL:
            steps.append(FixStep("Install fuse3", FUSE_INSTALL[family]))
        else:
            steps.extend(FixStep(f"Install fuse3 on {DISTRO_NAMES[f]}", cmd) for f, cmd in FUSE_INSTALL.items())
    return steps


def describe_error(exc: BaseException) -> str:
    """User-facing text for any controller failure. Never includes secrets."""
    if isinstance(exc, OAuthCancelled):
        return "Sign-in cancelled."
    if isinstance(exc, AccountMismatch):
        return f"Signed in as {exc.new}, but this app was set up with {exc.current}."
    if isinstance(exc, UnknownCacheOwner):
        return (
            f"{exc.count} file(s) in the cache are waiting to upload, but Mountly cannot tell which Google account "
            f"they belong to. Look in {exc.folder} to see them, then sign in as the same account they came from."
        )
    if isinstance(exc, DirtyCache):
        return f"{exc.count} file(s) are still waiting to upload. Connect and let uploads finish first."
    if isinstance(exc, CacheBusy):
        return "Disconnect Google Drive before clearing the cache."
    if isinstance(exc, CacheUnsafe):
        return "The cache folder contains something unexpected, so nothing was deleted."
    if isinstance(exc, KeyringUnavailable):
        return EXIT_MESSAGES[75]
    if isinstance(exc, (ConfigError, PathError, ConnectError, SystemctlError, CredentialsFormatError, OAuthError, CacheError)):
        return str(exc) or exc.__class__.__name__
    if isinstance(exc, OSError):
        return f"File error: {exc.strerror or exc.__class__.__name__}"
    return f"Unexpected error ({exc.__class__.__name__})."


def format_bytes(n: int | None) -> str:
    if n is None:
        return "Unknown"
    size = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1000 or unit == "TB":
            return f"{int(size)} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1000


def format_quota(usage: int | None, limit: int | None) -> str:
    if usage is None:
        return "Unknown"
    if limit is None:
        return f"{format_bytes(usage)} used (unlimited)"
    return f"{format_bytes(usage)} of {format_bytes(limit)} used"


def format_relative_time(ts: float | None, now: float) -> str:
    if ts is None:
        return "Never"
    delta = max(0, int(now - ts))
    if delta < 60:
        return "Just now"
    for seconds, name in ((86400, "day"), (3600, "hour"), (60, "minute")):
        if delta >= seconds:
            n = delta // seconds
            return f"{n} {name}{'' if n == 1 else 's'} ago"
    return "Just now"  # unreachable
