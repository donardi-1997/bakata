import hashlib
import json
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from intelligence.dropify_bridge import BridgeArchive
from intelligence.market_dropi import catalog_candidates, load, market_to_base_ratio


class MarketDropiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "bridge.sqlite"
        self.now = datetime(2026, 11, 26, 20, tzinfo=timezone.utc)
        with sqlite3.connect(self.path) as db:
            archive = BridgeArchive(db)
            for hours, price in ((30, "9000.00"), (2, "7000.25")):
                row = {"external_id": "2213796", "sku": "025216", "title": "Repisa flotante", "type": "simple",
                       "base_price": price, "suggested_price": "17000", "simple_stock": 41,
                       "categories": ["Hogar"], "warehouse": "Fixture"}
                other = {"external_id": "17", "sku": "A-17", "title": "Lámpara de escritorio", "type": "simple",
                         "base_price": "12000", "suggested_price": None, "simple_stock": 0,
                         "categories": ["Iluminación"], "warehouse": "Fixture"}
                raw = json.dumps({"schema": "bakata-dropify-bridge-v1",
                                  "captured_at": (self.now - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                                  "store_id": "7", "page": 1, "page_size": 10, "offset": 0, "possible_next": False,
                                  "approval_ref": "fixture", "query_sha256": hashlib.sha256(b"").hexdigest(),
                                  "rows": [row, other]}).encode()
                archive.ingest(raw, "fixture", self.now)
        self.candidates = [{"id": "BK-CAND-005", "dropi_id": "2213796"}, {"id": "BK-CAND-001", "dropi_id": None},
                           {"id": "BK-CAND-024", "dropi_id": "347022"}]

    def test_latest_fresh_observation_and_explicit_statuses(self):
        out = load(self.path, "7", self.candidates, self.now)
        self.assertEqual(out["BK-CAND-005"]["status"], "fresh")
        self.assertEqual(out["BK-CAND-005"]["base_price_minor"], 700025)     # latest capture, not the older one
        self.assertEqual(out["BK-CAND-005"]["simple_stock"], 41)
        self.assertEqual(out["BK-CAND-001"], {"status": "no_dropi_id"})
        self.assertEqual(out["BK-CAND-024"]["status"], "not_captured")
        self.assertEqual(market_to_base_ratio(2100075, out["BK-CAND-005"]), "3.00")

    def test_stale_data_is_not_used_and_archive_is_untouched(self):
        before = self.path.read_bytes()
        out = load(self.path, "7", self.candidates, self.now + timedelta(days=2))
        self.assertEqual(out["BK-CAND-005"]["status"], "stale")
        self.assertIsNone(market_to_base_ratio(2100075, out["BK-CAND-005"]))
        self.assertEqual(self.path.read_bytes(), before)

    def test_bridge_candidates_are_direct_read_only_and_paginated(self):
        before = self.path.read_bytes()
        first = catalog_candidates(self.path, "7", limit=1, offset=0)
        second = catalog_candidates(self.path, "7", limit=1, offset=1)
        self.assertEqual(first[0]["id"], "dropi-7-17")
        self.assertEqual(first[0]["name"], "Lámpara de escritorio")
        self.assertEqual(first[0]["supplier_stock_reported"], 0)
        self.assertEqual(first[0]["supplier_base_price_reported"], "12000")
        self.assertEqual(first[0]["bakata_price_minor"], None)
        self.assertEqual(second[0]["id"], "dropi-7-2213796")
        self.assertEqual(second[0]["supplier_approval_ref"], "fixture")
        self.assertRegex(second[0]["supplier_page_sha256"], r"^[0-9a-f]{64}$")
        self.assertEqual(self.path.read_bytes(), before)

    def test_bridge_candidate_pagination_and_provenance_are_required(self):
        with self.assertRaises(ValueError):
            catalog_candidates(self.path, "7", limit=61)
        with self.assertRaises(ValueError):
            catalog_candidates(self.path, "7", limit=1, offset=-1)
        other = Path(self.tmp.name) / "other.sqlite"
        sqlite3.connect(other).execute("CREATE TABLE x(a)").connection.commit()
        with self.assertRaises(ValueError):
            catalog_candidates(other, "7")

    def test_foreign_database_and_invalid_store_rejected(self):
        other = Path(self.tmp.name) / "other.sqlite"
        sqlite3.connect(other).execute("CREATE TABLE x(a)").connection.commit()
        with self.assertRaises(ValueError):
            load(other, "7", self.candidates, self.now)
        with self.assertRaises(ValueError):
            load(self.path, "7; DROP", self.candidates, self.now)


if __name__ == "__main__":
    unittest.main()
