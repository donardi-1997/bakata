"""Run the WhatsApp (Meta Graph) commerce proxy contract (network-free PHP)."""
import json
from pathlib import Path
import shutil
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]
PHP = shutil.which("php")


@unittest.skipUnless(PHP, "PHP CLI unavailable")
class CommerceMetaTests(unittest.TestCase):
    def test_graph_routes(self):
        result = subprocess.run(
            [PHP, "-n", str(ROOT / "scripts" / "test-commerce-proxy-meta.php")],
            cwd=ROOT, capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertEqual(json.loads(result.stdout), {"status": "PASS"})


if __name__ == "__main__":
    unittest.main()
