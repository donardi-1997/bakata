#!/usr/bin/env python3
import copy
from datetime import datetime, timedelta, timezone
import unittest

from bpr_release_gate import validate


NOW = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)


def good_manifest():
    return {
        "schema": "bakata-bpr-promotion-v1",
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
        "backup": {
            "snapshot_ref": "backup:qa:fixture-01",
            "sha256": "d" * 64,
            "verified_at": (NOW - timedelta(minutes=10)).isoformat(),
        },
        "rollback": {
            "artifact_digest": "sha256:" + "e" * 64,
            "procedure_ref": "runbook:bpr-rollback-v1",
            "tested_at": (NOW - timedelta(minutes=15)).isoformat(),
        },
        "gates": {
            "ci": "pass",
            "qa_acceptance": "pass",
            "security_review": "pass",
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
        data["backup"]["verified_at"] = (NOW - timedelta(days=2)).isoformat()
        with self.assertRaisesRegex(ValueError, "backup-evidence-stale"):
            validate(data, now=NOW)
        data = good_manifest()
        data["rollback"]["tested_at"] = (NOW - timedelta(days=2)).isoformat()
        with self.assertRaisesRegex(ValueError, "rollback-evidence-stale"):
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
