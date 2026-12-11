"""Two-phase boot boundaries; actual production units remain unwired."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
import os

import bakata_c1_boot_handoff as handoff
import bakata_prod_release_executor as outer


@unittest.skipUnless(os.name == "posix", "POSIX operations lock")
class BootHandoffTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.lock = self.root/"lock"
        self.backend = Mock()
        self.backend.current = self.root
        self.backend.outer_path = self.root/"outer"
        self.fence = Mock()
        self.fence.command.side_effect = self.command
        self.states = {"ActiveState":"active","SubState":"exited","Result":"success",
                       "ExecMainStatus":"0","Job":"0"}
        self.containment = Mock()
        self.kw = dict(ledger=Mock(),backend=self.backend,marker=self.root/"marker",
                       activation=self.root/"active",lock_factory=self.factory,
                       verify_containment=self.containment,smoke=Mock(),
                       fence_factory=lambda ledger:self.fence)

    def factory(self):
        return outer.operations_lock(self.lock)

    def command(self,*args):
        self.assertEqual(args[-1],handoff.RUNTIME_UNIT)
        return self.states[args[2].split("=")[1]]

    def assert_locked(self):
        with self.assertRaisesRegex(ValueError,"operations-lock-busy"):
            with self.factory():
                self.fail("missing operations lock")

    def test_boot_recovery_defers_socket_and_releases_lock(self):
        def recover(**kw):
            self.assert_locked()
            self.assertTrue(kw["cold"])
            self.assertTrue(kw["defer_reopen"])
            with kw["lock_factory"]():
                self.assert_locked()
            return {"state":"succeeded","access":"closed"}
        with patch.object(handoff,"fenced_recover",side_effect=recover), \
             patch.object(handoff,"require_boot_clear"):
            result=handoff.recover_runtime_for_boot(**self.kw)
        self.assertEqual(result["access"],"closed")
        self.fence.command.assert_not_called()
        with self.factory():
            pass

    def test_postboot_revalidates_inside_new_lock(self):
        def recover(**kw):
            self.assert_locked()
            self.assertFalse(kw["cold"])
            kw["verify_containment"]()
            return {"state":"succeeded","access":"open"}
        with patch.object(handoff,"fenced_recover",side_effect=recover), \
             patch.object(handoff,"require_boot_clear",side_effect=lambda **kw:self.assert_locked()):
            self.assertEqual(handoff.reopen_after_boot(**self.kw)["access"],"open")
        self.containment.assert_called_once()

    def test_runtime_activating_refuses_reopen(self):
        self.states["ActiveState"]="activating"
        with patch.object(handoff,"fenced_recover") as recover:
            with self.assertRaisesRegex(ValueError,"unit-not-ready"):
                handoff.reopen_after_boot(**self.kw)
        recover.assert_not_called()

    def test_runtime_pending_job_refuses_reopen(self):
        self.states["Job"]="42"
        with patch.object(handoff,"fenced_recover") as recover:
            with self.assertRaisesRegex(ValueError,"job-pending"):
                handoff.reopen_after_boot(**self.kw)
        recover.assert_not_called()

    def test_pending_journal_refuses_postboot_recovery(self):
        with patch.object(handoff,"require_boot_clear",side_effect=ValueError("pending")), \
             patch.object(handoff,"fenced_recover") as recover:
            with self.assertRaisesRegex(ValueError,"pending"):
                handoff.reopen_after_boot(**self.kw)
        recover.assert_not_called()

    def test_lock_contention_prevents_systemd_probe(self):
        with self.factory():
            with self.assertRaisesRegex(ValueError,"operations-lock-busy"):
                handoff.reopen_after_boot(**self.kw)
        self.fence.command.assert_not_called()


if __name__=="__main__":
    unittest.main()
