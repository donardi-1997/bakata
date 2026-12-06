#!/usr/bin/env python3
import hashlib
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
import zipfile

from bpr_provenance import (
    HANDOFF_WORKFLOW,
    PROVENANCE_SCHEMA,
    RECEIPT_SCHEMA,
    REPOSITORY,
    ProvenanceError,
)
from bpr_qa_artifact import REQUIRED, build as build_release_artifact
from bpr_qa_consumer import (
    APPLICATION_CHECKS,
    HANDOFF_ARTIFACT,
    PREFLIGHT_CHECKS,
    QA_FIXTURE_SCHEMA,
    RESTORE_COMPONENTS,
    fetch_verified_handoff,
    validate_handoff_package,
    validate_qa_fixture_evidence,
    verify_from_api,
)
from bci_security import inspect_workflow


class FakeApi:
    def __init__(self, run, jobs, artifact, raw):
        self.run = run
        self.jobs = jobs
        self.artifact = artifact
        self.raw = raw

    def json(self, endpoint):
        if endpoint == f"actions/runs/{self.run['id']}":
            return self.run
        raise AssertionError(f"unexpected API endpoint: {endpoint}")

    def pages(self, endpoint, key):
        if endpoint == (
            f"actions/runs/{self.run['id']}/attempts/"
            f"{self.run['run_attempt']}/jobs"
        ):
            return self.jobs
        if endpoint == f"actions/runs/{self.run['id']}/artifacts":
            return [self.artifact]
        raise AssertionError(f"unexpected API list endpoint: {endpoint}")

    def download(self, endpoint):
        if endpoint == f"actions/artifacts/{self.artifact['id']}/zip":
            return self.raw
        raise AssertionError(f"unexpected download endpoint: {endpoint}")


class BprQaConsumerTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="bpr-qa-consumer-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.git("init", "-q")
        self.git("config", "user.name", "qa-consumer-fixture")
        self.git("config", "user.email", "qa-consumer@example.invalid")
        self.git("checkout", "-qb", "main")
        for name in REQUIRED:
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("first-party QA consumer fixture\n", encoding="utf-8")
        self.git("add", "-A")
        self.git("commit", "-qm", "QA consumer release fixture")
        self.source_commit = self.git("rev-parse", "HEAD")
        self.git("update-ref", "refs/remotes/origin/main", self.source_commit)

        self.handoff_run = {
            "id": 9201,
            "run_attempt": 2,
            "path": HANDOFF_WORKFLOW + "@refs/heads/main",
            "head_branch": "main",
            "head_sha": self.source_commit,
            "event": "workflow_run",
            "status": "completed",
            "conclusion": "success",
            "repository": {"full_name": REPOSITORY},
        }
        self.release_zip = self.root / "release.zip"
        self.release_report = build_release_artifact(
            self.repo, self.release_zip, self.source_commit
        )
        self.publisher_id = 7101
        self.publisher_attempt = 1
        self.ci_id = 6101
        self.ci_attempt = 3
        self.provenance = {
            "schema": PROVENANCE_SCHEMA,
            "repository": REPOSITORY,
            "builder": {
                "workflow": ".github/workflows/bpr-release-artifact.yml",
                "run_id": self.publisher_id,
                "run_attempt": self.publisher_attempt,
                "commit": self.source_commit,
            },
            "ci": {
                "workflow": ".github/workflows/ci.yml",
                "run_id": self.ci_id,
                "run_attempt": self.ci_attempt,
                "source_commit": self.source_commit,
            },
            "source_commit": self.source_commit,
            "artifact": {
                "name": "bakata-release.zip",
                "sha256": self.release_report["artifact_sha256"],
                "manifest_sha256": self.release_report["manifest_sha256"],
                "file_count": self.release_report["files"],
                "scope": "first-party-wordpress-code-only",
            },
        }
        self.receipt = {
            "schema": RECEIPT_SCHEMA,
            "decision": "verified",
            "repository": REPOSITORY,
            "source_commit": self.source_commit,
            "artifact_sha256": self.release_report["artifact_sha256"],
            "manifest_sha256": self.release_report["manifest_sha256"],
            "file_count": self.release_report["files"],
            "builder_run_id": self.publisher_id,
            "builder_run_attempt": self.publisher_attempt,
            "builder_commit": self.source_commit,
            "ci_run_id": self.ci_id,
            "ci_run_attempt": self.ci_attempt,
            "github_artifact_id": 8101,
            "github_artifact_name": (
                f"bpr-release-{self.source_commit}-"
                f"{self.publisher_id}-{self.publisher_attempt}"
            ),
            "github_artifact_sha256": "8" * 64,
            "deployment_authorized": False,
            "deployment_performed": False,
            "verifier": {
                "workflow": HANDOFF_WORKFLOW,
                "run_id": self.handoff_run["id"],
                "run_attempt": self.handoff_run["run_attempt"],
                "commit": self.source_commit,
            },
        }
        self.package = self.make_package()
        self.artifact_name = (
            f"bpr-verified-handoff-{self.handoff_run['id']}-"
            f"{self.handoff_run['run_attempt']}"
        )
        self.remote_artifact = {
            "id": 9901,
            "name": self.artifact_name,
            "expired": False,
            "size_in_bytes": len(self.package),
            "digest": "sha256:" + hashlib.sha256(self.package).hexdigest(),
            "workflow_run": {"id": self.handoff_run["id"]},
        }

    def git(self, *args):
        return subprocess.run(
            ["git", "-C", str(self.repo), *args],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    def make_package(self, *, provenance=None, receipt=None, release_bytes=None):
        provenance = provenance or self.provenance
        receipt = receipt or self.receipt
        release_bytes = (
            release_bytes
            if release_bytes is not None
            else self.release_zip.read_bytes()
        )
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_STORED) as archive:
            for name, content in (
                ("bakata-release.zip", release_bytes),
                (
                    "provenance.json",
                    json.dumps(
                        provenance, sort_keys=True, separators=(",", ":")
                    ).encode(),
                ),
                (
                    "verification-receipt.json",
                    json.dumps(receipt, sort_keys=True, separators=(",", ":")).encode(),
                ),
            ):
                info = zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0))
                info.create_system = 3
                info.external_attr = 0o100600 << 16
                archive.writestr(info, content)
        return output.getvalue()

    def verify_package(
        self,
        *,
        raw=None,
        run=None,
        artifact=None,
        handoff_main=True,
        source_main=True,
    ):
        return validate_handoff_package(
            self.package if raw is None else raw,
            repository=REPOSITORY,
            handoff_run=self.handoff_run if run is None else run,
            remote_artifact=(
                self.remote_artifact if artifact is None else artifact
            ),
            run_id=self.handoff_run["id"],
            run_attempt=self.handoff_run["run_attempt"],
            handoff_commit_is_main_ancestor=handoff_main,
            source_commit_is_main_ancestor=lambda _commit: source_main,
        )

    def artifact_for(self, raw):
        return dict(
            self.remote_artifact,
            size_in_bytes=len(raw),
            digest="sha256:" + hashlib.sha256(raw).hexdigest(),
        )

    def valid_fixture_evidence(self):
        target = "f" * 64
        previous_fingerprint = "e" * 64
        candidate_fingerprint = "d" * 64
        snapshot_sha = "c" * 64
        previous_artifact = "a" * 64
        return {
            "schema": QA_FIXTURE_SCHEMA,
            "environment": "qa-fixture",
            "target_ref_sha256": target,
            "candidate_artifact_sha256": self.release_report["artifact_sha256"],
            "previous_artifact_sha256": previous_artifact,
            "preflight": {
                "status": "pass",
                "target_ref_sha256": target,
                "observed_fingerprint_sha256": previous_fingerprint,
                "checks": {name: "pass" for name in PREFLIGHT_CHECKS},
            },
            "backup": {
                "status": "pass",
                "target_ref_sha256": target,
                "snapshot_sha256": snapshot_sha,
                "pre_backup_fingerprint_sha256": previous_fingerprint,
                "restore": {
                    "status": "pass",
                    "isolated": True,
                    "target_ref_sha256": target,
                    "backup_sha256": snapshot_sha,
                    "evidence_sha256": "b" * 64,
                    "components": {
                        name: "pass" for name in RESTORE_COMPONENTS
                    },
                },
            },
            "smoke": {
                "result": "pass",
                "mutating": False,
                "target_ref_sha256": target,
                "artifact_sha256": self.release_report["artifact_sha256"],
                "candidate_fingerprint_sha256": candidate_fingerprint,
                "observed_fingerprint_sha256": candidate_fingerprint,
                "checks": {name: "pass" for name in APPLICATION_CHECKS},
            },
            "rollback": {
                "result": "pass",
                "scope": "application-only",
                "target_ref_sha256": target,
                "artifact_sha256": previous_artifact,
                "observed_fingerprint_sha256": previous_fingerprint,
                "database_restore_performed": False,
                "checks": {name: "pass" for name in APPLICATION_CHECKS},
            },
            "transaction": {
                "result": "fixture-rolled-back",
                "target_kind": "qa-fixture",
                "target_ref_sha256": target,
                "candidate_switch_simulated": True,
                "live_target_accessed": False,
                "deployment_authorized": False,
                "live_deployment_performed": False,
                "database_restore_performed": False,
                "initial_fingerprint_sha256": previous_fingerprint,
                "observed_fingerprint_sha256": previous_fingerprint,
                "database_before_sha256": "9" * 64,
                "database_after_sha256": "9" * 64,
            },
        }

    def test_consumer_verifies_exact_successful_handoff_and_emits_blocked_plan(self):
        api = FakeApi(
            self.handoff_run,
            [{"name": "verify", "status": "completed", "conclusion": "success"}],
            self.remote_artifact,
            self.package,
        )
        output = self.root / "consumer-output"
        output.mkdir(mode=0o700)
        plan = verify_from_api(
            repository=REPOSITORY,
            handoff_run_id=self.handoff_run["id"],
            handoff_run_attempt=self.handoff_run["run_attempt"],
            consumer_run_id=9301,
            consumer_run_attempt=1,
            consumer_commit=self.source_commit,
            api=api,
            output_dir=output,
            repository_root=self.repo,
        )
        self.assertEqual(plan["decision"], "blocked")
        self.assertEqual(plan["release"]["artifact_sha256"], self.receipt["artifact_sha256"])
        self.assertIn("oc2-window-and-active-qa-approval-required", plan["blockers"])
        self.assertFalse(plan["deployment_authorized"])
        self.assertFalse(plan["deployment_performed"])
        self.assertEqual(
            json.loads((output / "qa-consumer-plan.json").read_text())["decision"],
            "blocked",
        )

    def test_shared_handoff_fetch_returns_the_exact_verified_release_bytes(self):
        api = FakeApi(
            self.handoff_run,
            [{"name": "verify", "status": "completed", "conclusion": "success"}],
            self.remote_artifact,
            self.package,
        )
        receipt, files, handoff = fetch_verified_handoff(
            repository=REPOSITORY,
            handoff_run_id=self.handoff_run["id"],
            handoff_run_attempt=self.handoff_run["run_attempt"],
            api=api,
            repository_root=self.repo,
        )

        self.assertEqual(files["bakata-release.zip"], self.release_zip.read_bytes())
        self.assertEqual(receipt["artifact_sha256"], self.release_report["artifact_sha256"])
        self.assertEqual(handoff["run_id"], self.handoff_run["id"])
        self.assertEqual(handoff["run_attempt"], self.handoff_run["run_attempt"])
        self.assertEqual(
            handoff["package_sha256"], hashlib.sha256(self.package).hexdigest()
        )

    def test_consumer_refuses_handoff_run_without_successful_verifier_job(self):
        api = FakeApi(
            self.handoff_run,
            [{"name": "verify", "status": "completed", "conclusion": "failure"}],
            self.remote_artifact,
            self.package,
        )
        output = self.root / "failed-verifier"
        output.mkdir(mode=0o700)
        with self.assertRaisesRegex(
            ProvenanceError, "qa-handoff-verifier-job-unsuccessful"
        ):
            verify_from_api(
                repository=REPOSITORY,
                handoff_run_id=self.handoff_run["id"],
                handoff_run_attempt=self.handoff_run["run_attempt"],
                consumer_run_id=9301,
                consumer_run_attempt=1,
                consumer_commit=self.source_commit,
                api=api,
                output_dir=output,
                repository_root=self.repo,
            )

    def test_qa_consumer_workflow_is_readonly_environment_gated_and_plan_only(self):
        workflow = (
            Path(__file__).resolve().parents[1]
            / ".github"
            / "workflows"
            / "bpr-qa-consumer.yml"
        )
        source = workflow.read_text(encoding="utf-8")
        self.assertIn("workflow_run:", source)
        self.assertIn('workflows: ["BPR verify release handoff"]', source)
        self.assertIn("environment: bpr-qa-review", source)
        self.assertIn("permissions:\n  actions: read\n  contents: read", source)
        self.assertNotIn("id-token: write", source)
        self.assertNotIn("aws-actions/", source)
        self.assertIn("blocked QA plan", source)
        self.assertEqual(
            inspect_workflow("bpr-qa-consumer.yml", source, {}),
            [],
        )

    def test_package_binds_run_attempt_receipt_provenance_and_exact_bytes(self):
        receipt, files = self.verify_package()
        self.assertEqual(receipt["verifier"]["run_id"], self.handoff_run["id"])
        self.assertEqual(
            hashlib.sha256(files["bakata-release.zip"]).hexdigest(),
            self.release_report["artifact_sha256"],
        )
        self.assertEqual(
            self.remote_artifact["name"],
            f"bpr-verified-handoff-{receipt['verifier']['run_id']}-"
            f"{receipt['verifier']['run_attempt']}",
        )
        self.assertIsNotNone(HANDOFF_ARTIFACT.fullmatch(self.remote_artifact["name"]))

    def test_consumer_rejects_wrong_workflow_attempt_branch_or_repository(self):
        wrong_event = dict(self.handoff_run, event="workflow_dispatch")
        with self.assertRaisesRegex(ProvenanceError, "handoff-event-invalid"):
            self.verify_package(run=wrong_event)
        wrong_attempt = dict(self.remote_artifact, name="bpr-verified-handoff-9201-1")
        with self.assertRaisesRegex(
            ProvenanceError, "qa-handoff-artifact-run-mismatch"
        ):
            self.verify_package(artifact=wrong_attempt)
        wrong_repo = dict(
            self.handoff_run, repository={"full_name": "attacker/repo"}
        )
        with self.assertRaisesRegex(
            ProvenanceError, "workflow-run-repository-mismatch"
        ):
            self.verify_package(run=wrong_repo)
        with self.assertRaisesRegex(
            ProvenanceError, "qa-handoff-commit-not-on-main"
        ):
            self.verify_package(handoff_main=False)
        with self.assertRaisesRegex(
            ProvenanceError, "qa-handoff-run-binding-mismatch"
        ):
            self.verify_package(source_main=False)

    def test_consumer_rejects_expired_digest_size_and_artifact_run_drift(self):
        for artifact, reason in (
            (dict(self.remote_artifact, expired=True), "qa-handoff-artifact-run-mismatch"),
            (
                dict(self.remote_artifact, digest="sha256:" + "0" * 64),
                "qa-handoff-artifact-digest-mismatch",
            ),
            (
                dict(self.remote_artifact, size_in_bytes=len(self.package) + 1),
                "qa-handoff-artifact-size-mismatch",
            ),
            (
                dict(
                    self.remote_artifact,
                    workflow_run={"id": self.handoff_run["id"] + 1},
                ),
                "qa-handoff-artifact-run-mismatch",
            ),
        ):
            with self.subTest(reason=reason):
                with self.assertRaisesRegex(ProvenanceError, reason):
                    self.verify_package(artifact=artifact)

    def test_consumer_rejects_receipt_tamper_release_corruption_and_traversal(self):
        changed_receipt = dict(self.receipt)
        changed_receipt["verifier"] = dict(
            changed_receipt["verifier"], run_attempt=1
        )
        tampered = self.make_package(receipt=changed_receipt)
        with self.assertRaisesRegex(
            ProvenanceError, "qa-handoff-run-binding-mismatch"
        ):
            self.verify_package(raw=tampered, artifact=self.artifact_for(tampered))
        corrupt = self.make_package(
            release_bytes=self.release_zip.read_bytes() + b"corrupt"
        )
        with self.assertRaisesRegex(ProvenanceError, "qa-release-digest-mismatch"):
            self.verify_package(raw=corrupt, artifact=self.artifact_for(corrupt))

        traversal = io.BytesIO()
        with zipfile.ZipFile(traversal, "w") as archive:
            archive.writestr("../escape", b"bad")
        with self.assertRaisesRegex(ProvenanceError, "qa-handoff-members-invalid"):
            raw = traversal.getvalue()
            self.verify_package(raw=raw, artifact=self.artifact_for(raw))

    def test_qa_fixture_contract_accepts_only_synthetic_readonly_gates(self):
        evidence = self.valid_fixture_evidence()
        result = validate_qa_fixture_evidence(
            evidence,
            artifact_sha256=self.release_report["artifact_sha256"],
            target_ref_sha256=evidence["target_ref_sha256"],
        )
        self.assertEqual(result["decision"], "fixture-contract-pass")
        self.assertTrue(result["isolated_restore_verified"])
        self.assertTrue(result["read_only_smoke_verified"])
        self.assertTrue(result["application_rollback_verified"])
        self.assertTrue(result["fixture_transaction_verified"])
        self.assertFalse(result["live_target_accessed"])
        self.assertFalse(result["database_restore_performed"])
        self.assertFalse(result["deployment_authorized"])

    def test_qa_fixture_contract_rejects_each_preflight_dimension_and_target_drift(self):
        for check in PREFLIGHT_CHECKS:
            evidence = self.valid_fixture_evidence()
            evidence["preflight"]["checks"][check] = "fail"
            with self.subTest(check=check):
                with self.assertRaisesRegex(
                    ProvenanceError, "qa-fixture-preflight-failed"
                ):
                    validate_qa_fixture_evidence(
                        evidence,
                        artifact_sha256=self.release_report["artifact_sha256"],
                        target_ref_sha256=evidence["target_ref_sha256"],
                    )
        evidence = self.valid_fixture_evidence()
        with self.assertRaisesRegex(ProvenanceError, "qa-fixture-identity-invalid"):
            validate_qa_fixture_evidence(
                evidence,
                artifact_sha256=self.release_report["artifact_sha256"],
                target_ref_sha256="0" * 64,
            )

    def test_qa_fixture_contract_rejects_backup_drift_and_nonisolated_restore(self):
        evidence = self.valid_fixture_evidence()
        evidence["backup"]["pre_backup_fingerprint_sha256"] = "0" * 64
        with self.assertRaisesRegex(ProvenanceError, "qa-fixture-backup-failed"):
            validate_qa_fixture_evidence(
                evidence,
                artifact_sha256=self.release_report["artifact_sha256"],
                target_ref_sha256=evidence["target_ref_sha256"],
            )
        evidence = self.valid_fixture_evidence()
        evidence["backup"]["restore"]["isolated"] = False
        with self.assertRaisesRegex(
            ProvenanceError, "qa-fixture-isolated-restore-failed"
        ):
            validate_qa_fixture_evidence(
                evidence,
                artifact_sha256=self.release_report["artifact_sha256"],
                target_ref_sha256=evidence["target_ref_sha256"],
            )
        evidence = self.valid_fixture_evidence()
        evidence["backup"]["restore"]["components"].pop("database")
        with self.assertRaisesRegex(
            ProvenanceError, "qa-fixture-isolated-restore-failed"
        ):
            validate_qa_fixture_evidence(
                evidence,
                artifact_sha256=self.release_report["artifact_sha256"],
                target_ref_sha256=evidence["target_ref_sha256"],
            )

    def test_qa_fixture_contract_rejects_mutating_or_incomplete_smoke(self):
        evidence = self.valid_fixture_evidence()
        evidence["smoke"]["mutating"] = True
        with self.assertRaisesRegex(
            ProvenanceError, "qa-fixture-read-only-smoke-failed"
        ):
            validate_qa_fixture_evidence(
                evidence,
                artifact_sha256=self.release_report["artifact_sha256"],
                target_ref_sha256=evidence["target_ref_sha256"],
            )
        evidence = self.valid_fixture_evidence()
        evidence["smoke"]["checks"].pop("mariadb")
        with self.assertRaisesRegex(
            ProvenanceError, "qa-fixture-read-only-smoke-failed"
        ):
            validate_qa_fixture_evidence(
                evidence,
                artifact_sha256=self.release_report["artifact_sha256"],
                target_ref_sha256=evidence["target_ref_sha256"],
            )
        evidence = self.valid_fixture_evidence()
        evidence["smoke"]["artifact_sha256"] = "0" * 64
        with self.assertRaisesRegex(
            ProvenanceError, "qa-fixture-read-only-smoke-failed"
        ):
            validate_qa_fixture_evidence(
                evidence,
                artifact_sha256=self.release_report["artifact_sha256"],
                target_ref_sha256=evidence["target_ref_sha256"],
            )

    def test_qa_fixture_contract_rejects_database_restore_or_bad_app_rollback(self):
        evidence = self.valid_fixture_evidence()
        evidence["rollback"]["database_restore_performed"] = True
        with self.assertRaisesRegex(
            ProvenanceError, "qa-fixture-application-rollback-failed"
        ):
            validate_qa_fixture_evidence(
                evidence,
                artifact_sha256=self.release_report["artifact_sha256"],
                target_ref_sha256=evidence["target_ref_sha256"],
            )
        evidence = self.valid_fixture_evidence()
        evidence["rollback"]["artifact_sha256"] = "0" * 64
        with self.assertRaisesRegex(
            ProvenanceError, "qa-fixture-application-rollback-failed"
        ):
            validate_qa_fixture_evidence(
                evidence,
                artifact_sha256=self.release_report["artifact_sha256"],
                target_ref_sha256=evidence["target_ref_sha256"],
            )


if __name__ == "__main__":
    unittest.main()
