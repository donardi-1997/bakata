import unittest

from intelligence import mercadolibre_api_adapter as mercadolibre

CAPTURED = "2026-12-16T15:00:00Z"
API_VERSION = "v1"


def payload(**overrides):
    data = {
        "site_id": "MCO",
        "paging": {"total": 2, "offset": 0, "limit": 50},
        "results": [
            {
                "id": "MCO1000001",
                "title": "Organizador de cocina",
                "price": 45900,
                "currency_id": "COP",
                "available_quantity": 12,
                "sold_quantity": 3,
                "category_id": "MCO1234",
                "permalink": "https://articulo.mercadolibre.com.co/MCO-1000001",
                "seller": {"id": 777, "nickname": "tienda-uno"},
            },
            {
                "id": "MCO1000002",
                "title": "Termo acero",
                "price": 39900,
                "currency_id": "COP",
                "available_quantity": None,
                "sold_quantity": None,
                "category_id": "MCO5678",
                "permalink": "https://articulo.mercadolibre.com.co/MCO-1000002",
                "seller": {"id": 778, "nickname": "tienda-dos"},
            },
        ],
    }
    data.update(overrides)
    return data


class MercadoLibreApiAdapterTests(unittest.TestCase):
    def normalize(self, data=None):
        return mercadolibre.normalize_search(
            payload() if data is None else data,
            query_ref="query-001", captured_at=CAPTURED, api_version=API_VERSION, today=CAPTURED[:10])

    def test_valid_capture_normalizes_records(self):
        result = self.normalize()
        self.assertEqual(result["schema"], mercadolibre.SCHEMA)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["endpoint_ref"], "sites/MCO/search")
        self.assertEqual(result["api_version"], API_VERSION)
        self.assertEqual(len(result["records"]), 2)
        first = result["records"][0]
        self.assertEqual(first["item_id"], "MCO1000001")
        self.assertEqual(first["seller_id"], 777)
        self.assertEqual(first["price_cop"], 45900)
        self.assertTrue(first["currency_verified"])
        self.assertTrue(first["quantity_is_reference"])
        self.assertEqual(first["available_quantity_reference"], 12)
        self.assertEqual(first["ttl_seconds"], 86400)
        self.assertEqual(first["payload_sha256"], result["payload_sha256"])
        second = result["records"][1]
        self.assertIsNone(second["available_quantity_reference"])
        self.assertIsNone(second["sold_quantity_reference"])

    def test_non_cop_currency_is_kept_unverified(self):
        data = payload()
        data["results"][0]["currency_id"] = "USD"
        result = self.normalize(data)
        self.assertIsNone(result["records"][0]["price_cop"])
        self.assertFalse(result["records"][0]["currency_verified"])
        self.assertEqual(result["records"][0]["price_reported"], 45900)

    def test_wrong_site_is_rejected(self):
        with self.assertRaises(ValueError):
            self.normalize(payload(site_id="MLA"))

    def test_empty_results_are_empty_not_zero(self):
        result = self.normalize(payload(results=[], paging={"total": 0, "offset": 0, "limit": 50}))
        self.assertEqual(result["status"], "empty")
        self.assertEqual(result["records"], [])

    def test_strict_types_reject_bools_and_floats(self):
        for bad in (True, 459.0, "45900", -1, 0):
            data = payload()
            data["results"][0]["price"] = bad
            with self.assertRaises(ValueError):
                self.normalize(data)
        for bad in (True, -1, 1.5):
            data = payload()
            data["results"][0]["available_quantity"] = bad
            with self.assertRaises(ValueError):
                self.normalize(data)

    def test_missing_or_invalid_identity_is_rejected(self):
        for mutation in (
            lambda d: d["results"][0].pop("seller"),
            lambda d: d["results"][0]["seller"].update({"id": 0}),
            lambda d: d["results"][0].update({"id": "MLA1"}),
            lambda d: d["results"][0].update({"id": 1}),
        ):
            data = payload()
            mutation(data)
            with self.assertRaises(ValueError):
                self.normalize(data)

    def test_invalid_permalink_and_category_are_rejected(self):
        for field, value in (("permalink", "http://insecure.example"), ("category_id", "XYZ1")):
            data = payload()
            data["results"][0][field] = value
            with self.assertRaises(ValueError):
                self.normalize(data)

    def test_paging_contract(self):
        with self.assertRaises(ValueError):
            self.normalize(payload(paging={"total": 1, "offset": 0}))
        with self.assertRaises(ValueError):
            self.normalize(payload(paging={"total": 1, "offset": 0, "limit": 101}))
        with self.assertRaises(ValueError):
            self.normalize(payload(paging={"total": True, "offset": 0, "limit": 50}))

    def test_historical_capture_replays_with_the_current_reference_day(self):
        old = "2026-12-01T10:00:00Z"
        result = mercadolibre.normalize_search(
            payload(), query_ref="query-001", captured_at=old, api_version=API_VERSION, today="2026-12-20")
        self.assertEqual(result["captured_at"], old)
        with self.assertRaises(ValueError):
            mercadolibre.normalize_search(
                payload(), query_ref="query-001", captured_at=old, api_version=API_VERSION, today="2026-12-15")

    def test_query_and_api_version_are_strict(self):
        for query in ("", "has space", "https://example.com", "a" * 129):
            with self.assertRaises(ValueError):
                mercadolibre.normalize_search(payload(), query_ref=query, captured_at=CAPTURED, api_version=API_VERSION, today=CAPTURED[:10])
        for version in ("", "v 1", 1, None):
            with self.assertRaises(ValueError):
                mercadolibre.normalize_search(payload(), query_ref="query-001", captured_at=CAPTURED, api_version=version, today=CAPTURED[:10])

    def test_duplicate_items_are_deduplicated(self):
        data = payload()
        data["results"].append(dict(data["results"][0]))
        result = self.normalize(data)
        self.assertEqual(len(result["records"]), 2)


if __name__ == "__main__":
    unittest.main()
