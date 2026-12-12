import os
import tempfile
from pathlib import Path
import unittest
from unittest.mock import Mock

from bakata_c1_access_fence import AccessFence, SOCKET, PROXY, PREPARE, UNITS
from bakata_c1_swap_journal import Journal
from test_bci_c1_swap_journal import ident


@unittest.skipUnless(os.name == "posix", "POSIX durable access fence custody")
class FenceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.fence = AccessFence(Journal(Path(temp.name)/"transaction.json"))
        self.transaction = ident(1)
        self.states = {u:"active" for u in UNITS}
        self.listeners = "LISTEN 0 128 127.0.0.1:8080 0.0.0.0:*"
        self.fail_start = False
        self.events = []
        self.fence.command = Mock(side_effect=self.command)

    def command(self,*args):
        self.events.append(args)
        if args[0].endswith("ss"):
            return self.listeners
        if args[1] == "stop":
            assert self.fence.bound(self.transaction)
            self.states = {u:"inactive" for u in UNITS}
            self.listeners = ""
            return ""
        if args[1] == "start":
            assert not self.fence.path.exists()
            if self.fail_start:
                raise ValueError("injected-start-failure")
            self.states[SOCKET] = "active"
            self.listeners = "LISTEN 0 128 127.0.0.1:8080 0.0.0.0:*"
            return ""
        if args[2] == "--property=Job":
            return "0"
        return self.states[args[-1]]

    def test_close_is_durable_and_idempotent(self):
        self.fence.close(self.transaction)
        self.assertTrue(self.fence.bound(self.transaction))
        self.fence.close(self.transaction)
        self.assertEqual(self.fence.path.stat().st_mode & 0o777,0o600)

    def test_refuse_foreign_transaction(self):
        self.fence.close(self.transaction)
        before = list(self.events)
        with self.assertRaisesRegex(ValueError,"transaction-drift"):
            self.fence.close(ident(9))
        self.assertEqual(self.events,before)

    def test_validation_failure_preserves_closed_fence(self):
        self.fence.close(self.transaction)
        with self.assertRaisesRegex(ValueError,"injected"):
            self.fence.reopen(self.transaction,validate_terminal=Mock(side_effect=ValueError("injected")))
        self.assertTrue(self.fence.bound(self.transaction))
        self.assertFalse(self.listeners)

    def test_reopen_only_after_terminal_validation(self):
        self.fence.close(self.transaction)
        def terminal():
            self.assertTrue(self.fence.bound(self.transaction))
            self.assertFalse(self.listeners)
        self.fence.reopen(self.transaction,validate_terminal=terminal)
        self.assertFalse(self.fence.path.exists())
        self.assertEqual(self.states[SOCKET],"active")

    def test_reopen_failure_reseals(self):
        self.fence.close(self.transaction)
        self.fail_start = True
        with self.assertRaisesRegex(ValueError,"injected-start"):
            self.fence.reopen(self.transaction,validate_terminal=lambda: None)
        self.assertTrue(self.fence.bound(self.transaction))
        self.assertFalse(self.listeners)

    def test_closed_socket_with_unknown_listener_refused(self):
        self.fence.close(self.transaction)
        self.listeners = "LISTEN 0 128 0.0.0.0:8080 0.0.0.0:*"
        with self.assertRaisesRegex(ValueError,"listener-present"):
            self.fence.verify_closed(self.transaction)


if __name__ == "__main__":
    unittest.main()
