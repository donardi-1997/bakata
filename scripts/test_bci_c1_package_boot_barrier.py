"""Exercise durable package boot blocking with the real isolated engine."""
import hashlib
import os
from pathlib import Path
import subprocess
import shutil
import sys
import tempfile
import unittest

import build_c1_host_package as package

if os.name == "posix":
    import bakata_c1_host_install_transaction as engine
    import bakata_c1_package_boot_barrier as guard

ROOT = Path(__file__).resolve().parents[1]
UNITS = ("bakata-prod-runtime.service", "bakata-wordpress-upstream-prepare.service",
         "bakata-wordpress-upstream.service", "bakata-wordpress-upstream.socket",
         "bakata-scheduler-runner.service", "bakata-scheduler-runner.timer")


class GuardLayoutTests(unittest.TestCase):
    def test_guard_dropins_outside_mutable_package(self):
        directory = ROOT / "infra/c1-package-guard/systemd"
        paths = sorted(directory.rglob("*.conf"))
        self.assertEqual({p.relative_to(directory).as_posix() for p in paths},
                         {u + ".d/90-c1-package-barrier.conf" for u in UNITS})
        expected = ("[Unit]\n"
                    "AssertPathIsDirectory=/var/lib/bakata-c1-package-barrier\n"
                    "AssertPathExistsGlob=!/var/lib/bakata-c1-package-barrier/pending.json*\n")
        destinations = {dest for dest, _ in package.sources().values()}
        for path in paths:
            self.assertEqual(path.read_text(), expected)
            self.assertNotIn("/etc/systemd/system/" + path.relative_to(directory).as_posix(),
                             destinations)


    @unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("systemd-analyze"),
                         "Linux systemd assertion evaluator required")
    def test_systemd_assertions_evaluate_actual_filesystem(self):
        # Evaluate exact template directives, substituting only the state
        # directory. Never load, start, stop or reload a systemd unit.
        template = (ROOT / "infra/c1-package-guard/systemd" /
                    (UNITS[0] + ".d") / "90-c1-package-barrier.conf").read_text()
        with tempfile.TemporaryDirectory(prefix="c1-systemd-assert-") as tmp:
            state = Path(tmp) / "guard"
            args = [line.replace("/var/lib/bakata-c1-package-barrier", str(state))
                    for line in template.splitlines() if line.startswith("Assert")]
            self.assertEqual(len(args), 2)
            def expect(clear):
                result = subprocess.run([shutil.which("systemd-analyze"), "condition", *args],
                                        capture_output=True, text=True, timeout=15,
                                        env={**os.environ, "LC_ALL": "C"})
                evidence = result.stdout + result.stderr
                self.assertEqual(result.returncode, 0 if clear else 1, evidence)
                self.assertIn("Asserts succeeded." if clear else "Asserts failed.", evidence)

            expect(False)
            state.mkdir(mode=0o700)
            expect(True)
            unrelated = state / "lock"
            unrelated.touch()
            expect(True)
            for name in ("pending.json", "pending.json.bakata-c1-stage", "pending.json.foreign"):
                path = state / name
                with self.subTest(name=name):
                    path.touch()
                    expect(False)
                    path.unlink()
                    path.symlink_to(state / "nonexistent")
                    expect(False)
                    path.unlink()
                    path.mkdir()
                    expect(False)
                    path.rmdir()
                    expect(True)


class Interrupted(Exception):
    pass


