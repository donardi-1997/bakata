import copy
import json
import subprocess
import sys
import unittest

from intelligence.commercial_action import classify, MAX_INPUT
from intelligence.experiment_learning import baseline_digest
from test_campaign_economics import fixture
from test_experiment_learning import experiment, data as learning_data
from test_demand_trends import signal, data as demand_data


def good():
    a, b = experiment("a"), experiment("b")
    for row, dates in ((a, ("2026-09-30", "2026-10-01", "2026-10-11")),
                       (b, ("2026-10-11", "2026-10-12", "2026-10-22"))):
        base = row["baseline"]
        base.update(product_ref="product-fixture", frozen_on=dates[0],
                    starts_on=dates[1], ends_on=dates[2])
        row["baseline_sha256"] = baseline_digest(base)
        row["actual"].update(recorded_on="2026-11-06", placed_orders=10, retained_orders=8,
                             failed_delivery_orders=1, returned_orders=1, retained_revenue_minor=72000000,
                             retained_cost_minor=40000000, failed_delivery_loss_minor=1500000,
                             return_loss_minor=2000000, ad_spend_minor=15000000, fixed_test_cost_minor=1000000)
    next_campaign = fixture()
    next_campaign["plan"].update(placed_orders=12, max_loss_minor=43000000)
    return {"currency": "COP", "product_ref": "product-fixture", "as_of": "2026-11-29",
            "policy_ref": "synthetic-policy",
            "policy": {"min_completed": 2, "min_placed_orders": 20, "min_retained_bps": 7000,
                       "min_realized_margin_bps": 1000, "max_history_age_days": 90,
                       "max_plan_age_days": 7, "max_demand_lag_weeks": 0,
                       "max_gross_realized_loss_minor": 36000000, "available_direct_spend_minor": 20000000,
                       "available_loss_minor": 43000000, "min_failed_experiments_to_discard": 2,
                       "max_scale_growth_bps": 2000, "required_demand_metric": "search-share"},
            "operations": {"evidence_ref": "review", "reviewed_on": "2026-11-29", "status": "clear"},
            "learning": learning_data(a,b), "demand": demand_data(signal(), signal("s2")),
            "next_plan": {"product_ref": "product-fixture", "reviewed_on": "2026-11-29", "campaign": next_campaign}}


