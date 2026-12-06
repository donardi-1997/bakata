#!/usr/bin/env python3
"""In-memory QA-only adapter for exercising BPR gates with synthetic bytes.

This module has no filesystem, network, Docker, AWS, credential, or live-host
adapter. It is intentionally a fixture rehearsal, not a deployment mechanism.
"""
from __future__ import annotations

import hashlib
import json
import re

QA_FIXTURE_SCHEMA = "bakata-bpr-qa-fixture-acceptance-v2"
FIXTURE_ID = re.compile(r"\Aqa-fixture-[a-z0-9]{6,32}\Z")
SHA256 = re.compile(r"\A[0-9a-f]{64}\Z")
PREFLIGHT_CHECKS = frozenset({
    "identity",
    "configuration",
    "permissions",
    "resources",
    "services",
    "compatibility",
})
RESTORE_COMPONENTS = frozenset({
    "application",
    "database",
    "configuration",
    "uploads",
})
FAULTS = frozenset({
    "after-smoke",
    "preflight-configuration",
    "restore-database",
    "corrupt-candidate",
    "deploy-connection-loss",
    "smoke-connection-loss",
    "database-drift",
    "rollback-failure",
})
MAX_FIXTURE_BYTES = 2 * 1024 * 1024


class FixtureAdapterError(RuntimeError):
    """Sanitized failure from the in-memory fixture adapter."""


