from dataclasses import replace
import json
from pathlib import Path
import tempfile
import unittest

from intelligence.bif_catalog import ingest_fixture, snapshot_pages
from intelligence.bif_filter import FilterPolicy
from intelligence.bif_market import FixtureListing, FixtureSearch
from intelligence.bif_economics import FixtureCosts
from intelligence.bif_orchestrator import plan, research_plan, execute
from intelligence.research_local_census import LocalCensus
from intelligence.research_local_history import LocalHistory
from intelligence.research_local_receipts import LocalReceipts
from test_research_local_census import NOW, raw


class BifOrchestratorTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.history = LocalHistory.initialize(self.root / "history.sqlite")
        self.addCleanup(self.history.close)

    def capture(self, name, at, stocks):
        receipts = LocalReceipts.initialize(self.root / (name + ".sqlite"))
        self.addCleanup(receipts.close)
        census = LocalCensus(receipts, name)
        census.initialize(max_page=1)
        window = census.start_window(last=1, until=at+600, now=at,
                                     operator="ci", source_ref="fixture-bif")
        attempt = census.reserve(1, now=at)["attempt"]
        data = json.loads(raw(window, 1, at, count=len(stocks)))
        for row, stock in zip(data["rows"], stocks):
            row.update(categories=["Hogar"], title="Botella acero 500 ml",
                       simple_stock=stock)
        census.persist(1, attempt, json.dumps(data).encode(), now=at)
        census.close_window(now=at)
        ingest_fixture(self.history, census, now=at)

    def test_end_to_end_global_budget_and_replay(self):
        self.capture("fixture-a", NOW, [5, 10, 30, 20, 0])
        frozen = plan(self.history, now=NOW, page_size=2,
                      policy=FilterPolicy(shortlist_limit=2))
        self.assertEqual(frozen.shortlist, ("synthetic:dropify:7:3", "synthetic:dropify:7:4"))
        self.assertEqual([len(p) for p in frozen.pages], [2, 2, 1])
        self.assertEqual(frozen.filters[0].shortlist, ())
        ident = frozen.shortlist[0]
        searches = (FixtureSearch(ident, "ok", (
            FixtureListing("fixture:a", "Botella acero 500 ml", "COP", 100000, True),)),)
        market = research_plan(frozen, searches)[1]
        cost = FixtureCosts(ident, market["report_digest"], "fixture-cost", NOW,
                            40000, 10000, 0, 5000, 0, 1000)
        report = execute(frozen, searches, (cost,))
        self.assertEqual(report["counts"]["shortlisted"], 2)
        self.assertEqual(report["scanned"], 5)
        self.assertEqual(report["results"][0]["scenarios"]["median"]["contribution_minor"], 35000)
        self.assertIsNone(report["results"][1]["scenarios"])
        self.assertFalse(report["commercial_authorized"])
        self.assertFalse(report["coverage_verified"])
        self.assertEqual(report["provider_queries"], 0)
        self.assertEqual(report, execute(frozen, searches, (cost,)))
        self.assertEqual(frozen, plan(self.history, now=NOW, page_size=2,
                                     policy=frozen.policy))

    def test_frozen_snapshot_survives_new_history(self):
        self.capture("fixture-a", NOW, [10, 20])
        before = plan(self.history, now=NOW, page_size=1)
        old_report = execute(before)
        self.capture("fixture-b", NOW+20, [30, 5])
        after = plan(self.history, now=NOW+20, page_size=1)
        self.assertNotEqual(before.digest, after.digest)
        self.assertEqual(old_report, execute(before))
        self.assertEqual(after.shortlist[0], "synthetic:dropify:7:1")

    def test_truncation_and_exact_boundary(self):
        self.capture("fixture-a", NOW, [5, 6, 7, 8])
        p = plan(self.history, now=NOW, page_size=2, max_pages=1)
        self.assertTrue(execute(p)["truncated"])
        self.assertEqual(execute(p)["scanned"], 2)
        p = plan(self.history, now=NOW, page_size=2, max_pages=2)
        self.assertFalse(execute(p)["truncated"])
        self.assertFalse(execute(p)["coverage_verified"])

    def test_invalid_scope_and_allocation(self):
        self.capture("fixture-a", NOW, [5, 10])
        p = plan(self.history, now=NOW, policy=FilterPolicy(shortlist_limit=1))
        outside = FixtureSearch("synthetic:dropify:7:1", "ok")
        with self.assertRaises(ValueError):
            execute(p, (outside,))
        with self.assertRaises(ValueError):
            execute(replace(p, shortlist=()))
        with self.assertRaises(ValueError):
            execute(p, (), (FixtureCosts(p.shortlist[0], "0"*64, "fixture-a", NOW),))

    def test_empty_and_bounds(self):
        p = plan(self.history, now=NOW)
        self.assertEqual(execute(p)["scanned"], 0)
        self.assertEqual(execute(p)["results"], [])
        for kwargs in ({"max_pages": 11}, {"page_size": 101}, {"page_size": True}):
            with self.assertRaises(ValueError):
                plan(self.history, now=NOW, **kwargs)
        self.history.db.execute("BEGIN")
        try:
            with self.assertRaises(ValueError):
                snapshot_pages(self.history, now=NOW)
        finally:
            self.history.db.rollback()

    def test_snapshot_failure_releases_transaction(self):
        self.capture("fixture-a", NOW, [5])
        self.history.db.execute("UPDATE events SET payload='{}'")
        with self.assertRaises(ValueError):
            plan(self.history, now=NOW)
        self.assertFalse(self.history.db.in_transaction)


if __name__ == "__main__":
    unittest.main()
