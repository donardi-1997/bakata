"""Offline C1 package coherence checks; no live host access."""
import hashlib
from pathlib import Path
import subprocess
import unittest

import build_c1_host_package as package

ROOT = Path(__file__).resolve().parents[1]


class C1HostPackageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = subprocess.check_output(
            ["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True).strip()
        cls.payload = {destination: subprocess.check_output(
            ["git", "-C", str(ROOT), "show", cls.source + ":" + path])
            for path, (destination, mode) in package.sources().items()}

    def test_exact_commit_inventory_and_no_activation(self):
        first = package.build(ROOT, self.source)
        self.assertEqual(first, package.build(ROOT, self.source))
        self.assertEqual(first["source_commit"], self.source)
        self.assertFalse(first["activation_authorized"])
        self.assertFalse(first["deployment_authorized"])
        self.assertFalse(first["deployment_performed"])
        self.assertEqual(first["total_bytes"], sum(len(v) for v in self.payload.values()))
        for row in first["files"]:
            self.assertEqual(row["sha256"],
                             hashlib.sha256(self.payload[row["destination"]]).hexdigest())
        self.assertEqual(len(first["files"]), len(package.sources()))

    def test_missing_c1_dependency_rejected(self):
        payload = dict(self.payload)
        del payload[package.ROOT + "/scripts/bakata_c1_descriptor.py"]
        with self.assertRaisesRegex(ValueError, "inventory-mismatch"):
            package.validate_layout(payload)
        payload = dict(self.payload)
        path = package.ROOT + "/release_executor.py"
        payload[path] += b"\nimport bakata_unreviewed_dependency\n"
        with self.assertRaisesRegex(ValueError, "missing-import"):
            package.validate_layout(payload)

    def test_wrong_unit_target_rejected(self):
        payload = dict(self.payload)
        path = "/etc/systemd/system/bakata-prod-runtime.service"
        payload[path] = payload[path].replace(b"/bakata/scripts/bakata_prod_boot.py",
                                              b"/bakata/bakata_prod_boot.py")
        with self.assertRaisesRegex(ValueError, "unit-target-missing"):
            package.validate_layout(payload)

    def test_unpinned_source_rejected(self):
        with self.assertRaisesRegex(ValueError, "exact-source"):
            package.build(ROOT, "main")


if __name__ == "__main__":
    unittest.main()
