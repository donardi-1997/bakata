#!/usr/bin/env python3
"""Offline checks of opt-in patch boundaries with the pinned public ZIP."""
import importlib.util
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
import zipfile

ORIGINAL = Path(sys.argv.pop(1)).resolve()
spec = importlib.util.spec_from_file_location("dropify_builder", Path(__file__).with_name("harden-dropify.py"))
builder = importlib.util.module_from_spec(spec)
spec.loader.exec_module(builder)


def php_files(path):
    with zipfile.ZipFile(path) as archive:
        return {item.filename[len(builder.ROOT):]: archive.read(item).decode("utf-8")
                for item in archive.infolist()
                if item.filename.startswith(builder.ROOT) and item.filename.endswith(".php")}


class CommercialDraftTests(unittest.TestCase):
    def test_isolated_variant_and_php_syntax(self):
        with tempfile.TemporaryDirectory() as temp:
            temp = Path(temp)
            old, new = temp / "old.zip", temp / "new.zip"
            builder.build(ORIGINAL, old)
            builder.build(ORIGINAL, new, commercial_draft=True)
            before, after = php_files(old), php_files(new)
            self.assertEqual(set(before), set(after))
            changed = {name for name in after if before[name] != after[name]}
            self.assertEqual(changed, {"clasess/models/ProductsModel.php", "wc-dropi-integration.php",
                                       "clasess/Helper.php", "clasess/models/OrdersModel.php"})
            model = after["clasess/models/ProductsModel.php"]
            self.assertIn("$productaction === 'SYNC' || !empty($productselect) || !empty($chose_variations)", model)
            self.assertNotIn("file_get_contents($image_url)", model)
            self.assertNotIn("$this->setImportedOnImportLits($product, $post_id, $token);", model)
            self.assertNotIn("update_post_meta($post_id, '_dropi_product', serialize($product));", model)
            for name, text in after.items():
                self.assertNotRegex(text, r"update_post_meta\s*\([^;]*['_\"]_dropi_token['_\"]\s*,")
                target = temp / Path(name).name
                target.write_text(text, encoding="utf-8")
                subprocess.run(["php", "-l", str(target)], check=True, stdout=subprocess.DEVNULL)
            self.assertIn("file_get_contents($image_url)", before["clasess/models/ProductsModel.php"])

    def test_variants_cannot_be_combined(self):
        with tempfile.TemporaryDirectory() as temp:
            for options in (dict(catalog_only=True, commercial_draft=True),
                            dict(zero_based_offset=True, commercial_draft=True)):
                with self.assertRaises(ValueError):
                    builder.build(ORIGINAL, Path(temp) / "result.zip", **options)


if __name__ == "__main__":
    unittest.main()
