#!/usr/bin/env python3
"""BCO-10a: structural direct-release contract; never executes or authorizes."""
from datetime import datetime, timedelta, timezone
import hashlib
import json

from bpr_release_gate import (
    COMMIT, SHA256, _opaque, _validate_release_evidence, artifact_set_sha256,
)
from bpr_provenance import CI_WORKFLOW, RECEIPT_SCHEMA, REPOSITORY
from bakata_ops_targets import ACCOUNT, REGION, DESTINATIONS, UNPROVISIONED

SCHEMA = "bakata-bco-direct-release-v1"
TARGETS = {target: d.managed_instance for target, d in DESTINATIONS.items()}
GATES = (
    "ci", "artifact_provenance", "security_review", "target_preflight",
    "backup_restore", "isolated_candidate_acceptance", "smoke_tests",
    "human_approval", "target_authorization", "rollback_readiness",
    "durable_lock", "legacy_route_reconciled",
)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=True).encode()).hexdigest()


def target_digest(target):
    if isinstance(target, str) and target in UNPROVISIONED:
        raise ValueError("target-not-provisioned")
    if not isinstance(target, str) or target not in TARGETS:
        raise ValueError("unsupported-direct-target")
    return digest({"account": ACCOUNT, "region": REGION,
                   "environment": target, "managed_instance": TARGETS[target]})


def route_requirements(target):
    """Planning metadata only; no QA receipt is required for production."""
    return {"schema": SCHEMA, "source_ref": "refs/heads/main",
            "target": target, "target_ref_sha256": target_digest(target),
            "qa_promotion_required": False, "required_gates": list(GATES),
            "execution_enabled": False}


def _positive(value):
    return type(value) is int and 0 < value < 10**16


def validate(manifest, *, ci, receipt, now=None):
    """Inputs are observations from the existing provenance verifier.

    This function checks their structural binding only. It does not authenticate
    caller-supplied dictionaries, read packet bytes, verify owner identity,
    inspect live target state or make any deployment eligible. Re-fetch
    authenticated evidence and verify bytes before future execution.
    """
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None or now.utcoffset() != timedelta(0):
        raise ValueError("clock-must-be-utc")
    if type(manifest) is not dict or set(manifest) != {
        "schema", "release_ref", "source", "target", "created_at", "valid_until",
        "artifacts", "preflight", "backup", "rollback", "smoke", "gates",
        "provenance", "candidate_acceptance",
    } or manifest["schema"] != SCHEMA:
        raise ValueError("invalid-direct-schema")
    _opaque(manifest["release_ref"], "invalid-release-ref")
    source = manifest["source"]
    if (type(source) is not dict or set(source) != {"ref", "commit"}
            or source["ref"] != "refs/heads/main" or not isinstance(source["commit"], str)
            or not COMMIT.fullmatch(source["commit"])):
        raise ValueError("source-must-be-main-commit")
    commit = source["commit"]
    target = manifest["target"]
    binding = target_digest(target)
    _validate_release_evidence(manifest, now)
    if manifest["preflight"]["target_ref_sha256"] != binding:
        raise ValueError("direct-target-binding-mismatch")
    # Current direct contract is for the first-party store artifact only.
    # Census and other components require their own installation contract.
    artifacts = manifest["artifacts"]
    if len(artifacts) != 1 or artifacts[0]["name"] != "store.zip":
        raise ValueError("unsupported-direct-artifact-set")
    if (type(ci) is not dict or ci.get("workflow") != CI_WORKFLOW
            or ci.get("source_commit") != commit
            or not all(_positive(ci.get(k)) for k in ("run_id", "run_attempt"))):
        raise ValueError("direct-ci-binding-mismatch")
    if (type(receipt) is not dict or receipt.get("schema") != RECEIPT_SCHEMA
            or receipt.get("decision") != "verified" or receipt.get("repository") != REPOSITORY
            or receipt.get("source_commit") != commit
            or receipt.get("ci_run_id") != ci["run_id"]
            or receipt.get("ci_run_attempt") != ci["run_attempt"]
            or receipt.get("artifact_sha256") != artifacts[0]["sha256"]
            or not isinstance(receipt.get("manifest_sha256"), str)
            or not SHA256.fullmatch(receipt["manifest_sha256"])
            or not all(_positive(receipt.get(k)) for k in
                       ("builder_run_id", "builder_run_attempt", "github_artifact_id",
                        "ci_run_id", "ci_run_attempt"))
            or receipt.get("deployment_authorized") is not False
            or receipt.get("deployment_performed") is not False):
        raise ValueError("direct-provenance-binding-mismatch")
    if manifest["provenance"] != {
        "ci_run_id": ci["run_id"], "ci_run_attempt": ci["run_attempt"],
        "receipt_sha256": digest(receipt),
    } or any(not _positive(manifest["provenance"].get(k)) for k in ("ci_run_id", "ci_run_attempt")):
        raise ValueError("direct-receipt-digest-mismatch")
    acceptance = manifest["candidate_acceptance"]
    # Pre-deploy candidate tests run in a disposable isolated environment,
    # using the exact artifact and target-compatible runtime, not live QA.
    if (type(acceptance) is not dict or set(acceptance) != {
        "mode", "target_ref_sha256", "artifact_set_sha256", "smoke_evidence_sha256"
    } or acceptance["mode"] != "isolated-candidate"
            or acceptance["target_ref_sha256"] != binding
            or acceptance["artifact_set_sha256"] != artifact_set_sha256(artifacts)
            or acceptance["smoke_evidence_sha256"] != manifest["smoke"]["sha256"]):
        raise ValueError("direct-candidate-acceptance-mismatch")
    gates = manifest["gates"]
    if type(gates) is not dict or set(gates) != set(GATES):
        raise ValueError("invalid-direct-gates")
    blockers = ["gate-" + name for name in GATES if gates[name] != "pass"]
    # Structural pass never turns into authorization, even if all strings say pass.
    blockers.append("direct-executor-not-implemented")
    if target == "qa":
        blockers.append("qa-paused-until-owner-alignment")
    return {"schema": "bakata-bco-direct-result-v1", "decision": "NO-GO",
            "commit": commit, "target": target, "target_ref_sha256": binding,
            "manifest_sha256": digest(manifest), "blockers": blockers,
            "structural_evidence_valid": True, "execution_enabled": False,
            "deployment_authorized": False, "deployment_performed": False}
