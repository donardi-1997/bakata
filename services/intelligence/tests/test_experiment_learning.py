import copy
from fractions import Fraction
import json
import subprocess
import sys
import unittest

from intelligence.experiment_learning import baseline_digest, report, MAX_INPUT
from test_campaign_economics import fixture


def experiment(name="a"):
    b = {"experiment_ref": name, "product_ref": "product-"+name,
         "attribution_ref": "attribution-"+name, "frozen_on": "2026-10-01",
         "starts_on": "2026-10-02", "ends_on": "2026-10-12", "campaign": fixture()}
    a = {"evidence_ref": "actual-"+name, "recorded_on": "2026-10-26", "reconciled": True,
         "placed_orders": 8, "retained_orders": 5, "failed_delivery_orders": 2, "returned_orders": 1,
         "retained_revenue_minor": 45000000, "retained_cost_minor": 25000000,
         "failed_delivery_loss_minor": 3000000, "return_loss_minor": 2000000,
         "ad_spend_minor": 14400000, "fixed_test_cost_minor": 1200000}
    return {"baseline": b, "baseline_sha256": baseline_digest(b), "actual": a}


def data(*rows):
    return {"currency": "COP", "as_of": "2026-11-29", "policy_ref": "synthetic-policy",
            "maturity_days": 14, "min_completed": 2, "experiments": list(rows)}


def frac(v):
    return Fraction(v["numerator"], v["denominator"])


