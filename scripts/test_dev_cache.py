import tempfile
import time
import unittest
from pathlib import Path

import dev_cache


class CacheLayoutTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name) / "cache"

    def tearDown(self):
        self.temporary.cleanup()

    def test_layout_and_ensure_create_every_directory(self):
        directories = dev_cache.ensure(self.root)
        self.assertEqual(set(directories), set(dev_cache.CACHE_NAMES))
        for directory in directories.values():
            self.assertTrue(directory.is_dir())
            self.assertEqual(directory.parent, self.root)

    def test_environment_redirects_tool_caches(self):
        values = dev_cache.environment(self.root)
        self.assertEqual(values["UV_CACHE_DIR"], str(self.root / "uv"))
        self.assertEqual(values["PIP_CACHE_DIR"], str(self.root / "pip"))
        self.assertEqual(values["npm_config_cache"], str(self.root / "npm"))
        self.assertEqual(values["COMPOSER_CACHE_DIR"], str(self.root / "composer"))
        self.assertEqual(values["PLAYWRIGHT_BROWSERS_PATH"], str(self.root / "playwright"))
        self.assertEqual(values["XDG_CACHE_HOME"], str(self.root / "xdg"))
        self.assertEqual(values["TEMP"], str(self.root / "tmp"))

    def test_environment_can_keep_host_temp(self):
        values = dev_cache.environment(self.root, include_temp=False)
        self.assertNotIn("TEMP", values)
        self.assertNotIn("TMPDIR", values)
        self.assertIn("UV_CACHE_DIR", values)

    def test_stats_counts_nested_files(self):
        directories = dev_cache.ensure(self.root)
        (directories["uv"] / "nested").mkdir()
        (directories["uv"] / "nested" / "blob").write_bytes(b"x" * 10)
        (directories["npm"] / "blob").write_bytes(b"y" * 5)
        report = dev_cache.stats(self.root)
        self.assertEqual(report["uv"]["files"], 1)
        self.assertEqual(report["uv"]["bytes"], 10)
        self.assertEqual(report["total"]["files"], 2)
        self.assertEqual(report["total"]["bytes"], 15)

    def test_prune_removes_only_old_files(self):
        directories = dev_cache.ensure(self.root)
        old = directories["pip"] / "old.whl"
        new = directories["pip"] / "new.whl"
        old.write_bytes(b"old")
        new.write_bytes(b"new")
        stale = time.time() - 40 * 86400
        import os
        os.utime(old, (stale, stale))
        removed = dev_cache.prune(self.root, days=30)
        self.assertEqual(removed, [str(old)])
        self.assertFalse(old.exists())
        self.assertTrue(new.exists())

    def test_prune_dry_run_reports_without_deleting(self):
        directories = dev_cache.ensure(self.root)
        old = directories["uv"] / "old.bin"
        old.write_bytes(b"old")
        stale = time.time() - 40 * 86400
        import os
        os.utime(old, (stale, stale))
        planned = dev_cache.prune(self.root, days=30, dry_run=True)
        self.assertEqual(planned, [str(old)])
        self.assertTrue(old.exists())
        self.assertEqual(dev_cache.prune(self.root, days=30), [str(old)])
        self.assertFalse(old.exists())

    def test_clean_removes_every_cached_file(self):
        directories = dev_cache.ensure(self.root)
        (directories["composer"] / "package.zip").write_bytes(b"data")
        removed = dev_cache.prune(self.root, clean=True)
        self.assertEqual(len(removed), 1)
        self.assertFalse((directories["composer"] / "package.zip").exists())

    def test_prune_refuses_a_filesystem_root(self):
        with self.assertRaises(ValueError):
            dev_cache.prune(Path(self.root.anchor), clean=True)


if __name__ == "__main__":
    unittest.main()
