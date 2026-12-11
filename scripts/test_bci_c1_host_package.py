"""Offline C1 package coherence checks; no live host access."""
import hashlib
import io
import json
import stat
import zipfile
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

    def test_deterministic_archive_and_exact_manifest(self):
        raw = package.archive_bytes(ROOT, self.source)
        self.assertEqual(raw, package.archive_bytes(ROOT, self.source))
        receipt = package.verify_archive(ROOT, self.source, raw)
        self.assertEqual(receipt["sha256"], hashlib.sha256(raw).hexdigest())
        self.assertFalse(receipt["deployment_authorized"])
        self.assertFalse(receipt["deployment_performed"])
        self.assertFalse(receipt["activation_authorized"])
        with zipfile.ZipFile(io.BytesIO(raw)) as bundle:
            manifest = json.loads(bundle.read("manifest.json"))
            self.assertEqual(manifest, package.build(ROOT, self.source))
            expected = {"manifest.json"}
            for row in manifest["files"]:
                path = "payload/" + row["destination"].lstrip("/")
                expected.add(path)
                info = bundle.getinfo(path)
                self.assertEqual(info.date_time, (1980, 1, 1, 0, 0, 0))
                self.assertTrue(stat.S_ISREG(info.external_attr >> 16))
                self.assertEqual(stat.S_IMODE(info.external_attr >> 16), int(row["mode"], 8))
                data = bundle.read(path)
                self.assertEqual(data, self.payload[row["destination"]])
                self.assertEqual(hashlib.sha256(data).hexdigest(), row["sha256"])
            self.assertEqual(len(bundle.namelist()), len(expected))
            self.assertEqual(set(bundle.namelist()), expected)

    def test_changed_archive_rejected_without_extraction(self):
        raw = package.archive_bytes(ROOT, self.source)
        for changed in (raw[:-1], raw + b"extra", raw[:100] + bytes([raw[100] ^ 1]) + raw[101:]):
            with self.subTest(length=len(changed)):
                with self.assertRaisesRegex(ValueError, "archive-mismatch"):
                    package.verify_archive(ROOT, self.source, changed)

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
