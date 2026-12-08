"""Disposable byte-level release rehearsal; never a real target adapter."""
import hashlib
import os
from pathlib import Path
import tempfile
import unittest

from bpr_durable_lease import DurableLeaseStore
from bpr_promotion import execute_transaction, PromotionError
from bpr_release_gate import artifact_set_sha256
from test_bpr_promotion import (
    FakeAdapter, write_packet, make_private_stage_root, NOW, RUN_REF,
    ARTIFACT_BYTES, ROLLBACK_ARTIFACT_BYTES,
)

def digest(data):
    return hashlib.sha256(data).hexdigest()

class DisposableAdapter(FakeAdapter):
    """Test-only fixture. All writes confined to a new test-owned temp dir.

    Smoke checks inherited from FakeAdapter are synthetic, not WordPress tests.
    The observed fingerprint, backup bytes and installed file are real.
    """
    def __init__(self, folder, manifest, fail_smoke=False, fail_rollback=False):
        self.active = folder / "active"
        self.backup = folder / "backup"
        self.active.write_bytes(ROLLBACK_ARTIFACT_BYTES)
        self.manifest = manifest
        self.fail_smoke = fail_smoke
        self.fail_rollback = fail_rollback
        super().__init__(preflight_fingerprint=digest(ROLLBACK_ARTIFACT_BYTES),
                         backup_fingerprint=digest(ROLLBACK_ARTIFACT_BYTES),
                         rollback_fingerprint=digest(ROLLBACK_ARTIFACT_BYTES))

    def preflight(self, manifest):
        result = super().preflight(manifest)
        result["observed_fingerprint_sha256"] = digest(self.active.read_bytes())
        return result

    def create_backup(self, manifest):
        result = super().create_backup(manifest)
        previous = self.active.read_bytes()
        with self.backup.open("xb") as stream:
            stream.write(previous)
            stream.flush()
            os.fsync(stream.fileno())
        actual = self.backup.read_bytes()
        if actual != previous or digest(actual) != manifest["rollback"]["artifact_sha256"]:
            raise AssertionError("backup bytes do not match prior artifact")
        result.update(sha256=digest(actual), pre_backup_fingerprint_sha256=digest(actual))
        return result

    def deploy(self, files, expected_artifacts):
        super().deploy(files, expected_artifacts)
        if not self.backup.is_file() or len(files) != 1:
            raise AssertionError("backup not created or unexpected artifact set")
        self.active.write_bytes(files[0]["path"].read_bytes())

    def read_only_smoke(self, manifest):
        result = super().read_only_smoke(manifest)
        if self.fail_smoke:
            raise RuntimeError("injected smoke fault")
        actual = digest(self.active.read_bytes())
        artifact = dict(manifest["artifacts"][0], sha256=actual, digest="sha256:"+actual)
        result["observed_fingerprint_sha256"] = artifact_set_sha256([artifact])
        return result

    def rollback(self, backup, rollback_manifest, files):
        if self.fail_rollback:
            raise RuntimeError("injected rollback fault")
        if digest(self.backup.read_bytes()) != backup["sha256"]:
            raise AssertionError("backup corrupted")
        prior = files[0]["path"].read_bytes()
        if prior != self.backup.read_bytes():
            raise AssertionError("backup and rollback artifact disagree")
        self.active.write_bytes(prior)
        result = super().rollback(backup, rollback_manifest, files)
        result["observed_fingerprint_sha256"] = digest(self.active.read_bytes())
        return result

