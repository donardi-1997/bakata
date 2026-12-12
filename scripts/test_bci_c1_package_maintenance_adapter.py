"""Integrated C1 maintenance tests; no commands run against native services."""
import copy
import datetime as dt
import hashlib
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import build_c1_host_package as package

if os.name == "posix":
    import bakata_c1_package_maintenance_adapter as adapter
    import bakata_c1_host_install_admission as admission
    import bakata_c1_package_boot_barrier as guard
    import bakata_c1_host_install_transaction as engine

ROOT = Path(__file__).resolve().parents[1]


class Interrupted(Exception):
    pass


@unittest.skipUnless(os.name == "posix", "POSIX maintenance rehearsal")
class MaintenanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = subprocess.check_output(
            ["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True).strip()
        cls.archive = package.archive_bytes(ROOT, cls.source)
        cls.digest = hashlib.sha256(cls.archive).hexdigest()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="c1-maintenance-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.state = self.root / guard.STATE
        self.state.mkdir(parents=True, mode=0o700)
        lock = self.root / adapter.LOCK
        lock.parent.mkdir(parents=True)
        lock.touch(mode=0o600)
        self.runtime = {"units": {}, "containers": {
            "b" * 64: dict(id="b" * 64, running=False, status="exited", restart="no")}}
        for unit in admission.UNITS:
            dropin = ""
            if unit in admission.GUARDED_UNITS:
                dropin = "/etc/systemd/system/" + unit + ".d/" + admission.GUARD_DROPIN
                path = self.root / dropin.lstrip("/")
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(adapter.DROPIN)
                path.chmod(0o644)
            self.runtime["units"][unit] = dict(
                LoadState="loaded", ActiveState="inactive", SubState="dead",
                Job="0", UnitFileState="static", FragmentPath="/etc/systemd/system/" + unit,
                DropInPaths=dropin, NeedDaemonReload="no")
        self.before = {}
        for i, (name, _) in enumerate(package.sources().values()):
            path = self.root / name.lstrip("/")
            path.parent.mkdir(parents=True, exist_ok=True)
            if i % 2 == 0:
                path.write_bytes(b"previous")
                path.chmod(0o640)
            self.before[name] = engine.snapshot(path)
        self.now = dt.datetime(2026, 12, 11, 23, tzinfo=dt.timezone.utc)
        self.machine = "c" * 64
        self.review = dict(schema=admission.SCHEMA, host=admission.upstream.HOST,
                           machine_sha256=self.machine, review="independent fixture",
                           source_commit=self.source, archive_sha256=self.digest,
                           issued_at=(self.now - dt.timedelta(minutes=1)).isoformat(),
                           expires_at=(self.now + dt.timedelta(hours=1)).isoformat(),
                           expected={**copy.deepcopy(self.runtime), "files": {
                               name: adapter.inventory_row(v) for name, v in self.before.items()}})

    def maintenance(self, **overrides):
        raw = engine.encoded(self.review)
        args = dict(root=self.root, repository=ROOT, source=self.source,
                    archive=self.archive, digest=self.digest, review_raw=raw,
                    review_sha256=hashlib.sha256(raw).hexdigest(), machine=self.machine,
                    observe_runtime=lambda: copy.deepcopy(self.runtime))
        args.update(overrides)
        return adapter.Maintenance(**args)

    def execute(self, action, **kwargs):
        kwargs.setdefault("now", lambda: self.now)
        return self.maintenance().execute(action, **kwargs)

    def blocked(self):
        with self.assertRaisesRegex(ValueError, "barrier-pending"):
            guard.require_clear(self.state)

    def check_prior(self):
        self.assertEqual({name: engine.snapshot(self.root / name.lstrip("/"))
                          for name in self.before}, self.before)

    def interrupt(self, phase, path):
        # Barrier publication is also a "published" event. Interrupt only
        # after one of the reviewed package destinations is changed.
        if phase == "published" and Path(path) in {
                self.root / name.lstrip("/") for name in self.before}:
            raise Interrupted()

    def check_partial_install(self):
        tx = self.maintenance().tx
        self.assertTrue(tx.journal.is_file())
        self.assertFalse((tx.state / "installed.json").exists())
        changed = [name for name, prior in self.before.items()
                   if engine.snapshot(self.root / name.lstrip("/")) != prior]
        self.assertEqual(len(changed), 1)
        name = changed[0]
        self.assertEqual(engine.snapshot(self.root / name.lstrip("/")),
                         tx.plan[name.lstrip("/")])
        self.blocked()

    def test_expired_arm_without_journal_remains_blocked(self):
        def interrupt_arm(phase, path):
            if phase == "published" and Path(path) == self.state / guard.NAME:
                raise Interrupted()

        with self.assertRaises(Interrupted):
            self.execute("install", fault=interrupt_arm)
        self.blocked()
        self.assertFalse(self.maintenance().tx.journal.exists())
        self.check_prior()
        self.now += dt.timedelta(hours=2)
        with self.assertRaisesRegex(ValueError, "admission-time"):
            self.execute("install")
        with self.assertRaisesRegex(ValueError, "recovery-journal-required"):
            self.execute("rollback")
        self.blocked()
        self.check_prior()

    def test_install_and_explicit_terminal_release(self):
        result = self.execute("install")
        self.assertEqual(result["state"], "installed")
        self.assertFalse(result["installation_authorized"])
        self.blocked()
        result = self.execute("release-installed")
        self.assertTrue(result["barrier_cleared"])
        guard.require_clear(self.state)

    def test_partial_install_recovery_after_expiry(self):
        with self.assertRaises(Interrupted):
            self.execute("install", fault=self.interrupt)
        self.check_partial_install()
        self.now += dt.timedelta(hours=2)
        with self.assertRaisesRegex(ValueError, "admission-time"):
            self.execute("install")
        self.execute("rollback")
        self.check_prior()
        self.blocked()
        self.execute("release-rolled-back")
        guard.require_clear(self.state)

    def test_changed_review_cannot_recover(self):
        with self.assertRaises(Interrupted):
            self.execute("install", fault=self.interrupt)
        self.check_partial_install()
        self.review["review"] = "different review"
        with self.assertRaisesRegex(ValueError, "binding"):
            self.execute("rollback")
        self.blocked()

    def test_initial_inventory_drift_never_arms(self):
        name = next(iter(self.before))
        (self.root / name.lstrip("/")).write_bytes(b"drift")
        with self.assertRaisesRegex(ValueError, "prior-drift"):
            self.execute("install")
        guard.require_clear(self.state)

    def test_missing_guard_and_unknown_dropin_refused(self):
        unit = admission.GUARDED_UNITS[0]
        path = self.root / self.runtime["units"][unit]["DropInPaths"].lstrip("/")
        path.unlink()
        with self.assertRaisesRegex(ValueError, "guard-drift"):
            self.execute("install")
        path.write_bytes(adapter.DROPIN)
        path.chmod(0o644)
        self.runtime["units"][unit]["DropInPaths"] += " /etc/systemd/system/extra.conf"
        with self.assertRaisesRegex(ValueError, "not-quiescent"):
            self.execute("install")
        guard.require_clear(self.state)

    def test_runtime_drift_blocks_terminal_release(self):
        self.execute("install")
        self.runtime["units"][admission.UNITS[0]]["ActiveState"] = "active"
        with self.assertRaisesRegex(ValueError, "not-quiescent"):
            self.execute("release-installed")
        self.blocked()

    def test_shared_lock_contention_blocks_before_arming(self):
        with adapter.outer.operations_lock(self.root / adapter.LOCK):
            with self.assertRaisesRegex(ValueError, "operations-lock-busy"):
                self.execute("install")
        guard.require_clear(self.state)
        self.check_prior()

    def test_expired_unstarted_review_cannot_rollback(self):
        self.now += dt.timedelta(hours=2)
        with self.assertRaisesRegex(ValueError, "recovery-journal-required"):
            self.execute("rollback")
        guard.require_clear(self.state)

    def test_native_guard_observation_rejects_pending_and_drift(self):
        expected = dict(sha256=admission.sha(admission.GUARD_CONTENT),
                        bytes=len(admission.GUARD_CONTENT), mode="0644", uid=0, gid=0)
        self.assertEqual(adapter.DROPIN, admission.GUARD_CONTENT)
        with patch.object(admission, "GUARD_STATE", self.state), \
             patch.object(admission, "private_directory"), \
             patch.object(admission, "installed_file", return_value=expected) as inspect, \
             patch.object(admission.outer, "require_package_clear") as direct:
            admission.verify_guard_files()
            self.assertEqual(inspect.call_count, 6)
            direct.assert_called_once()
            marker = self.state / "pending.json"
            marker.symlink_to(self.state / "missing")
            with self.assertRaisesRegex(ValueError, "guard-pending"):
                admission.verify_guard_files()
            marker.unlink()
            inspect.return_value = None
            with self.assertRaisesRegex(ValueError, "guard-file-drift"):
                admission.verify_guard_files()

    def test_review_hash_mismatch_and_real_root_rejected(self):
        with self.assertRaisesRegex(ValueError, "review-digest"):
            self.maintenance(review_sha256="0" * 64)
        with self.assertRaisesRegex(ValueError, "isolated-root-required"):
            self.maintenance(root=Path("/"))


if __name__ == "__main__":
    unittest.main()
