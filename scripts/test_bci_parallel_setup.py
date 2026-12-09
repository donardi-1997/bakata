import subprocess
import threading
import unittest
from unittest.mock import patch

from bci_parallel_setup import run_pair


class ParallelSetupTests(unittest.TestCase):
    def test_both_commands_are_concurrent_and_joined(self):
        barrier = threading.Barrier(2, timeout=5)
        commands = [["first"], ["second"]]

        def fake_run(command, check):
            self.assertFalse(check)
            barrier.wait()
            return subprocess.CompletedProcess(command, 0 if command == commands[0] else 7)

        with patch("bci_parallel_setup.subprocess.run", side_effect=fake_run):
            results = run_pair(commands)
        self.assertEqual([result[0] for result in results], [0, 7])

    def test_success_requires_both_children(self):
        with patch("bci_parallel_setup.subprocess.run", return_value=subprocess.CompletedProcess([], 0)):
            results = run_pair([["first"], ["second"]])
        self.assertEqual([result[0] for result in results], [0, 0])


if __name__ == "__main__":
    unittest.main()
