"""Run the anonymous-buyer commerce proxy contract (network-free PHP)."""
import json
from pathlib import Path
import shutil
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]
PHP = shutil.which("php")


@unittest.skipUnless(PHP, "PHP CLI unavailable")
class CommerceBuyerTests(unittest.TestCase):
    def test_anonymous_buyer_routes(self):
        result = subprocess.run(
            [PHP, "-n", str(ROOT / "scripts" / "test-commerce-proxy-buyer.php")],
            cwd=ROOT, capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertEqual(json.loads(result.stdout), {
            "status": "PASS", "anonymous_cases": 30, "admin_cases": 6, "failure_modes": 2,
        })


if __name__ == "__main__":
    unittest.main()
