"""Isolated add-only provisioning: real files and flock, never host paths."""
import hashlib
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import build_c1_independent_provisioning as provision

if os.name == "posix":
    import fcntl
    import bakata_c1_independent_provisioning_transaction as tx

ROOT = Path(__file__).resolve().parents[1]


class Interrupted(Exception):
    pass


@unittest.skipUnless(os.name == "posix", "POSIX provisioning fixture")
class ProvisioningTransactionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = subprocess.check_output(["git", "-C", str(ROOT), "rev-parse", "HEAD"],
                                             text=True).strip()
        cls.raw, _ = provision.archive_bytes(ROOT, cls.source)
        cls.digest = hashlib.sha256(cls.raw).hexdigest()
        cls.verified = provision.verify(ROOT, cls.source, cls.raw)
        cls.plan = provision.plan(ROOT, cls.source)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="c1-provisioning-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        for name in ("usr/local/lib", "etc/systemd/system", "var/lib", "run/lock"):
            (self.root / name).mkdir(parents=True)
        # Build and verify the exact Git artifact once for this suite.
        # Reuse that verified plan for the filesystem fault cases.
        for name, result in (("verify", self.verified), ("plan", self.plan)):
            mock = patch.object(provision, name, return_value=result)
            mock.start()
            self.addCleanup(mock.stop)
        self.tx = tx.Provisioning(self.root, ROOT, self.source, self.raw, self.digest)

    def path(self, name):
        return self.root / name.lstrip("/")

    def install_prior(self):
        name = provision.GUARD + "/check.py"
        path = self.path(name)
        path.parent.mkdir(mode=0o755)
        raw, mode = self.tx.files[name]
        path.write_bytes(raw)
        path.chmod(mode)
        lock = self.path(provision.OPERATIONS)
        lock.write_bytes(b"existing lock contents")
        lock.chmod(0o600)
        return path, lock

    def test_install_and_rollback_preserve_existing_files_and_locks(self):
        prior, lock = self.install_prior()
        inode = (lock.stat().st_dev, lock.stat().st_ino)
        result = self.tx.execute("install")
        self.assertEqual(result["state"], "installed")
        self.assertFalse(result["activation_authorized"])
        for name, desired in self.tx.files.items():
            self.assertEqual(tx.fs.snapshot(self.path(name), tx.LIMIT), desired)
        self.assertEqual(self.tx.execute("install")["state"], "installed")
        self.assertEqual(self.tx.execute("rollback")["state"], "rolled-back")
        self.assertEqual(prior.read_bytes(), self.tx.files[provision.GUARD + "/check.py"][0])
        self.assertEqual((lock.stat().st_dev, lock.stat().st_ino), inode)
        self.assertEqual(lock.read_bytes(), b"existing lock contents")
        for name in self.tx.files:
            self.assertEqual(self.path(name).exists(), self.path(name) == prior)
        for name in self.tx.locks:
            self.assertTrue(self.path(name).is_file())
        self.assertEqual(self.tx.execute("rollback")["state"], "rolled-back")
        with self.assertRaisesRegex(ValueError, "rollback-started"):
            self.tx.execute("install")

    def test_interruption_during_payload_write_resumes(self):
        target = self.path(provision.RECOVERY + "/recovery.zip")
        def stop(phase, path):
            if phase == "staged" and Path(path) == target:
                raise Interrupted()
        with self.assertRaises(Interrupted):
            self.tx.execute("install", fault=stop)
        self.assertTrue(tx.fs.stage(target).exists())
        self.assertFalse(target.exists())
        self.assertEqual(self.tx.execute("install")["state"], "installed")
        self.assertFalse(tx.fs.stage(target).exists())

    def test_interrupted_install_can_rollback_without_replacing_prior(self):
        prior, lock = self.install_prior()
        original = lock.stat().st_ino
        target = self.path(provision.RECOVERY + "/recovery.zip")
        def stop(phase, path):
            if phase == "published" and Path(path) == target:
                raise Interrupted()
        with self.assertRaises(Interrupted):
            self.tx.execute("install", fault=stop)
        self.assertTrue(target.exists())
        self.tx.execute("rollback")
        self.assertFalse(target.exists())
        self.assertTrue(prior.exists())
        self.assertEqual(lock.stat().st_ino, original)

    def test_incompatible_prior_refused_before_state_creation(self):
        prior, _ = self.install_prior()
        prior.write_bytes(b"foreign protection")
        with self.assertRaisesRegex(ValueError, "existing-file-conflict"):
            self.tx.execute("install")
        self.assertFalse(self.tx.state.exists())
        self.assertEqual(prior.read_bytes(), b"foreign protection")

    def test_busy_operations_lock_never_changes_payload(self):
        prior, lock = self.install_prior()
        with lock.open("rb") as contender:
            fcntl.flock(contender, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaisesRegex(ValueError, "lock-busy"):
                self.tx.execute("install")
        self.assertEqual([name for name in self.tx.files if self.path(name).exists()],
                         [provision.GUARD + "/check.py"])
        self.assertTrue(prior.exists())
        self.tx.execute("install")

    def test_changed_lock_and_pending_package_refused(self):
        self.tx.execute("install")
        pending = self.path(provision.STATE) / "pending.json.foreign"
        pending.symlink_to(pending.with_name("missing"))
        with self.assertRaisesRegex(ValueError, "package-pending"):
            self.tx.execute("rollback")
        pending.unlink()
        lock = self.path(provision.OPERATIONS)
        lock.rename(lock.with_name("original"))
        lock.touch(mode=0o600)
        with self.assertRaisesRegex(ValueError, "lock-record-drift"):
            self.tx.execute("rollback")
        self.assertTrue(self.path(provision.RECOVERY + "/recovery.zip").exists())

    def test_terminal_drift_is_not_silently_repaired(self):
        self.tx.execute("install")
        path = self.path(provision.RECOVERY + "/recovery.zip")
        path.unlink()
        with self.assertRaisesRegex(ValueError, "terminal-drift"):
            self.tx.execute("install")
        self.assertFalse(path.exists())

    def test_native_root_refused(self):
        with self.assertRaisesRegex(ValueError, "isolated-root-required"):
            tx.Provisioning(Path("/"), ROOT, self.source, self.raw, self.digest)


if __name__ == "__main__":
    unittest.main()
