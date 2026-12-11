import json
from pathlib import Path
import shutil
import subprocess
import unittest


class MpSandboxSellerProofTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which("php"), "PHP CLI not installed")
    def test_seller_proof(self):
        script = Path(__file__).with_name("test-mp-sandbox-seller-proof.php")
        result = subprocess.run(
            ["php", str(script)], check=True, capture_output=True,
            text=True, timeout=30,
        )
        self.assertEqual(json.loads(result.stdout), {"ok": True, "cases": 18})


if __name__ == "__main__":
    unittest.main()
