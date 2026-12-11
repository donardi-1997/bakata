from fractions import Fraction
import unittest

from intelligence import learning_profile as lp


def rational(value):
    value = Fraction(value)
    return {"numerator": value.numerator, "denominator": value.denominator}


def review(ref="exp-1", net_error=500, planned=100000, attribution=None, cpa_error=1000,
           rates=None, stress=False, loss=False, status="reconciled-for-review"):
    attribution = attribution or {"volume": 0, "outcome_mix": 0,
                                  "revenue_and_non_ad_cost": 0, "advertising": -200,
                                  "fixed_cost": 0}
    rates = rates or {"retained": 0, "failed_delivery": 0, "returned": -100}
    return {"status": status, "experiment_ref": ref, "comparison": {
        "planned_orders": 10, "actual_orders": 10, "planned_base_net_minor": planned,
        "actual_net_minor": planned+net_error, "net_error_minor": net_error,
        "net_error_attribution_minor": {key: rational(value) for key, value in attribution.items()},
        "actual_cpa_minor": rational(5000), "cpa_error_minor": rational(cpa_error),
        "outcome_rate_errors": {key: rational(value) for key, value in rates.items()},
        "below_planned_stress": stress, "realized_loss_cap_exceeded": loss}}


class LearningProfileTests(unittest.TestCase):
    def test_observation_reuses_reconciled_review(self):
        value = lp.observation(review())
        self.assertEqual(value["net_error_bps"], Fraction(50))
        self.assertEqual(value["cpa_error_minor"], Fraction(1000))
        self.assertEqual(value["attribution"]["advertising"], Fraction(-200))
        self.assertEqual(value["rate_errors"]["returned"], Fraction(-100))
        self.assertFalse(value["below_planned_stress"])
        self.assertFalse(value["loss_cap_exceeded"])

    def test_insufficient_samples_do_not_emit_signals(self):
        value = lp.profile([review()])
        self.assertEqual((value["samples"], value["state"]), (1, "insufficient-evidence"))
        self.assertEqual(value["signals"], [])
        self.assertFalse(value["auto_policy_change"])
        self.assertFalse(value["weights_changed"])
        self.assertFalse(value["commercial_authorized"])

    def test_signals_require_minimum_samples(self):
        reviews = [review("exp-1"),
                   review("exp-2", rates={"retained": 0, "failed_delivery": 0, "returned": 200},
                          stress=True),
                   review("exp-3", rates={"retained": 0, "failed_delivery": 0, "returned": 200},
                          loss=True)]
        value = lp.profile(reviews)
        self.assertEqual(value["state"], "review")
        self.assertEqual(value["attribution_totals"]["advertising"], rational(-600))
        self.assertEqual(value["median_rate_errors"]["returned"], rational(200))
        self.assertIn("advertising-overrun", value["signals"])
        self.assertIn("return-rate-underestimated", value["signals"])
        self.assertIn("stress-plan-breached", value["signals"])
        self.assertIn("loss-cap-breached", value["signals"])

    def test_net_error_outside_tolerance(self):
        reviews = [review("exp-1", net_error=100000), review("exp-2", net_error=100000),
                   review("exp-3", net_error=100000)]
        self.assertIn("net-error-outside-tolerance", lp.profile(reviews)["signals"])
        aligned = [review("exp-1", net_error=0), review("exp-2", net_error=0),
                   review("exp-3", net_error=0)]
        self.assertNotIn("net-error-outside-tolerance", lp.profile(aligned)["signals"])

    def test_invalid_reviews_and_policy_rejected(self):
        for bad in ({**review(), "status": "awaiting-maturity"},
                    {**review(), "comparison": {}},
                    [review("exp-1"), review("exp-1")],
                    [review()]*101):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                lp.profile(bad if isinstance(bad, list) else [bad])
        with self.assertRaises(ValueError):
            lp.profile([review()], {**lp.DEFAULT_POLICY, "min_samples": 0})

    def test_rational_round_trip(self):
        self.assertEqual(lp.as_rational(lp.rational({"numerator": 3, "denominator": 4})),
                         {"numerator": 3, "denominator": 4})
        with self.assertRaises(ValueError):
            lp.rational({"numerator": 1, "denominator": 0})


if __name__ == "__main__":
    unittest.main()
