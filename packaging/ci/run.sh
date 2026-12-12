#!/bin/sh
# CI driver: build the native package for one distro family, install it, smoke-test it.
# Usage: packaging/ci/run.sh deb|rpm-fedora|rpm-suse|arch   (run as root inside a container)
set -eu
kind="$1"
cd "$(dirname "$0")/../.."

smoke() {
  python3 -c "import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
gi.require_version('Secret', '1')
from gi.repository import Adw, Gtk, Secret"
  # No Google, no config: must fail cleanly with a defined exit code, never a traceback.
  set +e
  out=$(HOME=$(mktemp -d) arch-drive-mount --check 2>&1)
  rc=$?
  set -e
  echo "$out"
  case "$rc" in 0|75|78|79|80|81|82|83) ;; *) echo "unexpected exit $rc" >&2; exit 1;; esac
  case "$out" in *Traceback*) echo "traceback in arch-drive-mount --check" >&2; exit 1;; esac
  test -f /usr/share/applications/io.github.archdrive.ArchDrive.desktop
  test -f /usr/lib/systemd/user/arch-drive.service
  test -f /usr/lib/systemd/user/arch-drive-monitor.service
}

mkdir -p out
case "$kind" in
  deb)
    export DEBIAN_FRONTEND=noninteractive
    apt-get update
    apt-get install -y --no-install-recommends build-essential make tar dpkg-dev debhelper dh-python \
      pybuild-plugin-pyproject python3-all python3-setuptools python3-wheel python3-gi
    make deb NOCHECK="${NOCHECK:-}"
    # Ubuntu and Debian builds share a file name; add the distro so release assets do not collide.
    . /etc/os-release
    for f in build/deb/*_all.deb; do
      base=$(basename "$f" _all.deb)
      cp "$f" "out/${base}_${ID}${VERSION_ID}_all.deb"
    done
    apt-get install -y --no-install-recommends ./build/deb/*.deb
    ;;
  rpm-fedora)
    dnf install -y make tar rpm-build python3-devel python3-pip python3-setuptools python3-wheel pyproject-rpm-macros desktop-file-utils \
      systemd-rpm-macros python3-gobject gtk4 libadwaita libsecret
    make rpm NOCHECK="${NOCHECK:-}"
    cp build/rpm/RPMS/noarch/*.rpm out/
    dnf install -y build/rpm/RPMS/noarch/*.rpm
    ;;
  rpm-suse)
    zypper --non-interactive install make tar rpm-build python3-devel python-rpm-macros \
      python3-pip python3-setuptools python3-wheel desktop-file-utils systemd-rpm-macros \
      python3-gobject python3-gobject-Gdk typelib-1_0-Gtk-4_0 typelib-1_0-Adw-1 typelib-1_0-Secret-1
    make rpm NOCHECK="${NOCHECK:-}"
    cp build/rpm/RPMS/noarch/*.rpm out/
    zypper --non-interactive --no-gpg-checks install build/rpm/RPMS/noarch/*.rpm
    ;;
  arch)
    pacman -Syu --noconfirm --needed base-devel python python-build python-installer \
      python-setuptools python-wheel python-gobject gtk4 libadwaita libsecret rclone fuse3 sudo
    useradd -m builder
    chown -R builder: .
    su builder -c "make arch NOCHECK='${NOCHECK:-}'"
    cp packaging/arch/*.pkg.tar.zst out/
    pacman -U --noconfirm packaging/arch/*.pkg.tar.zst
    ;;
  *) echo "unknown kind: $kind" >&2; exit 2;;
esac
smoke
