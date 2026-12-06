#!/usr/bin/env python3
import ast
import copy
from pathlib import Path
import unittest

from bpr_qa_consumer import (
    QA_FIXTURE_SCHEMA,
    validate_qa_fixture_evidence,
)
from bpr_qa_fixture_adapter import FixtureAdapterError, QaFixtureAdapter


class QaFixtureAdapterTests(unittest.TestCase):
    def make_adapter(self, *, fault="after-smoke", expected_candidate_sha256=None):
        return QaFixtureAdapter(
            fixture_id="qa-fixture-abcdef12",
            previous_application=b"previous immutable app fixture\n",
            candidate_application=b"candidate immutable app fixture\n",
            database=b"synthetic mariadb dump fixture\n",
            configuration=b"synthetic wp-config fixture\n",
            uploads=b"synthetic uploads fixture\n",
            expected_candidate_sha256=expected_candidate_sha256,
            fault=fault,
        )

    def test_end_to_end_fixture_runs_preflight_backup_restore_smoke_and_app_rollback(self):
        adapter = self.make_adapter()
        initial = adapter.observed_component_sha256

        evidence = adapter.rehearse()
        result = validate_qa_fixture_evidence(
            evidence,
            artifact_sha256=adapter.expected_candidate_sha256,
            target_ref_sha256=adapter.target_ref_sha256,
        )

        self.assertEqual(result["decision"], "fixture-contract-pass")
        self.assertEqual(evidence["schema"], QA_FIXTURE_SCHEMA)
        self.assertEqual(
            adapter.events,
            [
                "lock",
                "preflight",
                "backup",
                "isolated-restore",
                "deploy",
                "smoke",
                "rollback",
                "unlock",
            ],
        )
        self.assertEqual(adapter.observed_component_sha256, initial)
        self.assertTrue(evidence["backup"]["restore"]["isolated"])
        self.assertEqual(
            evidence["backup"]["restore"]["components"],
            {
                "application": "pass",
                "database": "pass",
                "configuration": "pass",
                "uploads": "pass",
            },
        )
        self.assertFalse(evidence["smoke"]["mutating"])
        self.assertFalse(evidence["rollback"]["database_restore_performed"])
        self.assertFalse(evidence["transaction"]["live_target_accessed"])
        self.assertFalse(evidence["transaction"]["live_deployment_performed"])
        self.assertFalse(adapter.live_target_accessed)
        self.assertFalse(adapter.database_restore_performed)
        self.assertEqual(adapter.rollback_attempts, 1)
        self.assertFalse(adapter.locked)

    def test_bad_configuration_fails_before_backup_or_deploy(self):
        adapter = self.make_adapter(fault="preflight-configuration")

        with self.assertRaisesRegex(
            FixtureAdapterError, "fixture-preflight-blocked"
        ):
            adapter.rehearse()

        self.assertEqual(adapter.events, ["lock", "preflight", "unlock"])
        self.assertEqual(adapter.observed_component_sha256["application"],
                         adapter.previous_sha256)
        self.assertEqual(adapter.rollback_attempts, 0)

    def test_failed_isolated_database_restore_blocks_before_deploy(self):
        adapter = self.make_adapter(fault="restore-database")
        initial = adapter.observed_component_sha256

        with self.assertRaisesRegex(
            FixtureAdapterError, "fixture-backup-restore-blocked"
        ):
            adapter.rehearse()

        self.assertEqual(adapter.events, [
            "lock", "preflight", "backup", "isolated-restore", "unlock",
        ])
        self.assertEqual(adapter.observed_component_sha256, initial)
        self.assertEqual(adapter.rollback_attempts, 0)
        self.assertFalse(adapter.database_restore_performed)

    def test_corrupt_candidate_digest_is_rejected_without_mutation(self):
        adapter = self.make_adapter(
            fault="corrupt-candidate",
            expected_candidate_sha256="0" * 64,
        )
        initial = adapter.observed_component_sha256

        with self.assertRaisesRegex(
            FixtureAdapterError, "fixture-candidate-digest-mismatch"
        ):
            adapter.rehearse()

        self.assertEqual(adapter.observed_component_sha256, initial)
        self.assertEqual(adapter.rollback_attempts, 0)
        self.assertFalse(adapter.locked)

    def test_deploy_connection_loss_rolls_back_application_once_and_preserves_db(self):
        adapter = self.make_adapter(fault="deploy-connection-loss")
        initial = adapter.observed_component_sha256

        with self.assertRaisesRegex(
            FixtureAdapterError, "fixture-operation-failed-rolled-back"
        ):
            adapter.rehearse()

        self.assertEqual(adapter.observed_component_sha256, initial)
        self.assertEqual(adapter.rollback_attempts, 1)
        self.assertEqual(adapter.events[-2:], ["rollback", "unlock"])
        self.assertFalse(adapter.database_restore_performed)

    def test_smoke_connection_loss_rolls_back_application_once(self):
        adapter = self.make_adapter(fault="smoke-connection-loss")
        initial = adapter.observed_component_sha256

        with self.assertRaisesRegex(
            FixtureAdapterError, "fixture-operation-failed-rolled-back"
        ):
            adapter.rehearse()

        self.assertEqual(adapter.observed_component_sha256, initial)
        self.assertEqual(adapter.rollback_attempts, 1)
        self.assertFalse(adapter.database_restore_performed)

    def test_database_drift_is_not_hidden_by_application_only_rollback(self):
        adapter = self.make_adapter(fault="database-drift")
        initial = adapter.observed_component_sha256

        with self.assertRaisesRegex(
            FixtureAdapterError, "fixture-rollback-unverified"
        ):
            adapter.rehearse()

        observed = adapter.observed_component_sha256
        self.assertEqual(observed["application"], initial["application"])
        self.assertNotEqual(observed["database"], initial["database"])
        self.assertEqual(adapter.rollback_attempts, 1)
        self.assertFalse(adapter.database_restore_performed)
        self.assertEqual(adapter.events[-2:], ["rollback", "unlock"])

    def test_ambiguous_rollback_is_not_retried_or_reported_as_success(self):
        adapter = self.make_adapter(fault="rollback-failure")

        with self.assertRaisesRegex(
            FixtureAdapterError, "fixture-rollback-failed"
        ):
            adapter.rehearse()

        self.assertEqual(adapter.rollback_attempts, 1)
        self.assertEqual(
            adapter.observed_component_sha256["application"],
            adapter.expected_candidate_sha256,
        )
        self.assertEqual(adapter.events[-2:], ["rollback", "unlock"])
        self.assertFalse(adapter.database_restore_performed)

    def test_fixture_identifier_is_required_and_cannot_name_live_qa(self):
        with self.assertRaisesRegex(FixtureAdapterError, "fixture-target-invalid"):
            QaFixtureAdapter(
                fixture_id="bakata-lightsail-qa",
                previous_application=b"previous",
                candidate_application=b"candidate",
                database=b"db",
                configuration=b"config",
                uploads=b"uploads",
            )

    def test_adapter_has_no_live_imports_or_workflow_wiring(self):
        root = Path(__file__).resolve().parents[1]
        adapter_path = root / "scripts" / "bpr_qa_fixture_adapter.py"
        tree = ast.parse(adapter_path.read_text(encoding="utf-8"))
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".", 1)[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".", 1)[0])
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                self.assertNotIn(node.func.id, {"open", "eval", "exec"})
        forbidden = {
            "boto3",
            "docker",
            "http",
            "paramiko",
            "pathlib",
            "requests",
            "socket",
            "subprocess",
            "urllib",
        }
        self.assertFalse(imported & forbidden)
        workflows = root / ".github" / "workflows"
        for workflow in workflows.glob("*.yml"):
            self.assertNotIn(
                "bpr_qa_fixture_adapter.py",
                workflow.read_text(encoding="utf-8"),
            )

    def test_fixture_evidence_rejects_live_or_database_restore_claims(self):
        adapter = self.make_adapter()
        evidence = adapter.rehearse()
        evidence = copy.deepcopy(evidence)
        evidence["transaction"]["live_target_accessed"] = True
        with self.assertRaisesRegex(
            ValueError, "qa-fixture-transaction-boundary-invalid"
        ):
            validate_qa_fixture_evidence(
                evidence,
                artifact_sha256=adapter.expected_candidate_sha256,
                target_ref_sha256=adapter.target_ref_sha256,
            )

        evidence = self.make_adapter().rehearse()
        evidence["transaction"]["database_restore_performed"] = True
        with self.assertRaisesRegex(
            ValueError, "qa-fixture-transaction-boundary-invalid"
        ):
            validate_qa_fixture_evidence(
                evidence,
                artifact_sha256=evidence["candidate_artifact_sha256"],
                target_ref_sha256=evidence["target_ref_sha256"],
            )

        evidence = self.make_adapter().rehearse()
        evidence["transaction"]["database_after_sha256"] = "0" * 64
        with self.assertRaisesRegex(
            ValueError, "qa-fixture-transaction-boundary-invalid"
        ):
            validate_qa_fixture_evidence(
                evidence,
                artifact_sha256=evidence["candidate_artifact_sha256"],
                target_ref_sha256=evidence["target_ref_sha256"],
            )


if __name__ == "__main__":
    unittest.main()
