import copy
import unittest
from datetime import datetime, timezone

from intelligence import commercial_experiment
from intelligence import experiment_observation as observation

H = lambda ch: ch * 64
TODAY = '2026-12-20'


def report_call(data):
    return observation.report(data, today=TODAY)



def epoch(value):
    parsed = datetime.strptime(value, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    return int(parsed.timestamp())


def valid():
    return {
        "schema": observation.SCHEMA,
        "experiment_ref": "exp-001",
        "stage2_binding": {
            "identity": H("a"), "prequal_evaluation_id": H("b"),
            "population_sha256": H("c"), "stage2_config_sha256": H("d"),
            "pareto_layer": 1,
        },
        "pre_registration_sha256": H("e"),
        "baseline_sha256": H("f"),
        "product_ref": "product-1",
        "attribution_ref": "attribution-1",
        "authorization_ref": "authorization-1",
        "window": {"starts_on": "2026-12-01", "ends_on": "2026-12-10"},
        "as_of": "2026-12-10",
        "recorded_on": "2026-12-17",
        "maturity_days": 7,
        "matured": True,
        "checkpoint_kind": "final",
        "placed_orders": 10,
        "retained_orders": 7,
        "returned_orders": 2,
        "failed_delivery_orders": 1,
        "retained_revenue_minor": 500000,
        "retained_cost_minor": 300000,
        "failed_delivery_loss_minor": 50000,
        "return_loss_minor": 40000,
        "ad_spend_minor": 60000,
        "fixed_test_cost_minor": 10000,
        "contribution_minor": 40000,
        "spend_total_minor": 70000,
        "realized_loss_minor": 0,
        "cac_ad_minor": 6000,
        "cac_total_minor": 7000,
        "cac_retained_minor": 8571,
        "margin_bps": 800,
        "retention_bps": 7000,
        "return_bps": 2000,
        "failed_bps": 1000,
        "evidence_ref": "sales-batch-1",
        "sales_sha256": H("1"),
        "reconciled": True,
        "source_authenticated": False,
        "supersedes_observation_ref": None,
        "commercial_authorized": False,
        "ic01_outcome": {
            "schema": commercial_experiment.OUTCOME_SCHEMA,
            "experiment_ref": "exp-001",
            "as_of": epoch("2026-12-10"),
            "orders": 10,
            "retained": 7,
            "revenue_minor": 500000,
            "spend_minor": 70000,
            "contribution_minor": 40000,
            "cpa_minor": 6000,
            "reconciled": True,
        },
    }


class ExperimentObservationTests(unittest.TestCase):
    def test_valid_observation_returns_digest(self):
        result = report_call(valid())
        self.assertEqual(len(result[observation.DIGEST]), 64)
        self.assertEqual(result["window"], {"starts_on": "2026-12-01", "ends_on": "2026-12-10"})
        self.assertEqual(result["stage2_binding"]["pareto_layer"], 1)

    def test_digest_is_deterministic(self):
        self.assertEqual(report_call(valid())[observation.DIGEST],
                         report_call(valid())[observation.DIGEST])

    def test_derived_fields_must_match(self):
        for field, bad in (("cac_ad_minor", 6001), ("retention_bps", 7001),
                           ("margin_bps", 801), ("realized_loss_minor", 1),
                           ("contribution_minor", True)):
            data = valid()
            data[field] = bad
            with self.assertRaises(ValueError):
                report_call(data)

    def test_terminal_outcomes_sum_to_placed(self):
        data = valid()
        data["returned_orders"] = 1
        with self.assertRaises(ValueError):
            report_call(data)

    def test_money_requires_matching_orders(self):
        data = valid()
        data["retained_revenue_minor"] = 1
        data["retained_orders"] = 0
        data["returned_orders"] = 2
        data["failed_delivery_orders"] = 1
        data["placed_orders"] = 3
        data["retention_bps"] = 0
        data["return_bps"] = 6666
        data["failed_bps"] = 3333
        data["cac_ad_minor"] = 20000
        data["cac_total_minor"] = 23333
        data["cac_retained_minor"] = None
        data["margin_bps"] = None
        data["contribution_minor"] = 1 - 300000 - 50000 - 40000 - 60000 - 10000
        data["realized_loss_minor"] = 459999
        with self.assertRaises(ValueError):
            report_call(data)

    def test_strict_integers_reject_bools_and_floats(self):
        for bad in (True, 10.0, "10"):
            data = valid()
            data["placed_orders"] = bad
            with self.assertRaises(ValueError):
                report_call(data)

    def test_final_checkpoint_requires_maturity_and_reconciliation(self):
        data = valid()
        data["matured"] = False
        data["recorded_on"] = "2026-12-11"
        with self.assertRaises(ValueError):
            report_call(data)
        data = valid()
        data["reconciled"] = False
        data["ic01_outcome"]["reconciled"] = True
        with self.assertRaises(ValueError):
            report_call(data)

    def test_maturity_flag_must_match_dates(self):
        data = valid()
        data["matured"] = False
        with self.assertRaises(ValueError):
            report_call(data)

    def test_ic01_outcome_must_equal_the_observation(self):
        data = valid()
        data["ic01_outcome"]["cpa_minor"] = 6001
        with self.assertRaises(ValueError):
            report_call(data)

    def test_authorization_and_provenance_flags(self):
        data = valid()
        data["source_authenticated"] = True
        with self.assertRaises(ValueError):
            report_call(data)
        data = valid()
        data["reconciled"] = False
        with self.assertRaises(ValueError):
            report_call(data)

    def test_dates_must_lie_inside_the_window(self):
        for field, value in (("as_of", "2026-12-11"), ("as_of", "2026-11-30"), ("recorded_on", "2026-12-01")):
            data = valid()
            data[field] = value
            with self.assertRaises(ValueError):
                report_call(data)

    def test_unknown_or_missing_keys_are_rejected(self):
        data = valid()
        data["extra"] = 1
        with self.assertRaises(ValueError):
            report_call(data)
        data = valid()
        del data["baseline_sha256"]
        with self.assertRaises(ValueError):
            report_call(data)

    def test_input_is_not_mutated(self):
        data = valid()
        frozen = copy.deepcopy(data)
        report_call(data)
        self.assertEqual(data, frozen)

    def test_today_is_required_and_keyword_only(self):
        with self.assertRaises(TypeError):
            observation.report(valid())
        with self.assertRaises(TypeError):
            observation.report(valid(), TODAY)

    def test_future_recorded_date_is_rejected(self):
        data = valid()
        data["recorded_on"] = "2026-12-21"
        with self.assertRaises(ValueError):
            report_call(data)

    def test_zero_maturity_is_rejected(self):
        data = valid()
        data["maturity_days"] = 0
        data["recorded_on"] = "2026-12-10"
        data["matured"] = True
        with self.assertRaises(ValueError):
            report_call(data)

    def test_retained_cost_requires_retained_orders(self):
        data = valid()
        data["retained_orders"] = 0
        data["returned_orders"] = 9
        data["retained_revenue_minor"] = 0
        data["contribution_minor"] = -300000 - 50000 - 40000 - 60000 - 10000
        data["realized_loss_minor"] = 460000
        data["cac_retained_minor"] = None
        data["margin_bps"] = None
        data["retention_bps"] = 0
        data["return_bps"] = 9000
        data["ic01_outcome"]["retained"] = 0
        data["ic01_outcome"]["revenue_minor"] = 0
        data["ic01_outcome"]["contribution_minor"] = -460000
        with self.assertRaises(ValueError):
            report_call(data)

    def test_final_requires_sales_digest(self):
        data = valid()
        data["sales_sha256"] = None
        with self.assertRaises(ValueError):
            report_call(data)
        data["checkpoint_kind"] = "interim"
        self.assertIsNone(report_call(data)["sales_sha256"])

    def test_returned_document_does_not_alias_the_input(self):
        data = valid()
        frozen = copy.deepcopy(data)
        result = report_call(data)
        result["ic01_outcome"]["cpa_minor"] = 1
        self.assertEqual(data, frozen)
        data["ic01_outcome"]["orders"] = 99
        self.assertEqual(result["ic01_outcome"]["orders"], 10)

    def test_experiment_reference_follows_plan_policy(self):
        data = valid()
        data["experiment_ref"] = "exp:1"
        data["ic01_outcome"]["experiment_ref"] = "exp:1"
        self.assertEqual(report_call(data)["experiment_ref"], "exp:1")

    def test_authorization_flag_is_exactly_false(self):
        for bad in (True, 1, 0, "false", None):
            data = valid()
            data["commercial_authorized"] = bad
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                report_call(data)

    def test_margin_guard_rejects_absurd_bps(self):
        # contribution 40000 over 1 COP of revenue is an absurd margin.
        data = valid()
        data["retained_revenue_minor"] = 1
        data["margin_bps"] = 40000 * 10000
        with self.assertRaises(ValueError):
            report_call(data)


if __name__ == "__main__":
    unittest.main()
