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
    execute_transaction as _execute_transaction,
    verify_packet_files,
)
from bpr_durable_lease import (
    DurableLeaseStore,
    LeaseReconciliationRequired,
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
PREVIOUS_FINGERPRINT = "e" * 64
RUN_REF = "github:actions/12345/attempt/1"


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
        backup_error=None, backup_fingerprint=PREVIOUS_FINGERPRINT,
        smoke_fingerprint=None, rollback_fingerprint=PREVIOUS_FINGERPRINT,
        preflight_fingerprint=PREVIOUS_FINGERPRINT, mutate_staged=False,
        release_lock_error=None,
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
        self.backup_error = backup_error
        self.backup_fingerprint = backup_fingerprint
        self.smoke_fingerprint = smoke_fingerprint
        self.rollback_fingerprint = rollback_fingerprint
        self.preflight_fingerprint = preflight_fingerprint
        self.mutate_staged = mutate_staged
        self.release_lock_error = release_lock_error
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
            "observed_fingerprint_sha256": self.preflight_fingerprint,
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
        if self.backup_error is not None:
            raise self.backup_error
        return {
            "snapshot_ref": "backup:fixture:created-at-runtime",
            "sha256": "d" * 64,
            "target_ref_sha256": self.target_ref_sha256,
            "restore_status": self.backup_restore_status,
            "pre_backup_fingerprint_sha256": self.backup_fingerprint,
        }

    def deploy(self, files, expected_artifacts):
        for staged, expected in zip(files, expected_artifacts, strict=True):
            self.asserted_deploy_file(staged, expected)
        self.events.append(("deploy", len(files), len(expected_artifacts)))
        self.application_state = "partially-promoted"
        if self.mutate_staged:
            path = files[0]["path"]
            path.chmod(0o600)
            path.write_bytes(b"tampered after staging\n")
            path.chmod(0o400)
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
            "observed_fingerprint_sha256": (
                self.smoke_fingerprint
                or manifest["smoke"]["artifact_set_sha256"]
            ),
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
            "observed_fingerprint_sha256": self.rollback_fingerprint,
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
        if self.release_lock_error is not None:
            raise self.release_lock_error


class FakeLeaseHandle:
    def __init__(self, store, generation, previous_fingerprint, candidate_fingerprint):
        self.store = store
        self.generation = generation
        self.previous_fingerprint = previous_fingerprint
        self.candidate_fingerprint = candidate_fingerprint
        self.phase = "claimed"
        self.closed = False

    def checkpoint(self, phase):
        allowed = {
            "claimed": {"preflight"},
            "preflight": {"backup"},
            "backup": {"deploy"},
            "deploy": {"smoke", "rollback"},
            "smoke": {"rollback"},
            "rollback": set(),
        }
        if phase not in allowed[self.phase]:
            raise AssertionError("invalid fixture lease transition")
        self.phase = phase
        self.store.state["phase"] = phase
        self.store.events.append(("checkpoint", phase))

    def finish(self, *, observed_fingerprint):
        if (
            observed_fingerprint == self.candidate_fingerprint
            and self.phase == "smoke"
        ):
            status = "completed"
        elif (
            observed_fingerprint == self.previous_fingerprint
            and self.phase == "rollback"
        ):
            status = "rolled-back"
        else:
            raise LeaseReconciliationRequired("lease-target-state-ambiguous")
        self.store.state.update({
            "status": status,
            "observed_fingerprint": observed_fingerprint,
        })
        self.store.events.append(("finish", status, observed_fingerprint))
        self.close()
        return {
            "generation": self.generation,
            "status": status,
        }

    def close(self):
        if not self.closed:
            self.closed = True
            self.store.events.append(("close",))


class FakeLeaseStore:
    def __init__(self, target_ref):
        self.target_ref = target_ref
        self.events = []
        self.state = None

    def inspect(self):
        return dict(self.state) if self.state is not None else None

    def acquire(
        self, *, release_ref, run_ref, previous_fingerprint, candidate_fingerprint
    ):
        if self.state is not None and self.state["status"] == "active":
            raise LeaseReconciliationRequired("lease-reconciliation-required")
        generation = 1 if self.state is None else self.state["generation"] + 1
        self.state = {
            "release_ref": release_ref,
            "run_ref": run_ref,
            "generation": generation,
            "status": "active",
            "phase": "claimed",
            "previous_fingerprint": previous_fingerprint,
            "candidate_fingerprint": candidate_fingerprint,
            "observed_fingerprint": None,
        }
        self.events.append(("acquire", run_ref))
        return FakeLeaseHandle(
            self, generation, previous_fingerprint, candidate_fingerprint
        )


def execute_fixture_transaction(manifest, packet_root, adapter, **kwargs):
    kwargs.setdefault("lease_store", FakeLeaseStore(adapter.target_ref_sha256))
    kwargs.setdefault("run_ref", RUN_REF)
    return _execute_transaction(manifest, packet_root, adapter, **kwargs)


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
                execute_fixture_transaction(manifest, root, adapter, now=NOW)
        self.assertEqual(adapter.events, [])

    def test_execution_requires_private_staging_before_lock(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "packet"
            manifest = write_packet(root)
            adapter = FakeAdapter()
            with self.assertRaisesRegex(
                PromotionError, "private-staging-directory-not-configured"
            ):
                execute_fixture_transaction(
                    manifest, root, adapter, execution_enabled=True, now=NOW
                )
        self.assertEqual(adapter.events, [])

    def test_execution_requires_target_scoped_durable_lease_before_lock(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "packet"
            manifest = write_packet(root)
            adapter = FakeAdapter()
            with self.assertRaisesRegex(
                PromotionError, "durable-lease-not-configured"
            ):
                execute_fixture_transaction(
                    manifest,
                    root,
                    adapter,
                    execution_enabled=True,
                    private_staging_root=make_private_stage_root(root),
                    lease_store=None,
                    run_ref=RUN_REF,
                    now=NOW,
                )
        self.assertEqual(adapter.events, [])

    def test_execution_rejects_lease_for_another_target_before_lock(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "packet"
            manifest = write_packet(root)
            adapter = FakeAdapter()
            with self.assertRaisesRegex(
                PromotionError, "durable-lease-target-mismatch"
            ):
                execute_fixture_transaction(
                    manifest,
                    root,
                    adapter,
                    execution_enabled=True,
                    private_staging_root=make_private_stage_root(root),
                    lease_store=FakeLeaseStore("a" * 64),
                    run_ref=RUN_REF,
                    now=NOW,
                )
        self.assertEqual(adapter.events, [])

    def test_execution_rejects_invalid_or_missing_attempt_reference_before_lock(self):
        for run_ref in (None, "../attempt", " ", "x" * 193):
            with self.subTest(run_ref=run_ref), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary) / "packet"
                manifest = write_packet(root)
                adapter = FakeAdapter()
                with self.assertRaisesRegex(
                    PromotionError, "durable-lease-configuration-invalid"
                ):
                    execute_fixture_transaction(
                        manifest,
                        root,
                        adapter,
                        execution_enabled=True,
                        private_staging_root=make_private_stage_root(root),
                        lease_store=FakeLeaseStore(adapter.target_ref_sha256),
                        run_ref=run_ref,
                        now=NOW,
                    )
                self.assertEqual(adapter.events, [])

    def test_existing_active_lease_blocks_before_backup_or_deploy(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "packet"
            manifest = write_packet(root)
            adapter = FakeAdapter()
            lease_store = FakeLeaseStore(adapter.target_ref_sha256)
            stale = lease_store.acquire(
                release_ref=manifest["release_ref"],
                run_ref="github:actions/previous/attempt/1",
                previous_fingerprint=PREVIOUS_FINGERPRINT,
                candidate_fingerprint=manifest["smoke"]["artifact_set_sha256"],
            )
            stale.close()
            with self.assertRaisesRegex(
                PromotionError, "durable-lease-reconciliation-required"
            ):
                execute_fixture_transaction(
                    manifest,
                    root,
                    adapter,
                    execution_enabled=True,
                    private_staging_root=make_private_stage_root(root),
                    lease_store=lease_store,
                    run_ref=RUN_REF,
                    now=NOW,
                )
        self.assertEqual(
            [event[0] for event in adapter.events],
            ["lock", "preflight", "unlock"],
        )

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
                    execute_fixture_transaction(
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
                execute_fixture_transaction(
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
            lease_store = FakeLeaseStore(adapter.target_ref_sha256)
            result = execute_fixture_transaction(
                manifest,
                root,
                adapter,
                execution_enabled=True,
                private_staging_root=stage_root,
                lease_store=lease_store,
                run_ref=RUN_REF,
                now=NOW,
            )
            self.assertEqual(list(stage_root.iterdir()), [])
        self.assertEqual(result["decision"], "completed")
        self.assertTrue(result["deployment_performed"])
        self.assertEqual(result["lease_generation"], 1)
        self.assertEqual(result["lease_status"], "completed")
        self.assertEqual(
            [event[0] for event in adapter.events],
            ["lock", "preflight", "backup", "deploy", "smoke", "unlock"],
        )
        self.assertEqual(
            [event[0] for event in lease_store.events],
            [
                "acquire", "checkpoint", "checkpoint", "checkpoint",
                "checkpoint", "finish", "close",
            ],
        )
        self.assertEqual(
            lease_store.state["observed_fingerprint"],
            manifest["smoke"]["artifact_set_sha256"],
        )

    def test_backup_must_attest_the_preflight_fingerprint_before_lease(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "packet"
            manifest = write_packet(root)
            adapter = FakeAdapter(backup_fingerprint="a" * 64)
            lease_store = FakeLeaseStore(adapter.target_ref_sha256)
            with self.assertRaisesRegex(
                PromotionError, "backup-verification-failed"
            ):
                execute_fixture_transaction(
                    manifest,
                    root,
                    adapter,
                    execution_enabled=True,
                    private_staging_root=make_private_stage_root(root),
                    lease_store=lease_store,
                    run_ref=RUN_REF,
                    now=NOW,
                )
        self.assertEqual(lease_store.events, [])
        self.assertEqual(
            [event[0] for event in adapter.events],
            ["lock", "preflight", "backup", "unlock"],
        )

    def test_release_lock_error_does_not_undo_verified_lease_completion(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "packet"
            manifest = write_packet(root)
            adapter = FakeAdapter(release_lock_error=OSError("fixture lock close"))
            lease_store = FakeLeaseStore(adapter.target_ref_sha256)
            with self.assertRaisesRegex(
                PromotionError, "release-lock-release-failed"
            ) as failure:
                execute_fixture_transaction(
                    manifest,
                    root,
                    adapter,
                    execution_enabled=True,
                    private_staging_root=make_private_stage_root(root),
                    lease_store=lease_store,
                    run_ref=RUN_REF,
                    now=NOW,
                )
        self.assertEqual(lease_store.state["status"], "completed")
        self.assertEqual(adapter.rollback_attempts, 0)
        self.assertEqual(
            failure.exception.cleanup_error,
            "release-lock-release-failed",
        )

    def test_cleanup_error_does_not_mask_verified_rollback_or_skip_unlock(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "packet"
            manifest = write_packet(root)
            adapter = FakeAdapter(
                deploy_error=ConnectionError("fixture deploy connection loss")
            )
            with patch(
                "bpr_promotion._cleanup_private_stage",
                side_effect=PermissionError("fixture cleanup failure"),
            ):
                with self.assertRaisesRegex(
                    PromotionError, "promotion-failed-rolled-back"
                ) as failure:
                    execute_fixture_transaction(
                        manifest,
                        root,
                        adapter,
                        execution_enabled=True,
                        private_staging_root=make_private_stage_root(root),
                        now=NOW,
                    )
        self.assertEqual(
            failure.exception.cleanup_error,
            "private-staging-cleanup-failed",
        )
        self.assertEqual(adapter.application_state, "previous")
        self.assertEqual(adapter.rollback_attempts, 1)
        self.assertEqual(adapter.events[-1][0], "unlock")

    def test_preflight_fingerprint_must_be_sha256_and_differ_from_candidate(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "packet"
            manifest = write_packet(root)
            adapter = FakeAdapter(preflight_fingerprint="not-a-sha")
            with self.assertRaisesRegex(
                PromotionError, "target-fingerprint-invalid"
            ):
                execute_fixture_transaction(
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

    @unittest.skipUnless(
        os.name == "posix" and hasattr(os, "getuid"),
        "durable lease integration uses POSIX flock and ownership checks",
    )
    def test_transaction_persists_verified_success_in_durable_journal(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "packet"
            manifest = write_packet(root)
            adapter = FakeAdapter()
            lease_root = Path(temporary) / "lease-state"
            lease_root.mkdir(mode=0o700)
            os.chmod(lease_root, 0o700)
            lease_store = DurableLeaseStore(
                lease_root,
                adapter.target_ref_sha256,
                required_uid=os.getuid(),
            )
            result = execute_fixture_transaction(
                manifest,
                root,
                adapter,
                execution_enabled=True,
                private_staging_root=make_private_stage_root(root),
                lease_store=lease_store,
                run_ref=RUN_REF,
                now=NOW,
            )
            journal = lease_store.inspect()
        self.assertEqual(result["lease_status"], "completed")
        self.assertEqual(result["lease_generation"], 1)
        self.assertEqual(journal["status"], "completed")
        self.assertEqual(
            journal["observed_fingerprint"],
            manifest["smoke"]["artifact_set_sha256"],
        )

    @unittest.skipUnless(
        os.name == "posix" and hasattr(os, "getuid"),
        "durable lease integration uses POSIX flock and ownership checks",
    )
    def test_ambiguous_rollback_keeps_durable_lease_and_readonly_stage(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "packet"
            manifest = write_packet(root)
            stage_root = make_private_stage_root(root)
            adapter = FakeAdapter(
                deploy_error=ConnectionError("fixture connection loss"),
                rollback_error=TimeoutError("fixture rollback timeout"),
            )
            lease_root = Path(temporary) / "lease-state"
            lease_root.mkdir(mode=0o700)
            os.chmod(lease_root, 0o700)
            lease_store = DurableLeaseStore(
                lease_root,
                adapter.target_ref_sha256,
                required_uid=os.getuid(),
            )
            with self.assertRaisesRegex(
                PromotionError, "promotion-failed-rollback-failed"
            ) as failure:
                execute_fixture_transaction(
                    manifest,
                    root,
                    adapter,
                    execution_enabled=True,
                    private_staging_root=stage_root,
                    lease_store=lease_store,
                    run_ref=RUN_REF,
                    now=NOW,
                )
            journal = lease_store.inspect()
            retained = stage_root / failure.exception.reconciliation_ref
            self.assertEqual(journal["status"], "active")
            self.assertEqual(journal["phase"], "rollback")
            self.assertNotIn("token_sha256", journal)
            self.assertTrue(retained.is_dir())
            self.assertTrue(
                all(path.stat().st_mode & 0o222 == 0 for path in retained.iterdir())
            )

            retry = FakeAdapter()
            with self.assertRaisesRegex(
                PromotionError, "durable-lease-reconciliation-required"
            ):
                execute_fixture_transaction(
                    manifest,
                    root,
                    retry,
                    execution_enabled=True,
                    private_staging_root=stage_root,
                    lease_store=lease_store,
                    run_ref="github:actions/12345/attempt/2",
                    now=NOW,
                )
            self.assertEqual(
                [event[0] for event in retry.events],
                ["lock", "preflight", "unlock"],
            )
            with self.assertRaises(LeaseReconciliationRequired):
                lease_store.reconcile(
                    observed_fingerprint="3" * 64,
                    operator_ref="operator:fixture",
                )
            reconciled = lease_store.reconcile(
                observed_fingerprint=manifest["smoke"]["artifact_set_sha256"],
                operator_ref="operator:fixture",
            )
            self.assertEqual(reconciled["status"], "reconciled-completed")
            _cleanup_private_stage(retained)

    def test_mutating_smoke_triggers_rollback_before_releasing_lock(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "packet"
            manifest = write_packet(root)
            adapter = FakeAdapter(smoke_mutating=True)
            with self.assertRaisesRegex(PromotionError, "promotion-failed-rolled-back"):
                execute_fixture_transaction(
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
                execute_fixture_transaction(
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

    def test_adapter_cannot_change_staged_artifact_and_report_success(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "packet"
            manifest = write_packet(root)
            adapter = FakeAdapter(mutate_staged=True)
            with self.assertRaisesRegex(
                PromotionError, "promotion-failed-rolled-back"
            ):
                execute_fixture_transaction(
                    manifest,
                    root,
                    adapter,
                    execution_enabled=True,
                    private_staging_root=make_private_stage_root(root),
                    now=NOW,
                )
        self.assertEqual(adapter.application_state, "previous")
        self.assertEqual(adapter.rollback_attempts, 1)

    def test_interrupted_partial_deploy_attempts_one_rollback(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "packet"
            manifest = write_packet(root)
            adapter = FakeAdapter(deploy_error=KeyboardInterrupt())
            with self.assertRaisesRegex(
                PromotionError, "promotion-failed-rolled-back"
            ):
                execute_fixture_transaction(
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
                execute_fixture_transaction(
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

    def test_wrong_smoke_fingerprint_triggers_rollback(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "packet"
            manifest = write_packet(root)
            adapter = FakeAdapter(smoke_fingerprint="9" * 64)
            lease_store = FakeLeaseStore(adapter.target_ref_sha256)
            with self.assertRaisesRegex(
                PromotionError, "promotion-failed-rolled-back"
            ):
                execute_fixture_transaction(
                    manifest,
                    root,
                    adapter,
                    execution_enabled=True,
                    private_staging_root=make_private_stage_root(root),
                    lease_store=lease_store,
                    run_ref=RUN_REF,
                    now=NOW,
                )
        self.assertEqual(adapter.application_state, "previous")
        self.assertEqual(
            lease_store.state["status"],
            "rolled-back",
        )

    def test_wrong_rollback_fingerprint_keeps_lease_active_for_reconciliation(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "packet"
            manifest = write_packet(root)
            stage_root = make_private_stage_root(root)
            adapter = FakeAdapter(
                smoke_error=TimeoutError("fixture smoke timeout"),
                rollback_fingerprint="9" * 64,
            )
            lease_store = FakeLeaseStore(adapter.target_ref_sha256)
            with self.assertRaisesRegex(
                PromotionError, "promotion-failed-rollback-failed"
            ) as failure:
                execute_fixture_transaction(
                    manifest,
                    root,
                    adapter,
                    execution_enabled=True,
                    private_staging_root=stage_root,
                    lease_store=lease_store,
                    run_ref=RUN_REF,
                    now=NOW,
                )
            self.assert_retained_reconciliation_stage(
                stage_root, failure, manifest
            )
        self.assertEqual(lease_store.state["status"], "active")
        self.assertEqual(lease_store.state["phase"], "rollback")
        self.assertEqual(adapter.rollback_attempts, 1)

    def test_ambiguous_rollback_failure_is_not_retried(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "packet"
            manifest = write_packet(root)
            stage_root = make_private_stage_root(root)
            adapter = FakeAdapter(
                deploy_error=ConnectionError("fixture deploy connection loss"),
                rollback_error=TimeoutError("fixture rollback timeout"),
            )
            lease_store = FakeLeaseStore(adapter.target_ref_sha256)
            with self.assertRaisesRegex(
                PromotionError, "promotion-failed-rollback-failed"
            ) as failure:
                execute_fixture_transaction(
                    manifest,
                    root,
                    adapter,
                    execution_enabled=True,
                    private_staging_root=stage_root,
                    lease_store=lease_store,
                    run_ref=RUN_REF,
                    now=NOW,
                )
            self.assert_retained_reconciliation_stage(stage_root, failure, manifest)
            self.assertEqual(lease_store.state["status"], "active")
            self.assertEqual(lease_store.state["phase"], "rollback")
        self.assertEqual(adapter.rollback_attempts, 1)
        self.assertEqual(adapter.application_state, "partially-promoted")
        self.assertEqual(
            [event[0] for event in adapter.events],
            ["lock", "preflight", "backup", "deploy", "rollback-failed", "unlock"],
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
                    PromotionError, "target-preflight-failed"
                ):
                    execute_fixture_transaction(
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
                PromotionError, "backup-verification-failed"
            ):
                execute_fixture_transaction(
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
                execute_fixture_transaction(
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

    def test_unverified_rollback_preserves_lease_and_releases_transient_lock(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "packet"
            manifest = write_packet(root)
            stage_root = make_private_stage_root(root)
            adapter = FakeAdapter(
                smoke_error=TimeoutError("fixture smoke timeout"),
                rollback_checks={"wordpress": "fail"},
            )
            lease_store = FakeLeaseStore(adapter.target_ref_sha256)
            with self.assertRaisesRegex(
                PromotionError, "promotion-failed-rollback-failed"
            ) as failure:
                execute_fixture_transaction(
                    manifest,
                    root,
                    adapter,
                    execution_enabled=True,
                    private_staging_root=stage_root,
                    lease_store=lease_store,
                    run_ref=RUN_REF,
                    now=NOW,
                )
            self.assert_retained_reconciliation_stage(stage_root, failure, manifest)
            self.assertEqual(lease_store.state["status"], "active")
            self.assertEqual(lease_store.state["phase"], "rollback")
        self.assertEqual(adapter.rollback_attempts, 1)
        self.assertEqual(
            [event[0] for event in adapter.events],
            ["lock", "preflight", "backup", "deploy", "smoke", "rollback", "unlock"],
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
                execute_fixture_transaction(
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
            with self.assertRaisesRegex(PromotionError, "target-preflight-failed"):
                execute_fixture_transaction(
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
                execute_fixture_transaction(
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

    def _assert_retired_shell_script(self, script: Path, message: str):
        source = script.read_text(encoding="utf-8")
        if os.name == "nt":
            exit_at = source.index("exit 78")
            shell_setup_at = source.index("set -euo pipefail")
            self.assertLess(exit_at, shell_setup_at)
            self.assertIn(f"echo '{message}' >&2", source[:exit_at])
            self.assertNotRegex(
                source[:exit_at],
                r"(?m)^\s*(?:install|cp|rm|systemctl|nginx|ufw|docker|git)\b",
            )
            return
        result = subprocess.run(
            ["bash", "-c", source],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 78)
        self.assertEqual(result.stdout, "")
        self.assertEqual(result.stderr, message + "\n")

    def test_retired_dev_deploy_script_refuses_before_any_operation(self):
        script = Path(__file__).resolve().parents[1] / "scripts" / "deploy-dev.sh"
        self._assert_retired_shell_script(
            script, "Legacy Dev deploy is retired; refusing to run."
        )

    def test_retired_dev_host_hardening_script_refuses_before_any_operation(self):
        script = (
            Path(__file__).resolve().parents[1]
            / "scripts"
            / "apply-host-hardening.sh"
        )
        self._assert_retired_shell_script(
            script, "Legacy Dev host hardening is retired; refusing to run."
        )


if __name__ == "__main__":
    unittest.main()
