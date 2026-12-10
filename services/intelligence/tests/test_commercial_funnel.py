from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from intelligence.commercial_funnel import (NAME, evaluate, evaluation_queue,
                                            publish, shortlist)
from intelligence.dropify_bridge import BridgeArchive
import test_research_live_pilot as fixtures


class CommercialFunnelTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name)/"bridge.sqlite"
        fixture = fixtures.LivePilotTests(methodName="test_partial_stop_archive_and_no_replay")
        fixture.now = 1795748400
        with closing(sqlite3.connect(self.path)) as db:
            archive = BridgeArchive(db)
            raw = fixture.raw({"run": "pilot-ci", "store": "1", "page": 1}, count=3)
            archive.ingest(raw, "ci", datetime.fromtimestamp(fixture.now, timezone.utc))
        self.now = fixture.now + 10
        self.inputs = {"schema": "bakata-candidate-inputs-v1", "products": [
            {"product_ref": "dropi-1-1", "sale_price_minor": 100000,
             "supplier_cost_minor": 40000, "shipping_minor": 10000,
             "fixed_fee_minor": 2000, "return_reserve_minor": 3000,
             "other_cost_minor": 0, "variable_deduction_bps": 500, "ad_cost_minor": 5000,
             "demand_score": 80, "competition_score": 70, "supplier_score": 90,
             "logistics_score": 60, "advertising_score": 50, "safety_blocked": False}]}

    def test_stages_merge_into_explainable_selection(self):
        view = evaluate(self.path, "1", now=self.now, inputs=self.inputs, limit=10)
        self.assertEqual(view["schema"], "bakata-commercial-funnel-v1")
        self.assertEqual(view["quality"]["identities"], 3)
        self.assertEqual(view["selection_ready"], 1)
        self.assertEqual(view["policy"]["counts"]["states"],
                         {"ranked": 1, "uncertain": 0, "blocked": 2})
        self.assertEqual(view["policy"]["counts"]["bands"]["validation-candidate"], 1)
        first = view["candidates"][0]
        self.assertEqual((first["product_ref"], first["policy_state"], first["policy_total"],
                          first["policy_band"]), ("dropi-1-1", "ranked", 83, "validation-candidate"))
        self.assertEqual(first["margin_bps"], 3500)
        self.assertEqual(first["max_cpa_minor"], 40000)
        self.assertEqual(first["break_even_price_minor"], 63158)
        self.assertTrue(all(item["policy_state"] == "blocked" for item in view["candidates"][1:]))
        self.assertFalse(view["coverage_verified"])
        self.assertFalse(view["commercial_authorized"])
        self.assertEqual(view["provider_queries"], 0)

    def test_without_reviewed_inputs_nothing_is_selected(self):
        view = evaluate(self.path, "1", now=self.now, limit=10)
        self.assertEqual(view["selection_ready"], 0)
        self.assertEqual(view["policy"]["counts"]["states"]["blocked"], 3)
        self.assertTrue(all(item["policy_band"] is None for item in view["candidates"]))

    def test_shortlist_is_explainable_and_abstains(self):
        view = shortlist(self.path, "1", now=self.now, inputs=self.inputs, limit=10)
        self.assertEqual(view["schema"], "bakata-commercial-shortlist-v1")
        self.assertEqual((view["evaluated"], view["ready_count"]), (3, 1))
        first = view["ready"][0]
        self.assertEqual((first["product_ref"], first["policy_band"], first["policy_total"]),
                         ("dropi-1-1", "validation-candidate", 83))
        self.assertEqual(first["margin_bps"], 3500)
        self.assertEqual(first["max_cpa_minor"], 40000)
        self.assertEqual(first["break_even_price_minor"], 63158)
        self.assertEqual(first["sensitivity"]["returns_loaded_contribution_minor"], 30000)
        self.assertIn("profitability-inputs-missing", view["blocked_reasons"])
        self.assertFalse(view["coverage_verified"])
        self.assertFalse(view["commercial_authorized"])
        self.assertEqual(view["provider_queries"], 0)
        empty = shortlist(self.path, "1", now=self.now, limit=10)
        self.assertEqual((empty["ready_count"], empty["ready"]), (0, []))
        with self.assertRaises(ValueError):
            shortlist(self.path, "1", now=0, limit=10)

    def test_evaluation_queue_orders_by_completeness_without_forcing_results(self):
        view = evaluation_queue(self.path, "1", now=self.now, limit=10)
        self.assertEqual(view["schema"], "bakata-commercial-evaluation-queue-v1")
        self.assertEqual((view["evaluated"], view["returned"]), (3, 3))
        self.assertEqual(view["with_sufficient_evidence"], 0)
        self.assertEqual(view["ordered_by"], "catalog-completeness-then-reference")
        self.assertEqual([item["product_ref"] for item in view["items"]],
                         ["dropi-1-1", "dropi-1-2", "dropi-1-3"])
        self.assertTrue(all(item["completeness"] == 5 for item in view["items"]))
        self.assertTrue(all(item["missing_catalog_fields"] == ["category", "suggested_price"]
                            for item in view["items"]))
        enriched = evaluation_queue(self.path, "1", now=self.now, inputs=self.inputs, limit=10)
        self.assertEqual(enriched["with_sufficient_evidence"], 1)
        with self.assertRaises(ValueError):
            evaluation_queue(self.path, "1", now=0, limit=10)

    def test_publish_is_atomic_monotonic_and_private(self):
        view = evaluate(self.path, "1", now=self.now, inputs=self.inputs, limit=10)
        directory = Path(self.temp.name)/"view"
        directory.mkdir(mode=0o700)
        self.assertEqual(publish(view, directory, now=self.now)["status"], "published")
        target = directory/NAME
        self.assertEqual(json.loads(target.read_bytes()), view)
        self.assertEqual(target.stat().st_mode & 0o777, 0o640)
        publish(view, directory, now=self.now)
        with self.assertRaisesRegex(ValueError, "roll back"):
            publish(dict(view, as_of=self.now-1), directory, now=self.now-1)
        with self.assertRaisesRegex(ValueError, "roll back"):
            publish(dict(view, quality=dict(view["quality"], source_digest="f"*64)),
                    directory, now=self.now)
        with self.assertRaises(ValueError):
            publish(dict(view, commercial_authorized=True), directory, now=self.now)

    def test_empty_page_and_unknown_inputs(self):
        empty = evaluate(self.path, "1", now=self.now, limit=10, offset=100)
        self.assertEqual(empty["quality"]["identities"], 0)
        self.assertEqual(empty["selection_ready"], 0)
        self.assertEqual(empty["candidates"], [])
        with self.assertRaises(ValueError):
            evaluate(self.path, "1", now=self.now, inputs={
                "schema": "bakata-candidate-inputs-v1",
                "products": [{"product_ref": "dropi-1-999"}]}, limit=10)
        with self.assertRaises(ValueError):
            evaluate(self.path, "1", now=self.now, limit=0)


if __name__ == "__main__":
    unittest.main()
