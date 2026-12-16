import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import research_boot_install_transaction as boot_install
import research_boot_release_package as package
from research_boot_install_transaction import (ADMISSION_SCHEMA, APPROVED, LINKS,
    PASS, Transaction, admission, execute, plan)


class FakePreflight:
    def __init__(self, post=None):
        self.post = post or {}

    def inspect_production(self):
        return {"mode": "first-install",
                "docker": {"MainPID": "1", "InvocationID": "a"*32},
                "commerce": {"mode": "composite"}}

    def boot_units(self):
        return {name: {"load": "not-found", "active": "inactive"} for name in package.NAMES}

    def unit_states(self):
        return {name: self.post.get(name, {"load": "loaded", "active": "inactive"})
                for name in package.NAMES}

    def daemon(self):
        return {"MainPID": "1", "InvocationID": "a"*32}

    def commerce(self):
        return {"mode": "composite"}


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

    def test_install_runs_validate_once_before_receipt(self):
        calls = []
        transaction = self.transaction()
        def validate():
            self.assertFalse(transaction.receipt.exists())
            calls.append("validate")
        transaction.install(validate=validate)
        self.assertEqual(calls, ["validate"])
        self.assertTrue(transaction.receipt.is_file())

    def test_failed_validate_leaves_no_receipt(self):
        transaction = self.transaction()
        def validate():
            raise RuntimeError("host check failed")
        with self.assertRaisesRegex(RuntimeError, "host check"):
            transaction.install(validate=validate)
        self.assertFalse(transaction.receipt.exists())
        transaction.rollback()

    def test_rollback_runs_finalize(self):
        calls = []
        transaction = self.transaction()
        transaction.install()
        transaction.rollback(finalize=lambda: calls.append("finalize"))
        self.assertEqual(calls, ["finalize"])

    def test_rollback_receipt_requires_successful_finalize(self):
        transaction = self.transaction()
        transaction.install()
        def failed():
            raise RuntimeError("reload failed")
        with self.assertRaisesRegex(RuntimeError, "reload failed"):
            transaction.rollback(finalize=failed)
        self.assertFalse(transaction.rolled_back.exists())
        calls = []
        transaction.rollback(finalize=lambda: calls.append("reload"))
        self.assertEqual(calls, ["reload"])
        self.assertTrue(transaction.rolled_back.exists())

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

    def test_legacy_pilot_unit_is_not_packaged_or_linked(self):
        self.assertNotIn("bakata-live-pilot-recovery.service", package.NAMES)
        self.assertFalse(any("bakata-live-pilot-recovery.service" in str(path)
                             for path in LINKS))


class BootInstallEntrypointTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.commit = subprocess.check_output(["git", "rev-parse", "HEAD"],
                                             text=True).strip()
        cls.raw = package.pack(cls.commit)
        cls.digest = package.sha(cls.raw)

    def setUp(self):
        self.input = tempfile.TemporaryDirectory()
        self.addCleanup(self.input.cleanup)
        base = Path(self.input.name)
        self.root = base/"root"
        self.root.mkdir(mode=0o700)
        self.package_path = base/"boot.zip"
        self.package_path.write_bytes(self.raw)
        self.package_path.chmod(0o600)
        self.admission_path = base/"admission.json"
        self.admission_data = {
            "schema": ADMISSION_SCHEMA, "state": APPROVED, "host": "test-host",
            "commit": self.commit, "package_sha256": self.digest, "full_ci": 1,
            "approval_ref": "ci-boot-install", "valid_until": int(time.time())+3600}
        self.admission_path.write_bytes(json.dumps(self.admission_data).encode())
        self.admission_path.chmod(0o600)
        self.calls = []

    def command(self, args, **kwargs):
        self.calls.append(list(args))
        return SimpleNamespace(returncode=0)

    def execute(self, action, preflight=None):
        return execute(action, self.package_path, self.commit, self.digest,
                       self.admission_path, root=self.root, hostname="test-host",
                       preflight=preflight or FakePreflight(), command=self.command)

    def transaction(self):
        return Transaction(self.root, plan(self.raw, self.commit, self.digest),
            admission(self.admission_data, now=int(time.time()), hostname="test-host"),
            docker=FakePreflight().daemon(), commerce=FakePreflight().commerce())

    def test_real_entrypoint_install_then_rollback(self):
        self.assertEqual(self.execute("install")["state"], PASS)
        transaction = self.transaction()
        self.assertTrue(transaction.receipt.is_file())
        for name in package.NAMES:
            self.assertTrue((transaction.units/name).is_file())
        self.assertFalse(any("pilot-recovery" in str(path) for path in transaction._links()))
        self.calls.clear()
        self.assertEqual(self.execute("rollback")["state"], "ROLLED_BACK")
        self.assertEqual(self.calls[-1], ["/usr/bin/systemctl", "daemon-reload"])
        for name in package.NAMES:
            self.assertFalse((transaction.units/name).exists())

    def test_rollback_recovers_after_admission_expiry(self):
        self.assertEqual(self.execute("install")["state"], PASS)
        future = self.admission_data["valid_until"]+10
        with patch.object(boot_install.time, "time", return_value=future):
            self.assertEqual(self.execute("rollback")["state"], "ROLLED_BACK")
        self.assertTrue(self.transaction().rolled_back.exists())

    def test_expired_admission_cannot_install(self):
        future = self.admission_data["valid_until"]+10
        with patch.object(boot_install.time, "time", return_value=future):
            with self.assertRaisesRegex(ValueError, "Invalid boot installation admission"):
                self.execute("install")

    def test_entrypoint_post_install_rejects_active_unit(self):
        active = FakePreflight(post={package.NAMES[0]: {"load": "loaded", "active": "active"}})
        with self.assertRaisesRegex(ValueError, "not inactive"):
            self.execute("install", preflight=active)
        self.assertFalse(self.transaction().receipt.exists())
        self.assertEqual(self.execute("rollback")["state"], "ROLLED_BACK")

    def test_entrypoint_post_install_rejects_commerce_drift_without_receipt(self):
        # B5 must re-read commerce completely after install: a drifted
        # post-install reading (different ID/StartedAt/networks/mounts in
        # the commerce dict) aborts validation and no receipt is written.
        class DriftingPreflight(FakePreflight):
            def commerce(self):
                return {"mode": "composite",
                        "wp": {"id": "f" * 64, "started_at": "changed"}}

        with self.assertRaisesRegex(ValueError, "changed during install"):
            self.execute("install", preflight=DriftingPreflight())
        self.assertFalse(self.transaction().receipt.exists())


if __name__ == "__main__":
    unittest.main()
