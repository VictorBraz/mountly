# Arch Drive

Mount Google Drive as a folder on Linux. Arch Drive is a streaming mount built on `rclone mount`, not a sync client: files are fetched when opened and kept in a local cache. It is not a full POSIX filesystem, see [limitations](docs/LIMITATIONS.md).

Not affiliated with or endorsed by Google.

## Supported distributions

Current releases only. Older releases are not supported: Ubuntu 22.04, Debian 12 and openSUSE Leap 15 ship libadwaita older than 1.5 and Python older than 3.12.

| Distribution | Supported versions | Package |
|---|---|---|
| Ubuntu, Linux Mint, Pop!_OS | Ubuntu 24.04+, Mint 22+, Pop!_OS 24.04+ | `.deb` |
| Debian | 13 (trixie) | `.deb` |
| Fedora | 40+ | `.rpm` |
| openSUSE | Tumbleweed | `.rpm` |
| Arch, Manjaro, EndeavourOS | current | `PKGBUILD` |

All need rclone 1.66 or newer. Ubuntu and Debian ship an older rclone, see [docs/INSTALL.md](docs/INSTALL.md).

## Quick start

1. Install ([docs/INSTALL.md](docs/INSTALL.md)).
2. Open Arch Drive from the application menu.
3. Follow the setup guide to create your Google OAuth client ([docs/OAUTH.md](docs/OAUTH.md)).
4. Click Connect. Drive appears in the Files sidebar and at `~/Cloud/GoogleDrive`.

## Architecture

- GUI (`arch-drive`): setup guide, sign-in, settings, dashboard.
- Mount runner (`arch-drive-mount`): validates config, reads secrets from the keyring, then replaces itself with `rclone mount`.
- `arch-drive.service`: user unit that runs the mount, with restart backoff.
- `arch-drive-monitor.service`: user unit that sends desktop notifications.
- Core library (`arch_drive.core`): shared by all of the above.

Secret flow:

```text
user -> GUI -> Google (browser, loopback redirect) -> tokens
GUI -> login keyring (libsecret)
arch-drive-mount -> keyring -> RCLONE_CONFIG_ARCHDRIVE_* environment -> rclone
```

## Security model

- Secrets live in the login keyring. They are passed to rclone only through its environment, never the command line, config files, or logs.
- Runs as your user. No root; only the setuid `fusermount3` is used.
- Deletes go to the Drive trash.
- Settings in `config.json` and state files hold no secrets.

## Limitations

Locks are local only, concurrent edits from other devices are last-writer-wins, permissions are synthetic, and offline use is limited to cached files. Details: [docs/LIMITATIONS.md](docs/LIMITATIONS.md). Problems: [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md).

## Development

```bash
make test
make run
```
