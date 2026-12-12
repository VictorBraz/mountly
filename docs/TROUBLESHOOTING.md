# Troubleshooting

## First look

```bash
systemctl --user status arch-drive.service
journalctl --user -u arch-drive.service -b
```

To see the exact rclone command and environment without starting anything (secrets are redacted):

```bash
arch-drive-mount --dry-run
```

## Exit codes

The mount service logs one of these when it stops. 75 is retried automatically. 78, 79, 80, 81, 82 and 83 are never retried until you fix the cause and start the service again.

### 75: keyring locked or unavailable

Message: "The login keyring is locked or unavailable. Unlock it; Arch Drive retries automatically." Cause: with auto-login, the keyring starts locked. Unlock it (any app that asks for the keyring password, or your keyring manager), and the service retries on its own.

### 78: invalid settings

Message: "The Arch Drive settings are invalid. Open Arch Drive and check the mount and cache folders." Cause: unreadable config, or a mount or cache folder failed validation (for example outside your home, a symlink, or nested). Check with `arch-drive-mount --check`.

### 79: not signed in

Message: "Arch Drive is not signed in to Google. Open Arch Drive and sign in." Cause: no config file, or a secret is missing from the keyring. Open the app and sign in.

### 80: mount folder busy

Message: "The mount folder is not empty or is already used by another mount." Empty the folder or pick another one in settings.

### 81: rclone missing

Message: "rclone is not installed. Install the rclone package." Fix: install rclone 1.66 or newer. Arch: `sudo pacman -S rclone`. Fedora: `sudo dnf install rclone`. openSUSE: `sudo zypper install rclone`. Ubuntu and Debian: see [INSTALL.md](INSTALL.md), because the packaged rclone is too old.

### 82: rclone too old

Message: "rclone is too old. Arch Drive needs rclone 1.66 or newer. Open Arch Drive for update instructions." Cause: the installed rclone is older than 1.66. Ubuntu 24.04 and Debian 13 package an older release (for example 1.60). Check with `rclone version`. Fix: install rclone from rclone.org, see [INSTALL.md](INSTALL.md), then restart the service.

### 83: fusermount3 missing

Message: "fusermount3 is missing. Install the fuse3 package." Fix: `sudo apt install fuse3` (Ubuntu, Debian), `sudo dnf install fuse3` (Fedora), `sudo zypper install fuse3` (openSUSE) or `sudo pacman -S fuse3` (Arch). Check with `command -v fusermount3`.

## Problems

### "Something Is Missing" page

At startup the app checks for rclone 1.66 or newer and `fusermount3`. If one is missing or too old, it shows a "Something Is Missing" page that lists what is wrong and the commands to fix it for your distribution. Commands are copied to the clipboard, never run for you. Run them in a terminal, then press Check Again. Continue Anyway dismisses the page, but the mount service then stops with exit code 81, 82 or 83.

### "Transport endpoint is not connected"

The mount died without being cleaned up. Unmount it, then click Connect:

```bash
fusermount3 -uz ~/Cloud/GoogleDrive
```

Use your own mount folder if you changed it.

### Sign-in expired after 7 days

Your Google project is in Testing mode, which expires tokens after 7 days. Sign in again, and see [OAUTH.md](OAUTH.md) to move to production.

### Drive missing in the Files sidebar

The bookmark may be missing. Check `~/.config/gtk-3.0/bookmarks` for a "Google Drive" line, or reconnect from the app. You can also open the mount folder directly.

### Dolphin (KDE) does not show the Google Drive bookmark

The app adds the bookmark to the GTK file list (`~/.config/gtk-3.0/bookmarks`). Dolphin uses its own Places panel and does not read it. Drag the mount folder (`~/Cloud/GoogleDrive` by default) into the Places panel, or right-click it and choose "Add to Places".

### Browser did not open during sign-in

Copy the sign-in URL shown in the app into your browser manually. The browser must run on the same machine, because Google redirects to `127.0.0.1`.

### Sign-in redirect fails

Google redirects to a temporary loopback port on `127.0.0.1`. A local firewall or proxy that blocks loopback connections breaks sign-in; allow local connections.

### Unit not found

```bash
systemctl --user daemon-reload
```

### Uploads stuck or errored

```bash
journalctl --user -u arch-drive.service -b | grep -i -E "error|failed"
```

Check your network and your Drive storage quota. Failed uploads retry with backoff, and pending files stay in the cache.

### Cache full or out of space

The cache cap `--vfs-cache-max-size` is soft. Lower `vfs_cache_max_size` or raise `vfs_cache_min_free_space` (`--vfs-cache-min-free-space`) in settings, or move the cache folder to a bigger disk. See [LIMITATIONS.md](LIMITATIONS.md).

### Notifications missing

```bash
systemctl --user status arch-drive-monitor.service
```

Start it with `systemctl --user enable --now arch-drive-monitor.service` if it is not running.