class ExperimentLearningTests(unittest.TestCase):
    def test_exact_profit_bridge(self):
        r = report(data(experiment()))["experiments"][0]["comparison"]
        self.assertEqual(r["actual_net_minor"], -600000)
        self.assertEqual(frac(r["planned_base_net_minor"]), 12750000)
        self.assertEqual(frac(r["net_error_minor"]), -13350000)
        self.assertEqual({k: frac(v) for k,v in r["net_error_attribution_minor"].items()},
                         {"volume": -2750000, "outcome_mix": -8000000,
                          "revenue_and_non_ad_cost": 0, "advertising": -2400000, "fixed_cost": -200000})
        self.assertEqual(frac(r["actual_cpa_minor"]), 1800000)
        self.assertEqual(frac(r["cpa_error_minor"]), 300000)
        self.assertEqual(frac(r["outcome_rate_errors"]["retained"]), Fraction(-7,40))
        self.assertTrue(r["below_planned_stress"])
        self.assertFalse(r["realized_loss_cap_exceeded"])

    def test_summary_requires_all_and_minimum(self):
        r = report(data(experiment("a"), experiment("b")))
        self.assertEqual(r["status"], "descriptive-review-ready")
        self.assertEqual(r["summary"]["actual_net_minor"], -1200000)
        self.assertEqual(frac(r["summary"]["mean_absolute_net_error_minor"]), 13350000)
        self.assertEqual(frac(r["summary"]["mean_signed_net_error_minor"]), -13350000)
        self.assertEqual(r["summary"]["below_stress_count"], 2)
        for flag in ("evidence_authenticated", "forecast_validated", "score_updated", "spend_authorized", "woo_mutation"):
            self.assertIs(r[flag], False)
        pending = experiment("b")
        pending["actual"] = None
        for rows in ((experiment(),), (experiment(), pending)):
            r = report(data(*rows))
            self.assertIsNone(r["summary"])
            self.assertEqual(r["status"], "insufficient-evidence")

    def test_pending_vs_missing(self):
        row = experiment()
        row["actual"] = None
        d = data(row)
        d["as_of"] = "2026-10-25"
        self.assertEqual(report(d)["experiments"][0]["status"], "awaiting-maturity")
        d["as_of"] = "2026-10-26"
        self.assertEqual(report(d)["experiments"][0]["status"], "missing-outcome")

    def test_zero_orders_preserves_ad_losses(self):
        row = experiment()
        a = row["actual"]
        for k in ("placed_orders", "retained_orders", "failed_delivery_orders", "returned_orders",
                  "retained_revenue_minor", "retained_cost_minor", "failed_delivery_loss_minor", "return_loss_minor"):
            a[k] = 0
        r = report(data(row))["experiments"][0]["comparison"]
        self.assertEqual(r["actual_net_minor"], -15600000)
        self.assertIsNone(r["actual_cpa_minor"])
        self.assertIsNone(r["cpa_error_minor"])
        self.assertEqual(r["zero_order_ad_spend_minor"], 14400000)
        self.assertTrue(all(v is None for v in r["outcome_rate_errors"].values()))
        self.assertEqual(sum(frac(v) for v in r["net_error_attribution_minor"].values()), frac(r["net_error_minor"]))

    def test_loss_cap_and_realized_cost_drift(self):
        row = experiment()
        row["actual"]["retained_cost_minor"] += 36000000
        r = report(data(row))["experiments"][0]["comparison"]
        self.assertTrue(r["realized_loss_cap_exceeded"])
        self.assertEqual(frac(r["net_error_attribution_minor"]["revenue_and_non_ad_cost"]), -36000000)

    def test_baseline_digest_and_prospective_dates(self):
        row = experiment()
        row["baseline"]["campaign"]["plan"]["placed_orders"] += 1
        with self.assertRaises(ValueError):
            report(data(row))
        row = experiment()
        row["baseline"]["frozen_on"] = row["baseline"]["starts_on"]
        row["baseline_sha256"] = baseline_digest(row["baseline"])
        with self.assertRaises(ValueError):
            report(data(row))

    def test_unreconciled_or_immature_rejected(self):
        for change in ({"recorded_on": "2026-10-25"}, {"recorded_on": "2026-11-30"},
                       {"reconciled": False}, {"reconciled": 1}, {"placed_orders": 9},
                       {"retained_orders": True}, {"ad_spend_minor": -1},
                       {"returned_orders": 0, "failed_delivery_orders": 3}):
            row = experiment()
            row["actual"].update(change)
            with self.assertRaises(ValueError):
                report(data(row))

    def test_duplicates_fail_closed(self):
        for key in ("experiment_ref", "attribution_ref"):
            a,b = experiment("a"),experiment("b")
            b["baseline"][key] = a["baseline"][key]
            b["baseline_sha256"] = baseline_digest(b["baseline"])
            with self.assertRaises(ValueError):
                report(data(a,b))
        a,b = experiment("a"),experiment("b")
        b["actual"]["evidence_ref"] = a["actual"]["evidence_ref"]
        with self.assertRaises(ValueError):
            report(data(a,b))

    def test_permutation_determinism_and_exact_fraction(self):
        a,b = experiment("a"),experiment("b")
        b["actual"]["placed_orders"] = 9
        b["actual"]["retained_orders"] = 6
        b["actual"]["ad_spend_minor"] += 1
        r = report(data(a,b))
        self.assertEqual(r, report(data(b,a)))
        self.assertEqual(frac(r["experiments"][1]["comparison"]["actual_cpa_minor"]), Fraction(14400001,9))
        for row in r["experiments"]:
            c = row["comparison"]
            self.assertEqual(sum(frac(v) for v in c["net_error_attribution_minor"].values()), frac(c["net_error_minor"]))

    def test_invalid_inputs(self):
        for mutate in (lambda d: d.update(currency="USD"), lambda d: d.update(extra=0),
                       lambda d: d.update(maturity_days=0), lambda d: d.update(min_completed=True),
                       lambda d: d.update(experiments=[]), lambda d: d["experiments"][0]["actual"].pop("ad_spend_minor")):
            d = data(experiment())
            mutate(d)
            with self.assertRaises(ValueError):
                report(d)

    def test_cli(self):
        def run(raw):
            return subprocess.run([sys.executable, "-m", "intelligence.experiment_learning"],
                                  input=raw, capture_output=True, timeout=10)
        d = data(experiment())
        result = run(json.dumps(d).encode())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), report(d))
        for bad in (b"", b"\xff", b" "*(MAX_INPUT+1), b'{"currency":"COP","currency":"COP"}'):
            result = run(bad)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(result.stdout, b"")
            self.assertNotIn(b"Traceback", result.stderr)


if __name__ == "__main__":
    unittest.main()
