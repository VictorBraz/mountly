Name:           mountly
Version:        0.1.0
Release:        1%{?dist}
Summary:        Stream your Google Drive as a folder (rclone mount, GNOME)
License:        MIT
URL:            https://github.com/VictorBraz/mountly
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
Provides:       arch-drive = %{version}-%{release}
Obsoletes:      arch-drive < %{version}-%{release}

%description
Mountly mounts Google Drive as a normal folder using rclone, so files open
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
install -Dpm644 data/io.github.mountly.Mountly.desktop %{buildroot}%{_datadir}/applications/io.github.mountly.Mountly.desktop
install -Dpm644 data/io.github.mountly.Mountly.metainfo.xml %{buildroot}%{_datadir}/metainfo/io.github.mountly.Mountly.metainfo.xml
for n in 16 24 32 48 64 128 256 512; do
  install -Dpm644 data/icons/hicolor/${n}x${n}/apps/io.github.mountly.Mountly.png %{buildroot}%{_datadir}/icons/hicolor/${n}x${n}/apps/io.github.mountly.Mountly.png
done
install -Dpm644 data/systemd/mountly.service %{buildroot}%{_userunitdir}/mountly.service
install -Dpm644 data/systemd/mountly-monitor.service %{buildroot}%{_userunitdir}/mountly-monitor.service

%check
desktop-file-validate %{buildroot}%{_datadir}/applications/io.github.mountly.Mountly.desktop
PYTHONPATH=src %{__python3} -m unittest discover -s tests -t .

%files
%license LICENSE
%doc README.md docs
%{_bindir}/mountly
%{_bindir}/mountly-mount
%{_bindir}/mountly-monitor
%{python3_sitelib}/mountly/
%{python3_sitelib}/mountly-%{version}.dist-info/
%{_datadir}/applications/io.github.mountly.Mountly.desktop
%{_datadir}/metainfo/io.github.mountly.Mountly.metainfo.xml
%{_datadir}/icons/hicolor/16x16/apps/io.github.mountly.Mountly.png
%{_datadir}/icons/hicolor/24x24/apps/io.github.mountly.Mountly.png
%{_datadir}/icons/hicolor/32x32/apps/io.github.mountly.Mountly.png
%{_datadir}/icons/hicolor/48x48/apps/io.github.mountly.Mountly.png
%{_datadir}/icons/hicolor/64x64/apps/io.github.mountly.Mountly.png
%{_datadir}/icons/hicolor/128x128/apps/io.github.mountly.Mountly.png
%{_datadir}/icons/hicolor/256x256/apps/io.github.mountly.Mountly.png
%{_datadir}/icons/hicolor/512x512/apps/io.github.mountly.Mountly.png
%{_userunitdir}/mountly.service
%{_userunitdir}/mountly-monitor.service

%changelog
* Sat Dec 12 2026 VictorBraz <12659786+VictorBraz@users.noreply.github.com> - 0.1.0-1
- Initial package
