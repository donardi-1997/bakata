#!/usr/bin/env python3
"""Contracts for the BCS cost model: rate card integrity, components and monotonicity."""
from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location("bcs_cost_model", ROOT / "scripts" / "bcs_cost_model.py")
model = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(model)


class CostModelTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.rates = model.load_rate_card(ROOT / "infra" / "bcs" / "rate-card.json")
        cls.profile = model.Profile()

    def test_required_volumes_produce_positive_monotonic_totals(self) -> None:
        rows = [model.estimate(v, self.rates, self.profile) for v in (100, 500, 1000, 5000, 10000)]
        totals = [row["total_meta_direct"] for row in rows]
        self.assertEqual(totals, sorted(totals))
        self.assertTrue(all(total > 0 for total in totals))
        for row in rows:
            components = (row["meta_messaging"] + row["bedrock_ai"] + row["storage"]
                          + row["processing"] + row["observability"])
            self.assertAlmostEqual(components, row["total_meta_direct"], places=5)

    def test_direct_meta_is_cheaper_than_aws_end_user_messaging(self) -> None:
        for volume in (100, 500, 1000, 5000, 10000):
            row = model.estimate(volume, self.rates, self.profile)
            self.assertLess(row["total_meta_direct"], row["total_aws_eums"])
            expected_delta = row["aws_messaging"]
            self.assertAlmostEqual(row["total_aws_eums"] - row["total_meta_direct"], expected_delta, places=5)

    def test_service_free_tier_is_applied_per_number(self) -> None:
        small = model.estimate(100, self.rates, self.profile)
        # 100 conversations x 3 service messages = 300, entirely inside the 1000 free tier.
        self.assertEqual(small["meta_messaging"],
                         round(100 * (1.0 * self.rates["meta"]["CO"]["utility"]
                                     + 0.5 * self.rates["meta"]["CO"]["marketing"]), 6))
        large = model.estimate(10000, self.rates, self.profile)
        self.assertGreater(large["meta_messaging"], small["meta_messaging"] * 100)

    def test_zero_volume_costs_nothing_but_alarms(self) -> None:
        row = model.estimate(0, self.rates, self.profile)
        self.assertEqual(row["meta_messaging"], 0)
        self.assertEqual(row["aws_messaging"], 0)
        self.assertEqual(row["bedrock_ai"], 0)
        self.assertEqual(row["observability"], round(3 * self.rates["aws_infrastructure"]["cloudwatch_alarm_month"], 6))

    def test_inbound_is_free_on_meta_but_charged_by_eums(self) -> None:
        self.assertEqual(self.rates["meta"]["inbound_per_message"], 0)
        self.assertGreater(self.rates["aws_end_user_messaging"]["inbound_per_message"], 0)

    def test_negative_volume_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            model.estimate(-1, self.rates, self.profile)

    def test_rate_card_rejects_wrong_market_and_schema(self) -> None:
        import json
        import tempfile

        for field, value in (("market", "US"), ("schema", "v0"), ("currency", "COP")):
            bad = dict(self.rates)
            bad[field] = value
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "rate-card.json"
                path.write_text(json.dumps(bad), encoding="utf-8")
                with self.assertRaises(ValueError):
                    model.load_rate_card(path)


if __name__ == "__main__":
    unittest.main(verbosity=2)
