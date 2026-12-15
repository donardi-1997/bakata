import json
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest import mock

import dropify_category_hotfix as hotfix

MODEL = """<?php
        if ($category_filter != null) {
            $data['category'] = $category_filter;
        }
"""
LISTING = """<?php
$category_filter = isset($_GET['category_filters']) ?  $_GET['category_filters'] : '';
"""


class HotfixTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name) / "wc-dropi-integration"
        (self.root / "clasess" / "models").mkdir(parents=True)
        (self.root / "clasess" / "tables").mkdir(parents=True)
        (self.root / hotfix.MODEL).write_text(MODEL, encoding="utf-8")
        (self.root / hotfix.LISTING).write_text(LISTING, encoding="utf-8")

    def tearDown(self):
        self.temporary.cleanup()

    def test_plan_apply_idempotence_and_rollback(self):
        before_model = (self.root / hotfix.MODEL).read_bytes()
        before_listing = (self.root / hotfix.LISTING).read_bytes()
        self.assertEqual(hotfix.inspect(self.root)["status"], "ready")
        result = hotfix.apply_patch(self.root, lint=False)
        self.assertEqual(result["status"], "applied")
        model = (self.root / hotfix.MODEL).read_text(encoding="utf-8")
        listing = (self.root / hotfix.LISTING).read_text(encoding="utf-8")
        self.assertIn("array((string) $category_filter)", model)
        self.assertNotIn("category_filters", listing)
        self.assertEqual(hotfix.inspect(self.root)["status"], "already-applied")
        self.assertEqual(hotfix.apply_patch(self.root, lint=False)["status"], "already-applied")
        manifest = json.loads((Path(result["backup"]) / hotfix.MANIFEST).read_text(encoding="utf-8"))
        self.assertEqual(manifest["before"]["ProductsModel.php"], result["before"]["ProductsModel.php"])
        rolled = hotfix.rollback(result["backup"])
        self.assertEqual(rolled["status"], "rolled-back")
        self.assertEqual((self.root / hotfix.MODEL).read_bytes(), before_model)
        self.assertEqual((self.root / hotfix.LISTING).read_bytes(), before_listing)

    def test_explicit_backup_directory(self):
        backup = Path(self.temporary.name) / "custody"
        result = hotfix.apply_patch(self.root, backup_dir=backup, lint=False)
        self.assertEqual(Path(result["backup"]), backup)
        self.assertTrue((backup / "ProductsModel.php").is_file())
        self.assertTrue((backup / hotfix.MANIFEST).is_file())

    def test_unknown_context_fails_closed(self):
        (self.root / hotfix.MODEL).write_text(MODEL.replace("$data['category']", "$data['cat']"),
                                             encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "unexpected ProductsModel context"):
            hotfix.inspect(self.root)

    def test_missing_tree_fails(self):
        with self.assertRaisesRegex(ValueError, "plugin tree not found"):
            hotfix.inspect(Path(self.temporary.name) / "absent")

    def test_tampered_backup_is_rejected(self):
        result = hotfix.apply_patch(self.root, lint=False)
        backup = Path(result["backup"]) / "ProductsModel.php"
        backup.write_text("tampered", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "backup checksum mismatch"):
            hotfix.rollback(result["backup"])

    def test_lint_failure_leaves_files_and_manifest_then_rollback_succeeds(self):
        model, listing = self.root / hotfix.MODEL, self.root / hotfix.LISTING
        before_bytes = {model: model.read_bytes(), listing: listing.read_bytes()}
        before_hashes = {model: hotfix.digest(model), listing: hotfix.digest(listing)}
        backup = Path(self.temporary.name) / "lint-failure-backup"
        with mock.patch.object(hotfix, "_php_lint",
                               side_effect=ValueError("PHP lint failed (simulated)")):
            with self.assertRaisesRegex(ValueError, "PHP lint failed"):
                hotfix.apply_patch(self.root, backup_dir=backup, lint=True)
        # Both destinations must be byte-identical to before the failed apply.
        for path, content in before_bytes.items():
            self.assertEqual(path.read_bytes(), content)
        # No lint temp files may be left behind in the destination dirs.
        for directory in (model.parent, listing.parent):
            self.assertEqual(list(directory.glob(".*.tmp-*")), [])
        # The manifest must already exist (written before any mutation) with
        # the before-hashes, and rollback from it must be a safe no-op.
        manifest_path = backup / hotfix.MANIFEST
        self.assertTrue(manifest_path.is_file())
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertEqual(manifest["schema"], hotfix.SCHEMA)
        self.assertEqual(manifest["before"]["ProductsModel.php"], before_hashes[model])
        self.assertEqual(manifest["before"]["Product_List.php"], before_hashes[listing])
        self.assertIsNone(manifest["after"])
        rolled = hotfix.rollback(backup)
        self.assertEqual(rolled["status"], "rolled-back")
        self.assertEqual(rolled["restored"]["ProductsModel.php"], before_hashes[model])
        self.assertEqual(rolled["restored"]["Product_List.php"], before_hashes[listing])
        for path, content in before_bytes.items():
            self.assertEqual(path.read_bytes(), content)

    def test_lint_runs_on_temp_copies_before_replace(self):
        seen = []

        def fake_lint(path):
            seen.append((Path(path), Path(path).read_bytes()))
            return "passed"

        with mock.patch.object(hotfix, "_php_lint", side_effect=fake_lint):
            result = hotfix.apply_patch(self.root, lint=True)
        self.assertEqual(result["status"], "applied")
        self.assertEqual(len(seen), 2)
        destinations = {self.root / hotfix.MODEL, self.root / hotfix.LISTING}
        for path, content in seen:
            self.assertNotIn(path, destinations)
            self.assertIn(path.parent, {p.parent for p in destinations})
            self.assertIn(b"category_filter", content)
        self.assertEqual(result["php_lint"], {"ProductsModel.php": "passed",
                                               "Product_List.php": "passed"})
        manifest = json.loads((Path(result["backup"]) / hotfix.MANIFEST).read_text(encoding="utf-8"))
        self.assertEqual(manifest["before"]["ProductsModel.php"], result["before"]["ProductsModel.php"])
        self.assertEqual(manifest["after"]["ProductsModel.php"], result["after"]["ProductsModel.php"])
        self.assertEqual(manifest["after"]["Product_List.php"], result["after"]["Product_List.php"])

    def test_rollback_restores_exact_before_hashes(self):
        model, listing = self.root / hotfix.MODEL, self.root / hotfix.LISTING
        before_bytes = {model: model.read_bytes(), listing: listing.read_bytes()}
        result = hotfix.apply_patch(self.root, lint=False)
        self.assertNotEqual(hotfix.digest(model), result["before"]["ProductsModel.php"])
        rolled = hotfix.rollback(result["backup"])
        self.assertEqual(rolled["restored"], result["before"])
        for path, content in before_bytes.items():
            self.assertEqual(path.read_bytes(), content)

    def test_tampered_listing_backup_rejected_before_any_restore(self):
        result = hotfix.apply_patch(self.root, lint=False)
        model, listing = self.root / hotfix.MODEL, self.root / hotfix.LISTING
        applied = {model: model.read_bytes(), listing: listing.read_bytes()}
        (Path(result["backup"]) / "Product_List.php").write_text("tampered", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "backup checksum mismatch"):
            hotfix.rollback(result["backup"])
        # Verification happens before mutation: applied files stay untouched.
        for path, content in applied.items():
            self.assertEqual(path.read_bytes(), content)

    def test_rollback_asserts_restored_hash(self):
        result = hotfix.apply_patch(self.root, lint=False)
        original_write = hotfix._write_atomic

        def corrupt(path, data):
            payload = b"corrupted-restore" if str(path).endswith(".php") else data
            return original_write(path, payload)

        with mock.patch.object(hotfix, "_write_atomic", side_effect=corrupt):
            with self.assertRaisesRegex(ValueError, "rollback verification failed"):
                hotfix.rollback(result["backup"])

    def test_apply_preserves_file_mode(self):
        model, listing = self.root / hotfix.MODEL, self.root / hotfix.LISTING
        paths = (model, listing)
        for path in paths:
            os.chmod(path, 0o640)
        # Windows normalizes modes to 0o666/0o444; POSIX keeps 0o640 exactly.
        recorded = {path: stat.S_IMODE(path.stat().st_mode) for path in paths}
        try:
            hotfix.apply_patch(self.root, lint=False)
            for path, expected in recorded.items():
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), expected)
            if os.name == "posix":
                self.assertEqual(stat.S_IMODE(model.stat().st_mode), 0o640)
                self.assertEqual(stat.S_IMODE(listing.stat().st_mode), 0o640)
        finally:
            for path in paths:
                try:
                    os.chmod(path, 0o644)
                except OSError:
                    pass


if __name__ == "__main__":
    unittest.main()
