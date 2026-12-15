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
        result = subprocess.run(
            [PHP, "-n", str(ROOT / "services" / "commerce-proxy" / "test_transport_failure.php")],
            cwd=ROOT, capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["status"], "PASS")
        self.assertEqual(payload["fault_cases"], 4)
        self.assertIs(payload["network"], False)
        cap_cases = {case["case"]: case for case in payload["response_cap_cases"]}
        self.assertEqual(
            list(cap_cases),
            [
                "categories_under_512k",
                "products_index_18mib",
                "products_index_over_32mib",
                "categories_over_512k",
            ],
        )
        # Deterministic stream/body outcomes; peak usage is environment
        # dependent but must be reported as a positive integer per case.
        self.assertEqual(cap_cases["categories_under_512k"]["returned_body_bytes"], 102400)
        self.assertEqual(cap_cases["products_index_18mib"]["returned_body_bytes"], 18874368)
        self.assertEqual(cap_cases["products_index_over_32mib"]["stream_calls"], 33)
        self.assertEqual(cap_cases["products_index_over_32mib"]["returned_body_bytes"], 0)
        self.assertEqual(cap_cases["categories_over_512k"]["stream_calls"], 1)
        for case in cap_cases.values():
            self.assertIsInstance(case["memory_peak_bytes"], int)
            self.assertGreater(case["memory_peak_bytes"], 0)
            self.assertIsInstance(case["memory_peak_delta_bytes"], int)
            self.assertIn("overflow=", case["log"])
            self.assertIn("limit=", case["log"])


if __name__ == "__main__":
    unittest.main()
