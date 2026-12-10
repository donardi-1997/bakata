import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "infra/ops-control"))
import action_scheduler as scheduler  # noqa: E402

NOW = 1_800_000_000


def document(**overrides):
    row = {"schema": "bakata-action-scheduler-v1", "generated_at": NOW - 60,
           "total": 120, "pending": 40, "past_due": 5, "failed": 3,
           "runner": "disabled", "policy_hold": 2, "last_execution": NOW - 120}
    row.update(overrides)
    return row


class ActionSchedulerTests(unittest.TestCase):
    def test_valid_document_and_alerts(self):
        view = scheduler.aggregate(document(), NOW)
        self.assertEqual(view["state"], "fresh")
        self.assertEqual((view["total"], view["pending"], view["failed"]), (120, 40, 3))
        codes = [alert["code"] for alert in view["alerts"]]
        self.assertEqual(codes, ["action-scheduler-failed", "action-scheduler-past-due",
                                 "action-scheduler-policy-hold"])
        labels = scheduler.indicators(view)
        self.assertEqual(labels["runner"], "Deshabilitado")
        self.assertEqual(labels["freshness"], "Reciente")

    def test_runner_active_is_reported_but_never_activated(self):
        view = scheduler.aggregate(document(runner="active"), NOW)
        self.assertIn("action-scheduler-runner-active", [a["code"] for a in view["alerts"]])
        self.assertNotIn("activate", str(view))

    def test_absence_is_not_zero(self):
        for value in (None, {}, {"schema": "bakata-action-scheduler-v1"}):
            view = scheduler.aggregate(value, NOW)
            self.assertEqual(view["state"], "unknown")
            self.assertIsNone(view["pending"])
            self.assertIsNone(view["failed"])
            self.assertEqual(scheduler.indicators(view)["pending"], "Sin verificar")
        empty = scheduler.aggregate(document(total=0, pending=0, past_due=0, failed=0, policy_hold=0), NOW)
        self.assertEqual(empty["pending"], 0)
        self.assertEqual(empty["alerts"], [])

    def test_consistency_and_ranges(self):
        for broken in (document(failed=121), document(pending=121), document(past_due=41),
                       document(policy_hold=121), document(total=-1), document(pending=True),
                       document(failed=1.5), document(runner="enabled"),
                       document(last_execution="now"), document(extra="x"),
                       document(schema="other"), document(captured=NOW)):
            self.assertEqual(scheduler.aggregate(broken, NOW)["state"], "unknown", broken)

    def test_freshness_and_future(self):
        self.assertEqual(scheduler.aggregate(document(generated_at=NOW - 901), NOW)["state"], "stale")
        self.assertIn("action-scheduler-stale",
                      [a["code"] for a in scheduler.aggregate(document(generated_at=NOW - 901), NOW)["alerts"]])
        self.assertEqual(scheduler.aggregate(document(generated_at=NOW + 301), NOW)["state"], "unknown")
        self.assertEqual(scheduler.aggregate(document(), "bad-time")["state"], "unknown")

    def test_last_execution_optional(self):
        self.assertIsNone(scheduler.aggregate(document(last_execution=None), NOW)["last_execution"])
        self.assertEqual(scheduler.aggregate(document(last_execution=0), NOW)["state"], "unknown")


if __name__ == "__main__":
    unittest.main()


class PolicyHoldExactnessTests(unittest.TestCase):
    def test_lower_bound_is_never_presented_as_exact(self):
        lower = scheduler.aggregate(document(policy_hold=2, policy_hold_exact=False), NOW)
        self.assertEqual(scheduler.indicators(lower)["policy_hold"], "≥2")
        exact = scheduler.aggregate(document(policy_hold=2, policy_hold_exact=True), NOW)
        self.assertEqual(scheduler.indicators(exact)["policy_hold"], "2")
        default = scheduler.aggregate(document(policy_hold=2), NOW)
        self.assertEqual(scheduler.indicators(default)["policy_hold"], "≥2")
        zero = scheduler.aggregate(document(policy_hold=0), NOW)
        self.assertEqual(scheduler.indicators(zero)["policy_hold"], "≥0")

    def test_exactness_flag_is_validated(self):
        self.assertEqual(scheduler.aggregate(document(policy_hold_exact="yes"), NOW)["state"], "unknown")
        self.assertEqual(scheduler.aggregate(document(policy_hold_exact=1), NOW)["state"], "unknown")

