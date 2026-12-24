import unittest

from intelligence import evidence_connector as connectors

TODAY = "2026-12-16"


def declaration(**overrides):
    data = {
        "schema": connectors.SCHEMA,
        "source_kind": "mercado_libre_api",
        "access_mode": "official_api",
        "authorization_state": "requires_approval",
        "authorization_ref": None,
        "ttl_seconds": 86400,
        "dedupe_fields": ["item_id", "seller_id"],
        "provenance_fields": ["source_url", "captured_at", "payload_sha256"],
        "rate_limit_note": "429 on quota; backoff with jitter",
        "last_verified_on": "2026-12-16",
        "doc_ref": "research-2026-12-16",
    }
    data.update(overrides)
    return data


class EvidenceConnectorTests(unittest.TestCase):
    def test_valid_declaration_normalizes(self):
        declared = connectors.declare(declaration(), today=TODAY)
        self.assertEqual(declared["source_kind"], "mercado_libre_api")
        self.assertEqual(declared["dedupe_fields"], ["item_id", "seller_id"])
        self.assertEqual(declared["authorization_state"], "requires_approval")
        self.assertEqual(declared["last_verified_on"], TODAY)

    def test_unknown_source_kind_is_rejected(self):
        with self.assertRaises(ValueError):
            connectors.declare(declaration(source_kind="scraped_site"), today=TODAY)

    def test_unknown_access_mode_is_rejected(self):
        with self.assertRaises(ValueError):
            connectors.declare(declaration(access_mode="headless_scrape"), today=TODAY)

    def test_unknown_authorization_state_is_rejected(self):
        with self.assertRaises(ValueError):
            connectors.declare(declaration(authorization_state="yes"), today=TODAY)

    def test_extra_or_missing_fields_are_rejected(self):
        with self.assertRaises(ValueError):
            connectors.declare({**declaration(), "extra": 1}, today=TODAY)
        missing = declaration()
        del missing["doc_ref"]
        with self.assertRaises(ValueError):
            connectors.declare(missing, today=TODAY)

    def test_ttl_bounds_and_strict_integer(self):
        for ttl in (-1, connectors.MAX_TTL_SECONDS + 1, True, "86400", 1.5):
            with self.assertRaises(ValueError):
                connectors.declare(declaration(ttl_seconds=ttl), today=TODAY)

    def test_dedupe_fields_are_closed_and_unique(self):
        for fields in ([], ["item_id", "item_id"], ["item_id", "unknown"], ["item_id"] * 9):
            with self.assertRaises(ValueError):
                connectors.declare(declaration(dedupe_fields=fields), today=TODAY)

    def test_provenance_requires_capture_time_and_hash(self):
        with self.assertRaises(ValueError):
            connectors.declare(declaration(provenance_fields=["source_url", "captured_at"]), today=TODAY)
        with self.assertRaises(ValueError):
            connectors.declare(declaration(provenance_fields=["captured_at", "payload_sha256", "unknown"]), today=TODAY)

    def test_future_verification_date_is_rejected(self):
        with self.assertRaises(ValueError):
            connectors.declare(declaration(last_verified_on="2026-12-17"), today=TODAY)
        for impossible in ("2026-02-31", "2026-13-01", "0000-01-01"):
            with self.subTest(impossible=impossible), self.assertRaises(ValueError):
                connectors.declare(declaration(last_verified_on=impossible), today=TODAY)

    def test_authorized_connector_requires_its_authorization_reference(self):
        with self.assertRaises(ValueError):
            connectors.declare(declaration(authorization_state="authorized"), today=TODAY)
        declared = connectors.declare(
            declaration(authorization_state="authorized", authorization_ref="auth-1"), today=TODAY)
        self.assertTrue(connectors.capture_allowed(declared))

    def test_opaque_reference_policy(self):
        for value in ("", "has space", "https://example.com/doc", "a" * 129):
            with self.assertRaises(ValueError):
                connectors.declare(declaration(doc_ref=value), today=TODAY)

    def test_dedupe_key_is_stable_and_order_independent(self):
        declared = connectors.declare(declaration(), today=TODAY)
        first = connectors.dedupe_key(declared, {"seller_id": "s1", "item_id": "MCO1"})
        second = connectors.dedupe_key(declared, {"item_id": "MCO1", "seller_id": "s1"})
        self.assertEqual(first, second)
        self.assertEqual(len(first), 64)
        different = connectors.dedupe_key(declared, {"item_id": "MCO2", "seller_id": "s1"})
        self.assertNotEqual(first, different)

    def test_dedupe_key_requires_exact_fields(self):
        declared = connectors.declare(declaration(), today=TODAY)
        with self.assertRaises(ValueError):
            connectors.dedupe_key(declared, {"item_id": "MCO1"})
        with self.assertRaises(ValueError):
            connectors.dedupe_key(declared, {"item_id": "MCO1", "seller_id": "s1", "country": "CO"})
        with self.assertRaises(ValueError):
            connectors.dedupe_key(declared, {"item_id": "", "seller_id": "s1"})

    def test_capture_only_when_authorized(self):
        declared = connectors.declare(declaration(), today=TODAY)
        self.assertFalse(connectors.capture_allowed(declared))
        authorized = connectors.declare(
            declaration(authorization_state="authorized", authorization_ref="auth-1"), today=TODAY)
        self.assertTrue(connectors.capture_allowed(authorized))


if __name__ == "__main__":
    unittest.main()