@unittest.skipUnless(os.name == "posix", "POSIX barrier required")
class PackageBootBarrierTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = subprocess.check_output(
            ["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True).strip()
        cls.raw = package.archive_bytes(ROOT, cls.source)
        cls.digest = hashlib.sha256(cls.raw).hexdigest()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="bakata-c1-barrier-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.state = self.root / guard.STATE
        self.state.mkdir(parents=True, mode=0o700)
        for index, (name, _) in enumerate(package.sources().values()):
            path = self.root / name.lstrip("/")
            path.parent.mkdir(parents=True, exist_ok=True)
            if index % 2 == 0:
                path.write_bytes(b"old content")
                path.chmod(0o640)

    def barrier(self):
        return guard.Barrier(engine.Transaction(
            self.root, ROOT, self.source, self.raw, self.digest))

    def blocked(self):
        with self.assertRaisesRegex(ValueError, "barrier-pending"):
            guard.require_clear(self.state)

    def test_install_requires_arm_and_verified_terminal(self):
        b = self.barrier()
        guard.require_clear(self.state)
        with self.assertRaisesRegex(ValueError, "binding"):
            b.execute("install")
        b.arm()
        self.blocked()
        with self.assertRaisesRegex(ValueError, "not-terminal"):
            b.release("installed")
        b.execute("install")
        self.blocked()
        result = self.barrier().release("installed")
        self.assertTrue(result["barrier_cleared"])
        self.assertFalse(result["activation_authorized"])
        guard.require_clear(self.state)

    def test_interrupted_arming_blocks_and_resumes(self):
        b = self.barrier()
        def fault(phase, path):
            if phase == "staged":
                raise Interrupted()
        with self.assertRaises(Interrupted):
            b.arm(fault=fault)
        self.blocked()
        self.assertFalse(b.tx.state.exists())
        self.barrier().arm()
        self.blocked()
        self.barrier().execute("install")
        self.barrier().release("installed")
        guard.require_clear(self.state)

    def test_interrupted_install_and_rollback_keep_barrier(self):
        b = self.barrier()
        b.arm()
        def fault(phase, path):
            if phase == "published" and engine.STATE not in Path(path).parts:
                raise Interrupted()
        with self.assertRaises(Interrupted):
            b.execute("install", fault=fault)
        self.blocked()
        with self.assertRaisesRegex(ValueError, "not-terminal"):
            self.barrier().release("installed")
        with self.assertRaises(Interrupted):
            self.barrier().execute("rollback", fault=fault)
        self.blocked()
        self.barrier().execute("rollback")
        self.blocked()
        self.barrier().release("rolled-back")
        guard.require_clear(self.state)

    def test_historical_install_receipt_cannot_clear_rollback(self):
        b = self.barrier()
        b.arm()
        b.execute("install")
        b.execute("rollback")
        with self.assertRaisesRegex(ValueError, "install-not-terminal"):
            b.release("installed")
        self.blocked()
        b.release("rolled-back")

    def test_terminal_drift_blocks_removal(self):
        b = self.barrier()
        b.arm()
        b.execute("install")
        name = next(iter(b.tx.plan))
        (self.root / name).write_bytes(b"foreign bytes")
        with self.assertRaisesRegex(ValueError, "target-drift"):
            b.release("installed")
        self.blocked()

    def test_malformed_and_dangling_record_never_clear(self):
        b = self.barrier()
        b.path.write_bytes(b"unknown")
        b.path.chmod(0o600)
        self.blocked()
        with self.assertRaisesRegex(ValueError, "binding"):
            b.arm()
        b.path.unlink()
        b.path.symlink_to(self.state / "missing")
        self.blocked()
        with self.assertRaises((ValueError, OSError)):
            b.arm()

    def test_preexisting_transaction_cannot_retroactively_arm(self):
        b = self.barrier()
        b.tx.install()
        with self.assertRaisesRegex(ValueError, "already-started"):
            b.arm()
        self.assertFalse(b.path.exists())

    def test_unknown_pending_suffix_blocks_and_cannot_arm(self):
        b = self.barrier()
        unknown = self.state / "pending.json.foreign"
        unknown.symlink_to(self.state / "missing")
        self.blocked()
        with self.assertRaisesRegex(ValueError, "unknown-pending"):
            b.arm()
        unknown.unlink()
        b.arm()
        unknown.touch()
        with self.assertRaisesRegex(ValueError, "binding"):
            b.execute("install")
        self.blocked()

    def test_missing_state_never_clear(self):
        self.state.rmdir()
        with self.assertRaises((OSError, ValueError)):
            guard.require_clear(self.state)


if __name__ == "__main__":
    unittest.main()
