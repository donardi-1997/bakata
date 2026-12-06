#!/usr/bin/env python3
import hashlib
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from bpr_promotion import (
    PromotionError,
    build_plan,
    _cleanup_private_stage,
    execute_transaction,
    verify_packet_files,
)
from bpr_release_gate import artifact_set_sha256
from test_bpr_release_gate import (
    NOW,
    PREFLIGHT_EVIDENCE,
    RESTORE_EVIDENCE,
    ROLLBACK_EVIDENCE,
    SMOKE_EVIDENCE,
    good_manifest,
)


ARTIFACT_BYTES = b"immutable QA artifact fixture\n"
ROLLBACK_ARTIFACT_BYTES = b"previous immutable release fixture\n"


def write_packet(root: Path):
    (root / "artifacts").mkdir(parents=True, exist_ok=True)
    (root / "evidence").mkdir(parents=True, exist_ok=True)
    (root / "artifacts" / "wordpress").write_bytes(ARTIFACT_BYTES)
    (root / "artifacts" / "prior-wordpress").write_bytes(ROLLBACK_ARTIFACT_BYTES)
    evidence = {
        "preflight.json": PREFLIGHT_EVIDENCE,
        "restore.json": RESTORE_EVIDENCE,
        "rollback.json": ROLLBACK_EVIDENCE,
        "smoke.json": SMOKE_EVIDENCE,
    }
    for name, content in evidence.items():
        (root / "evidence" / name).write_bytes(content)
    manifest = good_manifest()
    artifact_sha = hashlib.sha256(ARTIFACT_BYTES).hexdigest()
    manifest["artifacts"][0]["sha256"] = artifact_sha
    manifest["artifacts"][0]["digest"] = "sha256:" + artifact_sha
    rollback_sha = hashlib.sha256(ROLLBACK_ARTIFACT_BYTES).hexdigest()
    manifest["rollback"]["artifact_sha256"] = rollback_sha
    manifest["rollback"]["artifact_digest"] = "sha256:" + rollback_sha
    manifest["smoke"]["artifact_set_sha256"] = artifact_set_sha256(
        manifest["artifacts"]
    )
    return manifest


def make_private_stage_root(packet_root: Path) -> Path:
    stage_root = packet_root.parent / "private-stage"
    stage_root.mkdir(exist_ok=True)
    stage_root.chmod(0o700)
    return stage_root