def _digest(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _canonical(value) -> bytes:
    return (
        json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n"
    ).encode("ascii")


def _component_hashes(state: dict[str, bytes]) -> dict[str, str]:
    return {name: _digest(content) for name, content in sorted(state.items())}


class QaFixtureAdapter:
    """Simulate preflight, isolated restore, smoke, and app-only rollback.

    The only accepted target is a synthetic fixture identifier. ``rehearse``
    always injects a post-smoke failure so that the app rollback path is
    exercised; it never leaves the candidate selected and never restores DB.
    """

    def __init__(
        self,
        *,
        fixture_id: str,
        previous_application: bytes,
        candidate_application: bytes,
        database: bytes,
        configuration: bytes,
        uploads: bytes,
        expected_candidate_sha256: str | None = None,
        fault: str = "after-smoke",
    ):
        if not isinstance(fixture_id, str) or not FIXTURE_ID.fullmatch(fixture_id):
            raise FixtureAdapterError("fixture-target-invalid")
        contents = {
            "application": previous_application,
            "database": database,
            "configuration": configuration,
            "uploads": uploads,
        }
        if any(
            not isinstance(value, bytes)
            or not 0 < len(value) <= MAX_FIXTURE_BYTES
            for value in (*contents.values(), candidate_application)
        ):
            raise FixtureAdapterError("fixture-bytes-invalid")
        candidate_sha = _digest(candidate_application)
        expected_candidate_sha256 = (
            candidate_sha
            if expected_candidate_sha256 is None
            else expected_candidate_sha256
        )
        if (
            not isinstance(expected_candidate_sha256, str)
            or not SHA256.fullmatch(expected_candidate_sha256)
            or _digest(previous_application) == expected_candidate_sha256
            or not isinstance(fault, str)
            or fault not in FAULTS
        ):
            raise FixtureAdapterError("fixture-release-or-fault-invalid")

        self.fixture_id = fixture_id
        self.target_ref_sha256 = _digest(
            ("bakata-bpr/" + fixture_id).encode("ascii")
        )
        self.previous_application = previous_application
        self.candidate_application = candidate_application
        self.expected_candidate_sha256 = expected_candidate_sha256
        self._initial_state = dict(contents)
        self._state = dict(contents)
        self._fault = fault
        self._used = False
        self.events: list[str] = []
        self.locked = False
        self.candidate_switch_simulated = False
        self.database_restore_performed = False
        self.live_target_accessed = False
        self.rollback_attempts = 0
        self._backup = None
        self._preflight = None
        self._restore = None
        self._smoke = None
        self._rollback = None

    @property
    def previous_sha256(self) -> str:
        return _digest(self.previous_application)

    @property
    def database_sha256(self) -> str:
        return _digest(self._initial_state["database"])

    @property
    def observed_component_sha256(self) -> dict[str, str]:
        return _component_hashes(self._state)

    def acquire_lock(self) -> None:
        if self.locked:
            raise FixtureAdapterError("fixture-lock-busy")
        self.locked = True
        self.events.append("lock")

    def release_lock(self) -> None:
        if self.locked:
            self.locked = False
            self.events.append("unlock")

    def preflight(self) -> dict:
        if not self.locked:
            raise FixtureAdapterError("fixture-lock-required")
        checks = {name: "pass" for name in PREFLIGHT_CHECKS}
        if self._fault == "preflight-configuration":
            checks["configuration"] = "fail"
        result = {
            "status": "pass" if all(v == "pass" for v in checks.values()) else "blocked",
            "target_ref_sha256": self.target_ref_sha256,
            "observed_fingerprint_sha256": _digest(self._state["application"]),
            "checks": checks,
        }
        self._preflight = result
        self.events.append("preflight")
        return result

    def create_backup_and_test_isolated_restore(self) -> dict:
        if not self.locked or self._preflight is None:
            raise FixtureAdapterError("fixture-preflight-required")
        snapshot = dict(self._state)
        hashes = _component_hashes(snapshot)
        snapshot_sha256 = _digest(_canonical(hashes))

        # Restore only into this separate in-memory copy, never into _state.
        isolated = dict(snapshot)
        if self._fault == "restore-database":
            isolated["database"] = b"corrupted isolated database fixture"
        component_checks = {
            name: (
                "pass"
                if _digest(isolated[name]) == hashes[name]
                else "fail"
            )
            for name in RESTORE_COMPONENTS
        }
        restore_status = (
            "pass" if all(v == "pass" for v in component_checks.values()) else "fail"
        )
        restore_evidence = {
            "schema": QA_FIXTURE_SCHEMA,
            "target_ref_sha256": self.target_ref_sha256,
            "backup_sha256": snapshot_sha256,
            "isolated": True,
            "components": component_checks,
        }
        self._restore = {
            "status": restore_status,
            "isolated": True,
            "target_ref_sha256": self.target_ref_sha256,
            "backup_sha256": snapshot_sha256,
            "evidence_sha256": _digest(_canonical(restore_evidence)),
            "components": component_checks,
        }
        self._backup = {
            "status": "pass" if restore_status == "pass" else "blocked",
            "target_ref_sha256": self.target_ref_sha256,
            "snapshot_sha256": snapshot_sha256,
            "pre_backup_fingerprint_sha256": hashes["application"],
            "restore": self._restore,
        }
        self.events.append("backup")
        self.events.append("isolated-restore")
        if self._state != snapshot:
            raise FixtureAdapterError("fixture-target-mutated-by-isolated-restore")
        return self._backup

    def deploy_candidate_in_memory(self) -> None:
        if self._backup is None or self._backup["status"] != "pass":
            raise FixtureAdapterError("fixture-backup-restore-required")
        self.events.append("deploy")
        if _digest(self.candidate_application) != self.expected_candidate_sha256:
            raise FixtureAdapterError("fixture-candidate-digest-mismatch")
        self._state["application"] = self.candidate_application
        self.candidate_switch_simulated = True
        if self._fault == "database-drift":
            self._state["database"] += b"\nfixture-only-drift"
            raise FixtureAdapterError("fixture-deploy-state-drift")
        if self._fault == "deploy-connection-loss":
            raise FixtureAdapterError("fixture-deploy-connection-lost")

    def read_only_smoke(self) -> dict:
        if not self.candidate_switch_simulated:
            raise FixtureAdapterError("fixture-candidate-not-selected")
        self.events.append("smoke")
        if self._fault == "smoke-connection-loss":
            raise FixtureAdapterError("fixture-smoke-connection-lost")
        checks = {
            "wordpress": (
                "pass"
                if _digest(self._state["application"])
                == self.expected_candidate_sha256
                else "fail"
            ),
            "woocommerce": (
                "pass"
                if self._state["configuration"] == self._initial_state["configuration"]
                else "fail"
            ),
            "mariadb": (
                "pass"
                if self._state["database"] == self._initial_state["database"]
                else "fail"
            ),
            "bakata_core": (
                "pass"
                if _digest(self._state["application"])
                == self.expected_candidate_sha256
                else "fail"
            ),
            "security": (
                "pass"
                if not self.live_target_accessed
                and not self.database_restore_performed
                else "fail"
            ),
        }
        self._smoke = {
            "result": "pass" if all(v == "pass" for v in checks.values()) else "fail",
            "mutating": False,
            "target_ref_sha256": self.target_ref_sha256,
            "artifact_sha256": self.expected_candidate_sha256,
            "candidate_fingerprint_sha256": self.expected_candidate_sha256,
            "observed_fingerprint_sha256": _digest(self._state["application"]),
            "checks": checks,
        }
        return self._smoke

    def rollback_application_only(self) -> dict:
        self.rollback_attempts += 1
        self.events.append("rollback")
        if self.rollback_attempts != 1:
            raise FixtureAdapterError("fixture-rollback-retry-refused")
        if self._fault == "rollback-failure":
            raise FixtureAdapterError("fixture-rollback-failed")
        self._state["application"] = self.previous_application
        checks = {
            "wordpress": (
                "pass"
                if _digest(self._state["application"]) == self.previous_sha256
                else "fail"
            ),
            "woocommerce": (
                "pass"
                if self._state["configuration"] == self._initial_state["configuration"]
                else "fail"
            ),
            "mariadb": (
                "pass"
                if self._state["database"] == self._initial_state["database"]
                else "fail"
            ),
            "bakata_core": (
                "pass"
                if _digest(self._state["application"]) == self.previous_sha256
                else "fail"
            ),
            "security": (
                "pass"
                if not self.live_target_accessed
                and not self.database_restore_performed
                else "fail"
            ),
        }
        self._rollback = {
            "result": "pass" if all(v == "pass" for v in checks.values()) else "fail",
            "scope": "application-only",
            "target_ref_sha256": self.target_ref_sha256,
            "artifact_sha256": self.previous_sha256,
            "observed_fingerprint_sha256": _digest(self._state["application"]),
            "database_restore_performed": False,
            "checks": checks,
        }
        return self._rollback

    def rehearse(self) -> dict:
        """Run candidate, read-only smoke, then one injected failure/rollback."""
        if self._used:
            raise FixtureAdapterError("fixture-adapter-single-use")
        self._used = True
        self.acquire_lock()
        try:
            self._preflight = self.preflight()
            if self._preflight["status"] != "pass":
                raise FixtureAdapterError("fixture-preflight-blocked")
            self._backup = self.create_backup_and_test_isolated_restore()
            if self._backup["status"] != "pass":
                raise FixtureAdapterError("fixture-backup-restore-blocked")
            try:
                self.deploy_candidate_in_memory()
                self._smoke = self.read_only_smoke()
                if self._smoke["result"] != "pass":
                    raise FixtureAdapterError("fixture-read-only-smoke-failed")
                if self._fault not in {"after-smoke", "rollback-failure"}:
                    raise FixtureAdapterError("fixture-injected-operation-failure")
                raise FixtureAdapterError("fixture-injected-post-smoke-failure")
            except FixtureAdapterError:
                if not self.candidate_switch_simulated:
                    raise
                self._rollback = self.rollback_application_only()
                if self._rollback["result"] != "pass":
                    raise FixtureAdapterError("fixture-rollback-unverified") from None
                if self._fault != "after-smoke":
                    raise FixtureAdapterError(
                        "fixture-operation-failed-rolled-back"
                    ) from None
                return self._build_evidence()
        finally:
            self.release_lock()

    def _build_evidence(self) -> dict:
        if any(
            item is None
            for item in (
                self._preflight,
                self._backup,
                self._restore,
                self._smoke,
                self._rollback,
            )
        ):
            raise FixtureAdapterError("fixture-evidence-incomplete")
        final_hashes = _component_hashes(self._state)
        initial_hashes = _component_hashes(self._initial_state)
        return {
            "schema": QA_FIXTURE_SCHEMA,
            "environment": "qa-fixture",
            "target_ref_sha256": self.target_ref_sha256,
            "candidate_artifact_sha256": self.expected_candidate_sha256,
            "previous_artifact_sha256": self.previous_sha256,
            "preflight": self._preflight,
            "backup": self._backup,
            "smoke": self._smoke,
            "rollback": self._rollback,
            "transaction": {
                "result": "fixture-rolled-back",
                "target_kind": "qa-fixture",
                "target_ref_sha256": self.target_ref_sha256,
                "candidate_switch_simulated": self.candidate_switch_simulated,
                "live_target_accessed": self.live_target_accessed,
                "deployment_authorized": False,
                "live_deployment_performed": False,
                "database_restore_performed": self.database_restore_performed,
                "initial_fingerprint_sha256": initial_hashes["application"],
                "observed_fingerprint_sha256": final_hashes["application"],
                "database_before_sha256": initial_hashes["database"],
                "database_after_sha256": final_hashes["database"],
            },
        }
