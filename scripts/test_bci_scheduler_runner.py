import contextlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import bakata_scheduler_runner as runner

try:
    import fcntl as _fcntl
except ImportError:
    _fcntl = None
POSIX_ONLY = unittest.skipUnless(
    _fcntl is not None and hasattr(__import__("os"), "O_NOFOLLOW"), "POSIX-only")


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
        self.assertIn("$processed_actions >= 5", runner.PHP)
        bootstrap = runner.PHP.index("require '/var/www/html/wp-load.php'")
        for guard in ("pre_http_request", "pre_wp_mail",
                      "action_scheduler_allow_async_request_runner"):
            self.assertLess(runner.PHP.index(guard), bootstrap)

    def test_database_binding_rejects_injection_before_use(self):
        for raw in (b"", b"db; SELECT 1", b"--defaults-file=x", b"x" * 65):
            with self.subTest(raw=raw):
                with patch.object(runner, "docker", return_value=raw):
                    with self.assertRaises(ValueError):
                        runner.database()

    def test_table_prefix_is_derived_and_validated(self):
        for raw in (b"", b"wp_; DROP TABLE x", b"x" * 33, "wp_é".encode()):
            with self.subTest(raw=raw), patch.object(runner, "docker", return_value=raw):
                with self.assertRaises(ValueError):
                    runner.table_prefix()
        with patch.object(runner, "docker", return_value=b"custom_"):
            self.assertEqual(runner.table_prefix(), "custom_")

    def test_inventory_uses_the_effective_prefix(self):
        with patch.object(runner, "table_prefix", return_value="custom_"), \
                patch.object(runner, "database", return_value="proof"), \
                patch.object(runner, "docker", return_value=b"") as docker:
            runner.inventory()
        sql = docker.call_args.kwargs["input"].decode()
        self.assertIn("custom_actionscheduler_actions", sql)
        self.assertNotIn("wp_actionscheduler_actions", sql)

    def test_inventory_parses_hook_and_aggregate_rows(self):
        raw = (b"pending\twoocommerce_cleanup_logs\t12\n"
               b"failed\tunknown_hook\t1\npast_due\t13\nin_progress\t0\n")
        with patch.object(runner, "table_prefix", return_value="custom_"), \
                patch.object(runner, "database", return_value="proof"), \
                patch.object(runner, "docker", return_value=raw):
            self.assertEqual(runner.inventory(), {
                "pending": {"woocommerce_cleanup_logs": 12},
                "failed": {"unknown_hook": 1}, "past_due": 13, "in_progress": 0})

    def test_inventory_rejects_malformed_rows(self):
        for raw in (b"past_due\t13\textra", b"pending\tonly_hook",
                    b"unknown\t1", b"past_due\t-1"):
            with self.subTest(raw=raw), \
                    patch.object(runner, "table_prefix", return_value="wp_"), \
                    patch.object(runner, "database", return_value="proof"), \
                    patch.object(runner, "docker", return_value=raw):
                with self.assertRaises(ValueError):
                    runner.inventory()

    def test_docker_forwards_sql_stdin(self):
        with patch.object(runner.subprocess, "run") as run:
            run.return_value.returncode = 0
            run.return_value.stdout = b"past_due\t0"
            self.assertEqual(runner.docker("exec", input=b"SELECT 1;"), b"past_due\t0")
        self.assertEqual(run.call_args.kwargs["input"], b"SELECT 1;")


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
        import bakata_prod_release_executor as outer
        self.package_guard = stack.enter_context(patch.object(outer, "require_package_clear"))
        self.outcome = stack.enter_context(patch.object(runner, "outcome_unreconciled", return_value=False))
        self.stop = stack.enter_context(patch.object(runner, "stop_requested", return_value=False))
        self.inventory = stack.enter_context(patch.object(runner,"inventory"))
        self.publish = stack.enter_context(patch.object(runner,"publish"))
        self.docker = stack.enter_context(patch.object(runner,"docker"))
        self.base = {"runner_invoked":False}

    def assert_held(self):
        self.assertEqual(runner.run_locked(self.base),0)
        self.inventory.assert_not_called()
        self.docker.assert_not_called()
        self.assertEqual(self.publish.call_args.args[0]["decision"],"policy-hold")

    def test_package_guard_blocks_before_inventory(self):
        import bakata_prod_release_executor as outer
        self.package_guard.side_effect = outer.PackageGuardError("pending")
        self.assert_held()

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
            with patch.object(runner, "receipt") as receipt:
                self.assertEqual(runner.run_locked(self.base),0)
            self.inventory.assert_not_called()
            self.docker.assert_not_called()
        self.publish.assert_not_called()
        self.assertEqual(receipt.call_args.args[0]["decision"],"skipped-lock-busy")

    def test_existing_action_in_progress_never_invokes_php_runner(self):
        self.inventory.return_value={"pending":{},"failed":{},"past_due":0,"in_progress":1}
        self.assertEqual(runner.run_locked(self.base),0)
        self.docker.assert_not_called()
        self.assertEqual(self.publish.call_args.args[0]["error_code"],"existing-action-in-progress")


    def test_release_fence_does_not_clear_uncertain_outcome(self):
        self.fence.touch()
        self.outcome.return_value = True
        self.assertEqual(runner.run_locked(self.base), 2)
        self.inventory.assert_not_called()
        self.docker.assert_not_called()
        self.assertTrue(self.publish.call_args.args[0]["effects_uncertain"])
        self.assertEqual(self.publish.call_args.args[0]["decision"], "reconciliation-required")

    def test_stop_rechecked_after_inventory(self):
        self.stop.side_effect = [False, True]
        self.inventory.return_value = {"pending": {}, "failed": {}, "past_due": 0, "in_progress": 0}
        self.assertEqual(runner.run_locked(self.base), 0)
        self.docker.assert_not_called()
        self.assertEqual(self.publish.call_args.args[0]["decision"], "stopped")

    def test_release_fence_rechecked_after_inventory(self):
        def inventory_and_fence():
            self.fence.touch()
            return {"pending": {}, "failed": {}, "past_due": 0, "in_progress": 0}
        self.inventory.side_effect = inventory_and_fence
        self.assertEqual(runner.run_locked(self.base), 0)
        self.docker.assert_not_called()
        self.assertEqual(self.publish.call_args.args[0]["error_code"], "release-fenced")


