import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from bakata_candidate_runtime_layer import MP_ARTIFACTS, MP_PATH, stage_mp_layer, verify_runtime_release
from bakata_release_mounts import composite_mount_override
from test_bci_runtime_manifest import build_release, unseal

ROOT = Path(__file__).resolve().parents[1]
PACKAGE_FILES = (
    "scripts/bakata_prod_release_executor.py", "scripts/bakata_prod_runtime_adapter.py",
    "scripts/bakata_prod_upstream.py", "scripts/bakata_candidate_runtime_layer.py",
    "scripts/bakata_release_mounts.py", "scripts/bpr_qa_artifact.py",
    "scripts/bpr_qa_rehearsal.py",
    "services/intelligence/intelligence/composite_runtime.py",
    "services/intelligence/intelligence/__init__.py",
)


@unittest.skipUnless(os.name == "posix", "immutable composite staging requires POSIX")
class CompositeVendorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="bakata-release-stage-")
        self.root = Path(self.temp.name)
        self.root.chmod(0o700)
        self.base = build_release(self.root, {
            "wp-content/plugins/bakata-core/bakata-core.php": b"<?php // fixture",
            "wp-content/themes/bakata/style.css": b"/* fixture */",
        })
        self.pin = verify_runtime_release(self.base)["manifest_sha256"]
        self.archive = self.root / "vendor.zip"
        with zipfile.ZipFile(self.archive, "w") as package:
            package.writestr("woocommerce-mercadopago/woocommerce-mercadopago.php", "<?php // vendor")
        self.vendor_sha = hashlib.sha256(self.archive.read_bytes()).hexdigest()

    def tearDown(self):
        unseal(self.root)
        self.temp.cleanup()

    def stage(self):
        with patch.dict(MP_ARTIFACTS, {"fixture-only": self.vendor_sha}):
            return stage_mp_layer(self.root, self.base, self.pin, self.archive, "fixture-only")

    def test_single_manifest_inventory_and_mounts_for_both_consumers(self):
        result = self.stage()
        release = Path(result["release_dir"])
        self.assertEqual(result["manifest_schema"], "bakata-composite-runtime-v1")
        self.assertFalse((release / "release-manifest.json").exists())
        self.assertFalse(result["deployment_authorized"])
        override = composite_mount_override(release)
        self.assertEqual(override["services"]["wordpress"], override["services"]["cli"])
        mounts = override["services"]["wordpress"]["volumes"]
        self.assertEqual(len(mounts), 3)
        self.assertTrue(all(m["read_only"] and not m["bind"]["create_host_path"] for m in mounts))
        self.assertEqual(verify_runtime_release(self.base)["manifest_sha256"], self.pin)
        self.assertEqual(self.stage()["manifest_sha256"], result["manifest_sha256"])

    def test_legacy_two_mount_base_not_an_exact_vendor_rollback(self):
        with self.assertRaisesRegex(ValueError, "complete-core-theme-vendor-baseline-required"):
            composite_mount_override(self.base)

    def test_wrong_base_or_vendor_pin_rejected(self):
        with self.assertRaisesRegex(ValueError, "base-runtime-pin-mismatch"):
            stage_mp_layer(self.root, self.base, "0" * 64, self.archive, "official-8.11.0")
        with self.assertRaisesRegex(ValueError, "vendor-artifact-pin-mismatch"):
            stage_mp_layer(self.root, self.base, self.pin, self.archive, "official-8.11.0")

    def test_extra_vendor_file_after_stage_rejected(self):
        result = self.stage()
        release = Path(result["release_dir"])
        directory = release / MP_PATH
        directory.chmod(0o755)
        (directory / "unexpected.php").write_bytes(b"<?php")
        directory.chmod(0o555)
        with self.assertRaises(ValueError):
            composite_mount_override(release)

    def test_symlink_archive_rejected(self):
        original = self.root / "original.zip"
        self.archive.rename(original)
        self.archive.symlink_to(original)
        with self.assertRaises(OSError):
            self.stage()

    def test_vendor_cannot_silently_replace_existing_baseline(self):
        result = self.stage()
        with patch.dict(MP_ARTIFACTS, {"fixture-only": self.vendor_sha}):
            with self.assertRaisesRegex(ValueError, "vendor-already-present"):
                stage_mp_layer(self.root, Path(result["release_dir"]), result["manifest_sha256"],
                               self.archive, "fixture-only")

    def test_complete_adapter_package_imports_without_checkout(self):
        package_root = self.root / "adapter-package"
        for name in PACKAGE_FILES:
            target = package_root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / name, target)
        shutil.copyfile(ROOT / "infra/ops-control/release_executor.py",
                        package_root / "release_executor.py")
        result = self.stage()
        code = ("import sys; sys.path.insert(0,sys.argv[1]);"
                "from bakata_prod_release_executor import verify_release;"
                "import json; print(json.dumps(verify_release(sys.argv[2])))")
        process = subprocess.run([sys.executable, "-I", "-c", code,
                                  str(package_root / "scripts"), result["release_dir"]],
                                 cwd=package_root, capture_output=True, text=True, timeout=30)
        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertEqual(json.loads(process.stdout)["manifest_sha256"], result["manifest_sha256"])
        cli = subprocess.run([
            sys.executable, "-I", str(package_root / "release_executor.py"),
            "--sha", "a" * 40, "--correlation-id", "c" * 64, "--base", str(self.root / "empty-base"),
        ], cwd=package_root, capture_output=True, text=True, timeout=30)
        self.assertEqual(cli.returncode, 2, cli.stderr)
        self.assertEqual(json.loads(cli.stdout)["reason"], "runtime-current-unverified")
        (package_root / "services/intelligence/intelligence/composite_runtime.py").unlink()
        incomplete = subprocess.run([sys.executable, "-I", "-c", code,
                                     str(package_root / "scripts"), result["release_dir"]],
                                    cwd=package_root, capture_output=True, text=True, timeout=30)
        self.assertNotEqual(incomplete.returncode, 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
