# Contributing

## Dev setup

Needs Python 3.12 or newer. The GUI also needs PyGObject, GTK 4 and libadwaita 1.5 or newer; the core and monitor tests do not touch real Drive or rclone.

```bash
make run     # starts the app from the checkout (PYTHONPATH=src python3 -m mountly)
make test    # runs the full suite
```

Run the suite directly with:

```bash
PYTHONPATH=src python -m unittest discover -s tests -t .
```

## Code layout

- `src/mountly/core/`: shared library (config, OAuth, rclone command building, keyring, systemd units, mount runner). Must not import GUI code; `tests/test_layering.py` enforces this.
- `src/mountly/gui/`: GTK4/Libadwaita app (setup guide, dashboard, settings).
- `src/mountly/monitor/`: status monitor and desktop notifications.
- `tests/`: mirrors the source layout; shared fakes are in `tests/fakes.py`.
- `data/`: desktop file, AppStream metainfo, icons, systemd units.
- `packaging/`: Debian, RPM and Arch/AUR recipes. `docs/`: user documentation.

## Pull requests

- Keep changes focused and add or update tests for behavior changes.
- `make test` must pass.
- Update `docs/` and the README when user-visible behavior changes.
- Never write secrets (tokens, client secrets) to config files, the command line or logs.
- Never use real Google credentials or a real Drive in tests. Use the fakes in `tests/fakes.py` and addresses like `me@example.com`.

By contributing you agree your work is licensed under the [MIT License](LICENSE).

## Releasing (maintainers)

1. Bump the version in `src/mountly/__init__.py`, `packaging/debian/changelog`, `packaging/rpm/mountly.spec`, `packaging/arch/PKGBUILD` and `packaging/aur/PKGBUILD`. Check with `make release-check TAG=vX.Y.Z`.
2. Commit, then `git tag vX.Y.Z && git push origin main vX.Y.Z`. CI builds the .deb, .rpm and Arch packages and attaches them to the GitHub release.
3. After the release exists: `make aur-update TAG=vX.Y.Z` pins the AUR checksum. Commit it, then copy `packaging/aur/PKGBUILD` and `.SRCINFO` into the AUR repo and push.
