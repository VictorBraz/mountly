<p align="center">
  <img src="data/icons/hicolor/128x128/apps/io.github.mountly.Mountly.png" alt="Mountly logo" width="96" height="96">
</p>

<h1 align="center">Mountly</h1>

<p align="center">Stream Google Drive as a normal folder on Linux, with a GTK4/Libadwaita setup guide and dashboard.</p>

<p align="center">
  <a href="https://github.com/VictorBraz/mountly/actions/workflows/ci.yml"><img src="https://github.com/VictorBraz/mountly/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue.svg" alt="License: MIT"></a>
</p>

<p align="center">
  <a href="https://victorbraz.github.io/mountly/">Website</a> ·
  <a href="https://victorbraz.github.io/mountly/privacy/">Privacy</a> ·
  <a href="https://victorbraz.github.io/mountly/terms/">Terms</a>
</p>

![Mountly dashboard](docs/screenshots/dashboard.png)

Mountly is a streaming mount built on `rclone mount`, not a sync client: files are fetched when you open them and kept in a local cache. It is not a full POSIX filesystem, see [limitations](docs/LIMITATIONS.md).

## Features

- Drive appears at `~/Cloud/GoogleDrive` and as a "Google Drive" bookmark in the Files sidebar.
- Guided setup: create your own Google OAuth client, then sign in through your browser.
- Dashboard and settings for the mount and its rclone cache options.
- Optional mount at login.
- Desktop notifications from a status monitor.
- Deletes go to the Drive trash.
- Credentials are kept in the login keyring, never in config files.

## How it works

- `mountly.service` is a systemd **user** unit that runs `mountly-mount`. It restarts with backoff if the mount fails.
- `mountly-mount` reads your secrets from the keyring (libsecret) and replaces itself with `rclone mount` using a full VFS cache. Secrets reach rclone only through its environment, never the command line, config files or logs.
- `mountly-monitor.service` watches the mount and sends notifications.
- The GUI (`mountly`) runs as your user. No root; only the setuid `fusermount3` is used.

## Supported distributions

Current releases only. Ubuntu 22.04, Debian 12 and openSUSE Leap 15 ship libadwaita older than 1.5 and Python older than 3.12, so they are not supported.

| Distribution | Supported versions | Package |
|---|---|---|
| Ubuntu, Linux Mint, Pop!_OS | Ubuntu 24.04+, Mint 22+, Pop!_OS 24.04+ | `.deb` |
| Debian | 13 (trixie) | `.deb` |
| Fedora | 40+ | `.rpm` |
| openSUSE | Tumbleweed | `.rpm` |
| Arch, Manjaro, EndeavourOS | current | `PKGBUILD` |

All need rclone 1.66 or newer. Ubuntu and Debian ship an older rclone, so install it separately.

## Install

Packages are built from a checkout of this repository. Full steps, the rclone upgrade and uninstall are in [docs/INSTALL.md](docs/INSTALL.md).

```bash
git clone https://github.com/VictorBraz/mountly.git
cd mountly

# Ubuntu, Mint, Pop!_OS, Debian (after installing the build tools listed in INSTALL.md)
make deb && sudo apt install ./build/deb/mountly_*.deb

# Fedora, openSUSE Tumbleweed (needs rpm-build)
make rpm

# Arch, Manjaro, EndeavourOS
make arch && sudo pacman -U packaging/arch/mountly-*.pkg.tar.zst
```

Then open Mountly from the application menu.

## Google OAuth setup

Mountly needs your own Google OAuth client (type **Desktop app**) from your own Google Cloud project, so API quota is yours alone. The in-app guide walks through it; [docs/OAUTH.md](docs/OAUTH.md) has the details.

New projects start in **Testing** mode, where Google expires refresh tokens after 7 days for the `drive` scope, and you must sign in again. Publishing the project as **In production** avoids this; Google then shows an "unverified app" warning, which is fine for personal use.

## Limitations

Locks are local only, concurrent edits from other devices are last-writer-wins, permissions are synthetic, and offline use is limited to cached files. Details: [docs/LIMITATIONS.md](docs/LIMITATIONS.md).

## Troubleshooting

See [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md). Logs: `journalctl --user -u mountly`.

## Contributing

Bug reports and pull requests are welcome. See [CONTRIBUTING.md](CONTRIBUTING.md).

## Security

Report vulnerabilities privately, see [SECURITY.md](SECURITY.md).

## License

[MIT](LICENSE).

## Disclaimer

Mountly is not affiliated with or endorsed by Google. Google Drive is a trademark of Google LLC.
