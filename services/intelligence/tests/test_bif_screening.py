from copy import deepcopy
import unittest

from intelligence.bif_screening import build_screening, validate_screening
from intelligence.scoring import WEIGHTS


class BifScreeningTests(unittest.TestCase):
    def test_missing_evidence_stays_null_and_ineligible(self):
        result = build_screening(candidate_id="synthetic:dropify:7:1")
        self.assertEqual(result["status"], "insufficient-evidence")
        self.assertEqual(result["rubric_version"], "int06-v1")
        self.assertIsNone(result["score_bps"])
        self.assertEqual(result["coverage_pct"], 0)
        self.assertFalse(result["eligible_for_test"])
        self.assertFalse(result["commercial_authorized"])
        self.assertEqual(result["missing_costs"], [
            "supplier_cost_minor", "shipping_minor", "fixed_fee_minor",
            "return_reserve_minor", "other_cost_minor", "variable_deduction_bps",
        ])
        self.assertEqual(
            {key: value["weight"] for key, value in result["components"].items()},
            dict(WEIGHTS),
        )
        self.assertTrue(all(
            component["score"] is None and component["evidence_ref"] is None
            for component in result["components"].values()
        ))
        self.assertIn("unknown-costs", result["blockers"])

    def test_complete_but_synthetic_economics_still_has_no_score(self):
        economics = {
            "missing_costs": [],
            "blockers": ["synthetic-evidence", "commercial-criteria-unreviewed"],
            "scenarios": {"median": {"contribution_minor": 35000}},
        }
        result = build_screening(economics, candidate_id="synthetic:dropify:7:1")
        self.assertEqual(result["status"], "insufficient-evidence")
        self.assertIsNone(result["score_bps"])
        self.assertEqual(result["coverage_pct"], 0)
        self.assertEqual(
            result["components"]["profitability"]["reason"],
            "synthetic-scenario-only",
        )
        self.assertEqual(
            result["components"]["demand"]["reason"],
            "no-observed-demand",
        )
        self.assertNotIn("unknown-costs", result["blockers"])

    def test_negative_margin_is_a_blocker_not_a_score(self):
        result = build_screening({
            "candidate_id": "synthetic:dropify:7:1",
            "missing_costs": [],
            "blockers": [
                "synthetic-evidence", "commercial-criteria-unreviewed",
                "nonpositive-median-contribution",
            ],
            "scenarios": {"median": {"contribution_minor": -1}},
        })
        self.assertIsNone(result["score_bps"])
        self.assertEqual(
            result["components"]["profitability"]["reason"],
            "nonpositive-median-contribution",
        )

    def test_contract_rejects_inconsistent_or_invented_recommendations(self):
        valid = build_screening(candidate_id="synthetic:dropify:7:1")
        mutations = (
            ("status", "review-ready"),
            ("score_bps", 9000),
            ("coverage_pct", 100),
            ("eligible_for_test", True),
            ("commercial_authorized", True),
        )
        for key, value in mutations:
            invalid = deepcopy(valid)
            invalid[key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                validate_screening(invalid)
        invalid = deepcopy(valid)
        invalid["components"]["demand"]["score"] = 100
        with self.assertRaises(ValueError):
            validate_screening(invalid)
        with self.assertRaisesRegex(ValueError, "candidate mismatch"):
            validate_screening(valid, candidate_id="synthetic:dropify:7:2")
        invalid = deepcopy(valid)
        invalid["missing_costs"] = []
        with self.assertRaises(ValueError):
            validate_screening(invalid)


if __name__ == "__main__":
    unittest.main()
