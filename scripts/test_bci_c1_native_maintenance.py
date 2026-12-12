"""Native coordinator contract; fixed host paths are never written here."""
import contextlib
import datetime as dt
import hashlib
import os
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import build_c1_host_package as package

if os.name == "posix":
    import fcntl
    import bakata_c1_native_maintenance as native
    import bakata_c1_cold_recovery as cold
    import bakata_c1_host_install_transaction as engine
    import bakata_c1_package_boot_barrier as guard

ROOT = Path(__file__).resolve().parents[1]


class Interrupted(Exception):
    pass


@unittest.skipUnless(os.name == "posix", "POSIX transaction fixture")
class NativeMaintenanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = subprocess.check_output(
            ["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True).strip()
        cls.archive = package.archive_bytes(ROOT, cls.source)
        cls.digest = hashlib.sha256(cls.archive).hexdigest()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="c1-native-coordinator-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.state = self.root / guard.STATE
        self.state.mkdir(parents=True, mode=0o700)
        (self.state / "transactions").mkdir(mode=0o700)
        self.lease = self.state / "dispatch.lock"
        self.ops = self.root / "ops.lock"
        for lock in (self.lease, self.ops):
            lock.touch(mode=0o600)
        tx = engine.Transaction(self.root, ROOT, self.source, self.archive, self.digest)
        self.plan = tx.plan
        self.before = {}
        for index, (name, candidate) in enumerate(tx.plan.items()):
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            if name.startswith("etc/systemd/system/"):
                raw, mode = candidate
            elif index % 2:
                raw, mode = b"prior fixture", 0o640
            else:
                self.before[name] = None
                continue
            path.write_bytes(raw)
            path.chmod(mode)
            self.before[name] = engine.snapshot(path)
        self.changed = next(name for name in self.plan if self.before[name] != self.plan[name])
        self.machine = "c" * 64
        self.boot = "11111111-1111-1111-1111-111111111111"
        self.now = dt.datetime(2026, 12, 12, tzinfo=dt.timezone.utc)
        self.runtime = {key: {} for key in native.dispatch.KEYS - {"files"}}
        self.review = dict(schema=native.SCHEMA, host=native.admission.upstream.HOST,
                           review="synthetic native writer review", source_commit=self.source,
                           archive_sha256=self.digest, machine_sha256=self.machine,
                           issued_at=(self.now-dt.timedelta(minutes=1)).isoformat(),
                           expires_at=(self.now+dt.timedelta(hours=1)).isoformat(),
                           write_scope="inactive-host-package-only",
                           expected={**self.runtime, "files": {
                               "/" + name: native.inventory_row(value)
                               for name, value in self.before.items()}})
        self.writer_held = False
        self.interrupt = False
        self.fail_writer = False
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        def identity(fd, path):
            opened, named = os.fstat(fd), path.lstat()
            self.assertEqual((opened.st_dev, opened.st_ino), (named.st_dev, named.st_ino))
            return opened.st_dev, opened.st_ino
        d = native.dispatch
        # Only native path identity, metadata ownership, and host observation
        # are substituted. Actual file writes, flock, journal and barrier run.
        for obj, name, kwargs in (
            (native, "ROOT", {"new": self.root}),
            (native.NativeTransaction, "check_root", {"new": lambda tx: tx.check_directory(tx.root, private=True)}),
            (native, "dt", {"new": SimpleNamespace(
                datetime=SimpleNamespace(now=lambda tz: self.now), timezone=dt.timezone)}),
            (native.admission, "require_identity", {"return_value": self.machine}),
            (native, "read_review", {"side_effect": lambda: engine.encoded(self.review)}),
            (native.boundary, "boot_id", {"return_value": self.boot}),
            (native.boundary, "observe", {"return_value": {"policy_sha256": "d"*64, "boot_id": self.boot}}),
            (d, "LEASE", {"new": self.lease}),
            (d.outer, "LOCK", {"new": self.ops}),
            (d, "lock_identity", {"side_effect": identity}),
            (d, "exclusive_lease", {"side_effect": lambda: d.held_lock(self.lease, "lease-busy")}),
            (d, "operations_lease", {"side_effect": lambda: d.held_lock(self.ops, "operations-busy")}),
            (d, "pinned_independent", {"return_value": {}}),
            (d, "collect_independent", {"side_effect": lambda pins, pending: self.runtime["independent"]}),
            (d, "collect_units", {"side_effect": lambda cmd: self.runtime["units"]}),
            (d, "collect_routes", {"side_effect": lambda cmd: self.runtime["routes"]}),
            (native.admission, "collect_containers", {"side_effect": lambda cmd: self.runtime["containers"]}),
            (d, "collect_writers", {"side_effect": lambda cmd: self.runtime["writers"]}),
        ):
            stack.enter_context(patch.object(obj, name, **kwargs))

    @contextlib.contextmanager
    def fence(self):
        self.assertFalse(self.writer_held)
        self.writer_held = True
        try:
            yield self.verify_writer
        finally:
            self.writer_held = False

    def verify_writer(self):
        self.assertTrue(self.writer_held)
        # Verification happens under both exclusive leases.
        for path in (self.lease, self.ops):
            with path.open("rb") as contender:
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(contender, fcntl.LOCK_SH | fcntl.LOCK_NB)
        if self.fail_writer:
            raise ValueError("external-writer-uncontained")
        if self.interrupt and engine.snapshot(self.root / self.changed) != self.before[self.changed]:
            raise Interrupted()

    def execute(self, action, **overrides):
        args = dict(action=action, repository=ROOT, source=self.source,
                    archive=self.archive, digest=self.digest,
                    review_sha256=hashlib.sha256(engine.encoded(self.review)).hexdigest(),
                    writer_fence=self.fence, boundary_sha256="d"*64, original_boot_id=self.boot)
        args.update(overrides)
        return native.execute(**args)

    def blocked(self):
        with self.assertRaisesRegex(ValueError, "barrier-pending"):
            guard.require_clear(self.state)

    def assert_prior(self):
        self.assertEqual({name: engine.snapshot(self.root / name) for name in self.plan},
                         self.before)

    def test_install_keeps_barrier_until_explicit_terminal_release(self):
        result = self.execute("install")
        self.assertEqual(result["state"], "installed")
        self.assertFalse(result["activation_authorized"])
        self.blocked()
        self.assertEqual({name: engine.snapshot(self.root / name) for name in self.plan},
                         self.plan)
        self.execute("release-installed")
        guard.require_clear(self.state)

    def test_partial_install_rollback_after_expiry(self):
        self.interrupt = True
        with self.assertRaises(Interrupted):
            self.execute("install")
        self.blocked()
        self.assertNotEqual(engine.snapshot(self.root / self.changed), self.before[self.changed])
        self.interrupt = False
        self.now += dt.timedelta(hours=2)
        with self.assertRaisesRegex(ValueError, "admission-time"):
            self.execute("install")
        self.execute("rollback")
        self.assert_prior()
        self.blocked()
        self.execute("release-rolled-back")
        guard.require_clear(self.state)

    def test_interrupted_arm_resumes_only_with_exact_fresh_binding(self):
        real_publish = engine.publish
        def interrupted(path, current, desired, fault, limit=engine.MAX_FILE):
            if path == self.state / guard.NAME:
                def stop(event, name):
                    if event == "staged":
                        raise Interrupted()
                    fault(event, name)
                return real_publish(path, current, desired, stop, limit)
            return real_publish(path, current, desired, fault, limit)
        with patch.object(engine, "publish", side_effect=interrupted):
            with self.assertRaises(Interrupted):
                self.execute("install")
        self.blocked()
        self.assert_prior()
        self.assertFalse(list((self.state / "transactions").iterdir()))
        self.execute("install")
        self.execute("release-installed")
        guard.require_clear(self.state)

    def test_foreign_pending_entry_never_allows_native_write(self):
        foreign = self.state / "pending.json.foreign"
        foreign.symlink_to(self.state / "missing")
        with self.assertRaisesRegex(ValueError, "barrier-binding"):
            self.execute("install")
        self.assert_prior()
        self.blocked()

    def test_runtime_drift_refuses_terminal_release(self):
        self.execute("install")
        self.runtime["units"] = {"foreign": "active"}
        with self.assertRaisesRegex(ValueError, "runtime-inventory-drift"):
            self.execute("release-installed")
        self.blocked()

    def test_distinct_review_cannot_recover(self):
        self.execute("install")
        self.review["review"] = "different"
        with self.assertRaisesRegex(ValueError, "barrier-binding"):
            self.execute("rollback")
        self.blocked()

    def test_lease_contention_blocks_before_arming(self):
        for path in (self.lease, self.ops):
            with path.open("rb") as other:
                fcntl.flock(other, fcntl.LOCK_SH | fcntl.LOCK_NB)
                with self.assertRaisesRegex(ValueError, "busy"):
                    self.execute("install")
            guard.require_clear(self.state)
        self.assert_prior()

    def test_writer_exclusion_required(self):
        with self.assertRaisesRegex(ValueError, "writer-fence-required"):
            self.execute("install", writer_fence=None)
        self.fail_writer = True
        with self.assertRaisesRegex(ValueError, "external-writer-uncontained"):
            self.execute("install")
        guard.require_clear(self.state)
        self.assert_prior()

    def test_changed_writer_boundary_cannot_adopt_pending_transaction(self):
        self.execute("install")
        native.boundary.observe.return_value = {"policy_sha256": "e"*64, "boot_id": self.boot}
        with self.assertRaisesRegex(ValueError, "barrier-binding"):
            self.execute("rollback", boundary_sha256="e"*64)
        self.blocked()

    def test_writer_boundary_digest_drift_blocks_before_arming(self):
        native.boundary.observe.return_value = {"policy_sha256": "e"*64, "boot_id": self.boot}
        with self.assertRaisesRegex(ValueError, "writer-boundary-drift"):
            self.execute("install")
        guard.require_clear(self.state)
        self.assert_prior()

    def test_reboot_blocks_warm_rollback_and_release(self):
        self.execute("install")
        native.boundary.boot_id.return_value = "22222222-2222-2222-2222-222222222222"
        for action in native.ACTIONS:
            with self.assertRaisesRegex(ValueError, "cold-review-required"):
                self.execute(action)
        self.blocked()

    def cold_fixture(self, *, partial=False):
        # Pin the original boundary bytes before any native write.
        original_boundary = engine.encoded({
            "schema": native.boundary.SCHEMA, "boot_id": self.boot,
            "machine_sha256": self.machine,
            "maintenance_review_sha256": hashlib.sha256(engine.encoded(self.review)).hexdigest(),
        })
        boundary_digest = hashlib.sha256(original_boundary).hexdigest()
        native.boundary.observe.return_value = {
            "policy_sha256": boundary_digest, "boot_id": self.boot}
        if partial:
            self.interrupt = True
            with self.assertRaises(Interrupted):
                self.execute("install", boundary_sha256=boundary_digest)
            self.interrupt = False
        else:
            self.execute("install", boundary_sha256=boundary_digest)
        pending = self.state / guard.NAME
        binding = native.admission.parse(pending.read_bytes())["binding"]
        new_boot = "22222222-2222-2222-2222-222222222222"
        native.boundary.boot_id.return_value = new_boot
        self.now += dt.timedelta(hours=2)
        self.cold_review = dict(
            schema=cold.SCHEMA, host=self.review["host"], machine_sha256=self.machine,
            review="independent cold fixture", source_commit=self.source,
            archive_sha256=self.digest,
            issued_at=(self.now-dt.timedelta(minutes=1)).isoformat(),
            expires_at=(self.now+dt.timedelta(hours=1)).isoformat(),
            expected={**self.runtime, "ingress": {}, "processes": {}},
            original_binding_sha256=hashlib.sha256(engine.encoded(binding)).hexdigest(),
            boot_id=new_boot, scope="observe-rollback-only")
        journal = self.state / "transactions" / binding["review_sha256"] / "journal.json"
        self.cold_journal = journal
        self.cold_write_review = dict(self.cold_review, schema=cold.WRITE_SCHEMA,
                                      scope="rollback", journal_sha256=hashlib.sha256(journal.read_bytes()).hexdigest())
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        for obj, name, kwargs in (
            (cold, "read_write_review", {"side_effect": lambda: engine.encoded(self.cold_write_review)}),
            (cold, "dt", {"new": native.dt}),
            (cold, "read_review", {"side_effect": lambda: engine.encoded(self.cold_review)}),
            (native.boundary, "read_policy", {"return_value": original_boundary}),
            (native.boundary, "collect_ingress", {"return_value": {}}),
            (native.boundary, "collect_processes", {"return_value": {}}),
        ):
            stack.enter_context(patch.object(obj, name, **kwargs))

        def observe(**overrides):
            args = dict(repository=ROOT, source=self.source, archive=self.archive,
                        digest=self.digest, review_sha256=binding["review_sha256"],
                        boundary_sha256=boundary_digest, original_boot_id=self.boot,
                        cold_review_sha256=hashlib.sha256(engine.encoded(self.cold_review)).hexdigest())
            args.update(overrides)
            return cold.observe(**args)

        def write(action, **overrides):
            args = dict(repository=ROOT, source=self.source, archive=self.archive,
                        digest=self.digest, review_sha256=binding["review_sha256"],
                        boundary_sha256=boundary_digest, original_boot_id=self.boot,
                        cold_review_sha256=hashlib.sha256(engine.encoded(self.cold_write_review)).hexdigest(),
                        writer_fence=self.fence, action=action)
            args.update(overrides)
            return cold.execute(**args)

        self.cold_write = write
        return observe

    def test_cold_observation_retains_exact_pending_state(self):
        observe = self.cold_fixture()
        def snapshot():
            return {str(p.relative_to(self.root)): p.read_bytes()
                    for p in self.root.rglob("*") if p.is_file()}
        before = snapshot()
        result = observe()
        self.assertEqual(result["state"], "cold-rollback-evidence-observed")
        self.assertTrue(result["barrier_retained"])
        for key in ("rollback_authorized", "rollback_performed",
                    "writer_exclusion_proven", "activation_authorized", "deployment_authorized"):
            self.assertIs(result[key], False)
        self.assertEqual(snapshot(), before)
        self.blocked()

    def test_cold_review_cannot_substitute_original_binding(self):
        observe = self.cold_fixture()
        self.cold_review["original_binding_sha256"] = "e"*64
        with self.assertRaisesRegex(ValueError, "cold-review-binding"):
            observe()
        self.blocked()

    def test_cold_review_must_be_fresh_and_observation_only(self):
        observe = self.cold_fixture()
        self.cold_review["scope"] = "install"
        with self.assertRaisesRegex(ValueError, "cold-review-binding"):
            observe()
        self.cold_review["scope"] = "observe-rollback-only"
        self.now += dt.timedelta(hours=2)
        with self.assertRaisesRegex(ValueError, "admission-time"):
            observe()
        self.blocked()

    def test_cold_inventory_drift_blocks_observation(self):
        observe = self.cold_fixture()
        native.boundary.collect_processes.return_value = {"123": {"foreign": True}}
        with self.assertRaisesRegex(ValueError, "cold-runtime-inventory-drift"):
            observe()
        self.blocked()

    def test_cold_rollback_restores_partial_install_and_retains_barrier(self):
        self.cold_fixture(partial=True)
        journal = self.cold_journal.read_bytes()
        result = self.cold_write("rollback")
        self.assertEqual(result["state"], "rolled-back")
        self.assertTrue(result["barrier_retained"])
        self.assertTrue(result["rollback_performed"])
        self.assertFalse(result["activation_authorized"])
        self.assert_prior()
        self.assertEqual(self.cold_journal.read_bytes(), journal)
        self.blocked()
        # The rollback review cannot authorize clearing the barrier.
        with self.assertRaisesRegex(ValueError, "cold-write-review-required"):
            self.cold_write("release-rolled-back")
        self.blocked()
        self.cold_write_review["scope"] = "release-rolled-back"
        released = self.cold_write("release-rolled-back")
        self.assertTrue(released["barrier_cleared"])
        self.assertFalse(released["activation_authorized"])
        guard.require_clear(self.state)
        self.assert_prior()
        self.assertEqual(self.cold_journal.read_bytes(), journal)

    def test_cold_observation_review_cannot_authorize_rollback(self):
        self.cold_fixture()
        self.cold_write_review = dict(self.cold_review)
        with self.assertRaisesRegex(ValueError, "cold-write-review-required"):
            self.cold_write("rollback")
        self.blocked()

    def test_cold_rollback_requires_writer_fence_and_reviewed_journal(self):
        self.cold_fixture()
        with self.assertRaisesRegex(ValueError, "cold-writer-fence-required"):
            self.cold_write("rollback", writer_fence=None)
        self.cold_write_review["journal_sha256"] = "e"*64
        with self.assertRaisesRegex(ValueError, "cold-write-journal-drift"):
            self.cold_write("rollback")
        self.blocked()
        self.assertEqual({name: engine.snapshot(self.root / name) for name in self.plan},
                         self.plan)

    def test_cold_rollback_interruption_can_resume_without_rebinding(self):
        self.cold_fixture()
        original = self.cold_journal.read_bytes()
        real_publish = engine.publish
        def interrupted(path, current, desired, fault, limit=engine.MAX_FILE):
            if path == self.root / self.changed:
                def stop(event, name):
                    if event == "published":
                        raise Interrupted()
                    fault(event, name)
                return real_publish(path, current, desired, stop, limit)
            return real_publish(path, current, desired, fault, limit)
        with patch.object(engine, "publish", side_effect=interrupted):
            with self.assertRaises(Interrupted):
                self.cold_write("rollback")
        self.blocked()
        self.assertEqual(self.cold_journal.read_bytes(), original)
        self.cold_write("rollback")
        self.assert_prior()
        self.assertEqual(self.cold_journal.read_bytes(), original)
        self.blocked()

    def test_cold_release_requires_terminal_rollback_and_stable_runtime(self):
        self.cold_fixture()
        self.cold_write_review["scope"] = "release-rolled-back"
        with self.assertRaisesRegex(ValueError, "cold-rollback-not-terminal"):
            self.cold_write("release-rolled-back")
        self.cold_write_review["scope"] = "rollback"
        self.cold_write("rollback")
        self.cold_write_review["scope"] = "release-rolled-back"
        self.runtime["units"] = {"foreign": "active"}
        with self.assertRaisesRegex(ValueError, "cold-runtime-inventory-drift"):
            self.cold_write("release-rolled-back")
        self.blocked()
        self.assert_prior()

    def test_cold_writer_fence_failure_blocks_before_changes(self):
        self.cold_fixture()
        self.fail_writer = True
        with self.assertRaisesRegex(ValueError, "external-writer-uncontained"):
            self.cold_write("rollback")
        self.blocked()
        self.assertEqual({name: engine.snapshot(self.root / name) for name in self.plan},
                         self.plan)

    def lock_restore_fixture(self):
        self.cold_fixture(partial=True)
        self.ops.unlink()
        self.cold_write_review["scope"] = cold.RESTORE_LOCK
        info = self.lease.stat()
        self.cold_write_review["dispatch_lock_identity"] = [info.st_dev, info.st_ino]
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        # Substitute only the fixed parent location; use the real exclusive
        # create, file metadata, fsync, lock acquisition and pending journal.
        stack.enter_context(patch.object(cold, "verify_lock_parent",
                                         return_value=(self.root.stat().st_dev,
                                                       self.root.stat().st_ino)))
        def verify():
            self.assertTrue(self.writer_held)
            for path in (self.lease, self.ops):
                if path == self.ops and not path.exists():
                    continue
                with path.open("rb") as contender:
                    with self.assertRaises(BlockingIOError):
                        fcntl.flock(contender, fcntl.LOCK_SH | fcntl.LOCK_NB)
            if self.fail_writer:
                raise ValueError("external-writer-uncontained")
        stack.enter_context(patch.object(self, "verify_writer", side_effect=verify))

    def test_missing_operations_lock_restored_without_rollback(self):
        self.lock_restore_fixture()
        before = self.cold_journal.read_bytes()
        pending = (self.state / guard.NAME).read_bytes()
        targets = {name: engine.snapshot(self.root / name) for name in self.plan}
        self.assertFalse(self.ops.exists())
        result = self.cold_write(cold.RESTORE_LOCK)
        self.assertEqual(result["state"], "cold-operations-lock-restored")
        self.assertFalse(result["rollback_performed"])
        self.assertFalse(result["activation_authorized"])
        self.assertTrue(result["barrier_retained"])
        self.assertEqual(engine.snapshot(self.ops), (b"", 0o600))
        self.assertEqual(self.cold_journal.read_bytes(), before)
        self.assertEqual((self.state / guard.NAME).read_bytes(), pending)
        self.assertEqual({name: engine.snapshot(self.root / name) for name in self.plan}, targets)
        inode = self.ops.stat().st_ino
        with self.assertRaisesRegex(ValueError, "already-present"):
            self.cold_write(cold.RESTORE_LOCK)
        self.assertEqual(self.ops.stat().st_ino, inode)
        # The restored lock is usable by the separately reviewed rollback.
        self.cold_write_review["scope"] = "rollback"
        del self.cold_write_review["dispatch_lock_identity"]
        self.cold_write("rollback")
        self.assert_prior()
        self.assertEqual(self.cold_journal.read_bytes(), before)
        self.blocked()

    def test_lock_restore_refuses_wrong_persistent_identity(self):
        self.lock_restore_fixture()
        self.cold_write_review["dispatch_lock_identity"][1] += 1
        with self.assertRaisesRegex(ValueError, "dispatch-identity-drift"):
            self.cold_write(cold.RESTORE_LOCK)
        self.assertFalse(self.ops.exists())
        self.blocked()

    def test_lock_restore_refuses_wrong_scope_and_writer_failure(self):
        self.lock_restore_fixture()
        self.cold_write_review["scope"] = "rollback"
        with self.assertRaisesRegex(ValueError, "cold-write-review-required"):
            self.cold_write(cold.RESTORE_LOCK)
        self.cold_write_review["scope"] = cold.RESTORE_LOCK
        self.fail_writer = True
        with self.assertRaisesRegex(ValueError, "external-writer-uncontained"):
            self.cold_write(cold.RESTORE_LOCK)
        self.assertFalse(self.ops.exists())
        self.blocked()

    def test_lock_restore_refuses_existing_dangling_link(self):
        self.lock_restore_fixture()
        self.ops.symlink_to(self.root / "missing")
        with self.assertRaisesRegex(ValueError, "already-present"):
            self.cold_write(cold.RESTORE_LOCK)
        self.assertTrue(self.ops.is_symlink())
        self.blocked()

    def test_lock_restore_refuses_changed_journal_review(self):
        self.lock_restore_fixture()
        self.cold_write_review["journal_sha256"] = "e"*64
        with self.assertRaisesRegex(ValueError, "cold-write-journal-drift"):
            self.cold_write(cold.RESTORE_LOCK)
        self.assertFalse(self.ops.exists())
        self.blocked()

    def test_native_preclear_verification_refuses_changed_runtime(self):
        self.execute("install")
        original = guard.Barrier.release
        def release_with_drift(barrier, terminal, *, before_clear):
            def drift():
                self.runtime["units"] = {"foreign": "active"}
                before_clear()
            return original(barrier, terminal, before_clear=drift)
        with patch.object(guard.Barrier, "release", new=release_with_drift):
            with self.assertRaisesRegex(ValueError, "native-runtime-inventory-drift"):
                self.execute("release-installed")
        self.blocked()
        self.assertEqual({name: engine.snapshot(self.root / name) for name in self.plan},
                         self.plan)

    def test_read_only_review_is_not_write_authority(self):
        self.review["schema"] = native.dispatch.SCHEMA
        with self.assertRaisesRegex(ValueError, "write-review-required"):
            self.execute("install")
        guard.require_clear(self.state)
        self.assert_prior()

    def test_changed_systemd_definition_requires_separate_plan(self):
        name = next(name for name in self.plan if name.startswith("etc/systemd/system/"))
        path = self.root / name
        path.write_bytes(b"older definition")
        self.before[name] = engine.snapshot(path)
        self.review["expected"]["files"]["/" + name] = native.inventory_row(self.before[name])
        with self.assertRaisesRegex(ValueError, "unit-change"):
            self.execute("install")
        guard.require_clear(self.state)
        self.assert_prior()


@unittest.skipUnless(os.name == "posix", "POSIX root policies")
class NativeRootPolicyTests(unittest.TestCase):
    def test_abstract_and_native_root_policy_refuse_arbitrary_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with self.assertRaisesRegex(ValueError, "filesystem-root-policy-required"):
                engine.FilesystemTransaction(root, ROOT, "a"*40, b"", "b"*64)
            with patch.object(native, "ROOT", root):
                with self.assertRaisesRegex(ValueError, "native-root-required"):
                    native.NativeTransaction(ROOT, "a"*40, b"", "b"*64,
                                             review_sha256="c"*64, machine="d"*64)


if __name__ == "__main__":
    unittest.main()
