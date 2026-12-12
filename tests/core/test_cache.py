import json
import os
import tempfile
import unittest

from arch_drive.core import cache
from arch_drive.core.cache import CacheBusy, DirtyCache, CacheUnsafe, clear_cache, dirty_files, list_cached_files, cache_usage


class CacheTest(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = os.path.realpath(td.name)
        self.cache = os.path.join(self.root, "cache")
        self.data = os.path.join(self.cache, "vfs", "archdrive")
        self.meta = os.path.join(self.cache, "vfsMeta", "archdrive")
        os.makedirs(self.data)
        os.makedirs(self.meta)

    def add(self, rel, content=b"x", dirty=False, meta=None, atime=None):
        p = os.path.join(self.data, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as fh:
            fh.write(content)
        m = os.path.join(self.meta, rel)
        os.makedirs(os.path.dirname(m), exist_ok=True)
        with open(m, "w") as fh:
            fh.write(meta if meta is not None else json.dumps({"Size": len(content), "Dirty": dirty}))
        if atime is not None:
            os.utime(p, (atime, atime))
        return p

    def test_usage_missing_dir(self):
        self.assertEqual(cache.cache_usage(os.path.join(self.root, "none")), cache.CacheUsage(0, 0))

    def test_usage_sparse_uses_blocks(self):
        p = self.add("big.bin")
        with open(p, "r+b") as fh:
            fh.truncate(64 * 1024 * 1024)  # sparse: apparent 64 MiB
        u = cache_usage(self.cache)
        st = os.stat(p)
        self.assertEqual(u.files, 1)
        self.assertEqual(u.bytes_on_disk, st.st_blocks * 512)
        self.assertLess(u.bytes_on_disk, st.st_size // 2)

    def test_usage_skips_symlinks(self):
        self.add("a")
        outside = os.path.join(self.root, "outside.bin")
        with open(outside, "wb") as fh:
            fh.write(b"y" * 100000)
        os.symlink(outside, os.path.join(self.data, "link"))
        self.assertEqual(cache_usage(self.cache).files, 1)

    def test_dirty_detection(self):
        self.add("clean.txt", dirty=False)
        self.add("dir/dirty.txt", dirty=True)
        self.add("corrupt.txt", meta="{not json")
        self.add("list.txt", meta="[1]")
        self.add("nodirtykey.txt", meta=json.dumps({"Size": 1}))
        self.assertEqual(dirty_files(self.cache), ["corrupt.txt", "dir/dirty.txt", "list.txt"])

    def test_dirty_none_when_no_meta(self):
        self.assertEqual(dirty_files(os.path.join(self.root, "none")), [])
        self.assertEqual(dirty_files(self.cache), [])

    def test_list_cached_files_order_and_limit(self):
        self.add("old.txt", atime=1000)
        self.add("sub/new.txt", atime=3000)
        self.add("mid.txt", atime=2000)
        files = list_cached_files(self.cache)
        self.assertEqual([f.rel_path for f in files], ["sub/new.txt", "mid.txt", "old.txt"])
        self.assertEqual([f.atime for f in files], [3000, 2000, 1000])
        self.assertEqual([f.rel_path for f in list_cached_files(self.cache, limit=2)], ["sub/new.txt", "mid.txt"])
        self.assertEqual(list_cached_files(self.cache, limit=0), [])

    def test_clear_refuses_busy(self):
        self.add("a")
        with self.assertRaises(CacheBusy):
            clear_cache(self.cache, unit_active=True)
        self.assertTrue(os.path.exists(os.path.join(self.data, "a")))

    def test_clear_refuses_dirty(self):
        self.add("a", dirty=True)
        self.add("b", dirty=False)
        with self.assertRaises(DirtyCache) as cm:
            clear_cache(self.cache, unit_active=False)
        self.assertEqual(cm.exception.count, 1)
        self.assertTrue(os.path.exists(os.path.join(self.data, "b")))

    def test_clear_refuses_corrupt_meta(self):
        self.add("a", meta="garbage")
        with self.assertRaises(DirtyCache):
            clear_cache(self.cache, unit_active=False)

    def test_clear_removes_only_archdrive_subfolders(self):
        self.add("a")
        self.add("sub/b")
        keep = os.path.join(self.cache, "keep.txt")
        with open(keep, "w") as fh:
            fh.write("k")
        os.makedirs(os.path.join(self.cache, "other"))
        # a shared cache folder: another remote's data and metadata live beside ours
        for top in ("vfs", "vfsMeta"):
            foreign = os.path.join(self.cache, top, "gdrive", "f.txt")
            os.makedirs(os.path.dirname(foreign))
            with open(foreign, "w") as fh:
                fh.write("foreign" if top == "vfs" else '{"Dirty": false}')
        clear_cache(self.cache, unit_active=False)
        self.assertFalse(os.path.exists(self.data))
        self.assertFalse(os.path.exists(self.meta))
        for top in ("vfs", "vfsMeta"):
            self.assertTrue(os.path.exists(os.path.join(self.cache, top, "gdrive", "f.txt")), top)
        self.assertTrue(os.path.exists(keep))
        self.assertTrue(os.path.isdir(os.path.join(self.cache, "other")))
        self.assertEqual(cache_usage(self.cache).files, 1)  # only the foreign file remains

    def test_clear_removes_empty_parents(self):
        self.add("a")
        clear_cache(self.cache, unit_active=False)
        self.assertEqual(os.listdir(self.cache), [])

    def test_clear_refuses_symlinked_archdrive(self):
        target = os.path.join(self.root, "precious3")
        os.makedirs(target)
        with open(os.path.join(target, "f"), "w") as fh:
            fh.write("data")
        import shutil

        shutil.rmtree(self.data)
        os.symlink(target, self.data)
        with self.assertRaises(CacheUnsafe):
            clear_cache(self.cache, unit_active=False)
        self.assertTrue(os.path.exists(os.path.join(target, "f")))
        self.assertTrue(os.path.isdir(self.meta))

    def test_clear_missing_dirs_ok(self):
        clear_cache(os.path.join(self.root, "nothing"), unit_active=False)

    def test_clear_refuses_symlinked_vfs(self):
        target = os.path.join(self.root, "precious")
        os.makedirs(target)
        with open(os.path.join(target, "f"), "w") as fh:
            fh.write("data")
        import shutil

        shutil.rmtree(os.path.join(self.cache, "vfs"))
        os.symlink(target, os.path.join(self.cache, "vfs"))
        with self.assertRaises(CacheUnsafe):
            clear_cache(self.cache, unit_active=False)
        self.assertTrue(os.path.exists(os.path.join(target, "f")))
        self.assertTrue(os.path.isdir(os.path.join(self.cache, "vfsMeta")))  # nothing deleted at all

    def test_clear_refuses_symlinked_meta(self):
        import shutil

        target = os.path.join(self.root, "precious2")
        os.makedirs(target)
        shutil.rmtree(os.path.join(self.cache, "vfsMeta"))
        os.symlink(target, os.path.join(self.cache, "vfsMeta"))
        with self.assertRaises(CacheUnsafe):
            clear_cache(self.cache, unit_active=False)
        self.assertTrue(os.path.isdir(self.data))


if __name__ == "__main__":
    unittest.main()
