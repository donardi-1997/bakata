from pathlib import Path
import tempfile
import unittest

from intelligence import recommendation_policy as rp

NOW = 1796830000


def policy(**changes):
    data = {key: (dict(value) if isinstance(value, dict) else value)
            for key, value in rp.DEFAULT_POLICY.items()}
    data.update(changes)
    return data


def single_dimension(dimension="demand"):
    weights = {name: (10000 if name == dimension else 0) for name in rp.DIMENSIONS}
    return policy(weights=weights)


def evidence(**changes):
    data = dict(product_ref="dropi-1-96", observed_at=NOW-60, traceability_ref="trace-1",
                safety_blocked=False, quality_flags=(), stock_reported=10,
                sale_price_minor=100000, supplier_cost_minor=40000, shipping_minor=10000,
                fixed_fee_minor=2000, return_reserve_minor=3000, other_cost_minor=0,
                variable_deduction_bps=500, ad_cost_minor=5000,
                demand_score=80, competition_score=70, supplier_score=90,
                logistics_score=60, advertising_score=50)
    data.update(changes)
    return rp.Evidence(**data)


class PolicyTests(unittest.TestCase):
    def test_default_weights_and_bands_are_exact(self):
        reviewed = rp.policy()
        self.assertEqual(reviewed["weights"], {
            "profitability": 3000, "demand": 2500, "competition": 1500,
            "supplier": 1500, "logistics": 1000, "advertising": 500})
        self.assertEqual([band["label"] for band in reviewed["bands"]],
                         ["priority-candidate", "validation-candidate",
                          "further-research", "low-priority", "discard"])

    def test_invalid_weights_bands_and_sensitivity_rejected(self):
        for bad in (policy(weights={**rp.DEFAULT_WEIGHTS, "demand": 2400}),
                    policy(weights={**rp.DEFAULT_WEIGHTS, "extra": 0}),
                    policy(weights={**rp.DEFAULT_WEIGHTS, "demand": True}),
                    policy(bands=rp.DEFAULT_BANDS[:4]),
                    policy(bands=[dict(rp.DEFAULT_BANDS[0], max=99), *rp.DEFAULT_BANDS[1:]]),
                    policy(sensitivity={**rp.DEFAULT_SENSITIVITY, "returns_delta_bps": 5001}),
                    policy(version="bad version")):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                rp.policy(bad)

    def test_digest_tracks_versioned_policy(self):
        self.assertEqual(rp.digest(rp.policy()), rp.digest(rp.DEFAULT_POLICY))
        self.assertNotEqual(rp.digest(rp.policy({**rp.DEFAULT_POLICY, "version": "other"})),
                            rp.digest(rp.DEFAULT_POLICY))


