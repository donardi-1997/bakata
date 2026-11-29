import copy
from datetime import date, timedelta
import json
import subprocess
import sys
import unittest

from intelligence.demand_trends import report, MAX_INPUT

END = date(2026, 11, 23)


def weeks(end, counts):
    return [{"week_start": (end-timedelta(weeks=len(counts)-i)).isoformat(),
             "numerator": n, "denominator": d, "complete": True, "evidence_ref": "fixture"}
            for i, (n, d) in enumerate(counts)]


def signal(source="s1", metric="search-share", old=(10, 100), new=(15, 100)):
    return {"source_ref": source, "metric": metric, "definition_ref": "definition",
            "scope_ref": "co-fixture", "weeks": weeks(END, [old]*4+[new]*4),
            "prior_year_weeks": None}


def data(*rows):
    return {"product_ref": "product-fixture", "policy_ref": "fixture-policy",
            "as_of": "2026-11-29", "window_end": END.isoformat(),
            "policy": {"min_week_denominator": 50, "min_baseline_events": 20,
                       "change_threshold_bps": 2000, "min_sources": 2, "max_lag_weeks": 0},
            "series": list(rows)}


class DemandTrendsTests(unittest.TestCase):
    def test_corroborated_rising_and_supply_separation(self):
        r = report(data(signal(), signal("s2"), signal("s1", "active-offer-share")))
        self.assertEqual(r["demand_signals"]["search-share"]["status"], "corroborated-rising")
        self.assertEqual(r["supply_signals"]["active-offer-share"]["status"], "insufficient-evidence")
        self.assertEqual(r["series"][1]["trend"]["relative_change"], {"numerator": 1, "denominator": 2})
        for flag in ("seasonality_established", "sales_forecast_validated", "market_saturation_established",
                     "evidence_authenticated", "score_updated", "spend_authorized", "woo_mutation"):
            self.assertIs(r[flag], False)

    def test_normalization_and_exact_threshold(self):
        for new, expected in (((12,100), "rising"), ((8,100), "falling"),
                              ((11,100), "stable"), ((20,200), "stable")):
            r = report(data(signal(new=new)))
            self.assertEqual(r["series"][0]["trend"]["direction"], expected)

    def test_weighted_rate_not_average_of_weekly_rates(self):
        row = signal()
        row["weeks"] = weeks(END, [(10,100)]*4+[(10,100)]*3+[(90,900)])
        r = report(data(row))["series"][0]["trend"]
        self.assertEqual(r["recent_rate"], {"numerator": 1, "denominator": 10})
        self.assertEqual(r["direction"], "stable")

    def test_missing_and_zero_baseline_are_not_zero_growth(self):
        for old in ((0,100), (4,100), (10,20)):
            row = report(data(signal(old=old)))["series"][0]["trend"]
            self.assertEqual(row["direction"], "insufficient-evidence")
            self.assertIsNone(row["relative_change"])
        row = signal()
        row["weeks"][5].update(complete=False, numerator=None, denominator=None)
        self.assertEqual(report(data(row))["series"][0]["trend"]["reason"], "incomplete-or-small-week")

    def test_true_zero_recent_is_falling(self):
        r = report(data(signal(new=(0,100)), signal("s2", new=(0,100))))
        self.assertEqual(r["demand_signals"]["search-share"]["status"], "corroborated-falling")
        self.assertEqual(r["series"][0]["trend"]["relative_change"], {"numerator": -1, "denominator": 1})

    def test_disagreement_and_no_cross_metric_pooling(self):
        r = report(data(signal(), signal("s2", new=(5,100)), signal("s3", "placed-order-rate")))
        self.assertEqual(r["demand_signals"]["search-share"]["status"], "mixed")
        self.assertEqual(r["demand_signals"]["placed-order-rate"]["status"], "insufficient-evidence")
        r = report(data(signal(), signal("s2"), signal("s3", new=(10,100))))
        self.assertEqual(r["demand_signals"]["search-share"]["status"], "mixed")

    def test_lag_comparison_not_seasonality(self):
        row = signal()
        row["prior_year_weeks"] = weeks(END-timedelta(weeks=52), [(10,100)]*4)
        r = report(data(row))
        self.assertEqual(r["series"][0]["year_lag_comparison"]["direction"], "rising")
        self.assertFalse(r["seasonality_established"])

    def test_stale_future_or_misaligned_windows(self):
        for end in ("2026-11-16", "2026-11-30", "2026-11-24"):
            d = data(signal())
            d["window_end"] = end
            with self.assertRaises(ValueError):
                report(d)
        row = signal()
        row["weeks"][1]["week_start"] = row["weeks"][0]["week_start"]
        with self.assertRaises(ValueError):
            report(data(row))

    def test_duplicates_scope_definition_and_counts(self):
        for mutate in (lambda d: d["series"].append(copy.deepcopy(d["series"][0])),
                       lambda d: d["series"][1].update(scope_ref="other"),
                       lambda d: d["series"][1].update(definition_ref="other"),
                       lambda d: d["series"][0]["weeks"][0].update(numerator=True),
                       lambda d: d["series"][0]["weeks"][0].update(numerator=101),
                       lambda d: d["series"][0]["weeks"][0].update(denominator=None),
                       lambda d: d["series"][0]["weeks"][0].update(complete=1),
                       lambda d: d["policy"].update(min_sources=1)):
            d = data(signal(), signal("s2"))
            mutate(d)
            with self.assertRaises(ValueError):
                report(d)

    def test_deterministic_order_and_stable(self):
        a, b = signal(new=(10,100)), signal("s2", new=(10,100))
        self.assertEqual(report(data(a,b)), report(data(b,a)))
        self.assertEqual(report(data(a,b))["demand_signals"]["search-share"]["status"], "corroborated-stable")

    def test_cli(self):
        def run(raw):
            return subprocess.run([sys.executable, "-m", "intelligence.demand_trends"],
                                  input=raw, capture_output=True, timeout=10)
        d = data(signal(), signal("s2"))
        r = run(json.dumps(d).encode())
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout), report(d))
        for bad in (b"", b"\xff", b" "*(MAX_INPUT+1), b'{"product_ref":"a","product_ref":"b"}'):
            r = run(bad)
            self.assertNotEqual(r.returncode, 0)
            self.assertEqual(r.stdout, b"")
            self.assertNotIn(b"Traceback", r.stderr)


if __name__ == "__main__":
    unittest.main()
