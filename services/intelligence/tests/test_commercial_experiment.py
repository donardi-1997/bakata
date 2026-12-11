import unittest

from intelligence import commercial_experiment as ce

NOW = 1796830000


def plan(**changes):
    data = {"schema": ce.SCHEMA, "experiment_ref": "exp-1", "product_ref": "dropi-1-96",
            "hypothesis": "El producto mantiene margen positivo",
            "success_metric": "margin_bps", "success_threshold": 2500, "max_orders": 100,
            "max_spend_minor": 500000, "max_loss_minor": 200000, "max_days": 14,
            "min_samples": 5, "started_at": NOW-86400, "rollback_ref": "rollback-1",
            "evidence_ref": "plan-review-1", "reversible": True}
    data.update(changes)
    return data


def outcome(**changes):
    data = {"schema": ce.OUTCOME_SCHEMA, "experiment_ref": "exp-1", "as_of": NOW-60,
            "orders": 10, "retained": 7, "revenue_minor": 1000000, "spend_minor": 100000,
            "contribution_minor": 300000, "cpa_minor": 10000, "reconciled": True}
    data.update(changes)
    return data


def profile(signals=(), **changes):
    data = {"schema": "bakata-learning-profile-v1", "signals": list(signals),
            "auto_policy_change": False, "weights_changed": False,
            "commercial_authorized": False}
    data.update(changes)
    return data


class CommercialExperimentTests(unittest.TestCase):
    def test_success_is_explained_without_authorizing(self):
        result = ce.decide(plan(), outcome(), now=NOW)
        self.assertEqual(result["decision"], "success")
        self.assertIn("success-metric-reached", result["reasons"])
        self.assertEqual(result["metrics"]["margin_bps"], 3000)
        self.assertIsNone(result["rollback_ref"])
        self.assertFalse(result["auto_action"])
        self.assertFalse(result["commercial_authorized"])

    def test_minimum_samples(self):
        result = ce.decide(plan(), outcome(orders=2, retained=2), now=NOW)
        self.assertEqual(result["decision"], "insufficient-data")
        self.assertIn("samples-below-minimum", result["reasons"])

    def test_stop_rules_are_ordered_and_explainable(self):
        loss = ce.decide(plan(), outcome(contribution_minor=-200000), now=NOW)
        self.assertEqual((loss["decision"], loss["rollback_ref"]), ("stop-loss", "rollback-1"))
        self.assertIn("loss-cap-exceeded", loss["reasons"])
        spend = ce.decide(plan(), outcome(spend_minor=600000), now=NOW)
        self.assertEqual((spend["decision"], spend["rollback_ref"]), ("stop-spend", "rollback-1"))
        window = ce.decide(plan(), outcome(), now=NOW+15*86400)
        self.assertEqual(window["decision"], "stop-window")
        self.assertIn("window-exceeded", window["reasons"])

    def test_cpa_metric_is_lower_is_better(self):
        good = ce.decide(plan(success_metric="cpa_minor", success_threshold=12000),
                         outcome(cpa_minor=10000), now=NOW)
        self.assertEqual(good["decision"], "success")
        bad = ce.decide(plan(success_metric="cpa_minor", success_threshold=12000),
                        outcome(cpa_minor=15000), now=NOW)
        self.assertEqual(bad["decision"], "continue")

    def test_retention_metric(self):
        result = ce.decide(plan(success_metric="retention_bps", success_threshold=7000),
                           outcome(retained=7, orders=10), now=NOW)
        self.assertEqual(result["decision"], "success")
        self.assertEqual(result["metrics"]["retention_bps"], 7000)

    def test_learning_profile_signals_are_integrated(self):
        self.assertEqual(ce.decide(plan(), outcome(),
                         profile(["stress-plan-breached"]), now=NOW)["decision"], "stop-loss")
        self.assertEqual(ce.decide(plan(), outcome(),
                         profile(["advertising-overrun"]), now=NOW)["decision"], "review")
        self.assertEqual(ce.decide(plan(), outcome(),
                         profile(["net-error-outside-tolerance"]), now=NOW)["decision"], "review")
        with self.assertRaises(ValueError):
            ce.decide(plan(), outcome(), profile(auto_policy_change=True), now=NOW)
        with self.assertRaises(ValueError):
            ce.decide(plan(), outcome(), {"schema": "other"}, now=NOW)

    def test_plan_is_reversible_and_bounded(self):
        for bad in ({"reversible": False}, {"success_metric": "gmroi"},
                    {"max_days": 31}, {"started_at": 0}, {"hypothesis": ""},
                    {"hypothesis": "bad\x01text"}, {"min_samples": 101},
                    {"success_threshold": 10001}, {"extra": 1}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                ce.plan(plan(**bad))

    def test_outcome_identity_and_limits(self):
        for bad in ({"reconciled": False}, {"retained": 11}, {"orders": -1},
                    {"cpa_minor": -1}, {"experiment_ref": "other"}, {"extra": 1}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                ce.decide(plan(), outcome(**bad), now=NOW)
        with self.assertRaisesRegex(ValueError, "Future outcome"):
            ce.decide(plan(), outcome(as_of=NOW+60), now=NOW)
        with self.assertRaisesRegex(ValueError, "belong"):
            ce.decide(plan(experiment_ref="exp-2"), outcome(), now=NOW)


if __name__ == "__main__":
    unittest.main()
