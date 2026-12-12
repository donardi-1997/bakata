"""Offline provisioning transport tests. No host path is modified."""
import io
import json
from pathlib import Path
import subprocess
import unittest
import zipfile

import build_c1_independent_provisioning as provision
import build_c1_host_package as package

ROOT = Path(__file__).resolve().parents[1]


class IndependentProvisioningTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = subprocess.check_output(["git", "-C", str(ROOT), "rev-parse", "HEAD"],
                                             text=True).strip()
        cls.raw, cls.receipt = provision.archive_bytes(ROOT, cls.source)

    def test_exact_transport_deterministic_and_nonoverlapping(self):
        self.assertEqual(provision.archive_bytes(ROOT, self.source)[0], self.raw)
        result = provision.verify(ROOT, self.source, self.raw)
        self.assertEqual(len(result["files"]), 13)
        self.assertEqual(len(result["directories"]), 11)
        self.assertEqual(len(result["locks"]), 3)
        self.assertFalse(set(result["files"]) & {path for path, _ in package.sources().values()})
        for flag in ("reviews_included", "installation_authorized", "activation_authorized",
                     "deployment_authorized", "systemd_reload_performed"):
            self.assertIs(result[flag], False)

    def test_archive_modes_and_hashes_exact(self):
        with zipfile.ZipFile(io.BytesIO(self.raw)) as archive:
            self.assertEqual(json.loads(archive.read("manifest.json")), self.receipt)
            self.assertEqual(set(archive.namelist()),
                             {"manifest.json"} | {"payload/" + path.lstrip("/") for path in self.receipt["files"]})
            for path, row in self.receipt["files"].items():
                name = "payload/" + path.lstrip("/")
                self.assertEqual(archive.getinfo(name).external_attr >> 16,
                                 0o100000 | int(row["mode"], 8))
                self.assertEqual(provision.contract.sha(archive.read(name)), row["sha256"])
                self.assertEqual(len(archive.read(name)), row["bytes"])
                self.assertEqual((row["uid"], row["gid"]), (0, 0))

    def test_no_approval_or_lock_bytes_in_transport(self):
        self.assertEqual(self.receipt["locks"][provision.OPERATIONS]["lifetime"], "boot-local")
        for path in self.receipt["files"]:
            self.assertFalse(path.startswith("/etc/bakata-commerce/"))
            self.assertNotIn("pending.json", path)
            self.assertNotIn(path, self.receipt["locks"])
        self.assertEqual(self.receipt["files"][provision.RECOVERY + "/recovery.zip"]["mode"], "0600")
        self.assertEqual(self.receipt["directories"][provision.STATE], "0700")

    def test_extra_bytes_or_wrong_commit_refused(self):
        with self.assertRaisesRegex(ValueError, "provisioning-archive-drift"):
            provision.verify(ROOT, self.source, self.raw + b"foreign")
        with self.assertRaisesRegex(ValueError, "exact-source-required"):
            provision.archive_bytes(ROOT, "main")


if __name__ == "__main__":
    unittest.main()
