import json
from pathlib import Path
import tempfile
import unittest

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


if __name__ == "__main__":
    unittest.main()
