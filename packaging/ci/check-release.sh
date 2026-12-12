#!/bin/sh
# Release gate: all packaging versions match the tag, and the AUR PKGBUILD has real checksums.
# Usage: packaging/ci/check-release.sh vX.Y.Z
set -eu
cd "$(dirname "$0")/../.."
tag="${1:?usage: check-release.sh vX.Y.Z}"
want="${tag#v}"
fail=0

check() {
  if [ "$2" != "$want" ]; then
    echo "version mismatch: $1 is '$2', tag wants '$want'" >&2
    fail=1
  fi
}

check "arch_drive.__version__" "$(sed -n 's/^__version__ = "\(.*\)"$/\1/p' src/arch_drive/__init__.py)"
check "debian/changelog" "$(sed -n '1s/^[^(]*(\([^)]*\)).*$/\1/p' packaging/debian/changelog)"
check "arch-drive.spec" "$(sed -n 's/^Version:[[:space:]]*//p' packaging/rpm/arch-drive.spec)"
check "arch PKGBUILD" "$(sed -n 's/^pkgver=//p' packaging/arch/PKGBUILD)"
check "aur PKGBUILD" "$(sed -n 's/^pkgver=//p' packaging/aur/PKGBUILD)"

if grep -E '^sha256sums=.*SKIP' packaging/aur/PKGBUILD >/dev/null; then
  echo "packaging/aur/PKGBUILD still has SKIP in sha256sums; run updpkgsums for the tagged tarball" >&2
  fail=1
fi
exit "$fail"
