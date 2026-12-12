import json
import unittest

from arch_drive.monitor.journal import parse_journal_line


class JournalTest(unittest.TestCase):
    def test_plain(self):
        self.assertEqual(parse_journal_line(json.dumps({"MESSAGE": "hello"})), "hello")

    def test_bytes(self):
        self.assertEqual(parse_journal_line(json.dumps({"MESSAGE": list("h\xe9".encode())})), "h\xe9")

    def test_bad(self):
        for line in ("not json", "[]", "{}", json.dumps({"MESSAGE": 5}), json.dumps({"MESSAGE": ["a"]}), ""):
            self.assertIsNone(parse_journal_line(line))


if __name__ == "__main__":
    unittest.main()