@unittest.skipUnless(os.name == "posix", "durable lease rehearsal requires POSIX")
class ReleaseRehearsal(unittest.TestCase):
    def run_scenario(self, mode):
        with tempfile.TemporaryDirectory(prefix="bco-release-fixture-") as tmp:
            root = Path(tmp).resolve()
            packet = root / "packet"
            manifest = write_packet(packet)
            stage = make_private_stage_root(packet)
            lease_root = root / "lease"
            lease_root.mkdir(mode=0o700)
            lease_root.chmod(0o700)
            fixture = root / "fixture"
            fixture.mkdir(mode=0o700)
            adapter = DisposableAdapter(fixture, manifest, fail_smoke=mode!="success",
                                        fail_rollback=mode=="uncertain")
            lease = DurableLeaseStore(lease_root, adapter.target_ref_sha256, required_uid=os.getuid())
            kwargs=dict(execution_enabled=True,private_staging_root=stage,lease_store=lease,run_ref=RUN_REF,now=NOW)
            if mode == "success":
                result=execute_transaction(manifest,packet,adapter,**kwargs)
                self.assertEqual(result["decision"],"completed")
                self.assertEqual(adapter.active.read_bytes(),ARTIFACT_BYTES)
                self.assertEqual(lease.inspect()["status"],"completed")
                self.assertFalse(list(stage.iterdir()))
            else:
                with self.assertRaises(PromotionError) as ctx:
                    execute_transaction(manifest,packet,adapter,**kwargs)
                if mode == "rollback":
                    self.assertEqual(str(ctx.exception),"promotion-failed-rolled-back")
                    self.assertEqual(adapter.active.read_bytes(),ROLLBACK_ARTIFACT_BYTES)
                    self.assertEqual(lease.inspect()["status"],"rolled-back")
                    self.assertFalse(list(stage.iterdir()))
                else:
                    self.assertEqual(str(ctx.exception),"promotion-failed-rollback-failed")
                    self.assertEqual(adapter.active.read_bytes(),ARTIFACT_BYTES)
                    self.assertEqual(lease.inspect()["status"],"active")
                    self.assertTrue((stage/ctx.exception.reconciliation_ref).is_dir())
                    with self.assertRaises(PromotionError):
                        execute_transaction(manifest,packet,adapter,**kwargs)
            self.assertEqual(adapter.backup.read_bytes(),ROLLBACK_ARTIFACT_BYTES)

    def test_success(self):
        self.run_scenario("success")
    def test_smoke_failure_restores_previous_bytes(self):
        self.run_scenario("rollback")
    def test_failed_rollback_retains_lease_and_blocks_retry(self):
        self.run_scenario("uncertain")

