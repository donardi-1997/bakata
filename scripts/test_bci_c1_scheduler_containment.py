"""Run the C1 PHP guard contract in the existing BCI offline suite."""
import os
from pathlib import Path
import shutil
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]


class C1SchedulerContainmentTests(unittest.TestCase):
    def test_scheduler_guard_modes(self):
        php = shutil.which("php")
        if not php and os.environ.get("GITHUB_ACTIONS") == "true":
            self.fail("PHP must be available on the hosted validation runner")
        if not php:
            self.skipTest("PHP not installed on this local workstation")
        for mode in ("unset", "false", "enabled", "cron"):
            with self.subTest(mode=mode):
                result = subprocess.run(
                    [php, str(ROOT / "scripts/test-bci-c1-scheduler-containment.php"), mode],
                    capture_output=True, text=True, timeout=15)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn("C1_SCHEDULER_CONTAINMENT " + mode + " PASS", result.stdout)


if __name__ == "__main__":
    unittest.main()
