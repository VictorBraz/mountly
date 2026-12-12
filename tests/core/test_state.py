import json
import os
import stat
import tempfile
import threading
import unittest

from arch_drive.core.paths import default_paths
from arch_drive.core.state import RuntimeState, load_state, update_state
from tests import fakes


class StateTest(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.paths = default_paths(fakes.make_env(os.path.realpath(td.name)))

    def test_missing_gives_defaults(self):
        self.assertEqual(load_state(self.paths), RuntimeState())

    def test_corrupt_gives_defaults(self):
        os.makedirs(self.paths.state_dir)
        for text in ("{nope", "[1]", '{"last_connected_at": "x", "auth_error_at": true}'):
            with open(self.paths.state_file, "w") as fh:
                fh.write(text)
            self.assertEqual(load_state(self.paths), RuntimeState(), text)

    def test_update_merges(self):
        update_state(self.paths, last_connected_at=100)
        s = update_state(self.paths, auth_error_at=5.5)
        self.assertEqual(s, RuntimeState(100.0, 5.5))
        self.assertEqual(load_state(self.paths), s)
        s = update_state(self.paths, auth_error_at=None)
        self.assertEqual(s, RuntimeState(100.0, None))
        with open(self.paths.state_file) as fh:
            self.assertEqual(json.load(fh), {"last_connected_at": 100.0, "auth_error_at": None})

    def test_unknown_key_typeerror(self):
        with self.assertRaises(TypeError):
            update_state(self.paths, bogus=1)
        with self.assertRaises(TypeError):
            update_state(self.paths, last_connected_at="soon")
        self.assertFalse(os.path.exists(self.paths.state_file))

    def test_modes(self):
        update_state(self.paths, last_connected_at=1.0)
        self.assertEqual(stat.S_IMODE(os.stat(self.paths.state_file).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(self.paths.state_dir).st_mode), 0o700)

    def test_concurrent_updates_do_not_lose_keys(self):
        threads = [
            threading.Thread(target=update_state, args=(self.paths,), kwargs={k: float(i)})
            for i, k in enumerate(["last_connected_at", "auth_error_at"] * 10)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        s = load_state(self.paths)
        self.assertIsNotNone(s.last_connected_at)
        self.assertIsNotNone(s.auth_error_at)


if __name__ == "__main__":
    unittest.main()
