import os
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch

from bci_parallel_setup import main, run_pair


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

    def test_browser_setup_joins_full_store_and_locked_browser(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            env = {"GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": "github-hosted",
                   "GITHUB_RUN_ID": "42", "GITHUB_JOB": "browser_commerce",
                   "COMPOSE_PROJECT_NAME": "bci-42-browser_commerce",
                   "GITHUB_OUTPUT": str(root / "output"),
                   "GITHUB_STEP_SUMMARY": str(root / "summary")}
            with patch.dict(os.environ, env, clear=True), patch("sys.argv", ["setup", "true"]), \
                 patch("bci_parallel_setup.run_pair", return_value=[(0, 1), (0, 2)]) as pair:
                main()
            pair.assert_called_once_with([
                ["bash", "scripts/bci-browser-runtime.sh", "true"],
                ["bash", "scripts/bootstrap.sh", "--ci-isolated-browser"],
            ])
            self.assertEqual((root / "output").read_text(), "store_ready=true\n")
            self.assertIn("browser_runtime_seconds=1", (root / "summary").read_text())
            for failed in ([(1, 1), (0, 2)], [(0, 1), (1, 2)]):
                (root / "output").unlink(missing_ok=True)
                with patch.dict(os.environ, env, clear=True), patch("sys.argv", ["setup", "true"]), \
                     patch("bci_parallel_setup.run_pair", return_value=failed):
                    with self.assertRaises(SystemExit):
                        main()
                self.assertFalse((root / "output").exists())
            with patch.dict(os.environ, dict(env, RUNNER_ENVIRONMENT="self-hosted"), clear=True), \
                 patch("sys.argv", ["setup", "true"]), patch("bci_parallel_setup.run_pair") as pair:
                with self.assertRaises(SystemExit):
                    main()
                pair.assert_not_called()


if __name__ == "__main__":
    unittest.main()
