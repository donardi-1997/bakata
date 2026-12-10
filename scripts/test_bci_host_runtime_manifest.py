import hashlib
import json
from pathlib import Path
import tempfile
import unittest
import os
import subprocess
from unittest.mock import patch

import refresh_control_runtime_manifest as builder


class HostManifestTests(unittest.TestCase):
    @unittest.skipUnless(os.name == "posix", "real deployed POSIX shell wrapper")
    def test_wrapper_rejects_invalid_inputs_before_python(self):
        root = Path(__file__).resolve().parents[1]
        wrapper = root / "infra/ops-control/bakata-prod-release.sh"
        for args in ([], ["invalid", "c" * 64], ["a" * 40, "invalid"],
                     ["a" * 40, "c" * 64, "extra"]):
            process = subprocess.run(["/bin/sh", str(wrapper), *args],
                                     capture_output=True, text=True, timeout=5)
            self.assertNotEqual(process.returncode, 0)
            self.assertNotIn("release_executor", process.stderr)

    def test_refresh_preserves_commercial_identity_and_rejects_dirty_sources(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            folder = root / "infra/ops-control"
            folder.mkdir(parents=True)
            (root / "adapter.py").write_bytes(b"reviewed")
            manifest_path = folder / "control-runtime-package-v1.json"
            manifest_path.write_text(json.dumps({"files": [
                {"source": "adapter.py", "destination": "/fixed/adapter.py"}]}))
            receipt_path = folder / "technical-window-release-digests-v1.json"
            commercial = {"source_commit": "commercial-source",
                          "releases": {"candidate": {"runtime_sha256": "unchanged"}}}
            receipt_path.write_text(json.dumps(commercial))
            with patch.object(builder.subprocess, "check_output",
                              side_effect=[b"host-source\n", b"reviewed"]):
                builder.refresh(root)
            manifest = json.loads(manifest_path.read_bytes())
            receipt = json.loads(receipt_path.read_bytes())
            self.assertEqual(manifest["source_commit"], "host-source")
            self.assertEqual(manifest["total_bytes"], 8)
            self.assertEqual(receipt["source_commit"], commercial["source_commit"])
            self.assertEqual(receipt["releases"], commercial["releases"])
            self.assertEqual(receipt["control_package_manifest_sha256"],
                             hashlib.sha256(manifest_path.read_bytes()).hexdigest())
            original = manifest_path.read_bytes(), receipt_path.read_bytes()
            with patch.object(builder.subprocess, "check_output",
                              side_effect=[b"host-source\n", b"different"]):
                with self.assertRaisesRegex(ValueError, "uncommitted"):
                    builder.refresh(root)
            self.assertEqual(original, (manifest_path.read_bytes(), receipt_path.read_bytes()))


if __name__ == "__main__":
    unittest.main()
