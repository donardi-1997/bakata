import hashlib
import os
from pathlib import Path
import tempfile
import unittest

from bakata_ops_direct_engine import rehearse, PromotionError
from bakata_ops_direct_release import digest, target_digest
from bpr_release_gate import artifact_set_sha256
from test_bakata_ops_direct_release import fixture, NOW
from test_bpr_promotion import write_packet, ARTIFACT_BYTES, ROLLBACK_ARTIFACT_BYTES


def packet(root, target):
    old = write_packet(root)
    m, ci, receipt = fixture(target)
    (root/"artifacts"/"wordpress").rename(root/"artifacts"/"store.zip")
    m["artifacts"] = [dict(old["artifacts"][0],name="store.zip")]
    for k in ("preflight","backup","rollback","smoke"):
        m[k] = old[k]
    for k in ("preflight","backup","rollback"):
        m[k]["target_ref_sha256"] = target_digest(target)
    m["smoke"]["artifact_set_sha256"] = artifact_set_sha256(m["artifacts"])
    m["candidate_acceptance"]["artifact_set_sha256"] = m["smoke"]["artifact_set_sha256"]
    receipt["artifact_sha256"] = m["artifacts"][0]["sha256"]
    receipt["github_artifact_sha256"] = "1"*64
    m["provenance"]["receipt_sha256"] = digest(receipt)
    binding = {"schema":"bakata-bco-preparation-binding-v1",
               "source_commit":m["source"]["commit"],"target":target,
               "target_ref_sha256":target_digest(target),"ci_run_id":ci["run_id"],
               "ci_run_attempt":ci["run_attempt"],"publisher_run_id":receipt["builder_run_id"],
               "publisher_run_attempt":receipt["builder_run_attempt"],"github_artifact_id":receipt["github_artifact_id"],
               "github_artifact_sha256":"sha256:"+receipt["github_artifact_sha256"],
               "receipt_sha256":digest(receipt),"deployment_authorized":False}
    return m,ci,receipt,dict(binding,binding_sha256=digest(binding))


@unittest.skipUnless(os.name=="posix","POSIX rehearsal only")
class DirectEngineTests(unittest.TestCase):
    def scenario(self,target,fault):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)/"packet"
            m,ci,receipt,p=packet(root,target)
            before={str(x.relative_to(root)):x.read_bytes() for x in root.rglob("*") if x.is_file()}
            result=rehearse(m,root,ci=ci,receipt=receipt,preparation=p,now=NOW,fault=fault)
            self.assertEqual(before,{str(x.relative_to(root)):x.read_bytes() for x in root.rglob("*") if x.is_file()})
            self.assertFalse(result["deployment_authorized"])
            self.assertFalse(result["deployment_performed"])
            self.assertTrue(result["synthetic_smoke"])
            self.assertEqual(result["target"],target)
            self.assertEqual(result["target_ref_sha256"],target_digest(target))
            return result

    def test_independent_targets(self):
        for target in ("production","qa"):
            r=self.scenario(target,"none")
            self.assertEqual(r["status"],"completed")
            self.assertEqual(r["events"],["lock","preflight","backup","deploy","smoke","unlock"])
            self.assertEqual(r["lease_status"],"completed")
            self.assertEqual(r["observed_sha256"],hashlib.sha256(ARTIFACT_BYTES).hexdigest())
            self.assertFalse(r["retained_staging"])

    def test_smoke_and_partial_switch_restore_prior_bytes(self):
        for fault in ("smoke","partial"):
            r=self.scenario("production",fault)
            self.assertEqual(r["error"],"promotion-failed-rolled-back")
            self.assertEqual(r["lease_status"],"rolled-back")
            self.assertEqual(r["events"].count("rollback"),1)
            self.assertEqual(r["observed_sha256"],hashlib.sha256(ROLLBACK_ARTIFACT_BYTES).hexdigest())
            self.assertFalse(r["retained_staging"])

    def test_backup_and_lock_fail_before_switch(self):
        for fault,error in (("locked","release-lock-unavailable"),("backup","backup-verification-failed")):
            r=self.scenario("production",fault)
            self.assertEqual(r["error"],error)
            self.assertNotIn("deploy",r["events"])
            self.assertIsNone(r["lease_status"])
            self.assertEqual(r["observed_sha256"],hashlib.sha256(ROLLBACK_ARTIFACT_BYTES).hexdigest())

    def test_uncertain_rollback_keeps_active_journal_and_stage(self):
        r=self.scenario("qa","rollback")
        self.assertEqual(r["error"],"promotion-failed-rollback-failed")
        self.assertEqual(r["lease_status"],"active")
        self.assertTrue(r["retained_staging"])
        self.assertTrue(r["retry_blocked"])
        self.assertEqual(r["events"].count("deploy"),1)

    def test_binding_target_gate_and_bytes_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)/"packet"
            m,ci,receipt,p=packet(root,"production")
            def run():
                return rehearse(m,root,ci=ci,receipt=receipt,preparation=p,now=NOW)
            p["target"]="qa"
            with self.assertRaisesRegex(PromotionError,"preparation-binding-mismatch"):
                run()
            m,ci,receipt,p=packet(root,"production")
            m["gates"]["human_approval"]="blocked"
            with self.assertRaisesRegex(PromotionError,"direct-release-gates-blocked"):
                run()
            m,ci,receipt,p=packet(root,"production")
            (root/"artifacts"/"store.zip").write_bytes(b"tampered")
            with self.assertRaisesRegex(ValueError,"artifact-content-mismatch"):
                run()


if __name__=="__main__":
    unittest.main()
