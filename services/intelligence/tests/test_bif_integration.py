from dataclasses import replace
import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from intelligence.bif_catalog import Candidate
from intelligence.bif_filter import FilterPolicy
from intelligence.bif_orchestrator import _allocate
from intelligence.bif_ledger import FunnelLedger
from intelligence.bif_integration import review_bundle, agent_pages, build_agent_inputs
from test_research_local_census import NOW


class BifIntegrationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "runs.sqlite"
        self.ledger = FunnelLedger.initialize(self.path)
        self.addCleanup(self.ledger.close)
        digest = hashlib.sha256(b"fixture").hexdigest()
        rows = tuple(Candidate("synthetic:dropify:7:" + str(i), str(i),
                               "Botella acero 500 ml", "", "simple", ("Hogar",),
                               "", None, None, stock, NOW, NOW, "fixture-a",
                               digest, digest,
                               ("currency-unverified", "acquisition-cost-unknown"))
                     for i, stock in ((1, 5), (2, 20), (3, 10)))
        self.plan = _allocate(now=NOW, policy=FilterPolicy(shortlist_limit=2),
                              page_size=1, max_pages=3,
                              history_head=("fixture-a", digest, NOW),
                              pages=tuple((row,) for row in rows), truncated=False)
        self.run = self.ledger.register(self.plan, now=NOW)

    def complete(self, run=None):
        run = self.run if run is None else run
        lease = self.ledger.claim(run, now=NOW)
        self.ledger.step(lease, now=NOW)
        self.ledger.step(lease, now=NOW)

    def test_completed_gate_and_deterministic_bundle(self):
        with self.assertRaisesRegex(ValueError, "Completed"):
            review_bundle(self.ledger, self.run, now=NOW)
        self.complete()
        bundle = review_bundle(self.ledger, self.run, now=NOW)
        self.assertEqual(bundle, review_bundle(self.ledger, self.run, now=NOW))
        self.assertEqual(bundle["shortlist_count"], 2)
        self.assertEqual(bundle["scanned"], 3)
        self.assertFalse(bundle["commercial_authorized"])
        self.assertFalse(bundle["spend_authorized"])
        self.assertFalse(bundle["execution_authorized"])
        self.assertEqual(bundle["provider_queries"], 0)
        for row in bundle["rows"]:
            self.assertEqual(row["commercial"]["action"], "hold")
            self.assertIsNone(row["commercial"]["observed_metrics"])
            self.assertIsNone(row["commercial"]["next_plan"])
            self.assertIsNone(row["score"])
            for engine in ("operational", "marketing", "analytics"):
                self.assertEqual(row[engine]["status"], "blocked")

    def test_bba_pages_preserve_global_budget(self):
        self.complete()
        pages = agent_pages(self.ledger, self.run, now=NOW)
        self.assertEqual(len(pages), 2)
        self.assertEqual(len({p[0] for p in pages}), 2)
        self.assertEqual(tuple(i for _, result, _ in pages for i in result.shortlist),
                         self.plan.shortlist)
        self.assertEqual([p[1].offset for p in pages], [1, 2])

    def test_stale_and_future(self):
        self.complete()
        with self.assertRaises(ValueError):
            review_bundle(self.ledger, self.run, now=NOW-1)
        self.assertFalse(review_bundle(self.ledger, self.run, now=NOW+86400)["stale"])
        bundle = review_bundle(self.ledger, self.run, now=NOW+86401)
        self.assertTrue(bundle["stale"])
        self.assertEqual(bundle["routes"]["bba"], "blocked-stale")
        with self.assertRaises(ValueError):
            agent_pages(self.ledger, self.run, now=NOW+86401)

    def test_empty_run(self):
        empty = _allocate(now=NOW, policy=FilterPolicy(), page_size=1, max_pages=1,
                          history_head=None, pages=(), truncated=False)
        run = self.ledger.register(empty, now=NOW)
        self.complete(run)
        self.assertEqual(review_bundle(self.ledger, run, now=NOW)["rows"], [])
        self.assertEqual(build_agent_inputs(self.ledger, run, now=NOW), ())

    def test_ledger_reopen_and_missing_adapter(self):
        self.complete()
        other = FunnelLedger(self.path)
        self.addCleanup(other.close)
        self.assertEqual(review_bundle(other, self.run, now=NOW),
                         review_bundle(self.ledger, self.run, now=NOW))
        with patch.dict("sys.modules", {"bba_runtime.bif_adapter": None}):
            with self.assertRaisesRegex(ValueError, "adapter not installed"):
                build_agent_inputs(other, self.run, now=NOW)


if __name__ == "__main__":
    unittest.main()
