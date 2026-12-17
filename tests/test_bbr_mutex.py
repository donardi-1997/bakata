"""Deterministic offline mutex acquisition regression tests."""
import sys
import os
import contextlib
import tempfile
import subprocess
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

    @contextlib.contextmanager
    def intercept_guard_mkdir(self, callback):
        if os.name == "nt":
            with patch.object(Path, "mkdir", callback):
                yield
        else:
            original = os.mkdir
            def mkdir(path, mode=0o777, *, dir_fd=None):
                if dir_fd is not None and path == self.guard.name:
                    return callback(self.guard, _native=lambda: original(path, mode, dir_fd=dir_fd))
                return original(path, mode, dir_fd=dir_fd)
            with patch.object(os, "mkdir", mkdir):
                yield

    def test_transient_enoent(self):
        original = Path.mkdir
        attempts = []
        def mkdir(path, *args, **kwargs):
            if path == self.guard:
                attempts.append(path)
                if len(attempts) <= 3:
                    raise FileNotFoundError("synthetic transient")
            if "_native" in kwargs:
                return kwargs["_native"]()
            return original(path, *args, **kwargs)
        with self.intercept_guard_mkdir(mkdir):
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
            if "_native" in kwargs:
                return kwargs["_native"]()
            return original(path, *args, **kwargs)
        with self.intercept_guard_mkdir(mkdir):
            with self.assertRaises(FileNotFoundError):
                with bab.file_lock(self.lock):
                    self.fail("acquired without mkdir")
        self.assertEqual(len(attempts), 4)
        self.assertFalse(self.guard.exists())

    @unittest.skipIf(os.name == "nt", "Windows pins parent; prevention tested separately")
    def test_missing_parent_not_recreated(self):
        original = Path.mkdir
        def mkdir(path, *args, **kwargs):
            if path == self.guard:
                self.parent.rmdir()
                raise FileNotFoundError("synthetic custody loss")
            if "_native" in kwargs:
                return kwargs["_native"]()
            return original(path, *args, **kwargs)
        with self.intercept_guard_mkdir(mkdir):
            with self.assertRaises(FileNotFoundError):
                with bab.file_lock(self.lock):
                    self.fail("acquired after custody loss")
        self.assertFalse(self.parent.exists())

    @unittest.skipIf(os.name == "nt", "Windows pins parent; prevention tested separately")
    def test_replaced_parent_rejected(self):
        original = Path.mkdir
        def mkdir(path, *args, **kwargs):
            if path == self.guard:
                self.parent.rename(self.parent.with_name("old-bus"))
                original(self.parent)
                raise FileNotFoundError("synthetic custody replacement")
            if "_native" in kwargs:
                return kwargs["_native"]()
            return original(path, *args, **kwargs)
        with self.intercept_guard_mkdir(mkdir):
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

    @unittest.skipIf(os.name == "nt", "Windows pins parent; prevention tested separately")
    def test_successful_mkdir_after_parent_swap_rejected(self):
        original = Path.mkdir
        old = self.parent.with_name("old-bus")
        def mkdir(path, *args, **kwargs):
            if path == self.guard:
                self.parent.rename(old)
                original(self.parent)
            if "_native" in kwargs:
                return kwargs["_native"]()
            return original(path, *args, **kwargs)
        with self.intercept_guard_mkdir(mkdir):
            with self.assertRaisesRegex(RuntimeError, "custody changed"):
                with bab.file_lock(self.lock):
                    self.fail("entered substituted parent")
        self.assertFalse(self.guard.exists())
        self.assertTrue((old / self.guard.name).is_dir())

    @unittest.skipIf(os.name == "nt", "Windows pins parent; prevention tested separately")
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

    @unittest.skipUnless(os.name == "nt", "native Windows directory handles")
    def test_windows_parent_pinned_during_acquisition_and_release(self):
        original = Path.mkdir
        moved = self.parent.with_name("moved-bus")
        attempted = []
        def mkdir(path, *args, **kwargs):
            if path == self.guard:
                with self.assertRaises(OSError):
                    self.parent.rename(moved)
                attempted.append(True)
            if "_native" in kwargs:
                return kwargs["_native"]()
            return original(path, *args, **kwargs)
        with self.intercept_guard_mkdir(mkdir):
            with bab.file_lock(self.lock):
                with self.assertRaises(OSError):
                    self.parent.rename(moved)
                with self.assertRaises(OSError):
                    self.parent.parent.rename(self.parent.parent.with_name(
                        self.parent.parent.name + "-moved"))
                self.assertTrue(self.guard.is_dir())
        self.assertEqual(attempted, [True])
        self.assertFalse(self.guard.exists())
        self.parent.rename(moved)
        moved.rename(self.parent)

    @unittest.skipUnless(os.name == "posix", "POSIX descriptor traversal")
    def test_linked_ancestor_rejected(self):
        alias = self.parent.with_name("alias")
        alias.symlink_to(self.parent, target_is_directory=True)
        nested = self.parent / "nested"
        nested.mkdir()
        lock = alias / "nested" / self.lock.name
        with self.assertRaises(OSError):
            with bab.file_lock(lock):
                self.fail("entered through linked ancestor")
        self.assertEqual(list(nested.iterdir()), [])

    @unittest.skipUnless(os.name == "posix", "POSIX descriptor traversal")
    def test_linked_parent_rejected(self):
        alias = self.parent.with_name("alias")
        alias.symlink_to(self.parent, target_is_directory=True)
        with self.assertRaises(OSError):
            with bab.file_lock(alias / self.lock.name):
                self.fail("entered through linked parent")
        self.assertFalse(self.guard.exists())

    def test_initial_missing_parent_never_created(self):
        missing = self.parent / "missing" / "nested"
        with self.assertRaises(OSError):
            with bab.file_lock(missing / self.lock.name):
                self.fail("entered uninitialized parent")
        self.assertFalse((self.parent / "missing").exists())

    def test_missing_components_behind_link_never_created(self):
        outside = self.parent.with_name("outside")
        outside.mkdir()
        alias = self.parent / "redirect"
        if os.name == "nt":
            subprocess.run(["cmd.exe", "/c", "mklink", "/J", str(alias),
                            str(outside)], check=True, capture_output=True)
            self.addCleanup(lambda: alias.rmdir() if alias.exists() else None)
        else:
            alias.symlink_to(outside, target_is_directory=True)
        expected = ValueError if os.name == "nt" else OSError
        with self.assertRaises(expected):
            with bab.file_lock(alias / "missing" / "nested" / self.lock.name):
                self.fail("entered redirected parent")
        self.assertEqual(list(outside.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
