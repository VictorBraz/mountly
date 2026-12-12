# Install

## Requirements

A supported distribution (Ubuntu 24.04+, Linux Mint 22+, Pop!_OS 24.04+, Debian 13, Fedora 40+, openSUSE Tumbleweed, or current Arch, Manjaro or EndeavourOS) with a systemd user session and a desktop that provides a Secret Service keyring (GNOME Keyring or KWallet). Ubuntu 22.04, Debian 12 and openSUSE Leap 15 are not supported: they ship libadwaita older than 1.5 and Python older than 3.12.

- `rclone` 1.66 or newer
- `fuse3` (provides `fusermount3`)
- Python 3.12 or newer, PyGObject, GTK 4, libadwaita 1.5 or newer
- libsecret (provides `secret-tool`)

The packages below pull these in, except for the rclone version on Ubuntu and Debian.

### rclone 1.66 or newer

Fedora, openSUSE Tumbleweed and Arch package a new enough rclone. Ubuntu 24.04 and Debian 13 package an older one (about 1.60), and the `.deb` does not enforce a minimum, so apt installs it without complaint. Arch Drive then stops with exit code 82 (see [TROUBLESHOOTING.md](TROUBLESHOOTING.md)). On Ubuntu, Mint, Pop!_OS and Debian, install rclone with the official installer:

```bash
curl -O https://rclone.org/install.sh
less install.sh
sudo bash install.sh
rclone version
```

Read the script before running it. If apt installed the old rclone earlier, run `sudo apt remove rclone` first. The installer places the new binary in `/usr/bin`.

## Build and install the package

Run these from a checkout of the repository. `NOCHECK=1` (for example `make deb NOCHECK=1`) skips the test suite during the package build.

### Ubuntu, Linux Mint, Pop!_OS, Debian

```bash
sudo apt install dpkg-dev debhelper dh-python pybuild-plugin-pyproject python3-all python3-setuptools python3-wheel
make deb
sudo apt install ./build/deb/arch-drive_*.deb
```

Install rclone 1.66 or newer as described above.

### Fedora

```bash
sudo dnf install rpm-build
make rpm
sudo dnf install ./build/rpm/RPMS/noarch/arch-drive-*.rpm
```

### openSUSE Tumbleweed

```bash
sudo zypper install rpm-build
make rpm
sudo zypper install --allow-unsigned-rpm ./build/rpm/RPMS/noarch/arch-drive-*.rpm
```

The package is unsigned, so zypper needs `--allow-unsigned-rpm`.

### Arch, Manjaro, EndeavourOS

```bash
make arch
sudo pacman -U packaging/arch/arch-drive-*.pkg.tar.zst
```

`make arch` runs `makepkg --nodeps`, so install the build tools yourself first (`python-build python-installer python-setuptools python-wheel`).

To build from the AUR recipe instead, use `packaging/aur/PKGBUILD`. It downloads the tagged release tarball from GitHub. Set the checksum with `updpkgsums` first:

```bash
cd packaging/aur
updpkgsums
makepkg -si
```

After any install:

```bash
systemctl --user daemon-reload
```

## Development install

Installs into your home directory, no root needed:

```bash
make install PREFIX=~/.local
systemctl --user daemon-reload
```

Units go to `$XDG_DATA_HOME/systemd/user` (usually `~/.local/share/systemd/user`). Make sure `~/.local/bin` is on your `PATH`.

## First run

1. Open Arch Drive from the application menu.
2. Follow the setup guide to create a Google OAuth client (details in [OAUTH.md](OAUTH.md)).
3. Click Connect and approve access in your browser.
4. Open your files folder. The mount is at `~/Cloud/GoogleDrive` by default, and a "Google Drive" bookmark is added to the Files sidebar.

## Mount at login

Turn on the automount option in the app, or run:

```bash
systemctl --user enable --now arch-drive.service arch-drive-monitor.service
```

## Uninstall

Do these in order.

1. Click Disconnect in the app and wait until the dashboard shows 0 pending uploads.
2. Disable the services:

   ```bash
   systemctl --user disable --now arch-drive.service arch-drive-monitor.service
   ```

3. Remove the program:

   ```bash
   sudo apt remove arch-drive      # Ubuntu, Mint, Pop!_OS, Debian
   sudo dnf remove arch-drive      # Fedora
   sudo zypper remove arch-drive   # openSUSE
   sudo pacman -Rns arch-drive     # Arch, Manjaro, EndeavourOS
   ```

   If you installed rclone with the official installer, it is not managed by your package manager; leave it or remove it separately.

   For a development install use `make uninstall PREFIX=~/.local` instead.
4. Remove stored secrets from the keyring:

   ```bash
   secret-tool clear app arch-drive
   ```

5. Remove settings and state:

   ```bash
   rm -r ~/.config/arch-drive ~/.local/state/arch-drive
   ```

6. Remove the cache only after you confirmed there are no pending uploads. Files not yet uploaded live only in the cache, and deleting it loses them permanently.

   ```bash
   rm -r ~/.cache/arch-drive
   ```

7. Remove the "Google Drive" line from `~/.config/gtk-3.0/bookmarks`.
8. Optional: delete the mount folder (`~/Cloud/GoogleDrive`) if it is empty.
9. Optional: revoke app access at Google Account, Security, Third-party access, and delete the Google Cloud project.
