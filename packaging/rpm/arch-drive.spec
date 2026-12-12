Name:           arch-drive
Version:        0.1.0
Release:        1%{?dist}
Summary:        Stream your Google Drive as a folder (rclone mount, GNOME)
License:        MIT
URL:            https://github.com/archdrive/arch-drive
Source0:        %{name}-%{version}.tar.gz
BuildArch:      noarch

BuildRequires:  python3-devel >= 3.12
BuildRequires:  desktop-file-utils
BuildRequires:  systemd-rpm-macros
%if 0%{?suse_version}
# openSUSE's pyproject macros are per-flavor (python313/python314); plain pip on the default python3 is simpler.
BuildRequires:  python3-pip
BuildRequires:  python3-setuptools >= 68
BuildRequires:  python3-wheel
%else
BuildRequires:  pyproject-rpm-macros
%endif

Requires:       python3 >= 3.12
Requires:       fuse3
# rclone 1.66 or newer is needed; the app checks at runtime and guides the user.
Requires:       rclone
Requires:       hicolor-icon-theme
%if 0%{?suse_version}
Requires:       python3-gobject
Requires:       python3-gobject-Gdk
Requires:       typelib-1_0-Gtk-4_0
Requires:       typelib-1_0-Adw-1 >= 1.5
Requires:       typelib-1_0-Secret-1
%else
Requires:       python3-gobject
Requires:       gtk4
Requires:       libadwaita >= 1.5
Requires:       libsecret
%endif
Recommends:     gnome-keyring

%description
Arch Drive mounts Google Drive as a normal folder using rclone, so files open
on demand instead of being synced in full. It has a GTK4/libadwaita setup guide
and dashboard, and runs the mount and a status monitor as systemd user
services. It uses your own Google Cloud OAuth client and is not affiliated
with Google.

%prep
%autosetup -n %{name}-%{version}

%if !0%{?suse_version}
%generate_buildrequires
%pyproject_buildrequires
%endif

%build
%if 0%{?suse_version}
%{__python3} -m pip wheel --no-build-isolation --no-deps --disable-pip-version-check -w build .
%else
%pyproject_wheel
%endif

%install
%if 0%{?suse_version}
%{__python3} -m pip install --no-build-isolation --no-deps --disable-pip-version-check --root %{buildroot} --prefix %{_prefix} build/*.whl
%else
%pyproject_install
%endif
install -Dpm644 data/io.github.archdrive.ArchDrive.desktop %{buildroot}%{_datadir}/applications/io.github.archdrive.ArchDrive.desktop
install -Dpm644 data/io.github.archdrive.ArchDrive.metainfo.xml %{buildroot}%{_datadir}/metainfo/io.github.archdrive.ArchDrive.metainfo.xml
install -Dpm644 data/icons/hicolor/scalable/apps/io.github.archdrive.ArchDrive.svg %{buildroot}%{_datadir}/icons/hicolor/scalable/apps/io.github.archdrive.ArchDrive.svg
install -Dpm644 data/systemd/arch-drive.service %{buildroot}%{_userunitdir}/arch-drive.service
install -Dpm644 data/systemd/arch-drive-monitor.service %{buildroot}%{_userunitdir}/arch-drive-monitor.service

%check
desktop-file-validate %{buildroot}%{_datadir}/applications/io.github.archdrive.ArchDrive.desktop
PYTHONPATH=src %{__python3} -m unittest discover -s tests -t .

%files
%license LICENSE
%doc README.md docs
%{_bindir}/arch-drive
%{_bindir}/arch-drive-mount
%{_bindir}/arch-drive-monitor
%{python3_sitelib}/arch_drive/
%{python3_sitelib}/arch_drive-%{version}.dist-info/
%{_datadir}/applications/io.github.archdrive.ArchDrive.desktop
%{_datadir}/metainfo/io.github.archdrive.ArchDrive.metainfo.xml
%{_datadir}/icons/hicolor/scalable/apps/io.github.archdrive.ArchDrive.svg
%{_userunitdir}/arch-drive.service
%{_userunitdir}/arch-drive-monitor.service

%changelog
* Sat Dec 12 2026 Arch Drive contributors <arch-drive@users.noreply.github.com> - 0.1.0-1
- Initial package
