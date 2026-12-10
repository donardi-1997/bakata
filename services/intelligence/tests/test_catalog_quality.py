import unittest

from intelligence.catalog_quality import MAX_ROWS, SCHEMA, report

CAPTURED = "2026-12-08T00:27:20+00:00"
CAPTURED_EPOCH = 1796689640
NOW = CAPTURED_EPOCH + 600


def row(number, **changes):
    data = {"id": f"dropi-1-{number}", "name": f"Producto {number}", "category": "Hogar",
            "supplier_captured_at": CAPTURED,
            "supplier_page_sha256": "a"*64, "supplier_stock_reported": 5,
            "supplier_base_price_reported": "6500.00",
            "supplier_suggested_price_reported": "9000.00",
            "supplier_categories": ["Hogar"], "supplier_sku": f"S-{number}",
            "supplier_warehouse": "Bodega", "supplier_type": "simple",
            "quality_flags": ["currency-unverified"]}
    data.update(changes)
    return data


class CatalogQualityTests(unittest.TestCase):
    def test_complete_rows(self):
        value = report([row(1), row(2, supplier_stock_reported=0)], now=NOW)
        self.assertEqual(value["schema"], SCHEMA)
        self.assertEqual(value["identities"], 2)
        self.assertEqual(value["stock"], {"known": 2, "unknown": 0, "zero": 1, "positive": 1})
        self.assertEqual(set(value["missing"].values()), {0})
        self.assertEqual(value["distinct_categories"], 1)
        self.assertEqual(value["top_categories"], [{"label": "Hogar", "count": 2}])
        self.assertEqual(value["oldest_at"], value["latest_at"])
        self.assertEqual((value["stale"], value["future"]), (0, 0))
        self.assertEqual(value["quality_flags"], {"currency-unverified": 2})
        self.assertFalse(value["coverage_verified"])
        self.assertFalse(value["provider_total_verified"])
        self.assertFalse(value["commercial_authorized"])

    def test_missing_and_unresolved_are_counted_not_imputed(self):
        value = report([row(1, supplier_stock_reported=None, supplier_base_price_reported=None,
                            supplier_suggested_price_reported=None, supplier_categories=[],
                            category="", supplier_sku="", supplier_warehouse="",
                            supplier_type="unresolved")], now=NOW)
        self.assertEqual(value["stock"], {"known": 0, "unknown": 1, "zero": 0, "positive": 0})
        self.assertEqual(value["missing"], {"title": 0, "sku": 1, "base_price": 1,
            "suggested_price": 1, "category": 1, "warehouse": 1})
        self.assertEqual(value["unresolved_type"], 1)
        self.assertEqual(value["distinct_categories"], 0)

    def test_stale_and_future(self):
        self.assertEqual(report([row(1)], now=NOW+2*86400)["stale"], 1)
        self.assertEqual(report([row(1)], now=CAPTURED_EPOCH-60)["future"], 1)

    def test_digest_is_order_independent_and_stable(self):
        first, second = row(1), row(2)
        self.assertEqual(report([first, second], now=NOW)["source_digest"],
                         report([second, first], now=NOW)["source_digest"])
        self.assertEqual(report([first], now=NOW)["source_digest"],
                         report([first], now=NOW+100)["source_digest"])

    def test_invalid_inputs_rejected(self):
        for bad in ([row(1), row(1)], [row(1, supplier_stock_reported=-1)],
                    [row(1, supplier_captured_at="2026-12-08T00:27:20")],
                    [row(1, supplier_page_sha256="x")], [row(1)] * (MAX_ROWS+1)):
            with self.subTest(bad=len(bad)), self.assertRaises(ValueError):
                report(bad, now=NOW)
        with self.assertRaises(ValueError):
            report([row(1)], now=0)
        with self.assertRaises(ValueError):
            report("rows", now=NOW)


if __name__ == "__main__":
    unittest.main()
