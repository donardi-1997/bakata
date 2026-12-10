import unittest

from dropify_category_filter_patch import patch_category_filter

LIST_SOURCE = """<?php
$category_filter = isset($_GET['category_filters']) ?  $_GET['category_filters'] : '';
?>
<select name="category_filter" id="category-filter"></select>
"""

MODEL_SOURCE = """<?php
        if ($category_filter != null) {
            $data['category'] = $category_filter;
        }
        if ($warehouses_filter != null && $warehouses_filter != 'undefined') {
            $data['warehouse_id'] = $warehouses_filter;
        }
"""


class ProductListPatchTest(unittest.TestCase):
    def test_fixes_the_selected_value_typo(self):
        patched = patch_category_filter("clasess/tables/Product_List.php", LIST_SOURCE)
        self.assertIn("? $_GET['category_filter'] : ''", patched)
        self.assertNotIn("category_filters", patched)
        self.assertIn('name="category_filter"', patched)

    def test_other_files_are_untouched(self):
        self.assertEqual(patch_category_filter("clasess/Woocomerce.php", LIST_SOURCE),
                         LIST_SOURCE)

    def test_changed_upstream_context_fails_closed(self):
        with self.assertRaisesRegex(ValueError, "Unexpected source"):
            patch_category_filter("clasess/tables/Product_List.php",
                                  LIST_SOURCE.replace("category_filters", "category_ids"))


class ProductsModelPatchTest(unittest.TestCase):
    def test_exposes_the_request_payload_filter(self):
        patched = patch_category_filter("clasess/models/ProductsModel.php", MODEL_SOURCE)
        self.assertIn("if (function_exists('apply_filters'))", patched)
        self.assertIn("apply_filters('wc_dropi_products_request_data', $data", patched)
        self.assertIn("$data['category'] = array((string) $category_filter);", patched)
        self.assertIn("'have_description' => $filter_have_description", patched)

    def test_second_application_is_idempotent(self):
        patched = patch_category_filter("clasess/models/ProductsModel.php", MODEL_SOURCE)
        again = patch_category_filter("clasess/models/ProductsModel.php", patched)
        self.assertEqual(again, patched)
        self.assertEqual(again.count("wc_dropi_products_request_data"), 1)

    def test_changed_upstream_context_fails_closed(self):
        with self.assertRaisesRegex(ValueError, "Unexpected source"):
            patch_category_filter("clasess/models/ProductsModel.php",
                                  MODEL_SOURCE.replace("$data['category']", "$data['cat']"))


class BuilderWiringTest(unittest.TestCase):
    def test_harden_dropify_applies_the_category_patch(self):
        from pathlib import Path
        source = (Path(__file__).resolve().parents[1] / "scripts" / "harden-dropify.py").read_text(
            encoding="utf-8")
        self.assertIn("from dropify_category_filter_patch import patch_category_filter", source)
        self.assertIn("patch_category_filter(name, patch_hpos(", source)


if __name__ == "__main__":
    unittest.main()
