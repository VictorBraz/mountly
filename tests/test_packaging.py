import configparser
import os
import re
import shutil
import subprocess
import tempfile
import tomllib
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

from mountly import __version__
from mountly.core.constants import APP_ID
from mountly.core.systemd_units import render_monitor_unit, render_mount_unit

ROOT = Path(__file__).resolve().parent.parent
DESKTOP = ROOT / "data" / f"{APP_ID}.desktop"
METAINFO = ROOT / "data" / f"{APP_ID}.metainfo.xml"
ICON_SIZES = (16, 24, 32, 48, 64, 128, 256, 512)
ICON_ROOT = ROOT / "data" / "icons" / "hicolor"


class SystemdUnitsTest(unittest.TestCase):
    def test_static_units_match_renderers(self):
        for name, render in (
            ("mountly.service", render_mount_unit),
            ("mountly-monitor.service", render_monitor_unit),
        ):
            with self.subTest(name):
                self.assertEqual((ROOT / "data" / "systemd" / name).read_text(), render("/usr/bin"))


class PyprojectTest(unittest.TestCase):
    def test_metadata(self):
        data = tomllib.loads((ROOT / "pyproject.toml").read_text())
        self.assertEqual(
            data["project"]["scripts"],
            {
                "mountly": "mountly.gui.app:main",
                "mountly-mount": "mountly.core.runner:main",
                "mountly-monitor": "mountly.monitor.service:main",
            },
        )
        self.assertEqual(data["project"]["dependencies"], [])
        self.assertEqual(data["tool"]["setuptools"]["dynamic"]["version"]["attr"], "mountly.__version__")
        self.assertEqual(data["tool"]["setuptools"]["packages"]["find"]["where"], ["src"])


class DesktopTest(unittest.TestCase):
    def test_keys(self):
        cp = configparser.ConfigParser(interpolation=None, delimiters=("=",))
        cp.optionxform = str
        cp.read(DESKTOP)
        entry = cp["Desktop Entry"]
        for key in ("Type", "Name", "Comment", "Exec", "Icon", "Terminal", "Categories"):
            self.assertIn(key, entry)
        self.assertEqual(entry["Icon"], APP_ID)
        self.assertEqual(entry["Exec"], "mountly")

    @unittest.skipUnless(shutil.which("desktop-file-validate"), "desktop-file-validate missing")
    def test_validate(self):
        subprocess.run(["desktop-file-validate", str(DESKTOP)], check=True)


class MetainfoTest(unittest.TestCase):
    def test_fields(self):
        root = ET.parse(METAINFO).getroot()
        self.assertEqual(root.findtext("id"), APP_ID)
        self.assertEqual(root.find("releases/release").get("version"), __version__)
        self.assertEqual(root.find("launchable").text, f"{APP_ID}.desktop")

    @unittest.skipUnless(shutil.which("appstreamcli"), "appstreamcli missing")
    def test_validate(self):
        subprocess.run(["appstreamcli", "validate", "--no-net", str(METAINFO)], check=True, capture_output=True)


