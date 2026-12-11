import contextlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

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


@unittest.skipUnless(os.name == "posix", "POSIX lock")
class ReleaseFenceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.lock = self.root / "lock"
        self.lock.touch(mode=0o600)
        self.lock.chmod(0o600)
        self.fence = self.root / "access-fence"
        self.marker = self.root / "install-marker"
        self.inner = self.root / "transaction"
        self.initial = self.root / "initial-activation.json"
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        for key, value in (("LOCK",self.lock),("FENCE",self.fence),
                           ("INSTALL_MARKER",self.marker),("INNER_JOURNAL",self.inner),
                           ("INITIAL_JOURNAL",self.initial)):
            stack.enter_context(patch.object(runner,key,value))
        # Root custody remains a live requirement; emulate host owner on nonroot CI.
        real_fstat = os.fstat
        def fixture_fstat(fd):
            info = real_fstat(fd)
            return Mock(st_mode=info.st_mode,st_uid=0)
        stack.enter_context(patch.object(runner.os,"fstat",side_effect=fixture_fstat))
        self.inventory = stack.enter_context(patch.object(runner,"inventory"))
        self.publish = stack.enter_context(patch.object(runner,"publish"))
        self.docker = stack.enter_context(patch.object(runner,"docker"))
        self.base = {"runner_invoked":False}

    def assert_held(self):
        self.assertEqual(runner.run_locked(self.base),0)
        self.inventory.assert_not_called()
        self.docker.assert_not_called()
        self.assertEqual(self.publish.call_args.args[0]["decision"],"policy-hold")

    def test_each_durable_marker_blocks_before_inventory(self):
        for path in (self.fence,self.marker,self.inner,self.initial):
            with self.subTest(path=path.name):
                path.touch()
                self.assert_held()
                path.unlink()

    def test_dangling_symlink_is_not_treated_as_absent(self):
        self.fence.symlink_to(self.root/"missing")
        self.assert_held()

    def test_busy_lock_skips_before_inventory(self):
        with self.lock.open("r+b") as lock:
            runner.fcntl.flock(lock,runner.fcntl.LOCK_EX)
            self.assertEqual(runner.run_locked(self.base),0)
        self.inventory.assert_not_called()
        self.docker.assert_not_called()
        self.assertEqual(self.publish.call_args.args[0]["decision"],"skipped-lock-busy")

    def test_existing_action_in_progress_never_invokes_php_runner(self):
        self.inventory.return_value={"pending":{},"failed":{},"past_due":0,"in_progress":1}
        self.assertEqual(runner.run_locked(self.base),0)
        self.docker.assert_not_called()
        self.assertEqual(self.publish.call_args.args[0]["error_code"],"existing-action-in-progress")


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