class FakeAdapter:
    target_ref_sha256 = "f" * 64

    def __init__(
        self, *, smoke_mutating=False, preflight_status="pass",
        preflight_checks=None, backup_restore_status="pass", smoke_checks=None,
        deploy_error=None, smoke_error=None, rollback_error=None,
        rollback_checks=None, mutate_preflight_input=False,
    ):
        self.events = []
        self.smoke_mutating = smoke_mutating
        self.preflight_status = preflight_status
        self.preflight_checks = preflight_checks or {}
        self.backup_restore_status = backup_restore_status
        self.smoke_checks = smoke_checks
        self.deploy_error = deploy_error
        self.smoke_error = smoke_error
        self.rollback_error = rollback_error
        self.rollback_checks = rollback_checks
        self.mutate_preflight_input = mutate_preflight_input
        self.rollback_attempts = 0
        self.application_state = "previous"

    def acquire_lock(self, release_ref):
        self.events.append(("lock", release_ref))
        return "fixture-lock"

    def preflight(self, manifest):
        self.events.append(("preflight",))
        if self.mutate_preflight_input:
            manifest["rollback"]["artifact_sha256"] = "0" * 64
        return {
            "status": self.preflight_status,
            "target_ref_sha256": self.target_ref_sha256,
            "checks": {
                name: self.preflight_checks.get(name, "pass")
                for name in (
                    "identity", "configuration", "permissions", "resources",
                    "services", "compatibility",
                )
            },
        }

    def create_backup(self, manifest):
        self.events.append(("backup",))
        return {
            "snapshot_ref": "backup:fixture:created-at-runtime",
            "sha256": "d" * 64,
            "target_ref_sha256": self.target_ref_sha256,
            "restore_status": self.backup_restore_status,
        }

    def deploy(self, files, expected_artifacts):
        for staged, expected in zip(files, expected_artifacts, strict=True):
            self.asserted_deploy_file(staged, expected)
        self.events.append(("deploy", len(files), len(expected_artifacts)))
        self.application_state = "partially-promoted"
        if self.deploy_error is not None:
            raise self.deploy_error

    @staticmethod
    def asserted_deploy_file(staged, expected):
        path = staged["path"]
        if (
            staged["name"] != expected["name"]
            or path.is_symlink()
            or path.stat().st_mode & 0o222
            or hashlib.sha256(path.read_bytes()).hexdigest() != expected["sha256"]
        ):
            raise AssertionError("Adapter did not receive the immutable staged artifact.")

    def read_only_smoke(self, manifest):
        self.events.append(("smoke",))
        if self.smoke_error is not None:
            raise self.smoke_error
        return {
            "result": "pass",
            "mutating": self.smoke_mutating,
            "target_ref_sha256": self.target_ref_sha256,
            "artifact_set_sha256": manifest["smoke"]["artifact_set_sha256"],
            "checks": self.smoke_checks or {
                name: "pass"
                for name in (
                    "wordpress", "woocommerce", "mariadb", "bakata_core",
                    "security",
                )
            },
        }

    def rollback(self, backup, rollback_manifest, files):
        self.rollback_attempts += 1
        if len(files) != 1 or files[0]["name"] != rollback_manifest["artifact_name"]:
            raise AssertionError("Rollback must receive the exact prior artifact.")
        self.asserted_deploy_file(
            files[0],
            {
                "name": rollback_manifest["artifact_name"],
                "sha256": rollback_manifest["artifact_sha256"],
            },
        )
        if self.rollback_error is not None:
            self.events.append(("rollback-failed", backup["snapshot_ref"]))
            raise self.rollback_error
        self.application_state = "previous"
        self.events.append(("rollback", backup["snapshot_ref"]))
        return {
            "result": "pass",
            "target_ref_sha256": self.target_ref_sha256,
            "artifact_sha256": rollback_manifest["artifact_sha256"],
            "checks": self.rollback_checks or {
                name: "pass"
                for name in (
                    "wordpress", "woocommerce", "mariadb", "bakata_core",
                    "security",
                )
            },
        }

    def release_lock(self, lock):
        self.events.append(("unlock", lock))


