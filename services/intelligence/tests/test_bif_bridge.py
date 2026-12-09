from contextlib import closing
from datetime import datetime, timezone
import hashlib
from pathlib import Path
import sqlite3
import tempfile
import unittest

from intelligence.bif_catalog import ObservedCandidate, bridge_candidates
from intelligence.bif_filter import FilterPolicy, screen_bridge, screen_rows
from intelligence.dropify_bridge import BridgeArchive
import test_research_live_pilot as fixtures


class BridgeFunnelTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name)/"bridge.sqlite"
        self.fixture = fixtures.LivePilotTests(methodName="test_partial_stop_archive_and_no_replay")
        self.fixture.now = 1795748400
        with closing(sqlite3.connect(self.path)) as db:
            archive = BridgeArchive(db)
            raw = self.fixture.raw({"run": "pilot-ci", "store": "1", "page": 1}, count=3)
            archive.ingest(raw, "ci", datetime.fromtimestamp(self.fixture.now, timezone.utc))
        self.now = self.fixture.now + 10

    def test_bridge_rows_are_observed_not_synthetic(self):
        rows = bridge_candidates(self.path, "1", now=self.now, limit=10)
        self.assertEqual(len(rows), 3)
        for row in rows:
            self.assertIsInstance(row, ObservedCandidate)
            self.assertEqual(row.mode, "observed-bridge")
            self.assertTrue(row.candidate_id.startswith("dropi-1-"))
            self.assertEqual(row.first_seen, self.fixture.now)
            self.assertEqual(row.last_seen, self.fixture.now)
            self.assertIn("currency-unverified", row.quality_flags)
            self.assertIn("acquisition-cost-unknown", row.quality_flags)
            self.assertIn("category-missing", row.quality_flags)

    def test_bridge_screening_is_bounded_and_never_authorizes_sale(self):
        result = screen_bridge(self.path, "1", now=self.now,
                               policy=FilterPolicy(min_stock=5), limit=10)
        summary = result.summary()
        self.assertEqual(summary["mode"], "observed-bridge")
        self.assertEqual(summary["evaluated"], 3)
        self.assertEqual(summary["counts"]["review"], 3)
        self.assertEqual(summary["counts"]["shortlisted"], 0)
        self.assertFalse(summary["coverage_verified"])
        self.assertFalse(summary["commercial_authorized"])
        self.assertEqual(summary["provider_queries"], 0)
        self.assertEqual(screen_rows((), now=self.now, policy=FilterPolicy(),
                                     limit=10, offset=0).summary()["mode"], "synthetic")

    def test_stale_and_future_observations_block(self):
        stale = screen_bridge(self.path, "1", now=self.fixture.now + 2*86400, limit=10)
        self.assertEqual(stale.summary()["counts"]["blocked"], 3)
        future = screen_bridge(self.path, "1", now=self.fixture.now - 60, limit=10)
        self.assertEqual(future.summary()["counts"]["blocked"], 3)

    def test_pagination_bounds_and_read_only_archive(self):
        before = hashlib.sha256(self.path.read_bytes()).hexdigest()
        for bad in (0, 61):
            with self.subTest(limit=bad), self.assertRaises(ValueError):
                bridge_candidates(self.path, "1", now=self.now, limit=bad)
        self.assertEqual(bridge_candidates(self.path, "1", now=self.now, limit=10, offset=10), ())
        self.assertEqual(hashlib.sha256(self.path.read_bytes()).hexdigest(), before)


if __name__ == "__main__":
    unittest.main()