class EvaluationTests(unittest.TestCase):
    def test_explainable_weighted_total(self):
        result = rp.evaluate(evidence(), now=NOW)
        self.assertEqual(result["state"], "ranked")
        self.assertEqual(result["total"], 83)
        self.assertEqual(result["band"], "validation-candidate")
        self.assertEqual(sum(item["points_bps"] for item in result["dimensions"]), 825000)
        self.assertEqual([item["dimension"] for item in result["dimensions"]], list(rp.DIMENSIONS))
        self.assertFalse(result["authorized_recommendation"])
        self.assertFalse(result["approved_for_publication"])
        self.assertFalse(result["commercial_authorized"])
        self.assertEqual(result["kind"], "commercial-candidate")

    def test_band_boundaries(self):
        expected = {100: "priority-candidate", 85: "priority-candidate",
                    84: "validation-candidate", 70: "validation-candidate",
                    69: "further-research", 55: "further-research",
                    54: "low-priority", 40: "low-priority",
                    39: "discard", 0: "discard"}
        for score, band in expected.items():
            with self.subTest(score=score):
                result = rp.evaluate(evidence(demand_score=score), single_dimension(), now=NOW)
                self.assertEqual((result["total"], result["band"]), (score, band))

    def test_missing_dimension_is_uncertain_not_zero(self):
        result = rp.evaluate(evidence(demand_score=None), now=NOW)
        self.assertEqual(result["state"], "uncertain")
        self.assertIsNone(result["total"])
        self.assertIsNone(result["band"])
        self.assertIn("demand", result["missing"])
        demand = next(item for item in result["dimensions"] if item["dimension"] == "demand")
        self.assertIsNone(demand["score"])
        self.assertIsNone(demand["points_bps"])

    def test_hard_requirements_block(self):
        cases = (({"stock_reported": None}, "stock-unknown"),
                 ({"stock_reported": 0}, "stock-not-positive"),
                 ({"observed_at": NOW+60}, "future-observation"),
                 ({"observed_at": NOW-86401}, "stale-observation"),
                 ({"traceability_ref": None}, "traceability-missing"),
                 ({"safety_blocked": True}, "safety-blocked"),
                 ({"quality_flags": ("future-observation",)}, "quality-future-observation"),
                 ({"quality_flags": ("unrecognized",)}, "quality-unrecognized"))
        for change, blocker in cases:
            with self.subTest(change=change):
                result = rp.evaluate(evidence(**change), now=NOW)
                self.assertEqual(result["state"], "blocked")
                self.assertIn(blocker, result["blockers"])
                self.assertIsNone(result["total"])

    def test_unknown_safety_is_uncertain(self):
        result = rp.evaluate(evidence(safety_blocked=None), now=NOW)
        self.assertEqual(result["state"], "uncertain")
        self.assertIn("safety", result["missing"])

    def test_missing_profitability_inputs_are_not_invented(self):
        result = rp.evaluate(evidence(supplier_cost_minor=None), now=NOW)
        self.assertEqual(result["state"], "blocked")
        self.assertIn("profitability-inputs-missing", result["blockers"])
        self.assertIn("supplier_cost", result["missing"])
        self.assertNotIn("loaded_contribution_minor", result["economics"])

    def test_nonpositive_and_policy_margin_block(self):
        self.assertIn("nonpositive-contribution", rp.evaluate(
            evidence(sale_price_minor=50000), now=NOW)["blockers"])
        strict = policy(requirements={**rp.DEFAULT_REQUIREMENTS, "min_margin_bps": 5000})
        self.assertIn("margin-below-policy", rp.evaluate(evidence(), strict, now=NOW)["blockers"])

    def test_economics_break_even_and_sensitivity(self):
        result = rp.evaluate(evidence(), now=NOW)
        economics = result["economics"]
        self.assertEqual(economics["loaded_contribution_minor"], 35000)
        self.assertEqual(economics["contribution_before_ads_minor"], 40000)
        self.assertEqual(economics["max_cpa_minor"], 40000)
        self.assertEqual(economics["margin_bps"], 3500)
        self.assertEqual(economics["break_even_price_minor"], 63158)
        sensitivity = result["sensitivity"]
        self.assertEqual(sensitivity["returns_loaded_contribution_minor"], 30000)
        self.assertEqual(sensitivity["supplier_loaded_contribution_minor"], 31000)
        self.assertEqual(sensitivity["ad_loaded_contribution_minor"], 34000)

    def test_invalid_evidence_and_time_rejected(self):
        for bad in ({"product_ref": ""}, {"observed_at": 0}, {"stock_reported": -1},
                    {"demand_score": 101}, {"quality_flags": ["a", "a"]}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                evidence(**bad)
        with self.assertRaises(ValueError):
            rp.evaluate(evidence(), now=0)


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)/"view"
        self.directory.mkdir(mode=0o700)
        self.uncertain = rp.evaluate(evidence(demand_score=None), now=NOW)
        self.blocked = rp.evaluate(evidence(stock_reported=None), now=NOW)

    def test_report_counts_and_revalidates(self):
        value = rp.report([self.blocked, self.uncertain], now=NOW)
        self.assertEqual(value["schema"], "bakata-recommendation-report-v1")
        self.assertEqual(value["counts"]["states"], {"ranked": 0, "uncertain": 1, "blocked": 1})
        self.assertEqual(value["counts"]["bands"]["unclassified"], 2)
        self.assertFalse(value["coverage_verified"])
        self.assertFalse(value["commercial_authorized"])
        for bad in ([dict(self.blocked, commercial_authorized=True)],
                    [dict(self.blocked, approved_for_publication=True)],
                    [dict(self.blocked, policy_sha256="f"*64)],
                    [dict(self.blocked, as_of=NOW-1)],
                    []):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                rp.report(bad, now=NOW)

    def test_publish_atomic_monotonic_and_private(self):
        value = rp.report([self.blocked], now=NOW)
        self.assertEqual(rp.publish(value, self.directory, now=NOW)["status"], "published")
        target = self.directory/rp.REPORT_NAME
        self.assertEqual(target.read_bytes(), rp.canonical(value))
        self.assertEqual(target.stat().st_mode & 0o777, 0o640)
        rp.publish(value, self.directory, now=NOW)
        with self.assertRaisesRegex(ValueError, "roll back"):
            rp.publish(dict(value, as_of=NOW-1), self.directory, now=NOW-1)
        other_policy = {**rp.DEFAULT_POLICY, "version": "other"}
        other = rp.report([rp.evaluate(evidence(stock_reported=None), other_policy, now=NOW)],
                          other_policy, now=NOW)
        with self.assertRaisesRegex(ValueError, "roll back"):
            rp.publish(other, self.directory, now=NOW)


