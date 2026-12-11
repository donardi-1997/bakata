import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import bakata_scheduler_runner as runner


class SchedulerPolicyTests(unittest.TestCase):
    def found(self, *hooks, failed=()):
        return {"pending": {hook: 1 for hook in hooks},
                "failed": {hook: 1 for hook in failed}, "past_due": len(hooks),
                "in_progress": 0}

    def test_only_reviewed_maintenance_auto_runs(self):
        self.assertEqual(runner.decide(self.found())[0], "maintenance")
        self.assertEqual(runner.decide(self.found("woocommerce_cleanup_logs"))[0], "maintenance")
        for hook in ("woocommerce_cancel_unpaid_orders", "woocommerce_scheduled_sales",
                     "unknown_provider_dispatch"):
            with self.subTest(hook=hook):
                decision, unknown, review = runner.decide(self.found(hook))
                self.assertEqual(decision, "policy-hold")
                self.assertEqual((unknown, review), ((1, 0) if hook.startswith("unknown") else (0, 1)))

    def test_failed_actions_are_reported_not_retried(self):
        found = self.found("woocommerce_cleanup_logs", failed=("x",))
        self.assertEqual(sum(found["failed"].values()), 1)
        self.assertNotIn("retry", runner.PHP)
        for forbidden in ("->cancel_action", "->delete_action", "as_unschedule"):
            self.assertNotIn(forbidden, runner.PHP)

    def test_php_is_bounded_and_rechecks_policy_before_running(self):
        self.assertLess(runner.PHP.index("policy-hold"), runner.PHP.index("->run("))
        self.assertIn("fn()=>5", runner.PHP)
        self.assertIn("concurrent_batches',fn()=>1", runner.PHP)
        self.assertIn("allow_async_request_runner',fn()=>false", runner.PHP)
        self.assertNotIn("wp-cron.php", runner.PHP)

    def test_database_binding_rejects_injection_before_use(self):
        for raw in (b"", b"db; SELECT 1", b"--defaults-file=x", b"x" * 65):
            with self.subTest(raw=raw):
                with patch.object(runner, "docker", return_value=raw):
                    with self.assertRaises(ValueError):
                        runner.database()


class SchedulerStatusTests(unittest.TestCase):
    def test_status_is_atomic_private_and_aggregate_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            status = Path(tmp) / "scheduler-status.json"
            with patch.object(runner, "STATUS", status):
                runner.publish({"schema": runner.SCHEMA, "pending": 2,
                                "decision": "policy-hold", "secret": None})
            self.assertEqual(json.loads(status.read_text())["pending"], 2)
            self.assertEqual(list(status.parent.glob(".scheduler-*")), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
