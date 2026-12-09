import importlib.util
import os
from pathlib import Path
import sys
import tempfile
import unittest
import zipfile

spec=importlib.util.spec_from_file_location("rehearsal",Path(__file__).with_name("dropify-rollout-rehearsal.py"))
r=importlib.util.module_from_spec(spec)
spec.loader.exec_module(r)


class RehearsalTests(unittest.TestCase):
    def test_paths(self):
        for name in ("../secret","a/../../b","/absolute","a//b","a\\b","a/./b"):
            self.assertFalse(r.path_ok(name))
        self.assertTrue(r.path_ok("js/sweetalert2@11.js"))

    def test_zip_rejects_traversal_and_symlink(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            with zipfile.ZipFile(root/"traversal.zip","w") as archive:
                archive.writestr(r.ROOT+"../outside",b"bad")
            with self.assertRaises(ValueError):
                r.archive_files(root/"traversal.zip")
            with zipfile.ZipFile(root/"link.zip","w") as archive:
                info=zipfile.ZipInfo(r.ROOT+"link")
                info.create_system=3
                info.external_attr=0o120777<<16
                archive.writestr(info,b"/tmp")
            with self.assertRaises(ValueError):
                r.archive_files(root/"link.zip")

    def test_directory_integrity_and_rollback(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            old={"one.php":b"old","js/test@1.js":b"script"}
            r.materialize(root/"active",old)
            self.assertEqual(r.verify(root/"active",old),r.tree_digest(old))
            (root/"active"/"one.php").write_bytes(b"modified")
            with self.assertRaises(ValueError):
                r.verify(root/"active",old)
            (root/"active"/"one.php").write_bytes(b"old")
            (root/"active"/"unexpected").symlink_to(root/"active"/"one.php")
            with self.assertRaises(ValueError):
                r.verify(root/"active",old)

    def test_unknown_variant_fails_before_file_access(self):
        with self.assertRaisesRegex(ValueError, "Unexpected rehearsal variant"):
            r.rehearse(Path("unread"), Path("unread"), "a"*64, variant="normal-offset")

    def test_explicit_digest(self):
        with self.assertRaises(ValueError):
            r.rehearse(Path("unread"),Path("unread"),"not-a-sha")

    def test_transaction_interruptions_and_completed_rollback(self):
        old = {"plugin.php": b"old", "js/a.js": b"old script"}
        new = {"plugin.php": b"new", "js/a.js": b"new script"}
        for phase in ("prepared", "saved", "installed"):
            with self.subTest(phase=phase):
                self.assertEqual(r.transaction_rehearsal(old, new, phase), "recovered")
        self.assertEqual(r.transaction_rehearsal(old, new), "rolled_back")

    def test_transaction_rejects_tampered_saved_tree_before_recovery(self):
        def tamper(root):
            (root / "saved" / "plugin.php").write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "Staged files differ"):
            r.transaction_rehearsal({"plugin.php": b"old"}, {"plugin.php": b"new"},
                                    "installed", tamper)

    def test_transaction_rejects_occupied_recovery_target(self):
        def tamper(root):
            r.materialize(root / "rejected", {"plugin.php": b"new"})
        with self.assertRaisesRegex(ValueError, "Recovery target occupied"):
            r.transaction_rehearsal({"plugin.php": b"old"}, {"plugin.php": b"new"},
                                    "installed", tamper)

    @unittest.skipUnless(os.name == "posix", "directory fsync requires POSIX")
    def test_durable_journal_and_process_restart(self):
        old = {"plugin.php": b"old", "js/a.js": b"old script"}
        new = {"plugin.php": b"new", "js/a.js": b"new script"}
        for phase in ("prepared", "saved", "installed"):
            with self.subTest(phase=phase):
                self.assertEqual(r.durable_restart_rehearsal(old, new, phase), "recovered")

    @unittest.skipUnless(os.name == "posix", "directory fsync requires POSIX")
    def test_interrupted_recovery_restarts(self):
        old, new = {"plugin.php": b"old"}, {"plugin.php": b"new"}
        for phase in ("recover-intent", "recover-rejected", "recover-restored"):
            with self.subTest(phase=phase):
                self.assertEqual(r.durable_restart_rehearsal(old, new, "installed", phase),
                                 "recovered")

    @unittest.skipUnless(os.name == "posix", "directory fsync requires POSIX")
    def test_recovery_rejects_changed_saved_tree_before_renames(self):
        old, new = {"plugin.php": b"old"}, {"plugin.php": b"new"}
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for name, files in (("reference-old", old), ("reference-new", new),
                                ("active", new), ("saved", {"plugin.php": b"altered"})):
                r.materialize(root / name, files)
            r._journal(root, "recovering", r.tree_digest(old), r.tree_digest(new))
            with self.assertRaisesRegex(ValueError, "Staged files differ"):
                r._restart_worker(root, "recover")
            self.assertEqual((root / "active" / "plugin.php").read_bytes(), b"new")
            self.assertFalse((root / "rejected").exists())


if __name__=="__main__":
    unittest.main()
