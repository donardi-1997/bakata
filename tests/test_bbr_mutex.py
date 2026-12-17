"""Deterministic offline mutex acquisition regression tests."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import bab


class MutexTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.parent = Path(tmp.name) / "bus"
        self.parent.mkdir()
        self.lock = self.parent / ".messages.lock"
        self.guard = self.parent / ".messages.lock.mutex"

    def test_transient_enoent(self):
        original = Path.mkdir
        attempts = []
        def mkdir(path, *args, **kwargs):
            if path == self.guard:
                attempts.append(path)
                if len(attempts) <= 3:
                    raise FileNotFoundError("synthetic transient")
            return original(path, *args, **kwargs)
        with patch.object(Path, "mkdir", mkdir):
            with bab.file_lock(self.lock):
                self.assertTrue(self.guard.is_dir())
        self.assertEqual(len(attempts), 4)
        self.assertFalse(self.guard.exists())

    def test_persistent_enoent(self):
        original = Path.mkdir
        attempts = []
        def mkdir(path, *args, **kwargs):
            if path == self.guard:
                attempts.append(path)
                raise FileNotFoundError("synthetic persistent")
            return original(path, *args, **kwargs)
        with patch.object(Path, "mkdir", mkdir):
            with self.assertRaises(FileNotFoundError):
                with bab.file_lock(self.lock):
                    self.fail("acquired without mkdir")
        self.assertEqual(len(attempts), 4)
        self.assertFalse(self.guard.exists())

    def test_missing_parent_not_recreated(self):
        original = Path.mkdir
        def mkdir(path, *args, **kwargs):
            if path == self.guard:
                self.parent.rmdir()
                raise FileNotFoundError("synthetic custody loss")
            return original(path, *args, **kwargs)
        with patch.object(Path, "mkdir", mkdir):
            with self.assertRaises(FileNotFoundError):
                with bab.file_lock(self.lock):
                    self.fail("acquired after custody loss")
        self.assertFalse(self.parent.exists())

    def test_replaced_parent_rejected(self):
        original = Path.mkdir
        def mkdir(path, *args, **kwargs):
            if path == self.guard:
                self.parent.rename(self.parent.with_name("old-bus"))
                original(self.parent)
                raise FileNotFoundError("synthetic custody replacement")
            return original(path, *args, **kwargs)
        with patch.object(Path, "mkdir", mkdir):
            with self.assertRaisesRegex(RuntimeError, "custody changed"):
                with bab.file_lock(self.lock):
                    self.fail("acquired after custody replacement")
        self.assertFalse(self.guard.exists())

    def test_existing_mutex_never_stolen(self):
        self.guard.mkdir()
        with self.assertRaises(TimeoutError):
            with bab.file_lock(self.lock, timeout=0):
                self.fail("stole mutex")
        self.assertTrue(self.guard.is_dir())

    def test_successful_mkdir_after_parent_swap_rejected(self):
        original = Path.mkdir
        old = self.parent.with_name("old-bus")
        def mkdir(path, *args, **kwargs):
            if path == self.guard:
                self.parent.rename(old)
                original(self.parent)
            return original(path, *args, **kwargs)
        with patch.object(Path, "mkdir", mkdir):
            with self.assertRaisesRegex(RuntimeError, "custody changed"):
                with bab.file_lock(self.lock):
                    self.fail("entered substituted parent")
        self.assertTrue(self.guard.is_dir())
        self.assertFalse((old / self.guard.name).exists())

    def test_parent_swap_before_release_preserves_both_guards(self):
        old = self.parent.with_name("old-bus")
        with self.assertRaisesRegex(RuntimeError, "custody changed"):
            with bab.file_lock(self.lock):
                self.parent.rename(old)
                self.parent.mkdir()
                self.guard.mkdir()
        self.assertTrue(self.guard.is_dir())
        self.assertTrue((old / self.guard.name).is_dir())

    def test_guard_swap_before_release_preserves_both_guards(self):
        old = self.parent / "old-guard"
        with self.assertRaisesRegex(RuntimeError, "custody changed"):
            with bab.file_lock(self.lock):
                self.guard.rename(old)
                self.guard.mkdir()
        self.assertTrue(self.guard.is_dir())
        self.assertTrue(old.is_dir())


if __name__ == "__main__":
    unittest.main()
