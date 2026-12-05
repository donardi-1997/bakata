#!/usr/bin/env python3
import copy
from datetime import datetime, timedelta, timezone
import hashlib
import unittest

from bpr_release_gate import artifact_set_sha256, validate


NOW = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)
PREFLIGHT_EVIDENCE = b'{"status":"pass","fixture":true}\n'
RESTORE_EVIDENCE = b'{"restore":"pass","fixture":true}\n'
ROLLBACK_EVIDENCE = b'{"rollback":"pass","fixture":true}\n'
SMOKE_EVIDENCE = b'{"mutating":false,"status":"pass","fixture":true}\n'


def good_manifest():
    return {
        "schema": "bakata-bpr-promotion-v2",
        "release_ref": "release-test-01",
        "source": {"environment": "qa", "commit": "a" * 40},
        "target": "production",
        "created_at": (NOW - timedelta(minutes=5)).isoformat(),
        "valid_until": (NOW + timedelta(minutes=55)).isoformat(),
        "artifacts": [{
            "name": "wordpress",
            "digest": "sha256:" + "c" * 64,
            "sha256": "c" * 64,
        }],
        "preflight": {
            "target_ref_sha256": "f" * 64,
            "evidence_ref": "evidence/preflight.json",
            "evidence_sha256": hashlib.sha256(PREFLIGHT_EVIDENCE).hexdigest(),
            "checked_at": (NOW - timedelta(minutes=8)).isoformat(),
        },
        "backup": {
            "restore_test_ref": "evidence/restore.json",
            "restore_test_sha256": hashlib.sha256(RESTORE_EVIDENCE).hexdigest(),
            "restore_tested_at": (NOW - timedelta(minutes=9)).isoformat(),
            "target_ref_sha256": "f" * 64,
        },
        "rollback": {
            "artifact_name": "prior-wordpress",
            "artifact_digest": "sha256:" + "e" * 64,
            "artifact_sha256": "e" * 64,
            "procedure_ref": "runbook:bpr-rollback-v1",
            "tested_at": (NOW - timedelta(minutes=15)).isoformat(),
            "evidence_ref": "evidence/rollback.json",
            "evidence_sha256": hashlib.sha256(ROLLBACK_EVIDENCE).hexdigest(),
            "target_ref_sha256": "f" * 64,
        },
        "smoke": {
            "evidence_ref": "evidence/smoke.json",
            "sha256": hashlib.sha256(SMOKE_EVIDENCE).hexdigest(),
            "completed_at": (NOW - timedelta(minutes=7)).isoformat(),
            "mutating": False,
            "result": "pass",
            "artifact_set_sha256": artifact_set_sha256([{
                "name": "wordpress",
                "digest": "sha256:" + "c" * 64,
                "sha256": "c" * 64,
            }]),
        },
        "gates": {
            "ci": "pass",
            "qa_acceptance": "pass",
            "security_review": "pass",
            "target_preflight": "pass",
            "backup_restore": "pass",
            "smoke_tests": "pass",
            "human_approval": "pass",
            "commercial_authorization": "pass",
        },
    }


