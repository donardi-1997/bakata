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

if __name__ == "__main__":
    unittest.main()
