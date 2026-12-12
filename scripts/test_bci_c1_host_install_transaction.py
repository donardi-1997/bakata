"""Exercise the real C1 filesystem transaction, never a host deployment."""
import hashlib
import os
from pathlib import Path
import stat
import subprocess
import tempfile
import unittest

import build_c1_host_package as package

if os.name == "posix":
    import bakata_c1_host_install_transaction as installer

ROOT = Path(__file__).resolve().parents[1]


class Interrupted(Exception):
    pass


@unittest.skipUnless(os.name == "posix", "POSIX transaction required")
class C1HostInstallTransactionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = subprocess.check_output(
            ["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True).strip()
        cls.raw = package.archive_bytes(ROOT, cls.source)
        cls.digest = hashlib.sha256(cls.raw).hexdigest()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="bakata-c1-transaction-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.targets = []
        for index, (name, _) in enumerate(package.sources().values()):
            path = self.root / name.lstrip("/")
            path.parent.mkdir(parents=True, exist_ok=True)
            self.targets.append(path)
            if index % 2 == 0:
                path.write_bytes(("prior %d" % index).encode())
                path.chmod(0o640 if index % 4 else 0o600)
        self.unrelated = self.root / "unrelated"
        self.unrelated.write_bytes(b"keep")
        self.before = self.files()

    def files(self):
        return {p.relative_to(self.root).as_posix(): (p.read_bytes(),
                stat.S_IMODE(p.stat().st_mode))
                for p in self.root.rglob("*") if p.is_file()
                and installer.STATE not in p.relative_to(self.root).parts}

    def transaction(self):
        return installer.Transaction(self.root, ROOT, self.source, self.raw, self.digest)

    def interrupt(self, phase, cutoff):
        count = 0
        def fault(event, path):
            nonlocal count
            if event == phase and installer.STATE not in Path(path).parts:
                count += 1
                if count == cutoff:
                    raise Interrupted()
        return fault

    def test_install_and_rollback_restore_actual_prior_files(self):
        tx = self.transaction()
        receipt = tx.install()
        self.assertEqual(receipt["state"], "installed")
        self.assertFalse(receipt["activation_authorized"])
        self.assertFalse(receipt["deployment_performed"])
        self.assertEqual(len(tx.plan), 48)
        for name, expected in tx.plan.items():
            self.assertEqual(self.files()[name], expected)
        self.assertEqual(self.unrelated.read_bytes(), b"keep")
        self.assertEqual(self.transaction().install(), receipt)
        rolled = self.transaction().rollback()
        self.assertEqual(rolled["state"], "rolled-back")
        self.assertEqual(self.files(), self.before)
        self.assertEqual(self.transaction().rollback(), rolled)
        with self.assertRaisesRegex(ValueError, "rollback-already-started"):
            self.transaction().install()

    def test_partial_published_install_and_partial_rollback(self):
        with self.assertRaises(Interrupted):
            self.transaction().install(fault=self.interrupt("published", 21))
        self.assertNotEqual(self.files(), self.before)
        with self.assertRaises(Interrupted):
            self.transaction().rollback(fault=self.interrupt("published", 10))
        with self.assertRaisesRegex(ValueError, "rollback-already-started"):
            self.transaction().install()
        self.transaction().rollback()
        self.assertEqual(self.files(), self.before)

    def test_interrupted_staging_is_reconciled_on_resume(self):
        with self.assertRaises(Interrupted):
            self.transaction().install(fault=self.interrupt("staged", 1))
        self.assertTrue(any(installer.stage(p).exists() for p in self.targets))
        self.transaction().install()
        self.transaction().rollback()
        self.assertEqual(self.files(), self.before)

    def test_journal_staging_interruption_precedes_target_changes(self):
        def interrupt(event, path):
            if event == "staged" and Path(path).name == "journal.json":
                raise Interrupted()
        with self.assertRaises(Interrupted):
            self.transaction().install(fault=interrupt)
        self.assertEqual(self.files(), self.before)
        self.transaction().install()
        self.transaction().rollback()
        self.assertEqual(self.files(), self.before)

    def test_process_exit_then_reopen_and_rollback(self):
        pid = os.fork()
        if pid == 0:
            try:
                def terminate(event, path):
                    if event == "published" and installer.STATE not in Path(path).parts:
                        os._exit(73)
                self.transaction().install(fault=terminate)
            except BaseException:
                os._exit(74)
            os._exit(75)
        _, status = os.waitpid(pid, 0)
        self.assertEqual(os.waitstatus_to_exitcode(status), 73)
        self.assertNotEqual(self.files(), self.before)
        self.transaction().rollback()
        self.assertEqual(self.files(), self.before)

    def test_unknown_drift_blocks_before_other_target_mutation(self):
        self.transaction().install()
        path = self.targets[-1]
        path.write_bytes(b"unexpected third-party content")
        before = self.files()
        with self.assertRaisesRegex(ValueError, "target-drift"):
            self.transaction().rollback()
        self.assertEqual(self.files(), before)

    def test_symlink_and_hardlink_are_rejected(self):
        path = self.targets[0]
        path.unlink()
        path.symlink_to(self.unrelated)
        with self.assertRaises((OSError, ValueError)):
            self.transaction().install()
        path.unlink()
        os.link(self.unrelated, path)
        with self.assertRaisesRegex(ValueError, "untrusted-file"):
            self.transaction().install()
        self.assertEqual(self.unrelated.read_bytes(), b"keep")

    def test_bad_digest_and_nonisolated_root_refused(self):
        with self.assertRaisesRegex(ValueError, "archive-digest-mismatch"):
            installer.Transaction(self.root, ROOT, self.source, self.raw, "0" * 64)
        with self.assertRaisesRegex(ValueError, "isolated-root-required"):
            installer.Transaction(Path("/"), ROOT, self.source, self.raw, self.digest)
        self.assertEqual(self.files(), self.before)


if __name__ == "__main__":
    unittest.main()
