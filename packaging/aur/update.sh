#!/bin/sh
# After a GitHub release exists: pin the AUR recipe to that tag's tarball checksum.
# Usage: packaging/aur/update.sh vX.Y.Z   (or: make aur-update TAG=vX.Y.Z)
# Then copy PKGBUILD and .SRCINFO into your AUR clone (ssh://aur@aur.archlinux.org/mountly.git) and push.
set -eu
cd "$(dirname "$0")"
tag="${1:?usage: update.sh vX.Y.Z}"
case "$tag" in v[0-9]*.[0-9]*.[0-9]*) ;; *) echo "tag must look like v1.2.3" >&2; exit 2 ;; esac
ver="${tag#v}"
url=$(sed -n "s/^url='\(.*\)'$/\1/p" PKGBUILD)
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
curl -fsSL -o "$tmp/src.tar.gz" "$url/archive/refs/tags/$tag.tar.gz"
sum=$(sha256sum "$tmp/src.tar.gz" | cut -d' ' -f1)
sed -i -e "s/^pkgver=.*/pkgver=$ver/" -e "s/^pkgrel=.*/pkgrel=1/" -e "s/^sha256sums=.*/sha256sums=('$sum')/" PKGBUILD
if command -v makepkg >/dev/null; then
  makepkg --printsrcinfo > .SRCINFO
else
  echo "makepkg not found: regenerate .SRCINFO on an Arch system" >&2
fi
echo "PKGBUILD pinned to $tag ($sum)"
