import json
import sqlite3
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest import mock

import intelligence.market_run as market_run
from intelligence.market_ingest import CANDIDATE_SOURCE, utc_now
from intelligence.market_review import approve, pending
from intelligence.market_sources import MarketSource
from intelligence.market_store import open_store
from intelligence.storage import CommercialStore
from intelligence.store_probe import PoliteFetcher, Response

VT = MarketSource("vt", "vt.example.co", "vtex-search", "usable", "fixture", "2026-12-01")
QUERY = "https://vt.example.co/api/catalog_system/pub/products/search?ft=termo%20acero%20inoxidable&_from=0&_to=9"


def product(price, name="Termo Acero Inoxidable 500 ml", pid="1", ean="660902607495"):
    return [{"productId": pid, "productName": name, "brand": "Cliff", "link": f"https://vt.example.co/caramañola-{pid}/p",
             "items": [{"ean": ean, "sellers": [{"sellerName": "VT", "commertialOffer":
                       {"Price": price, "IsAvailable": True, "AvailableQuantity": 2}}]}]}]


class Clock:
    """Strictly increasing UTC seconds in the past, so captures never collide or lie in the future."""
    def __init__(self):
        self.t = utc_now() - timedelta(minutes=30)

    def __call__(self):
        self.t += timedelta(seconds=1)
        return self.t


class MarketIngestTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = open_store(str(Path(self.tmp.name) / "market.sqlite"))
        self.cdb = sqlite3.connect(Path(self.tmp.name) / "commercial.sqlite")
        self.addCleanup(self.db.close)
        self.addCleanup(self.cdb.close)
        self.store = CommercialStore(self.cdb)
        self.body = product(25600.0)
        self.fetcher = PoliteFetcher(open=lambda u, t: Response(200, "application/json", json.dumps(self.body).encode())
                                     if u == QUERY else Response(404, "", b""), clock=lambda: 0.0, sleep=lambda s: None)
        self.candidates = [{"id": "BK-CAND-001", "name": "Termo acero inoxidable 500 ml", "category": None,
                            "priority": "alta", "dropi_id": None, "bakata_price_minor": None}]
        patcher = mock.patch.object(market_run, "utc_now", Clock())
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_once(self):
        return market_run.run(self.db, self.candidates, [VT], self.fetcher, {}, self.store)

    def test_provenance_queue_and_review_flow(self):
        report = self.run_once()
        self.assertEqual(report["commercial_archive"], {"candidates": 1, "listings": 1, "queued_for_review": 1})
        # Listing stored in the existing archive with provenance (approval ref + response endpoint, no query).
        listing = self.cdb.execute("SELECT source, external_id, url, price_minor FROM observations WHERE source='vt'").fetchone()
        self.assertEqual(listing[:2], ("vt", "1"))
        self.assertEqual(listing[2], "https://vt.example.co/carama%C3%B1ola-1/p")
        self.assertEqual(listing[3], 2560000)
        capture = self.cdb.execute("SELECT url, approval_ref FROM captures WHERE source='vt'").fetchone()
        self.assertEqual(capture, ("https://vt.example.co/api/catalog_system/pub/products/search",
                                   "owner-public-low-volume-2026-12-01"))
        self.assertEqual(self.cdb.execute("SELECT count(*) FROM observations WHERE source=?", (CANDIDATE_SOURCE,)).fetchone()[0], 1)
        queue = pending(self.db)
        self.assertEqual([(q["candidate_id"], q["market_state"], q["listing_gtin"]) for q in queue],
                         [("BK-CAND-001", "probable", "00660902607495")])

        args = dict(candidate_id="BK-CAND-001", source="vt", external_id="1", actor_ref="operator",
                    review_ref="TICKET-1", candidate_evidence_ref="dropi-2213796")
        with self.assertRaises(ValueError):            # title similarity alone is never approvable
            approve(self.db, self.store, **args, variants_confirmed=True)
        with self.assertRaises(ValueError):            # variant equivalence must be explicit
            approve(self.db, self.store, **args, candidate_gtin="660902607495")
        review_id = approve(self.db, self.store, **args, candidate_gtin="660902607495", variants_confirmed=True)
        stored = self.store.review("equivalence", review_id)
        self.assertIsNotNone(stored)
        self.assertEqual(pending(self.db), [])

        # Next run: the approved pair is reported as confirmed and stays approved.
        self.body = product(23040.0)
        second = self.run_once()
        listing = second["candidates"][0]["listings"][0]
        self.assertEqual((listing["state"], listing["price_change_pct"]), ("confirmed", -10.0))
        self.assertEqual(second["candidates"][0]["confirmed"], 1)
        self.assertEqual(self.db.execute("SELECT status FROM review_queue").fetchall(), [("approved",)])
        self.assertEqual(self.cdb.execute("SELECT count(*) FROM observations WHERE source='vt'").fetchone()[0], 2)

    def test_gtin_conflict_cannot_be_approved(self):
        self.run_once()
        with self.assertRaises(ValueError):
            approve(self.db, self.store, candidate_id="BK-CAND-001", source="vt", external_id="1", actor_ref="op",
                    review_ref="T-2", candidate_evidence_ref="dropi-x", candidate_gtin="4006381333931",
                    variants_confirmed=True)
        self.assertEqual(len(pending(self.db)), 1)

    def test_market_archive_v1_migrates_additively(self):
        path = Path(self.tmp.name) / "v1.sqlite"
        legacy = sqlite3.connect(path)
        from intelligence.market_store import APPLICATION_ID, SCHEMA
        legacy.executescript(SCHEMA)
        legacy.execute(f"PRAGMA application_id={APPLICATION_ID}")
        legacy.execute("PRAGMA user_version=1")
        legacy.commit()
        legacy.close()
        migrated = open_store(str(path))
        self.assertEqual(migrated.execute("PRAGMA user_version").fetchone()[0], 2)
        self.assertEqual(migrated.execute("SELECT count(*) FROM review_queue").fetchone()[0], 0)
        migrated.close()


if __name__ == "__main__":
    unittest.main()
