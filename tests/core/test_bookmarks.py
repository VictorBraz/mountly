import os
import stat
import tempfile
import unittest

from mountly.core.bookmarks import add_bookmark, relabel_bookmark, remove_bookmark


class BookmarksTest(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = os.path.realpath(td.name)
        self.file = os.path.join(self.root, "gtk-3.0", "bookmarks")
        self.mount = "/home/u/Cloud/GoogleDrive"

    def read(self):
        with open(self.file, "rb") as fh:
            return fh.read()

    def test_add_creates_file_0600(self):
        self.assertTrue(add_bookmark(self.file, self.mount))
        self.assertEqual(self.read(), b"file:///home/u/Cloud/GoogleDrive Google Drive\n")
        self.assertEqual(stat.S_IMODE(os.stat(self.file).st_mode), 0o600)

    def test_add_idempotent(self):
        self.assertTrue(add_bookmark(self.file, self.mount))
        before = self.read()
        self.assertFalse(add_bookmark(self.file, self.mount))
        self.assertEqual(self.read(), before)

    def test_percent_encoding(self):
        add_bookmark(self.file, "/home/u/My Drive/ä")
        self.assertEqual(self.read(), b"file:///home/u/My%20Drive/%C3%A4 Google Drive\n")
        self.assertFalse(add_bookmark(self.file, "/home/u/My Drive/ä"))

    def test_other_lines_preserved_byte_for_byte(self):
        os.makedirs(os.path.dirname(self.file))
        original = b"file:///home/u/Documents\nfile:///tmp/odd\xff name\n\nsftp://host/x Remote\n"
        with open(self.file, "wb") as fh:
            fh.write(original)
        os.chmod(self.file, 0o644)
        self.assertTrue(add_bookmark(self.file, self.mount))
        self.assertEqual(self.read(), original + b"file:///home/u/Cloud/GoogleDrive Google Drive\n")
        self.assertEqual(stat.S_IMODE(os.stat(self.file).st_mode), 0o644)  # existing mode kept
        self.assertTrue(remove_bookmark(self.file, self.mount))
        self.assertEqual(self.read(), original)

    def test_add_to_file_without_trailing_newline(self):
        os.makedirs(os.path.dirname(self.file))
        with open(self.file, "wb") as fh:
            fh.write(b"file:///a")
        add_bookmark(self.file, self.mount)
        self.assertEqual(self.read(), b"file:///a\nfile:///home/u/Cloud/GoogleDrive Google Drive\n")

    def test_remove(self):
        add_bookmark(self.file, self.mount)
        add_bookmark(self.file, "/home/u/other")
        self.assertTrue(remove_bookmark(self.file, self.mount))
        self.assertEqual(self.read(), b"file:///home/u/other Google Drive\n")
        self.assertFalse(remove_bookmark(self.file, self.mount))
        self.assertFalse(remove_bookmark(os.path.join(self.root, "missing"), self.mount))
        self.assertFalse(os.path.exists(os.path.join(self.root, "missing")))

    def test_custom_label_and_prefix_not_confused(self):
        add_bookmark(self.file, "/home/u/Drive", label="Mine")
        self.assertFalse(add_bookmark(self.file, "/home/u/Drive"))
        add_bookmark(self.file, "/home/u/Drive2")
        self.assertTrue(remove_bookmark(self.file, "/home/u/Drive"))
        self.assertEqual(self.read(), b"file:///home/u/Drive2 Google Drive\n")

    def test_relabel(self):
        os.makedirs(os.path.dirname(self.file))
        with open(self.file, "wb") as fh:
            fh.write(b"file:///home/u/Cloud/GoogleDrive Old\nfile:///home/u/x Old\n")
        self.assertTrue(relabel_bookmark(self.file, self.mount, "Old"))
        self.assertEqual(self.read(), b"file:///home/u/Cloud/GoogleDrive Google Drive\nfile:///home/u/x Old\n")
        self.assertFalse(relabel_bookmark(self.file, self.mount, "Old"))
        self.assertFalse(relabel_bookmark(self.file, self.mount, "Google Drive"))
        self.assertFalse(relabel_bookmark(os.path.join(self.root, "missing"), self.mount, "Old"))


if __name__ == "__main__":
    unittest.main()