class PromotionPlanTests(unittest.TestCase):
    def assert_retained_reconciliation_stage(self, stage_root, error, manifest):
        reference = error.exception.reconciliation_ref
        self.assertIsInstance(reference, str)
        self.assertTrue(reference.startswith("bpr-promotion-"))
        self.assertEqual(Path(reference).name, reference)
        self.assertNotIn(reference, str(error.exception))
        retained = stage_root / reference
        self.assertTrue(retained.is_dir())
        expected = {
            artifact["name"]: artifact["sha256"]
            for artifact in manifest["artifacts"]
        }
        expected[manifest["rollback"]["artifact_name"]] = (
            manifest["rollback"]["artifact_sha256"]
        )
        self.assertEqual({path.name for path in retained.iterdir()}, set(expected))
        for name, digest in expected.items():
            path = retained / name
            self.assertFalse(path.is_symlink())
            self.assertFalse(path.stat().st_mode & 0o222)
            self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), digest)

    def test_cleanup_retries_readonly_file_with_owner_write_inside_stage(self):
        with tempfile.TemporaryDirectory() as temporary:
            stage = Path(temporary) / "bpr-promotion-fixture"
            stage.mkdir(mode=0o700)
            artifact = stage / "wordpress"
            artifact.write_bytes(ARTIFACT_BYTES)
            artifact.chmod(0o400)
            chmod_modes = []
            real_chmod = os.chmod

            def simulated_rmtree(path, *, onerror):
                failure = PermissionError("simulated read-only unlink failure")
                onerror(os.unlink, str(artifact), (PermissionError, failure, None))
                os.rmdir(path)

            def record_chmod(path, mode):
                chmod_modes.append(mode)
                real_chmod(path, mode)

            with patch("bpr_promotion.shutil.rmtree", side_effect=simulated_rmtree):
                with patch("bpr_promotion.os.chmod", side_effect=record_chmod):
                    _cleanup_private_stage(stage)

            self.assertEqual(len(chmod_modes), 1)
            self.assertTrue(chmod_modes[0] & 0o200)
            self.assertFalse(artifact.exists())
            self.assertFalse(stage.exists())

    @unittest.skipUnless(os.name == "nt", "Windows-specific read-only unlink behavior")
    def test_cleanup_removes_readonly_file_on_windows(self):
        with tempfile.TemporaryDirectory() as temporary:
            stage = Path(temporary) / "bpr-promotion-fixture"
            stage.mkdir()
            artifact = stage / "wordpress"
            artifact.write_bytes(ARTIFACT_BYTES)
            artifact.chmod(0o400)

            _cleanup_private_stage(stage)

            self.assertFalse(artifact.exists())
            self.assertFalse(stage.exists())

    def test_packet_hashes_are_verified_but_missing_target_blocks_execution(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "packet"
            manifest = write_packet(root)
            plan = build_plan(manifest, root, now=NOW)
        self.assertEqual(plan["decision"], "blocked")
        self.assertEqual(plan["verified_file_count"], 6)
        self.assertIn("production-destination-not-configured", plan["blockers"])
        self.assertIn("production-deployment-adapter-not-configured", plan["blockers"])
        self.assertFalse(plan["deployment_performed"])
        self.assertTrue(all(step["mode"] == "planned-only" for step in plan["steps"]))

    def test_cli_records_execution_request_as_blocked_without_deploying(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            repository = base / "repo"
            packet = repository / "releases" / "fixture"
            manifest = write_packet(packet)
            now = datetime.now(timezone.utc).replace(microsecond=0)
            manifest["created_at"] = (now - timedelta(minutes=5)).isoformat()
            manifest["valid_until"] = (now + timedelta(minutes=55)).isoformat()
            manifest["preflight"]["checked_at"] = (
                now - timedelta(minutes=8)
            ).isoformat()
            manifest["backup"]["restore_tested_at"] = (
                now - timedelta(minutes=9)
            ).isoformat()
            manifest["rollback"]["tested_at"] = (
                now - timedelta(minutes=15)
            ).isoformat()
            manifest["smoke"]["completed_at"] = (
                now - timedelta(minutes=7)
            ).isoformat()
            (packet / "manifest.json").write_text(
                json.dumps(manifest), encoding="utf-8"
            )
            output = base / "promotion-plan.json"
            result = subprocess.run(
                [
                    sys.executable,
                    str(Path(__file__).with_name("bpr_promotion.py")),
                    "--repository-root",
                    str(repository),
                    "--packet-path",
                    "releases/fixture",
                    "--output",
                    str(output),
                    "--request-execution",
                ],
                check=True,
                capture_output=True,
                text=True,
            )
            plan = json.loads(result.stdout)
            saved_plan = json.loads(output.read_text(encoding="utf-8"))
        self.assertEqual(plan, saved_plan)
        self.assertEqual(plan["decision"], "blocked")
        self.assertIn("execution-disabled-in-this-build", plan["blockers"])
        self.assertIn("production-destination-not-configured", plan["blockers"])
        self.assertFalse(plan["execution_enabled"])
        self.assertFalse(plan["deployment_performed"])

    def test_changed_artifact_or_evidence_fails_closed(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "packet"
            manifest = write_packet(root)
            (root / "artifacts" / "wordpress").write_bytes(b"changed\n")
            with self.assertRaisesRegex(ValueError, "artifact-content-mismatch"):
                verify_packet_files(manifest, root)

            write_packet(root)
            (root / "artifacts" / "prior-wordpress").write_bytes(b"changed\n")
            with self.assertRaisesRegex(
                ValueError, "rollback-artifact-content-mismatch"
            ):
                verify_packet_files(manifest, root)

            write_packet(root)
            (root / "evidence" / "smoke.json").write_bytes(b'{"mutating":true}\n')
            with self.assertRaisesRegex(ValueError, "evidence-content-mismatch"):
                verify_packet_files(manifest, root)

    def test_execution_is_disabled_without_explicit_injected_adapter_authority(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "packet"
            manifest = write_packet(root)
            adapter = FakeAdapter()
            with self.assertRaisesRegex(PromotionError, "execution-disabled"):
                execute_transaction(manifest, root, adapter, now=NOW)
        self.assertEqual(adapter.events, [])

    def test_execution_requires_private_staging_before_lock(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "packet"
            manifest = write_packet(root)
            adapter = FakeAdapter()
            with self.assertRaisesRegex(
                PromotionError, "private-staging-directory-not-configured"
            ):
                execute_transaction(
                    manifest, root, adapter, execution_enabled=True, now=NOW
                )
        self.assertEqual(adapter.events, [])

    def test_shared_or_packet_local_staging_is_rejected_before_lock(self):
        for inside_packet in (False, True):
            with self.subTest(inside_packet=inside_packet), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary) / "packet"
                manifest = write_packet(root)
                stage_root = (
                    root / "private-stage"
                    if inside_packet
                    else root.parent / "shared-stage"
                )
                stage_root.mkdir(mode=0o700)
                if not inside_packet:
                    stage_root.chmod(0o755)
                adapter = FakeAdapter()
                expected = (
                    "invalid-private-staging-directory"
                    if inside_packet
                    else "private-staging-permissions-invalid"
                )
                with self.assertRaisesRegex(PromotionError, expected):
                    execute_transaction(
                        manifest,
                        root,
                        adapter,
                        execution_enabled=True,
                        private_staging_root=stage_root,
                        now=NOW,
                    )
                self.assertEqual(adapter.events, [])

    def test_writable_staging_ancestor_is_rejected_before_lock(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "packet"
            manifest = write_packet(root)
            writable_parent = root.parent / "writable-parent"
            writable_parent.mkdir(mode=0o700)
            writable_parent.chmod(0o777)
            stage_root = writable_parent / "private-stage"
            stage_root.mkdir(mode=0o700)
            adapter = FakeAdapter()
            with self.assertRaisesRegex(
                PromotionError, "private-staging-ancestor-permissions-invalid"
            ):
                execute_transaction(
                    manifest,
                    root,
                    adapter,
                    execution_enabled=True,
                    private_staging_root=stage_root,
                    now=NOW,
                )
        self.assertEqual(adapter.events, [])

    def test_fixture_transaction_orders_preflight_backup_deploy_and_read_only_smoke(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "packet"
            manifest = write_packet(root)
            stage_root = make_private_stage_root(root)
            adapter = FakeAdapter()
            result = execute_transaction(
                manifest,
                root,
                adapter,
                execution_enabled=True,
                private_staging_root=stage_root,
                now=NOW,
            )
            self.assertEqual(list(stage_root.iterdir()), [])
        self.assertEqual(result["decision"], "completed")
        self.assertTrue(result["deployment_performed"])
        self.assertEqual(
            [event[0] for event in adapter.events],
            ["lock", "preflight", "backup", "deploy", "smoke", "unlock"],
        )

    def test_mutating_smoke_triggers_rollback_before_releasing_lock(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "packet"
            manifest = write_packet(root)
            adapter = FakeAdapter(smoke_mutating=True)
            with self.assertRaisesRegex(PromotionError, "promotion-failed-rolled-back"):
                execute_transaction(
                    manifest,
                    root,
                    adapter,
                    execution_enabled=True,
                    private_staging_root=make_private_stage_root(root),
                    now=NOW,
                )
        self.assertEqual(
            [event[0] for event in adapter.events],
            ["lock", "preflight", "backup", "deploy", "smoke", "rollback", "unlock"],
        )

    def test_connection_loss_after_partial_deploy_rolls_back_once(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "packet"
            manifest = write_packet(root)
            adapter = FakeAdapter(deploy_error=ConnectionError("fixture connection loss"))
            with self.assertRaisesRegex(
                PromotionError, "promotion-failed-rolled-back"
            ):
                execute_transaction(
                    manifest,
                    root,
                    adapter,
                    execution_enabled=True,
                    private_staging_root=make_private_stage_root(root),
                    now=NOW,
                )
        self.assertEqual(adapter.application_state, "previous")
        self.assertEqual(adapter.rollback_attempts, 1)
        self.assertEqual(
            [event[0] for event in adapter.events],
            ["lock", "preflight", "backup", "deploy", "rollback", "unlock"],
        )

    def test_interrupted_partial_deploy_attempts_one_rollback(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "packet"
            manifest = write_packet(root)
            adapter = FakeAdapter(deploy_error=KeyboardInterrupt())
            with self.assertRaisesRegex(
                PromotionError, "promotion-failed-rolled-back"
            ):
                execute_transaction(
                    manifest,
                    root,
                    adapter,
                    execution_enabled=True,
                    private_staging_root=make_private_stage_root(root),
                    now=NOW,
                )
        self.assertEqual(adapter.application_state, "previous")
        self.assertEqual(adapter.rollback_attempts, 1)
        self.assertEqual(
            [event[0] for event in adapter.events],
            ["lock", "preflight", "backup", "deploy", "rollback", "unlock"],
        )

    def test_lost_smoke_connection_rolls_back_exact_artifact_once(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "packet"
            manifest = write_packet(root)
            adapter = FakeAdapter(smoke_error=TimeoutError("fixture smoke timeout"))
            with self.assertRaisesRegex(
                PromotionError, "promotion-failed-rolled-back"
            ):
                execute_transaction(
                    manifest,
                    root,
                    adapter,
                    execution_enabled=True,
                    private_staging_root=make_private_stage_root(root),
                    now=NOW,
                )
        self.assertEqual(adapter.application_state, "previous")
        self.assertEqual(adapter.rollback_attempts, 1)
        self.assertEqual(
            [event[0] for event in adapter.events],
            ["lock", "preflight", "backup", "deploy", "smoke", "rollback", "unlock"],
        )

    def test_ambiguous_rollback_failure_is_not_retried(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "packet"
            manifest = write_packet(root)
            stage_root = make_private_stage_root(root)
            adapter = FakeAdapter(
                deploy_error=ConnectionError("fixture deploy connection loss"),
                rollback_error=TimeoutError("fixture rollback timeout"),
            )
            with self.assertRaisesRegex(
                PromotionError, "promotion-failed-rollback-failed-lock-retained"
            ) as failure:
                execute_transaction(
                    manifest,
                    root,
                    adapter,
                    execution_enabled=True,
                    private_staging_root=stage_root,
                    now=NOW,
                )
            self.assert_retained_reconciliation_stage(stage_root, failure, manifest)
        self.assertEqual(adapter.rollback_attempts, 1)
        self.assertEqual(adapter.application_state, "partially-promoted")
        self.assertEqual(
            [event[0] for event in adapter.events],
            ["lock", "preflight", "backup", "deploy", "rollback-failed"],
        )

    def test_failed_preflight_check_blocks_each_target_contract_gate(self):
        for check in (
            "identity", "configuration", "permissions", "resources", "services",
            "compatibility",
        ):
            with self.subTest(check=check), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary) / "packet"
                manifest = write_packet(root)
                adapter = FakeAdapter(preflight_checks={check: "fail"})
                with self.assertRaisesRegex(
                    PromotionError, "promotion-failed-before-deploy"
                ):
                    execute_transaction(
                        manifest,
                        root,
                        adapter,
                        execution_enabled=True,
                        private_staging_root=make_private_stage_root(root),
                        now=NOW,
                    )
                self.assertEqual(
                    [event[0] for event in adapter.events],
                    ["lock", "preflight", "unlock"],
                )

    def test_unrestorable_backup_blocks_before_partial_deployment(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "packet"
            manifest = write_packet(root)
            stage_root = make_private_stage_root(root)
            adapter = FakeAdapter(backup_restore_status="blocked")
            with self.assertRaisesRegex(
                PromotionError, "promotion-failed-before-deploy"
            ):
                execute_transaction(
                    manifest,
                    root,
                    adapter,
                    execution_enabled=True,
                    private_staging_root=stage_root,
                    now=NOW,
                )
            self.assertEqual(list(stage_root.iterdir()), [])
        self.assertEqual(adapter.application_state, "previous")
        self.assertEqual(
            [event[0] for event in adapter.events],
            ["lock", "preflight", "backup", "unlock"],
        )

    def test_incomplete_post_deploy_component_smoke_rolls_back(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "packet"
            manifest = write_packet(root)
            adapter = FakeAdapter(
                smoke_checks={
                    "wordpress": "pass",
                    "woocommerce": "pass",
                    "mariadb": "pass",
                    "bakata_core": "missing",
                    "security": "pass",
                }
            )
            with self.assertRaisesRegex(
                PromotionError, "promotion-failed-rolled-back"
            ):
                execute_transaction(
                    manifest,
                    root,
                    adapter,
                    execution_enabled=True,
                    private_staging_root=make_private_stage_root(root),
                    now=NOW,
                )
        self.assertEqual(adapter.application_state, "previous")
        self.assertEqual(adapter.rollback_attempts, 1)
        self.assertEqual(
            [event[0] for event in adapter.events],
            ["lock", "preflight", "backup", "deploy", "smoke", "rollback", "unlock"],
        )

    def test_unverified_rollback_keeps_release_lock_for_reconciliation(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "packet"
            manifest = write_packet(root)
            stage_root = make_private_stage_root(root)
            adapter = FakeAdapter(
                smoke_error=TimeoutError("fixture smoke timeout"),
                rollback_checks={"wordpress": "fail"},
            )
            with self.assertRaisesRegex(
                PromotionError, "promotion-failed-rollback-failed-lock-retained"
            ) as failure:
                execute_transaction(
                    manifest,
                    root,
                    adapter,
                    execution_enabled=True,
                    private_staging_root=stage_root,
                    now=NOW,
                )
            self.assert_retained_reconciliation_stage(stage_root, failure, manifest)
        self.assertEqual(adapter.rollback_attempts, 1)
        self.assertEqual(
            [event[0] for event in adapter.events],
            ["lock", "preflight", "backup", "deploy", "smoke", "rollback"],
        )

    def test_adapter_cannot_mutate_transaction_manifest(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "packet"
            manifest = write_packet(root)
            adapter = FakeAdapter(
                smoke_error=TimeoutError("fixture smoke timeout"),
                mutate_preflight_input=True,
            )
            with self.assertRaisesRegex(
                PromotionError, "promotion-failed-rolled-back"
            ):
                execute_transaction(
                    manifest,
                    root,
                    adapter,
                    execution_enabled=True,
                    private_staging_root=make_private_stage_root(root),
                    now=NOW,
                )
        self.assertEqual(adapter.application_state, "previous")
        self.assertEqual(adapter.rollback_attempts, 1)

    def test_failed_preflight_stops_before_backup_or_deploy(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "packet"
            manifest = write_packet(root)
            adapter = FakeAdapter(preflight_status="blocked")
            with self.assertRaisesRegex(PromotionError, "promotion-failed-before-deploy"):
                execute_transaction(
                    manifest,
                    root,
                    adapter,
                    execution_enabled=True,
                    private_staging_root=make_private_stage_root(root),
                    now=NOW,
                )
        self.assertEqual(
            [event[0] for event in adapter.events],
            ["lock", "preflight", "unlock"],
        )

    def test_adapter_target_must_match_preflight_evidence_before_lock(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "packet"
            manifest = write_packet(root)
            adapter = FakeAdapter()
            adapter.target_ref_sha256 = "a" * 64
            with self.assertRaisesRegex(PromotionError, "adapter-target-mismatch"):
                execute_transaction(
                    manifest,
                    root,
                    adapter,
                    execution_enabled=True,
                    private_staging_root=make_private_stage_root(root),
                    now=NOW,
                )
        self.assertEqual(adapter.events, [])

    def test_manual_workflow_is_dispatch_only_read_only_and_disabled_by_default(self):
        workflow = (
            Path(__file__).resolve().parents[1]
            / ".github"
            / "workflows"
            / "bpr-promotion.yml"
        ).read_text(encoding="utf-8")
        self.assertIn("workflow_dispatch:", workflow)
        self.assertNotRegex(workflow, r"(?m)^\s*(push|pull_request|schedule):")
        self.assertIn("default: false", workflow)
        self.assertIn("contents: read", workflow)
        self.assertNotIn("id-token: write", workflow)
        self.assertNotIn("environment: production", workflow)
        self.assertIn("scripts/bpr_promotion.py", workflow)

    def test_retired_dev_deploy_script_refuses_before_any_operation(self):
        script = Path(__file__).resolve().parents[1] / "scripts" / "deploy-dev.sh"
        result = subprocess.run(
            ["bash", str(script)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 78)
        self.assertEqual(result.stdout, "")
        self.assertEqual(
            result.stderr,
            "Legacy Dev deploy is retired; refusing to run.\n",
        )


if __name__ == "__main__":
    unittest.main()
