#!/usr/bin/env python3
"""Cross-language contract: the BCS PHP helper shape must satisfy A1's consumer.

The golden document mirrors ActionSchedulerSnapshot::compose() output:
bakata-action-scheduler-v1 with total = all observed rows, epoch
last_execution and captured == generated_at.
"""
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "infra/ops-control"))
sys.path.insert(0, str(ROOT / "scripts"))
import action_scheduler  # noqa: E402
import bcs_control_ingest as contract  # noqa: E402

SCHEMA = json.loads((ROOT / "services/contracts/action-scheduler/control-aggregate-v1.schema.json").read_text(encoding="utf-8"))
GOLDEN = {
    "schema": "bakata-action-scheduler-v1",
    "generated_at": 1700000000,
    "total": 6,
    "pending": 2,
    "past_due": 1,
    "failed": 1,
    "runner": "active",
    "policy_hold": 0,
    "policy_hold_exact": True,
    "last_execution": 1699995600,
    "captured": 1700000000,
}


class ProducerConsumerContractTest(unittest.TestCase):
    def test_golden_document_satisfies_the_published_schema(self):
        self.assertEqual(contract.validate(GOLDEN, SCHEMA), [])
        self.assertEqual(contract.pii_findings(GOLDEN), [])

    def test_control_consumer_accepts_the_helper_shape(self):
        view = action_scheduler.aggregate(GOLDEN, now=GOLDEN["generated_at"] + 100)
        self.assertEqual(view["state"], "fresh")
        self.assertEqual((view["total"], view["pending"], view["past_due"], view["failed"]), (6, 2, 1, 1))
        self.assertEqual(view["runner"], "active")
        self.assertEqual(view["policy_hold"], 0)
        self.assertEqual(view["last_execution"], 1699995600)
        codes = {alert["code"] for alert in view["alerts"]}
        self.assertTrue({"action-scheduler-past-due", "action-scheduler-failed", "action-scheduler-runner-active"} <= codes)

    def test_policy_hold_is_a_bounded_count(self):
        document = dict(GOLDEN, policy_hold=3, policy_hold_exact=False)
        view = action_scheduler.aggregate(document, now=GOLDEN["generated_at"])
        self.assertEqual(view["policy_hold"], 3)
        self.assertFalse(view["policy_hold_exact"])
        self.assertEqual(action_scheduler.indicators(view)["policy_hold"], "≥3")
        self.assertEqual(action_scheduler.indicators(action_scheduler.aggregate(GOLDEN, now=GOLDEN["generated_at"]))["policy_hold"], "0")
        self.assertIn("action-scheduler-policy-hold", {alert["code"] for alert in view["alerts"]})
        over = action_scheduler.aggregate(dict(GOLDEN, policy_hold=7), now=GOLDEN["generated_at"])
        self.assertEqual(over["state"], "unknown")
        self.assertIsNone(over["policy_hold"])

    def test_unknown_is_not_zero(self):
        broken = [
            {k: v for k, v in GOLDEN.items() if k != "generated_at"},
            dict(GOLDEN, captured=GOLDEN["generated_at"] + 1),
            dict(GOLDEN, pending=7),
            dict(GOLDEN, runner="policy_hold"),
            dict(GOLDEN, schema="bakata-action-scheduler-v0"),
            dict(GOLDEN, phone="3001234567"),
        ]
        for document in broken:
            with self.subTest(document=document):
                view = action_scheduler.aggregate(document, now=GOLDEN["generated_at"])
                self.assertEqual(view["state"], "unknown")
                self.assertIsNone(view["pending"])
                self.assertIsNone(view["total"])

    def test_stale_and_future_documents(self):
        stale = action_scheduler.aggregate(GOLDEN, now=GOLDEN["generated_at"] + action_scheduler.MAX_AGE_SECONDS + 1)
        self.assertEqual(stale["state"], "stale")
        future = action_scheduler.aggregate(GOLDEN, now=GOLDEN["generated_at"] - action_scheduler.FUTURE_TOLERANCE_SECONDS - 1)
        self.assertEqual(future["state"], "unknown")

    def test_indicators_keep_unknown_explicit(self):
        labels = action_scheduler.indicators(action_scheduler.aggregate({}, now=GOLDEN["generated_at"]))
        self.assertEqual(labels["pending"], "Sin verificar")
        self.assertEqual(labels["runner"], "Sin verificar")


if __name__ == "__main__":
    unittest.main(verbosity=2)