class CommercialActionTests(unittest.TestCase):
    def test_scale_and_no_authority(self):
        r = classify(good())
        self.assertEqual(r["recommendation"], "scale")
        self.assertEqual(r["observed"]["net_minor"], 25000000)
        self.assertEqual(r["next_plan"]["direct_spend_minor"], 19000000)
        self.assertEqual(r["next_plan"]["worst_case_loss_minor"], 43000000)
        self.assertTrue(r["human_review_required"])
        for key in ("evidence_authenticated", "spend_authorized", "execution_authorized", "woo_mutation"):
            self.assertIs(r[key], False)

    def test_hold_equal_or_reduced_volume(self):
        d = good()
        d["next_plan"]["campaign"]["plan"]["placed_orders"] = 10
        self.assertEqual(classify(d)["recommendation"], "hold")

    def test_growth_cap(self):
        d = good()
        d["policy"]["max_scale_growth_bps"] = 1999
        r = classify(d)
        self.assertEqual(r["recommendation"], "optimize")
        self.assertIn("proposed-growth-cap-exceeded", r["reasons"])

    def test_hard_caps_precede_other_signals(self):
        for key, val, reason in (("available_direct_spend_minor", 18999999, "next-plan-direct-spend-cap-exceeded"),
                                 ("available_loss_minor", 42999999, "next-plan-loss-cap-exceeded")):
            d = good()
            d["policy"][key] = val
            d["demand"] = None
            r = classify(d)
            self.assertEqual(r["recommendation"], "suspend")
            self.assertIn(reason, r["reasons"])
        d = good()
        d["operations"]["status"] = "blocked"
        self.assertEqual(classify(d)["recommendation"], "suspend")
        d = good()
        d["next_plan"]["campaign"]["plan"]["max_loss_minor"] -= 1
        self.assertIn("next-plan-own-loss-cap-exceeded", classify(d)["risk_flags"])

    def test_historical_losses_not_netted(self):
        d = good()
        d["learning"]["experiments"][0]["actual"]["retained_cost_minor"] += 13000000
        d["policy"]["max_gross_realized_loss_minor"] = 499999
        r = classify(d)
        self.assertGreater(r["observed"]["net_minor"], 0)
        self.assertEqual(r["observed"]["gross_realized_loss_minor"], 500000)
        self.assertEqual(r["recommendation"], "suspend")

    def test_discard_repeated_loss_and_unviable_new_plan(self):
        d = good()
        for row in d["learning"]["experiments"]:
            row["actual"]["retained_cost_minor"] += 13000000
        d["next_plan"]["campaign"]["scenarios"]["stress"] = {
            "retained_bps": 0, "failed_delivery_bps": 10000, "returned_bps": 0}
        r = classify(d)
        self.assertEqual(r["recommendation"], "discard")
        self.assertEqual(r["observed"]["failed_experiments"], 2)
        d["operations"]["status"] = "blocked"
        self.assertEqual(classify(d)["recommendation"], "suspend")

    def test_missing_stale_or_incomplete_evidence_holds(self):
        for mutate in (lambda d: d.update(learning=None), lambda d: d.update(demand=None),
                       lambda d: d.update(next_plan=None),
                       lambda d: d["learning"]["experiments"][1].update(actual=None),
                       lambda d: d["policy"].update(max_history_age_days=30),
                       lambda d: d["operations"].update(status="unknown"),
                       lambda d: d["operations"].update(reviewed_on="2026-11-01"),
                       lambda d: d["next_plan"].update(reviewed_on="2026-11-01"),
                       lambda d: d["policy"].update(min_placed_orders=21)):
            d = good()
            mutate(d)
            self.assertEqual(classify(d)["recommendation"], "hold")

    def test_adverse_demand_or_performance(self):
        d = good()
        d["demand"] = demand_data(signal(new=(5,100)), signal("s2", new=(5,100)))
        self.assertEqual(classify(d)["recommendation"], "optimize")
        d = good()
        d["policy"]["min_realized_margin_bps"] = 2000
        self.assertIn("below-realized-margin", classify(d)["reasons"])
        d = good()
        d["policy"]["min_retained_bps"] = 8001
        self.assertIn("below-retained-rate", classify(d)["reasons"])

    def test_optimistic_cpa_cannot_scale(self):
        d = good()
        d["next_plan"]["campaign"]["plan"]["ad_cpa_minor"] -= 1
        r = classify(d)
        self.assertEqual(r["recommendation"], "optimize")
        self.assertIn("next-plan-cpa-below-observed", r["reasons"])

    def test_identity_dates_and_overlaps(self):
        for mutate in (lambda d: d["demand"].update(product_ref="other"),
                       lambda d: d["learning"].update(as_of="2026-11-28"),
                       lambda d: d["next_plan"].update(product_ref="other"),
                       lambda d: d["operations"].update(reviewed_on="2026-11-30")):
            d = good()
            mutate(d)
            with self.assertRaises(ValueError):
                classify(d)
        d = good()
        row = d["learning"]["experiments"][1]
        row["baseline"].update(starts_on="2026-10-10", frozen_on="2026-10-09")
        row["baseline_sha256"] = baseline_digest(row["baseline"])
        with self.assertRaises(ValueError):
            classify(d)

    def test_determinism_and_strict_inputs(self):
        d = good()
        r = classify(d)
        d["learning"]["experiments"].reverse()
        d["demand"]["series"].reverse()
        self.assertEqual(classify(d), r)
        for change in ({"min_completed": True}, {"max_scale_growth_bps": 10001},
                       {"required_demand_metric": "active-offer-share"}):
            d = good()
            d["policy"].update(change)
            with self.assertRaises(ValueError):
                classify(d)

    def test_cli(self):
        def run(raw):
            return subprocess.run([sys.executable, "-m", "intelligence.commercial_action"],
                                  input=raw, capture_output=True, timeout=10)
        d = good()
        result = run(json.dumps(d).encode())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), classify(d))
        for bad in (b"", b"\xff", b" "*(MAX_INPUT+1), b'{"currency":"COP","currency":"COP"}'):
            result = run(bad)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(result.stdout, b"")
            self.assertNotIn(b"Traceback", result.stderr)


if __name__ == "__main__":
    unittest.main()
