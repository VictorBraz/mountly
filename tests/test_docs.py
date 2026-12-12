"""Checks that the docs exist and contain the load-bearing facts."""

from __future__ import annotations

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FILES = ["README.md", "docs/INSTALL.md", "docs/TROUBLESHOOTING.md", "docs/LIMITATIONS.md", "docs/OAUTH.md"]
FLAGS = [
    "--vfs-cache-max-size", "--vfs-cache-max-age", "--vfs-cache-min-free-space", "--vfs-read-ahead",
    "--buffer-size", "--vfs-write-back", "--dir-cache-time", "--poll-interval", "--transfers",
    "--checkers", "--drive-chunk-size",
]


def text(name: str) -> str:
    return (ROOT / name).read_text(encoding="utf-8")


class DocsTest(unittest.TestCase):
    def test_files_exist_nonempty(self) -> None:
        for name in FILES:
            self.assertTrue((ROOT / name).is_file(), name)
            self.assertTrue(text(name).strip(), name)

    def test_install(self) -> None:
        t = text("docs/INSTALL.md")
        self.assertIn("secret-tool clear app arch-drive", t)
        self.assertIn("disable --now arch-drive.service", t)
        self.assertRegex(t, r"(?m)^#+ Uninstall")

    def test_oauth(self) -> None:
        t = text("docs/OAUTH.md")
        for word in ("7 days", "Testing", "CASA", "Desktop app"):
            self.assertIn(word, t)

    def test_troubleshooting_codes(self) -> None:
        t = text("docs/TROUBLESHOOTING.md")
        for code in ("75", "78", "79", "80", "81", "82", "83"):
            self.assertIn(code, t)

    def test_limitations_flags(self) -> None:
        t = text("docs/LIMITATIONS.md")
        for flag in FLAGS:
            self.assertIn(flag, t)

    def test_no_concrete_home(self) -> None:
        for name in FILES:
            self.assertIsNone(re.search(r"/home/(?!<user>|USER|\$)", text(name)), name)

    def test_relative_links_resolve(self) -> None:
        for name in FILES:
            base = (ROOT / name).parent
            for target in re.findall(r"\]\(([^)#\s]+)(?:#[^)]*)?\)", text(name)):
                if re.match(r"[a-z]+:", target):
                    continue
                self.assertTrue((base / target).exists(), f"{name} -> {target}")


if __name__ == "__main__":
    unittest.main()