class SchedulerStatusTests(unittest.TestCase):
    def test_write_ahead_failure_never_invokes_docker(self):
        with patch.object(runner, "publish", side_effect=OSError("disk-full")), \
                patch.object(runner, "docker") as docker:
            with self.assertRaises(OSError):
                runner.invoke({})
        docker.assert_not_called()

    def test_success_clears_uncertainty_only_after_execution(self):
        with patch.object(runner, "publish") as publish, \
                patch.object(runner, "docker", return_value=b'{"decision":"maintenance-ran"}'):
            self.assertEqual(runner.invoke({}), 0)
        self.assertTrue(publish.call_args_list[0].args[0]["effects_uncertain"])
        self.assertFalse(publish.call_args_list[-1].args[0]["effects_uncertain"])

    def test_stop_marker_fences_execution_without_reading_contents(self):
        with tempfile.TemporaryDirectory() as tmp:
            stop = Path(tmp) / "scheduler.stop"
            with patch.object(runner, "STOP", stop):
                self.assertFalse(runner.stop_requested())
                stop.write_text("operator stop")
                self.assertTrue(runner.stop_requested())

    def test_internal_timeout_and_uncertain_failure_are_explicit(self):
        with patch.object(runner, "docker", side_effect=RuntimeError("timeout")) as docker, \
                patch.object(runner, "latch_stop") as latch, \
                patch.object(runner, "publish") as publish:
            self.assertEqual(runner.invoke({"runner_invoked": False}), 2)
        latch.assert_called_once()
        args = docker.call_args.args
        self.assertIn("timeout", args)
        self.assertIn("--kill-after=10s", args)
        self.assertIn("150s", args)
        document = publish.call_args.args[0]
        self.assertEqual(document["decision"], "reconciliation-required")
        self.assertTrue(document["runner_invoked"])
        self.assertTrue(document["effects_uncertain"])

    def test_invalid_result_never_reports_no_execution(self):
        with patch.object(runner, "docker", return_value=b"not-json"), \
                patch.object(runner, "latch_stop"), \
                patch.object(runner, "publish") as publish:
            self.assertEqual(runner.invoke({}), 2)
        self.assertTrue(publish.call_args.args[0]["effects_uncertain"])

    def test_success_preserves_observed_execution_metrics(self):
        value = {"decision": "maintenance-ran", "processed": 5, "blocked_http": 2}
        with patch.object(runner, "docker", return_value=json.dumps(value).encode()), \
                patch.object(runner, "publish") as publish:
            self.assertEqual(runner.invoke({}), 0)
        self.assertEqual(publish.call_args.args[0]["processed"], 5)

    @POSIX_ONLY
    def test_contender_never_overwrites_a_write_ahead_status(self):
        import contextlib
        import io
        with tempfile.TemporaryDirectory() as tmp:
            lock, status = Path(tmp) / "lock", Path(tmp) / "status.json"
            lock.write_bytes(b"")
            lock.chmod(0o600)
            write_ahead = json.dumps({"schema": runner.SCHEMA, "host": runner.HOST,
                                      "decision": "running", "effects_uncertain": True})
            status.write_text(write_ahead)
            status.chmod(0o600)
            holder = open(lock, "r+b")
            try:
                import fcntl
                fcntl.flock(holder, fcntl.LOCK_EX | fcntl.LOCK_NB)
                output = io.StringIO()
                with patch.object(runner, "LOCK", lock), \
                        patch.object(runner, "STATUS", status), \
                        patch.object(runner, "require"), \
                        contextlib.redirect_stdout(output):
                    self.assertEqual(runner.main(), 0)
            finally:
                holder.close()
            self.assertEqual(status.read_text(), write_ahead)
            self.assertEqual(json.loads(output.getvalue())["decision"], "skipped-lock-busy")

    @POSIX_ONLY
    def test_unreconciled_prior_status_is_latched_under_lock(self):
        with tempfile.TemporaryDirectory() as tmp:
            lock, status = Path(tmp) / "lock", Path(tmp) / "status.json"
            lock.write_bytes(b"")
            lock.chmod(0o600)
            status.write_text(json.dumps({"schema": runner.SCHEMA, "host": runner.HOST,
                                          "decision": "running", "effects_uncertain": True}))
            status.chmod(0o600)
            with patch.object(runner, "LOCK", lock), \
                    patch.object(runner, "STATUS", status), \
                    patch.object(runner, "require"):
                self.assertEqual(runner.main(), 2)
            document = json.loads(status.read_text())
            self.assertEqual(document["decision"], "reconciliation-required")
            self.assertTrue(document["effects_uncertain"])

    @POSIX_ONLY
    def test_emergency_publish_respects_held_lock(self):
        import contextlib
        import io
        with tempfile.TemporaryDirectory() as tmp:
            lock, status = Path(tmp) / "lock", Path(tmp) / "status.json"
            lock.write_bytes(b"")
            lock.chmod(0o600)
            status.write_text("holder-write-ahead")
            status.chmod(0o600)
            holder = open(lock, "r+b")
            try:
                import fcntl
                fcntl.flock(holder, fcntl.LOCK_EX | fcntl.LOCK_NB)
                output = io.StringIO()
                with patch.object(runner, "LOCK", lock), \
                        patch.object(runner, "STATUS", status), \
                        contextlib.redirect_stdout(output):
                    self.assertFalse(runner.publish_unless_locked({"decision": "error"}))
            finally:
                holder.close()
            self.assertEqual(status.read_text(), "holder-write-ahead")
            self.assertEqual(json.loads(output.getvalue())["decision"], "error")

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
