import copy
import unittest

from bpr_release_gate import artifact_set_sha256, validate as old_validate
from bpr_provenance import CI_WORKFLOW, RECEIPT_SCHEMA, REPOSITORY
from test_bpr_release_gate import good_manifest, NOW
from bakata_ops_direct_release import SCHEMA, GATES, digest, target_digest, validate


def fixture(target="production"):
    m = good_manifest()
    m.update(schema=SCHEMA, source={"ref": "refs/heads/main", "commit": "a"*40},
             target=target)
    m["artifacts"][0]["name"] = "store.zip"
    binding = target_digest(target)
    for section in ("preflight", "backup", "rollback"):
        m[section]["target_ref_sha256"] = binding
    m["smoke"]["artifact_set_sha256"] = artifact_set_sha256(m["artifacts"])
    m["candidate_acceptance"] = {
        "mode": "isolated-candidate", "target_ref_sha256": binding,
        "artifact_set_sha256": m["smoke"]["artifact_set_sha256"],
        "smoke_evidence_sha256": m["smoke"]["sha256"],
    }
    m["gates"] = dict.fromkeys(GATES, "pass")
    ci = {"workflow": CI_WORKFLOW, "source_commit": "a"*40, "run_id": 31, "run_attempt": 1}
    receipt = {"schema": RECEIPT_SCHEMA, "decision": "verified", "repository": REPOSITORY,
               "source_commit": "a"*40, "ci_run_id": 31, "ci_run_attempt": 1,
               "artifact_sha256": "c"*64, "manifest_sha256": "d"*64,
               "builder_run_id": 32, "builder_run_attempt": 1, "github_artifact_id": 33,
               "deployment_authorized": False, "deployment_performed": False}
    m["provenance"] = {"ci_run_id": 31, "ci_run_attempt": 1,
                       "receipt_sha256": digest(receipt)}
    return m, ci, receipt


class DirectReleaseTests(unittest.TestCase):
    def test_independent_destinations_without_qa_promotion(self):
        for target in ("production", "qa"):
            m, ci, receipt = fixture(target)
            result = validate(m, ci=ci, receipt=receipt, now=NOW)
            self.assertTrue(result["structural_evidence_valid"])
            self.assertEqual(result["decision"], "NO-GO")
            self.assertFalse(result["execution_enabled"])
            self.assertFalse(result["deployment_authorized"])
            self.assertFalse(result["deployment_performed"])
            self.assertNotIn("qa_acceptance", m["gates"])
            self.assertEqual("qa-paused-until-owner-alignment" in result["blockers"], target == "qa")
        self.assertNotEqual(target_digest("production"), target_digest("qa"))

    def test_legacy_contract_unchanged_and_cannot_consume_direct_packet(self):
        self.assertEqual(old_validate(good_manifest(), now=NOW)["decision"],
                         "eligible-for-human-release-decision")
        m, _, _ = fixture()
        with self.assertRaises(ValueError):
            old_validate(m, now=NOW)

    def test_cross_target_and_dev_rejected(self):
        for target in ("qa", "dev", "bqi-qa", ["production"]):
            m, ci, r = fixture()
            m["target"] = target
            with self.assertRaises(ValueError):
                validate(m, ci=ci, receipt=r, now=NOW)

    def test_stale_or_wrong_ci_and_provenance_rejected(self):
        for field, value in (("source_commit", "b"*40), ("run_attempt", 2),
                             ("workflow", "other"), ("run_id", True)):
            m, ci, r = fixture()
            ci[field] = value
            with self.assertRaises(ValueError):
                validate(m, ci=ci, receipt=r, now=NOW)
        for field, value in (("artifact_sha256", "f"*64), ("ci_run_attempt", 2),
                             ("deployment_authorized", True), ("repository", "other/repo"),
                             ("github_artifact_id", 34)):
            m, ci, r = fixture()
            r[field] = value
            with self.assertRaises(ValueError):
                validate(m, ci=ci, receipt=r, now=NOW)

    def test_shared_evidence_checks_and_isolated_acceptance(self):
        for section, field, value in (
            ("source", "ref", "refs/heads/qa"),
            ("backup", "target_ref_sha256", "0"*64),
            ("rollback", "target_ref_sha256", "0"*64),
            ("backup", "restore_tested_at", "2020-01-01T00:00:00Z"),
            ("smoke", "mutating", True),
            ("candidate_acceptance", "mode", "qa-live"),
            ("candidate_acceptance", "target_ref_sha256", target_digest("qa")),
            ("candidate_acceptance", "artifact_set_sha256", "0"*64),
        ):
            m, ci, r = fixture()
            m[section][field] = value
            with self.assertRaises(ValueError):
                validate(m, ci=ci, receipt=r, now=NOW)

    def test_every_required_gate_blocks_and_unknown_gate_rejected(self):
        for name in GATES:
            m, ci, r = fixture()
            m["gates"][name] = "blocked"
            self.assertIn("gate-"+name, validate(m, ci=ci, receipt=r, now=NOW)["blockers"])
        m, ci, r = fixture()
        m["gates"]["qa_acceptance"] = "pass"
        with self.assertRaises(ValueError):
            validate(m, ci=ci, receipt=r, now=NOW)


if __name__ == "__main__":
    unittest.main()