class IconTest(unittest.TestCase):
    def test_pngs_exist_with_matching_size(self):
        for n in ICON_SIZES:
            path = ICON_ROOT / f"{n}x{n}" / "apps" / f"{APP_ID}.png"
            with self.subTest(size=n):
                head = path.read_bytes()[:24]
                self.assertEqual(head[:8], b"\x89PNG\r\n\x1a\n")
                self.assertEqual((int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")), (n, n))

    def test_no_svg_and_master_kept_in_repo(self):
        self.assertFalse(list(ICON_ROOT.rglob("*.svg")))
        self.assertTrue((ROOT / "data" / "icons" / "mountly-logo.png").is_file())

    def test_every_packaging_recipe_installs_every_size(self):
        recipes = {
            "packaging/arch/PKGBUILD": r"for n in " + " ".join(map(str, ICON_SIZES)) + "; do",
            "packaging/aur/PKGBUILD": r"for n in " + " ".join(map(str, ICON_SIZES)) + "; do",
            "packaging/rpm/mountly.spec": r"for n in " + " ".join(map(str, ICON_SIZES)) + "; do",
            "Makefile": "ICON_SIZES := " + " ".join(map(str, ICON_SIZES)),
        }
        for rel, needle in recipes.items():
            with self.subTest(rel):
                self.assertIn(needle, (ROOT / rel).read_text())
        install = (ROOT / "packaging/debian/mountly.install").read_text()
        spec = (ROOT / "packaging/rpm/mountly.spec").read_text()
        for n in ICON_SIZES:
            self.assertIn(f"{n}x{n}/apps/{APP_ID}.png usr/share/icons/hicolor/{n}x{n}/apps", install)
            self.assertIn(f"%{{_datadir}}/icons/hicolor/{n}x{n}/apps/{APP_ID}.png", spec)


class PkgbuildTest(unittest.TestCase):
    def setUp(self):
        self.text = (ROOT / "packaging" / "arch" / "PKGBUILD").read_text()

    def test_version(self):
        self.assertRegex(self.text, rf"(?m)^pkgver={re.escape(__version__)}$")

    def test_depends(self):
        deps = re.search(r"(?s)^depends=\((.*?)\)", self.text, re.M).group(1)
        for dep in ("rclone", "fuse3", "python-gobject", "gtk4", "libadwaita", "libsecret"):
            self.assertIn(dep, deps)

    def test_installs_units(self):
        for unit in ("mountly.service", "mountly-monitor.service"):
            self.assertRegex(self.text, rf"usr/lib/systemd/user/{re.escape(unit)}")


class DistroPackagesTest(unittest.TestCase):
    def read(self, rel):
        return (ROOT / rel).read_text()

    def test_debian(self):
        self.assertTrue(self.read("packaging/debian/changelog").startswith(f"mountly ({__version__})"))
        control = self.read("packaging/debian/control")
        for dep in ("python3-gi", "gir1.2-gtk-4.0", "gir1.2-adw-1 (>= 1.5)", "gir1.2-secret-1", "fuse3", "rclone"):
            self.assertIn(dep, control)
        self.assertIn("pybuild-plugin-pyproject", control)
        install = self.read("packaging/debian/mountly.install")
        self.assertIn("usr/lib/systemd/user", install)
        self.assertIn(APP_ID, install)
        self.assertIn("PYTHONPATH=src", self.read("packaging/debian/rules"))

    def test_rpm_spec(self):
        spec = self.read("packaging/rpm/mountly.spec")
        self.assertRegex(spec, rf"(?m)^Version:\s+{re.escape(__version__)}$")
        for needle in ("%{_userunitdir}", "suse_version", "typelib-1_0-Adw-1", "libadwaita", "fuse3", "rclone"):
            self.assertIn(needle, spec)

    def test_aur_pkgbuild(self):
        aur = self.read("packaging/aur/PKGBUILD")
        self.assertRegex(aur, rf"(?m)^pkgver={re.escape(__version__)}$")
        self.assertIn("archive/refs/tags/v$pkgver.tar.gz", aur)
        self.assertIn(f"pkgver = {__version__}", self.read("packaging/aur/.SRCINFO"))

    def test_release_gate(self):
        script = ROOT / "packaging" / "ci" / "check-release.sh"
        ok = subprocess.run(["sh", str(script), f"v{__version__}"], capture_output=True, text=True)
        # The AUR PKGBUILD ships a SKIP placeholder, so the gate must reject it (and only for that reason).
        self.assertNotEqual(ok.returncode, 0)
        self.assertIn("SKIP", ok.stderr)
        self.assertNotIn("version mismatch", ok.stderr)
        bad = subprocess.run(["sh", str(script), "v9.9.9"], capture_output=True, text=True)
        self.assertIn("version mismatch", bad.stderr)

    def test_ci_covers_all_distros(self):
        ci = self.read(".github/workflows/ci.yml")
        for image in ("ubuntu:24.04", "debian:trixie", "fedora:latest", "archlinux:latest", "opensuse/tumbleweed"):
            self.assertIn(image, ci)


@unittest.skipUnless(os.environ.get("MOUNTLY_TEST_MAKE") == "1" and shutil.which("make"), "set MOUNTLY_TEST_MAKE=1")
class MakeRoundTripTest(unittest.TestCase):
    def test_install_uninstall(self):
        with tempfile.TemporaryDirectory() as tmp:
            prefix, home = Path(tmp, "prefix"), Path(tmp, "home")
            home.mkdir()
            env = {k: v for k, v in os.environ.items() if not k.startswith("XDG_")}
            env["HOME"] = str(home)
            args = ["make", "-C", str(ROOT), f"PREFIX={prefix}", "SYSTEMCTL=false"]
            subprocess.run(args + ["install"], check=True, env=env, capture_output=True)
            for rel in ("bin/mountly", "bin/mountly-mount", "bin/mountly-monitor"):
                self.assertTrue(os.access(prefix / rel, os.X_OK), rel)
            self.assertIn(f"ExecStart={prefix}/bin/mountly-mount", (home / ".local/share/systemd/user/mountly.service").read_text())
            self.assertIn(f"Exec={prefix}/bin/mountly", (home / f".local/share/applications/{APP_ID}.desktop").read_text())
            subprocess.run(args + ["uninstall"], check=True, env=env, capture_output=True)
            left = [p for base in (prefix, home) for p in base.rglob("*") if p.is_file()]
            self.assertEqual(left, [])
            subprocess.run(args + ["install"], check=True, env=env, capture_output=True)
            icons = sorted(p.relative_to(home / ".local/share/icons/hicolor").as_posix() for p in (home / ".local/share/icons/hicolor").rglob("*.png"))
            self.assertEqual(icons, sorted(f"{n}x{n}/apps/{APP_ID}.png" for n in ICON_SIZES))
            subprocess.run(args + ["uninstall"], check=True, env=env, capture_output=True)

    def test_ignores_relative_xdg_data_home(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = {**os.environ, "HOME": tmp, "XDG_DATA_HOME": "rel"}
            r = subprocess.run(["make", "-C", str(ROOT), "-n", "check-paths"], capture_output=True, text=True, env=env)
            self.assertIn(f'"{tmp}/.local/share"', r.stdout)

    def test_rejects_spaces(self):
        r = subprocess.run(["make", "-C", str(ROOT), "PREFIX=/tmp/a b", "SYSTEMCTL=false", "install"], capture_output=True, text=True)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("spaces", r.stderr)


if __name__ == "__main__":
    unittest.main()
