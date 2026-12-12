"""Boot gate and serialization regressions, without touching production."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import bakata_prod_boot as boot
import bakata_prod_release_executor as outer


@unittest.skipUnless(os.name == "posix", "POSIX operations lock")
class LockedBootTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.lock = Path(temp.name)/"operations.lock"

    def factory(self):
        return outer.operations_lock(self.lock)

    def assert_held(self):
        with self.assertRaisesRegex(ValueError, "operations-lock-busy"):
            with self.factory():
                self.fail("operations lock was not held")

    def test_gate_and_full_start_are_serialized(self):
        events = []
        def gate():
            self.assert_held()
            events.append("gate")
        def start():
            self.assert_held()
            events.append("start")
        with patch.object(boot, "_start_locked", side_effect=start):
            boot.start(lock_factory=self.factory, boot_gate=gate)
        self.assertEqual(events, ["gate", "start"])
        with self.factory():
            pass

    def test_pending_transaction_never_starts_runtime(self):
        with patch.object(boot, "_start_locked") as start:
            with self.assertRaisesRegex(ValueError, "pending"):
                boot.start(lock_factory=self.factory, boot_gate=Mock(side_effect=ValueError("pending")))
            start.assert_not_called()
        with self.factory():
            pass

    def test_busy_release_never_runs_gate_or_runtime(self):
        gate = Mock()
        with self.factory(), patch.object(boot, "_start_locked") as start:
            with self.assertRaisesRegex(ValueError, "operations-lock-busy"):
                boot.start(lock_factory=self.factory, boot_gate=gate)
            gate.assert_not_called()
            start.assert_not_called()

    def test_stop_serializes_without_start_gate(self):
        with patch.object(boot, "_stop_locked", side_effect=self.assert_held) as stop:
            boot.stop(lock_factory=self.factory)
            stop.assert_called_once()

    def test_database_health_uses_pinned_database(self):
        with patch.object(boot, "command") as command:
            self.assertTrue(boot.database_ready())
            command.assert_called_once_with(boot.DOCKER, "exec", boot.upstream.DB,
                                            "healthcheck.sh", "--connect", "--innodb_initialized",
                                            timeout=8)


if __name__ == "__main__":
    unittest.main()