class VersionedFixtureAdapter(DisposableAdapter):
    """Exercise atomic pointer promotion and real locking in a disposable fixture.

    No host paths, network, systemd, subprocess, credentials or production
    entrypoint. Commerce smoke checks remain synthetic.
    """
    def __init__(self, folder, manifest, fail_smoke=False, fail_rollback=False):
        super().__init__(folder, manifest, fail_smoke, fail_rollback)
        self.folder = folder
        self.releases = folder / "releases"
        self.releases.mkdir(mode=0o700)
        self.previous = digest(ROLLBACK_ARTIFACT_BYTES)
        self.candidate = digest(ARTIFACT_BYTES)
        self.prior_path = self.releases / self.previous
        self.prior_path.mkdir(mode=0o700)
        self.active.rename(self.prior_path / "artifact")
        (self.prior_path / "artifact").chmod(0o400)
        self.pointer = folder / "current"
        self.pointer.write_text(self.previous+"\n", encoding="ascii")
        self.pointer.chmod(0o600)
        self.sentinel = folder / "unrelated"
        self.sentinel.write_bytes(b"unchanged")
        self.lock_path = folder / "release.lock"
        self.active = self.prior_path / "artifact"

    def acquire_lock(self, release_ref):
        import fcntl
        fd = os.open(self.lock_path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(fd)
            return None
        return fd

    def release_lock(self, lock):
        os.close(lock)

    def observed(self):
        value = self.pointer.read_text(encoding="ascii")
        if value not in {self.previous+"\n", self.candidate+"\n"}:
            raise ValueError("unknown fixture pointer")
        path = self.releases / value.strip() / "artifact"
        if path.is_symlink() or not path.is_file() or path.stat().st_mode & 0o222:
            raise ValueError("unexpected fixture artifact")
        raw = path.read_bytes()
        if digest(raw) != value.strip():
            raise ValueError("fixture release drift")
        return raw

    def switch(self, value):
        if value not in {self.previous, self.candidate}:
            raise ValueError("unexpected fixture release")
        # Refuse a switch to missing or corrupted data.
        if digest((self.releases / value / "artifact").read_bytes()) != value:
            raise ValueError("fixture destination drift")
        fd, name = tempfile.mkstemp(prefix=".current-", dir=self.folder)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write((value+"\n").encode("ascii"))
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(name, self.pointer)
            directory = os.open(self.folder, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            Path(name).unlink(missing_ok=True)

    def preflight(self, manifest):
        result = FakeAdapter.preflight(self, manifest)
        result["observed_fingerprint_sha256"] = digest(self.observed())
        if result["observed_fingerprint_sha256"] != manifest["rollback"]["artifact_sha256"]:
            raise ValueError("prior fixture release mismatch")
        return result

    def create_backup(self, manifest):
        result = FakeAdapter.create_backup(self, manifest)
        raw = self.observed()
        with self.backup.open("xb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        if self.backup.read_bytes() != raw:
            raise ValueError("fixture backup mismatch")
        result.update(sha256=digest(raw), pre_backup_fingerprint_sha256=digest(raw))
        return result

    def deploy(self, files, expected_artifacts):
        FakeAdapter.deploy(self, files, expected_artifacts)
        if self.observed() != self.backup.read_bytes():
            raise ValueError("fixture changed before promotion")
        path = self.releases / self.candidate
        path.mkdir(mode=0o700)
        with (path / "artifact").open("xb") as stream:
            stream.write(files[0]["path"].read_bytes())
            stream.flush()
            os.fsync(stream.fileno())
        (path / "artifact").chmod(0o400)
        self.switch(self.candidate)

    def read_only_smoke(self, manifest):
        result = FakeAdapter.read_only_smoke(self, manifest)
        if self.fail_smoke:
            raise RuntimeError("fixture smoke failure")
        actual = digest(self.observed())
        result["observed_fingerprint_sha256"] = artifact_set_sha256([
            dict(manifest["artifacts"][0], sha256=actual, digest="sha256:"+actual)
        ])
        return result

    def rollback(self, backup, rollback_manifest, files):
        if self.fail_rollback:
            raise RuntimeError("fixture rollback failure")
        # Do not overwrite unexpected changes to either release.
        if self.observed() != ARTIFACT_BYTES:
            raise ValueError("fixture drift before rollback")
        prior = files[0]["path"].read_bytes()
        if (digest(prior) != backup["sha256"] or prior != self.backup.read_bytes()
                or prior != (self.prior_path / "artifact").read_bytes()):
            raise ValueError("fixture rollback evidence mismatch")
        self.switch(self.previous)
        result = FakeAdapter.rollback(self, backup, rollback_manifest, files)
        result["observed_fingerprint_sha256"] = digest(self.observed())
        return result


@unittest.skipUnless(os.name == "posix", "versioned fixture requires POSIX")
class VersionedReleaseRehearsal(unittest.TestCase):
    def scenario(self, mode):
        with tempfile.TemporaryDirectory(prefix="bco-versioned-fixture-") as tmp:
            root = Path(tmp).resolve()
            packet = root / "packet"
            manifest = write_packet(packet)
            stage = make_private_stage_root(packet)
            journal = root / "journal"
            journal.mkdir(mode=0o700)
            folder = root / "fixture"
            folder.mkdir(mode=0o700)
            adapter = VersionedFixtureAdapter(folder, manifest,
                fail_smoke=mode in ("rollback", "uncertain"), fail_rollback=mode=="uncertain")
            lease = DurableLeaseStore(journal, adapter.target_ref_sha256, required_uid=os.getuid())
            kwargs = dict(execution_enabled=True, private_staging_root=stage,
                          lease_store=lease, run_ref=RUN_REF, now=NOW)
            def execute():
                return execute_transaction(manifest, packet, adapter, **kwargs)
            if mode == "locked":
                lock = adapter.acquire_lock("fixture-other-run")
                self.assertIsNotNone(lock)
                try:
                    with self.assertRaisesRegex(PromotionError, "release-lock-unavailable"):
                        execute()
                finally:
                    adapter.release_lock(lock)
                self.assertIsNone(lease.inspect())
                self.assertFalse(adapter.backup.exists())
                self.assertEqual(adapter.observed(), ROLLBACK_ARTIFACT_BYTES)
            elif mode == "success":
                self.assertEqual(execute()["decision"], "completed")
                self.assertEqual(adapter.observed(), ARTIFACT_BYTES)
                self.assertEqual(lease.inspect()["status"], "completed")
            else:
                with self.assertRaises(PromotionError) as ctx:
                    execute()
                if mode == "rollback":
                    self.assertEqual(str(ctx.exception), "promotion-failed-rolled-back")
                    self.assertEqual(adapter.observed(), ROLLBACK_ARTIFACT_BYTES)
                    self.assertEqual(lease.inspect()["status"], "rolled-back")
                else:
                    self.assertEqual(str(ctx.exception), "promotion-failed-rollback-failed")
                    self.assertEqual(lease.inspect()["status"], "active")
                    self.assertEqual(adapter.observed(), ARTIFACT_BYTES)
                    self.assertTrue((stage / ctx.exception.reconciliation_ref).is_dir())
                    with self.assertRaises(PromotionError):
                        execute()
            self.assertEqual((adapter.prior_path / "artifact").read_bytes(), ROLLBACK_ARTIFACT_BYTES)
            self.assertEqual(adapter.sentinel.read_bytes(), b"unchanged")
            if mode != "locked":
                self.assertEqual(adapter.backup.read_bytes(), ROLLBACK_ARTIFACT_BYTES)

    def test_atomic_version_switch(self):
        self.scenario("success")

    def test_real_file_lock_rejects_concurrent_release(self):
        self.scenario("locked")

    def test_rollback_preserves_both_versions(self):
        self.scenario("rollback")

    def test_uncertain_rollback_blocks_retry(self):
        self.scenario("uncertain")


if __name__ == "__main__":
    unittest.main()
