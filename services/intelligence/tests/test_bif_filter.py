import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from dataclasses import replace

from intelligence.bif_catalog import candidates, ingest_fixture
from intelligence.bif_filter import FilterPolicy, screen
from intelligence.research_local_census import LocalCensus
from intelligence.research_local_history import LocalHistory
from intelligence.research_local_receipts import LocalReceipts
from test_research_local_census import raw, NOW


class BifFilterTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.h = LocalHistory.initialize(self.root / "history.sqlite")
        self.addCleanup(self.h.close)

    def ingest(self, changes):
        r = LocalReceipts.initialize(self.root / "receipts.sqlite")
        self.addCleanup(r.close)
        c = LocalCensus(r, "fixture-filter")
        c.initialize(max_page=1)
        p = c.start_window(last=1, until=NOW+600, now=NOW, operator="ci",
                           source_ref="fixture-bif")
        attempt = c.reserve(1, now=NOW)["attempt"]
        data = json.loads(raw(p, 1, NOW, count=len(changes)))
        for row, change in zip(data["rows"], changes):
            row.update(categories=["Hogar"])
            row.update(change)
        c.persist(1, attempt, json.dumps(data).encode(), now=NOW)
        c.close_window(now=NOW)
        ingest_fixture(self.h, c, now=NOW)

    def test_stock_and_data_quality(self):
        self.ingest([{}, {"simple_stock": 0}, {"simple_stock": None},
                     {"type": "unresolved", "simple_stock": None}, {"categories": []},
                     {"simple_stock": 4}, {"base_price": None}])
        r = screen(self.h, now=NOW)
        self.assertEqual([d.state for d in r.decisions],
                         ["shortlisted", "watch", "review", "review", "review",
                          "watch", "shortlisted"])
        self.assertIn("acquisition-cost-unknown", r.decisions[0].evidence_flags)
        self.assertIn("base-price-unknown", r.decisions[-1].evidence_flags)
        self.assertFalse(r.summary()["commercial_authorized"])
        self.assertFalse(r.summary()["coverage_verified"])
        self.assertEqual(r.summary()["provider_queries"], 0)

    def test_ranking_orders_by_state_then_reported_stock(self):
        self.ingest([{}, {"simple_stock": 0}, {"simple_stock": None},
                     {"simple_stock": 4}, {"simple_stock": 9}])
        r = screen(self.h, now=NOW)
        ranking = r.ranking()
        weights = {"shortlisted": 0, "eligible": 1, "watch": 2, "review": 3,
                   "excluded": 4, "blocked": 5}
        self.assertEqual({d.candidate_id for d in ranking},
                         {d.candidate_id for d in r.decisions})
        self.assertEqual([weights[d.state] for d in ranking],
                         sorted(weights[d.state] for d in ranking))
        for state in {d.state for d in ranking}:
            stocks = [d.stock_reported or 0 for d in ranking if d.state == state]
            self.assertEqual(stocks, sorted(stocks, reverse=True))

    def test_category_policy_and_precedence(self):
        self.ingest([{"categories": ["  Electrónica  "]},
                     {"categories": ["Hogar", "Restringida"]}, {}])
        p = FilterPolicy(review_categories=("ELECTRÓNICA",),
                         excluded_categories=("restringida",))
        r = screen(self.h, now=NOW, policy=p)
        self.assertEqual([d.state for d in r.decisions], ["review", "excluded", "shortlisted"])
        self.assertEqual(p.digest, FilterPolicy(review_categories=(" electrónica ",),
                                                excluded_categories=("RESTRINGIDA",)).digest)
        self.assertEqual([d.state for d in screen(self.h, now=NOW+86401, policy=p).decisions],
                         ["blocked"]*3)

    def test_budget_and_deterministic_order(self):
        self.ingest([{"simple_stock": 5}, {"simple_stock": 10}, {"simple_stock": 10}])
        p = FilterPolicy(shortlist_limit=1)
        a = screen(self.h, now=NOW, policy=p)
        self.assertEqual(a, screen(self.h, now=NOW, policy=p))
        self.assertEqual(a.shortlist, ("synthetic:dropify:7:2",))
        self.assertEqual(a.summary()["counts"]["watch"], 2)
        self.assertEqual(sum(a.summary()["counts"].values()), 3)
        self.assertNotEqual(a.policy_digest, FilterPolicy().digest)

    def test_future_and_unknown_flag(self):
        self.ingest([{}])
        self.assertEqual(screen(self.h, now=NOW-1).decisions[0].state, "blocked")
        row = candidates(self.h, now=NOW)[0]
        with patch("intelligence.bif_filter.candidates",
                   return_value=(replace(row, quality_flags=("unexpected",)),)):
            self.assertEqual(screen(self.h, now=NOW).decisions[0].state, "blocked")

    def test_invalid_policy(self):
        for kwargs in ({"min_stock": True}, {"min_stock": 0},
                       {"shortlist_limit": 21}, {"review_categories": ("A", "a")},
                       {"review_categories": ("a",), "excluded_categories": ("A",)}):
            with self.assertRaises(ValueError):
                FilterPolicy(**kwargs)

    def test_empty_and_page_scope(self):
        self.assertEqual(screen(self.h, now=NOW).shortlist, ())
        self.ingest([{}, {}, {}])
        r = screen(self.h, now=NOW, limit=1, offset=1)
        self.assertEqual(r.summary()["evaluated"], 1)
        self.assertEqual(r.summary()["scope"], "candidate-page")
        self.assertEqual(r.summary()["offset"], 1)
        self.assertEqual(r.shortlist, ("synthetic:dropify:7:2",))

    def test_duplicate_identity_fails(self):
        self.ingest([{}])
        row = candidates(self.h, now=NOW)[0]
        with patch("intelligence.bif_filter.candidates", return_value=(row, row)):
            with self.assertRaisesRegex(ValueError, "Duplicate"):
                screen(self.h, now=NOW)


if __name__ == "__main__":
    unittest.main()