class ReleaseGateTests(unittest.TestCase):
    def test_all_gates_only_make_packet_eligible_for_human_decision(self):
        result = validate(good_manifest(), now=NOW)
        self.assertEqual(result["decision"], "eligible-for-human-release-decision")
        self.assertEqual(result["blockers"], [])
        self.assertFalse(result["deployment_performed"])

    def test_dev_is_not_an_implicit_production_source(self):
        data = good_manifest()
        data["source"]["environment"] = "dev"
        with self.assertRaisesRegex(ValueError, "source-must-be-qa-commit"):
            validate(data, now=NOW)

    def test_mutable_tag_cannot_replace_immutable_digest(self):
        data = good_manifest()
        data["artifacts"][0]["digest"] = "latest"
        with self.assertRaisesRegex(ValueError, "mutable-or-invalid-artifact-digest"):
            validate(data, now=NOW)

    def test_each_release_gate_fails_closed(self):
        data = good_manifest()
        data["gates"]["qa_acceptance"] = "blocked"
        result = validate(data, now=NOW)
        self.assertEqual(result["decision"], "blocked")
        self.assertEqual(result["blockers"], ["gate-qa_acceptance"])

    def test_missing_human_and_commercial_authorization_are_blockers(self):
        data = good_manifest()
        data["gates"]["human_approval"] = "missing"
        data["gates"]["commercial_authorization"] = "missing"
        self.assertEqual(validate(data, now=NOW)["blockers"], [
            "gate-human_approval", "gate-commercial_authorization",
        ])

    def test_stale_restore_and_rollback_evidence_are_rejected(self):
        data = good_manifest()
        data["backup"]["restore_tested_at"] = (NOW - timedelta(days=2)).isoformat()
        with self.assertRaisesRegex(ValueError, "restore-test-evidence-stale"):
            validate(data, now=NOW)
        data = good_manifest()
        data["rollback"]["tested_at"] = (NOW - timedelta(days=2)).isoformat()
        with self.assertRaisesRegex(ValueError, "rollback-evidence-stale"):
            validate(data, now=NOW)

    def test_preflight_backup_rollback_and_smoke_are_bound_to_same_target(self):
        data = good_manifest()
        data["backup"]["target_ref_sha256"] = "a" * 64
        with self.assertRaisesRegex(ValueError, "backup-target-mismatch"):
            validate(data, now=NOW)
        data = good_manifest()
        data["rollback"]["target_ref_sha256"] = "a" * 64
        with self.assertRaisesRegex(ValueError, "rollback-target-mismatch"):
            validate(data, now=NOW)
        data = good_manifest()
        data["smoke"]["artifact_set_sha256"] = "a" * 64
        with self.assertRaisesRegex(ValueError, "smoke-artifact-set-mismatch"):
            validate(data, now=NOW)

    def test_mutating_smoke_and_stale_preflight_are_rejected(self):
        data = good_manifest()
        data["smoke"]["mutating"] = True
        with self.assertRaisesRegex(ValueError, "smoke-must-be-read-only"):
            validate(data, now=NOW)
        data = good_manifest()
        data["preflight"]["checked_at"] = (NOW - timedelta(days=2)).isoformat()
        with self.assertRaisesRegex(ValueError, "target-preflight-stale"):
            validate(data, now=NOW)

    def test_expired_or_overlong_approval_window_is_rejected(self):
        data = good_manifest()
        data["valid_until"] = (NOW - timedelta(seconds=1)).isoformat()
        with self.assertRaisesRegex(ValueError, "promotion-window-invalid"):
            validate(data, now=NOW)
        data = good_manifest()
        data["valid_until"] = (NOW + timedelta(days=2)).isoformat()
        with self.assertRaisesRegex(ValueError, "promotion-window-invalid"):
            validate(data, now=NOW)

    def test_duplicate_artifacts_and_extra_fields_are_rejected(self):
        data = good_manifest()
        data["artifacts"].append(copy.deepcopy(data["artifacts"][0]))
        with self.assertRaisesRegex(ValueError, "duplicate-artifact"):
            validate(data, now=NOW)
        data = good_manifest()
        data["artifacts"][0]["sha256"] = "d" * 64
        with self.assertRaisesRegex(ValueError, "artifact-digest-checksum-mismatch"):
            validate(data, now=NOW)
        data = good_manifest()
        data["artifacts"].append({
            "name": "wordpress",
            "digest": "sha256:" + "e" * 64,
            "sha256": "e" * 64,
        })
        with self.assertRaisesRegex(ValueError, "duplicate-artifact-name"):
            validate(data, now=NOW)
        data = good_manifest()
        data["source"]["region"] = "us-east-1"
        with self.assertRaisesRegex(ValueError, "invalid-source"):
            validate(data, now=NOW)


if __name__ == "__main__":
    unittest.main()
