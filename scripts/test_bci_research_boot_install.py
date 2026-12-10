import os
from pathlib import Path
import tempfile
import unittest

import research_boot_release_package as package
from research_boot_install_transaction import (ADMISSION_SCHEMA, APPROVED, LINKS,
    PASS, Transaction, admission, post_install_check, unchanged_runtime)
from research_boot_production_preflight import classify_units


class BootInstallTests(unittest.TestCase):
    NOW = 1796830000

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.root.chmod(0o700)
        self.plan = {
            "release": {"services/intelligence/intelligence/__init__.py": b"x = 1\n",
                        "scripts/research_live_guarded_service.py": b"y = 2\n"},
            "units": {name: ("[Service]\nExecStart=/bin/true\n# " + name + "\n").encode()
                      for name in package.NAMES},
        }
        self.admission = {
            "schema": ADMISSION_SCHEMA, "state": APPROVED, "host": os.uname().nodename,
            "commit": "a"*40, "package_sha256": "b"*64, "full_ci": 1,
            "approval_ref": "ci-boot-install", "valid_until": self.NOW+3600,
        }

    def transaction(self, root=None):
        return Transaction(root or self.root, self.plan, self.admission,
                           docker={"MainPID": "1"}, commerce={"mode": "composite"})

    def test_install_and_idempotent_rollback(self):
        transaction = self.transaction()
        receipt = transaction.install()
        self.assertEqual(receipt["state"], PASS)
        self.assertTrue((transaction.release /
                         "services/intelligence/intelligence/__init__.py").is_file())
        self.assertEqual(transaction.release.stat().st_mode & 0o777, 0o555)
        for name in package.NAMES:
            self.assertEqual((transaction.units/name).stat().st_mode & 0o777, 0o644)
        for path, target in transaction._links().items():
            link = self.root/path
            self.assertTrue(link.is_symlink())
            self.assertEqual(os.readlink(link), target)
        self.assertFalse(any("pilot-recovery" in path for path in transaction._links()))
        transaction.rollback()
        for name in package.NAMES:
            self.assertFalse((transaction.units/name).exists())
        self.assertTrue(transaction.release.is_dir())
        self.assertTrue(transaction.journal.is_file())
        self.assertEqual(transaction.rollback()["state"], "ROLLED_BACK")

    def test_faults_require_explicit_rollback(self):
        for phase in ("journal", "release", "unit", "links"):
            with self.subTest(phase=phase), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                root.chmod(0o700)
                transaction = self.transaction(root)
                def fault(current, name, target=phase):
                    if current == target:
                        raise RuntimeError("injected failure")
                with self.assertRaisesRegex(RuntimeError, "injected"):
                    transaction.install(fault=fault)
                transaction.rollback()

    def test_drift_refuses_rollback(self):
        transaction = self.transaction()
        transaction.install()
        target = transaction.units/package.NAMES[0]
        target.write_bytes(b"unrelated mutation\n")
        target.chmod(0o644)
        with self.assertRaisesRegex(ValueError, "unit drift"):
            transaction.rollback()
        self.assertEqual(target.read_bytes(), b"unrelated mutation\n")

    def test_admission_is_exact_and_bounded(self):
        valid = admission(self.admission, now=self.NOW, hostname=os.uname().nodename)
        self.assertEqual(valid["commit"], "a"*40)
        for bad in ({**self.admission, "host": "other"},
                    {**self.admission, "valid_until": self.NOW},
                    {**self.admission, "valid_until": self.NOW+86401},
                    {**self.admission, "state": "PENDING"},
                    {**self.admission, "extra": 1},
                    {**self.admission, "commit": "x"}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                admission(bad, now=self.NOW, hostname=os.uname().nodename)

    def test_post_install_accepts_loaded_inactive_units_unlike_migration_gate(self):
        installed = {name: {"load": "loaded", "active": "inactive", "enabled": "static"}
                     for name in package.NAMES}
        before = {"docker": {"MainPID": "1"}, "commerce": {"mode": "composite"}}
        result = post_install_check(before, unit_states=installed,
                                    daemon=before["docker"], commerce=before["commerce"])
        self.assertEqual(result, before)
        # The pre-install migration policy must keep rejecting this state: that
        # is exactly why the installer cannot reuse it after installation.
        with self.assertRaisesRegex(ValueError, "Unexpected existing boot unit"):
            classify_units(installed)
        for name, state in (("active", {"active": "active"}),
                            ("missing", {"load": "not-found"})):
            with self.subTest(name), self.assertRaisesRegex(ValueError, "not inactive"):
                post_install_check(before, unit_states={
                    **installed, package.NAMES[0]: {**installed[package.NAMES[0]], **state}},
                    daemon=before["docker"], commerce=before["commerce"])
        with self.assertRaisesRegex(ValueError, "Commercial runtime changed"):
            post_install_check(before, unit_states=installed,
                               daemon={"MainPID": "2"}, commerce=before["commerce"])

    def test_rollback_reloads_only_after_restoring(self):
        transaction = self.transaction()
        transaction.install()
        observed = []
        result = transaction.rollback(reload=lambda: observed.append(
            {name: (transaction.units/name).exists() for name in package.NAMES}))
        self.assertEqual(result["state"], "ROLLED_BACK")
        self.assertEqual(observed, [{name: False for name in package.NAMES}])

    def test_legacy_pilot_unit_is_not_packaged_or_linked(self):
        self.assertNotIn("bakata-live-pilot-recovery.service", package.NAMES)
        self.assertFalse(any("bakata-live-pilot-recovery.service" in str(path)
                             for path in LINKS))


if __name__ == "__main__":
    unittest.main()
