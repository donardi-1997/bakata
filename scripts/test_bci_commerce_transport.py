"""Run the commerce adapter's network-free PHP contracts from BCI discovery."""
import json
from pathlib import Path
import shutil
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]
PHP = shutil.which("php")


@unittest.skipUnless(PHP, "PHP CLI unavailable")
class CommerceTransportTests(unittest.TestCase):
    def run_contract(self, name, expected):
        result = subprocess.run(
            [PHP, "-n", str(ROOT / "services" / "commerce-proxy" / name)],
            cwd=ROOT, capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), expected)

    def test_catalog_policy(self):
        self.run_contract("test_policy.php", {
            "status": "PASS", "policy_cases": 14, "prior_decision_cases": 5,
        })

    def test_transport_configuration_faults(self):
        self.run_contract("test_transport_failure.php", {
            "status": "PASS", "fault_cases": 4, "network": False,
        })


if __name__ == "__main__":
    unittest.main()
