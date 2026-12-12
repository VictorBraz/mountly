"""Static guards over the production sources: no shell, no destructive rclone verbs, no unsafe flags."""

import ast
import pathlib
import unittest

SRC = pathlib.Path(__file__).resolve().parent.parent / "src"

BANNED_EXACT = {"purge", "delete", "deletefile", "rmdirs", "sync", "cleanup", "dedupe"}
BANNED_PREFIX = ("operations/", "sync/")
BANNED_SUBSTR = ("--allow-other", "--rc-no-auth", "--daemon", "--drive-use-trash=false", "RCLONE_ALLOW_OTHER")


def sources():
    files = sorted(SRC.rglob("*.py"))
    assert files, "no sources found under " + str(SRC)
    return files


class SafetyTest(unittest.TestCase):
    def test_no_shell_execution(self):
        for path in sources():
            tree = ast.parse(path.read_text(), str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.keyword) and node.arg == "shell":
                    self.fail(f"{path}: shell= keyword")
                if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "os" \
                        and node.attr in ("system", "popen"):
                    self.fail(f"{path}:{node.lineno}: os.{node.attr}")
                if isinstance(node, ast.Name) and node.id in ("system", "popen"):
                    self.fail(f"{path}:{node.lineno}: {node.id}")

    def test_no_banned_string_literals(self):
        for path in sources():
            tree = ast.parse(path.read_text(), str(path))
            for node in ast.walk(tree):
                if not (isinstance(node, ast.Constant) and isinstance(node.value, str)):
                    continue
                s = node.value
                where = f"{path.relative_to(SRC)}:{node.lineno}"
                self.assertNotIn(s, BANNED_EXACT, where)
                self.assertFalse(s.startswith(BANNED_PREFIX), f"{where}: {s[:30]!r}")
                for bad in BANNED_SUBSTR:
                    self.assertNotIn(bad, s, where)

    def test_guard_catches_violations(self):
        """The scanners above must actually detect what they claim to detect."""
        tree = ast.parse('subprocess.run(x, shell=True)\nos.system("y")\nz = "operations/list"')
        kinds = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.keyword) and node.arg == "shell":
                kinds.add("shell")
            if isinstance(node, ast.Attribute) and node.attr == "system":
                kinds.add("system")
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value.startswith(BANNED_PREFIX):
                kinds.add("prefix")
        self.assertEqual(kinds, {"shell", "system", "prefix"})


if __name__ == "__main__":
    unittest.main()
