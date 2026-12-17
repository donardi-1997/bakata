"""Regression probes for BAB publication custody; synthetic files only."""
import os
from pathlib import Path
import sys
import subprocess
import contextlib
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import bab


@contextlib.contextmanager
def redirected_directory(custody, outside):
    if os.name == "nt":
        subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J",
                        str(custody), str(outside)],
                       check=True, capture_output=True)
    else:
        custody.symlink_to(outside, target_is_directory=True)
    try:
        yield
    finally:
        if os.name == "nt":
            custody.rmdir()
        else:
            custody.unlink()


class AtomicPublicationTests(unittest.TestCase):
    def test_link_failure_never_replaces_existing_target(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "message.json"
            target.write_bytes(b"original")
            with patch.object(bab.os, "link", side_effect=PermissionError("synthetic")), \
                    patch.object(bab.os, "replace") as replace:
                with self.assertRaises(PermissionError):
                    bab.publish_json(target, {"synthetic": True})
                replace.assert_not_called()
            self.assertEqual(target.read_bytes(), b"original")
            self.assertEqual(list(Path(directory).iterdir()), [target])

    def test_link_failure_does_not_create_target(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "message.json"
            with patch.object(bab.os, "link", side_effect=OSError("synthetic")):
                with self.assertRaises(OSError):
                    bab.publish_json(target, {"synthetic": True})
            self.assertEqual(list(Path(directory).iterdir()), [])

    def test_late_parent_substitution_before_publication(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            custody = root / "custody"
            custody.mkdir()
            outside = root / "outside"
            outside.mkdir()
            sentinel = outside / "sentinel"
            sentinel.write_bytes(b"unchanged")
            original = bab.publish_json
            # Model the auditor's swap after preflight but before publication.
            custody.rmdir()
            with redirected_directory(custody, outside):
                with self.assertRaises((OSError, ValueError)):
                    original(custody / "request.pending", {"synthetic": True})
                self.assertEqual(list(outside.iterdir()), [sentinel])
                self.assertEqual(sentinel.read_bytes(), b"unchanged")

    @unittest.skipUnless(os.name == "nt", "native Windows handles")
    def test_pinned_windows_directory_cannot_be_renamed(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            custody = root / "custody"
            custody.mkdir()
            moved = root / "moved"
            with bab._pin_windows_directory(custody):
                with self.assertRaises(OSError):
                    custody.rename(moved)
                self.assertTrue(custody.is_dir())
                self.assertFalse(moved.exists())
            custody.rename(moved)
            self.assertTrue(moved.is_dir())

    def test_linked_parent_rejected_before_write(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            outside = root / "outside"
            outside.mkdir()
            sentinel = outside / "sentinel"
            sentinel.write_bytes(b"unchanged")
            custody = root / "custody"
            with redirected_directory(custody, outside):
                with self.assertRaises((OSError, ValueError)):
                    bab.publish_json(custody / "message.json", {"synthetic": True})
                self.assertEqual(list(outside.iterdir()), [sentinel])
                self.assertEqual(sentinel.read_bytes(), b"unchanged")


if __name__ == "__main__":
    unittest.main()
