#!/usr/bin/env python3
"""Transport contract: the fixed Action Scheduler read over the existing SSM collector."""
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "infra/ops-control"))
import action_scheduler  # noqa: E402
import collect_bcs  # noqa: E402

NODE = "mi-071156ed6317fad48"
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


class SchedulerTransportTest(unittest.TestCase):
    def test_success_is_validated_and_read_only(self):
        invocation = Mock(return_value=("Success", json.dumps(GOLDEN), 0))
        result = collect_bcs.read_scheduler(invocation, now=GOLDEN["generated_at"] + 10)
        self.assertEqual(result["view"]["state"], "fresh")
        self.assertEqual(result["view"]["pending"], 2)
        self.assertTrue(result["read_only"])
        self.assertEqual(result["transport"]["source"], "bakata-action-scheduler-v1")
        self.assertEqual(result["transport"]["status_file"], "/var/lib/bakata/production/scheduler-status.json")
        target, command, timeout = invocation.call_args.args
        self.assertEqual((target, timeout), (NODE, 60))
        self.assertIn("--filter label=bakata.release", command)
        self.assertNotIn("bakata.purpose", command)
        self.assertIn("action-scheduler-observability.php", command)
        self.assertIn("scheduler-status.json", command)
        self.assertIn("< /dev/null", command)
        self.assertIn('test -z "$wp" || exit 3', command)
        self.assertNotIn("wp option", command)
        self.assertNotIn("mysql", command)

    def test_stale_is_labelled_not_rejected(self):
        invocation = Mock(return_value=("Success", json.dumps(GOLDEN), 0))
        result = collect_bcs.read_scheduler(
            invocation, now=GOLDEN["generated_at"] + action_scheduler.MAX_AGE_SECONDS + 1)
        self.assertEqual(result["view"]["state"], "stale")

    def test_failures_fail_closed(self):
        missing_generated = {k: v for k, v in GOLDEN.items() if k != "generated_at"}
        answers = [
            ("Failed", "", 1),
            ("Success", "", 0),
            ("Success", "not json", 0),
            ("Success", "x" * (collect_bcs.MAX_OUTPUT + 1), 0),
            ("Success", json.dumps(dict(GOLDEN, pending=99)), 0),
            ("Success", json.dumps(missing_generated), 0),
            ("Success", json.dumps(dict(GOLDEN, phone="3001234567")), 0),
        ]
        for answer in answers:
            with self.subTest(answer=answer[1][:40]):
                with self.assertRaises(ValueError):
                    collect_bcs.read_scheduler(Mock(return_value=answer))

    def test_node_and_transport_are_validated(self):
        for node in ("", "i-abc", "mi-ZZZ", "mi-071156ed6317fad4", None):
            with self.assertRaises(ValueError):
                collect_bcs.read_scheduler(Mock(), node=node)
        with self.assertRaises(ValueError):
            collect_bcs.read_scheduler(None)


if __name__ == "__main__":
    unittest.main(verbosity=2)
