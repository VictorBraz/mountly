PREFIX ?= $(HOME)/.local
PYTHON ?= python3
SYSTEMCTL ?= systemctl
DATA_HOME ?= $(if $(filter /%,$(XDG_DATA_HOME)),$(XDG_DATA_HOME),$(HOME)/.local/share)

APP_ID := io.github.mountly.Mountly
VERSION := $(shell PYTHONPATH=src $(PYTHON) -c 'import mountly; print(mountly.__version__)')
LIBDIR := $(PREFIX)/lib/mountly
BINDIR := $(PREFIX)/bin
UNITDIR := $(DATA_HOME)/systemd/user
APPDIR := $(DATA_HOME)/applications
ICONROOT := $(DATA_HOME)/icons/hicolor
ICON_SIZES := 16 24 32 48 64 128 256 512
SCRIPTS := mountly:mountly.gui.app mountly-mount:mountly.core.runner mountly-monitor:mountly.monitor.service
UNITS := mountly.service mountly-monitor.service

.PHONY: test run units dist install uninstall clean check-paths deb rpm arch srcinfo release-check aur-update

test:
	PYTHONPATH=src $(PYTHON) -m unittest discover -s tests -t .

run:
	PYTHONPATH=src $(PYTHON) -m mountly

units:
	PYTHONPATH=src $(PYTHON) -m mountly.core.systemd_units --bindir /usr/bin --out data/systemd

dist:
	mkdir -p packaging/arch
	if [ -d .git ] && git rev-parse --verify -q HEAD >/dev/null 2>&1; then \
	  git archive --format=tar.gz --prefix=mountly-$(VERSION)/ -o packaging/arch/mountly-$(VERSION).tar.gz HEAD; \
	else \
	  tar --exclude-vcs --exclude=./dist --exclude=./build --exclude='*.egg-info' --exclude=__pycache__ \
	    --exclude='./packaging/arch/*.tar.gz' --exclude='./packaging/arch/*.pkg.tar.*' \
	    --exclude=./packaging/arch/pkg --exclude=./packaging/arch/src \
	    --transform 's,^\./,mountly-$(VERSION)/,' -czf packaging/arch/mountly-$(VERSION).tar.gz .; \
	fi
	@echo packaging/arch/mountly-$(VERSION).tar.gz

# Native packages. Build tools come from the distro (dpkg-dev/debhelper, rpm-build, makepkg).
# NOCHECK=1 skips the test suite inside the package build.
# Output: build/deb/*.deb, build/rpm/RPMS/noarch/*.rpm, packaging/arch/*.pkg.tar.zst
deb: dist
	rm -rf build/deb
	mkdir -p build/deb
	tar -xzf packaging/arch/mountly-$(VERSION).tar.gz -C build/deb
	cp -r packaging/debian build/deb/mountly-$(VERSION)/debian
	cd build/deb/mountly-$(VERSION) && DEB_BUILD_OPTIONS="$(if $(NOCHECK),nocheck)" dpkg-buildpackage -us -uc -b
	@ls build/deb/*.deb

rpm: dist
	rm -rf build/rpm
	mkdir -p build/rpm/SOURCES
	cp packaging/arch/mountly-$(VERSION).tar.gz build/rpm/SOURCES/
	rpmbuild -bb $(if $(NOCHECK),--nocheck) --define "_topdir $(CURDIR)/build/rpm" packaging/rpm/mountly.spec
	@ls build/rpm/RPMS/noarch/*.rpm

arch: dist
	cd packaging/arch && makepkg -f --nodeps $(if $(NOCHECK),--nocheck)
	@ls packaging/arch/*.pkg.tar.*

# Usage: make release-check TAG=v0.1.0
release-check:
	sh packaging/ci/check-release.sh "$(TAG)"

# After the GitHub release exists. Usage: make aur-update TAG=v0.1.0
aur-update:
	sh packaging/aur/update.sh "$(TAG)"

srcinfo:
	cd packaging/aur && makepkg --printsrcinfo > .SRCINFO

check-paths:
	@for p in "$(PREFIX)" "$(DATA_HOME)"; do \
	  case "$$p" in \
	    *[[:space:]]*) echo "error: PREFIX and data dir must not contain spaces" >&2; exit 1;; \
	    /*) ;; \
	    *) echo "error: PREFIX and data dir must be absolute" >&2; exit 1;; \
	  esac; \
	done

install: check-paths
	rm -rf "$(LIBDIR)/mountly"
	mkdir -p "$(LIBDIR)" "$(BINDIR)" "$(UNITDIR)" "$(APPDIR)"
	cp -r src/mountly "$(LIBDIR)/mountly"
	find "$(LIBDIR)" -name __pycache__ -type d -prune -exec rm -rf {} +
	for s in $(SCRIPTS); do \
	  name=$${s%%:*}; mod=$${s#*:}; \
	  printf '#!/usr/bin/python3\nimport sys\nsys.path.insert(0, "%s")\nfrom %s import main\nsys.exit(main())\n' "$(LIBDIR)" "$$mod" > "$(BINDIR)/$$name"; \
	  chmod 0755 "$(BINDIR)/$$name"; \
	done
	PYTHONPATH=src $(PYTHON) -m mountly.core.systemd_units --bindir "$(BINDIR)" --out "$(UNITDIR)"
	sed 's,^Exec=.*,Exec=$(BINDIR)/mountly,' data/$(APP_ID).desktop > "$(APPDIR)/$(APP_ID).desktop"
	chmod 0644 "$(APPDIR)/$(APP_ID).desktop"
	for n in $(ICON_SIZES); do \
	  install -Dm 0644 data/icons/hicolor/$${n}x$${n}/apps/$(APP_ID).png "$(ICONROOT)/$${n}x$${n}/apps/$(APP_ID).png"; \
	done
	-$(SYSTEMCTL) --user daemon-reload

uninstall: check-paths
	-$(SYSTEMCTL) --user disable --now $(UNITS)
	rm -rf "$(LIBDIR)/mountly"
	-rmdir "$(LIBDIR)"
	for s in $(SCRIPTS); do rm -f "$(BINDIR)/$${s%%:*}"; done
	for u in $(UNITS); do rm -f "$(UNITDIR)/$$u"; done
	rm -f "$(APPDIR)/$(APP_ID).desktop"
	for n in $(ICON_SIZES); do rm -f "$(ICONROOT)/$${n}x$${n}/apps/$(APP_ID).png"; done
	-$(SYSTEMCTL) --user daemon-reload

clean:
	rm -rf dist build src/*.egg-info packaging/arch/*.tar.gz packaging/arch/*.pkg.tar.* packaging/arch/pkg packaging/arch/src
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