class BridgeProducerTests(unittest.TestCase):
    def setUp(self):
        from contextlib import closing
        from datetime import datetime, timezone
        import sqlite3
        from intelligence.dropify_bridge import BridgeArchive
        import test_research_live_pilot as fixtures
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
        self.inputs = {"schema": rp.INPUTS_SCHEMA, "products": [
            {"product_ref": f"dropi-1-{number}", "sale_price_minor": 100000,
             "supplier_cost_minor": 40000, "shipping_minor": 10000, "fixed_fee_minor": 2000,
             "return_reserve_minor": 3000, "other_cost_minor": 0, "variable_deduction_bps": 500,
             "ad_cost_minor": 5000, "demand_score": 80, "competition_score": 70,
             "supplier_score": 90, "logistics_score": 60, "advertising_score": 50,
             "safety_blocked": False}
            for number in (1, 2, 3)]}

    def test_reviewed_inputs_rank_real_bridge_rows(self):
        results = rp.from_bridge(self.path, "1", now=self.now, inputs=self.inputs)
        self.assertEqual(len(results), 3)
        for result in results:
            self.assertEqual((result["state"], result["total"], result["band"]),
                             ("ranked", 83, "validation-candidate"))
        blocked = rp.from_bridge(self.path, "1", now=self.now)
        self.assertTrue(all(result["state"] == "blocked" for result in blocked))
        self.assertTrue(all("profitability-inputs-missing" in result["blockers"]
                            for result in blocked))

    def test_inputs_template_names_page_without_inventing_values(self):
        template = rp.inputs_template(self.path, "1", now=self.now, limit=10)
        self.assertEqual(template["schema"], rp.INPUTS_SCHEMA)
        self.assertEqual([item["product_ref"] for item in template["products"]],
                         ["dropi-1-1", "dropi-1-2", "dropi-1-3"])
        self.assertTrue(all(set(item) == {"product_ref"} for item in template["products"]))
        results = rp.from_bridge(self.path, "1", now=self.now, inputs=template, limit=10)
        self.assertTrue(all(result["state"] == "blocked" for result in results))

    def test_inputs_are_exact_and_bounded_to_the_page(self):
        for bad in ({"schema": "other", "products": []},
                    {"schema": rp.INPUTS_SCHEMA, "products": [{"product_ref": "dropi-1-999"}]},
                    {"schema": rp.INPUTS_SCHEMA, "products": [{"product_ref": "dropi-1-1", "unknown": 1}]},
                    {"schema": rp.INPUTS_SCHEMA, "products": [{"product_ref": "dropi-1-1"},
                                                              {"product_ref": "dropi-1-1"}]}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                rp.from_bridge(self.path, "1", now=self.now, inputs=bad)


if __name__ == "__main__":
    unittest.main()
