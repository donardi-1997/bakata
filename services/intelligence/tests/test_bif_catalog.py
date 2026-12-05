import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from intelligence.bif_catalog import candidates, ingest_fixture
from intelligence.research_local_census import LocalCensus
from intelligence.research_local_history import LocalHistory
from intelligence.research_local_receipts import LocalReceipts
from test_research_local_census import raw, NOW


class BifCatalogTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / "history.sqlite"
        self.h = LocalHistory.initialize(self.path)
        self.addCleanup(self.h.close)
        self.serial = 0

    def census(self, name, at, ids, *, changes=None, ceiling=False):
        self.serial += 1
        r = LocalReceipts.initialize(self.root / f"source-{self.serial}.sqlite")
        self.addCleanup(r.close)
        c = LocalCensus(r, name)
        c.initialize(max_page=1 if ceiling else 2)
        p = c.start_window(last=1, until=at+600, now=at, operator="ci",
                           source_ref="fixture-bif")
        attempt = c.reserve(1, now=at)["attempt"]
        data = json.loads(raw(p, 1, at, count=len(ids)))
        for row, ident in zip(data["rows"], ids):
            row.update(external_id=str(ident), sku="shared")
            row.update((changes or {}).get(ident, {}))
        c.persist(1, attempt, json.dumps(data).encode(), now=at)
        c.close_window(now=at)
        return c

    def test_identity_replay_and_reopen(self):
        c = self.census("fixture-a", NOW, [2, 10])
        first = ingest_fixture(self.h, c, now=NOW)
        self.assertEqual(first, ingest_fixture(self.h, c, now=NOW))
        h = LocalHistory(self.path)
        self.addCleanup(h.close)
        result = candidates(h, now=NOW)
        self.assertEqual([r.external_id for r in result], ["2", "10"])
        self.assertEqual(len({r.candidate_id for r in result}), 2)
        self.assertEqual(len(h.history("2")), 1)
        self.assertEqual(result[0].mode, "synthetic")
        self.assertFalse(result[0].commercial_authorized)
        self.assertIsNone(result[0].acquisition_cost_minor)
        self.assertIsNone(result[0].currency)
        self.assertEqual(len(result[0].page_sha256), 64)
        self.assertEqual(candidates(h, now=NOW, limit=1, offset=1), result[1:])

    def test_history_prices_and_stock(self):
        a = self.census("fixture-a", NOW, [1, 2])
        b = self.census("fixture-b", NOW+20, [1, 2], changes={
            1: {"base_price": "8000.25", "simple_stock": 0},
            2: {"base_price": "7000.00"}})
        ingest_fixture(self.h, a, now=NOW)
        summary = ingest_fixture(self.h, b, now=NOW+20)
        self.assertEqual((summary["price_changes"], summary["stock_changes"]), (1, 1))
        r = candidates(self.h, now=NOW+20)[0]
        self.assertEqual(r.base_price_reported, "8000.25")
        self.assertEqual((r.first_seen, r.last_seen), (NOW, NOW+20))
        self.assertIn("stock-reported-zero", r.quality_flags)
        self.assertEqual(len(self.h.history("1")), 2)

    def test_partial_missing_is_not_zero(self):
        a = self.census("fixture-a", NOW, [100])
        b = self.census("fixture-b", NOW+20, list(range(1, 11)), ceiling=True)
        ingest_fixture(self.h, a, now=NOW)
        ingest_fixture(self.h, b, now=NOW+20)
        r = candidates(self.h, now=NOW+20)[-1]
        self.assertEqual(r.external_id, "100")
        self.assertEqual(r.stock_reported, 5)
        self.assertIn("not-in-latest-round", r.quality_flags)
        self.assertNotIn("not-observed", r.quality_flags)

    def test_unknown_stale_and_future(self):
        a = self.census("fixture-a", NOW, [1], changes={
            1: {"type": "unresolved", "simple_stock": None, "base_price": None}})
        ingest_fixture(self.h, a, now=NOW)
        flags = candidates(self.h, now=NOW+86401)[0].quality_flags
        for flag in ("variant-unresolved", "stock-unknown", "base-price-unknown",
                     "stale-observation", "category-missing"):
            self.assertIn(flag, flags)
        self.assertIn("future-observation", candidates(self.h, now=NOW-1)[0].quality_flags)

    def test_terminal_missing_is_not_deletion(self):
        a = self.census("fixture-a", NOW, [1])
        b = self.census("fixture-b", NOW+20, [])
        ingest_fixture(self.h, a, now=NOW)
        ingest_fixture(self.h, b, now=NOW+20)
        r = candidates(self.h, now=NOW+20)[0]
        self.assertIn("not-observed", r.quality_flags)
        self.assertEqual(r.stock_reported, 5)

    def test_digest_mismatch_and_conflicting_round(self):
        a = self.census("fixture-a", NOW, [1])
        with self.assertRaisesRegex(ValueError, "evidence changed"):
            self.h.import_census(a, now=NOW, expected_digest="0"*64)
        self.assertEqual(candidates(self.h, now=NOW), ())
        ingest_fixture(self.h, a, now=NOW)
        b = self.census("fixture-a", NOW+20, [2])
        with self.assertRaises(ValueError):
            ingest_fixture(self.h, b, now=NOW+20)
        self.assertEqual(len(candidates(self.h, now=NOW+20)), 1)

    def test_import_limit_and_invalid_pagination(self):
        a = self.census("fixture-a", NOW, [1, 2])
        with patch("intelligence.bif_capture.MAX_PILOT_ROWS", 1):
            with self.assertRaises(ValueError):
                ingest_fixture(self.h, a, now=NOW)
        self.assertEqual(candidates(self.h, now=NOW), ())
        for limit in (0, 101, True):
            with self.assertRaises(ValueError):
                candidates(self.h, now=NOW, limit=limit)

    def test_inconsistent_event_blocks_read(self):
        a = self.census("fixture-a", NOW, [1])
        ingest_fixture(self.h, a, now=NOW)
        self.h.db.execute("UPDATE events SET payload='{}'")
        with self.assertRaises(ValueError):
            candidates(self.h, now=NOW)


if __name__ == "__main__":
    unittest.main()
