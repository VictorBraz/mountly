"""Dependency direction: gui -> core, monitor -> core. core never imports gui, monitor or gi (except secret_store)."""

import ast
import pathlib
import unittest

PKG = pathlib.Path(__file__).resolve().parent.parent / "src" / "arch_drive"


def imported_modules(path: pathlib.Path) -> list[tuple[str, int]]:
    """Absolute dotted names imported anywhere in the file (also inside functions)."""
    tree = ast.parse(path.read_text(), str(path))
    pkg_parts = list(path.relative_to(PKG.parent).with_suffix("").parts[:-1])
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out += [(a.name, node.lineno) for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = pkg_parts[: len(pkg_parts) - node.level + 1]
                mod = ".".join(base + ([node.module] if node.module else []))
            else:
                mod = node.module or ""
            out.append((mod, node.lineno))
            out += [(f"{mod}.{a.name}", node.lineno) for a in node.names]
    return out


class LayeringTest(unittest.TestCase):
    def test_core_does_not_import_gui_or_monitor(self):
        files = sorted((PKG / "core").glob("*.py"))
        self.assertTrue(files)
        for f in files:
            for mod, line in imported_modules(f):
                for banned in ("arch_drive.gui", "arch_drive.monitor"):
                    self.assertFalse(mod == banned or mod.startswith(banned + "."), f"{f.name}:{line} imports {mod}")

    def test_core_imports_gi_only_in_secret_store(self):
        for f in sorted((PKG / "core").glob("*.py")):
            uses_gi = any(m == "gi" or m.startswith("gi.") for m, _ in imported_modules(f))
            self.assertEqual(uses_gi, f.name == "secret_store.py", f.name)

    def test_secret_store_imports_gi_lazily(self):
        tree = ast.parse((PKG / "core" / "secret_store.py").read_text())
        for node in tree.body:  # module level only
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else \
                    [node.module or ""] if isinstance(node, ast.ImportFrom) else []
            for n in names:
                self.assertFalse(n == "gi" or n.startswith("gi."), "gi imported at module level")

    def test_core_has_no_third_party_imports(self):
        stdlib = __import__("sys").stdlib_module_names
        for f in sorted((PKG / "core").glob("*.py")):
            for mod, line in imported_modules(f):
                top = mod.split(".")[0]
                self.assertTrue(top in stdlib or top in ("arch_drive", "gi"), f"{f.name}:{line} imports {mod}")

    def test_monitor_never_imports_gtk_or_adw(self):
        monitor = PKG / "monitor"
        if not monitor.is_dir():
            self.skipTest("monitor package not built yet")
        for f in sorted(monitor.rglob("*.py")):
            for mod, line in imported_modules(f):
                self.assertNotIn(mod.rsplit(".", 1)[-1], ("Gtk", "Adw"), f"{f.name}:{line} imports {mod}")
                self.assertFalse(mod.startswith("arch_drive.gui"), f"{f.name}:{line} imports {mod}")


if __name__ == "__main__":
    unittest.main()
