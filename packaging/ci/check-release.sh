#!/bin/sh
# Release gate: every packaging version matches the tag.
# The AUR checksum is NOT checked here: it hashes the tag's own tarball, so it can only be
# filled in after the release exists (see packaging/aur/update.sh / make aur-update).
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

check "mountly.__version__" "$(sed -n 's/^__version__ = "\(.*\)"$/\1/p' src/mountly/__init__.py)"
check "debian/changelog" "$(sed -n '1s/^[^(]*(\([^)]*\)).*$/\1/p' packaging/debian/changelog)"
check "mountly.spec" "$(sed -n 's/^Version:[[:space:]]*//p' packaging/rpm/mountly.spec)"
check "arch PKGBUILD" "$(sed -n 's/^pkgver=//p' packaging/arch/PKGBUILD)"
check "aur PKGBUILD" "$(sed -n 's/^pkgver=//p' packaging/aur/PKGBUILD)"
exit "$fail"
