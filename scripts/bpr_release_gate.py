#!/usr/bin/env python3
"""Fail-closed validator for immutable QA-to-production release manifests.

This module never deploys. It validates a human-reviewed promotion packet and
prints only gate names/reason codes; it does not read credentials or contact a
deployment target.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
import re
import sys
from pathlib import PurePosixPath

MAX_INPUT_BYTES = 128 * 1024
MAX_AGE = timedelta(hours=24)
REQUIRED_GATES = (
    "ci",
    "qa_acceptance",
    "security_review",
    "target_preflight",
    "backup_restore",
    "smoke_tests",
    "human_approval",
    "commercial_authorization",
)
SHA256 = re.compile(r"\A[0-9a-f]{64}\Z")
COMMIT = re.compile(r"\A[0-9a-f]{40}\Z")
OPAQUE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._:/-]{0,191}\Z")


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate-key")
        result[key] = value
    return result


def _utc(value, field):
    if not isinstance(value, str):
        raise ValueError("invalid-" + field)
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("invalid-" + field) from exc
    if parsed.tzinfo is None or parsed.utcoffset() != timedelta(0):
        raise ValueError("invalid-" + field)
    return parsed.astimezone(timezone.utc)


def _opaque(value, reason):
    if not isinstance(value, str) or not OPAQUE.fullmatch(value):
        raise ValueError(reason)
    return value


def _packet_ref(value, reason):
    value = _opaque(value, reason)
    path = PurePosixPath(value)
    if (
        "\\" in value
        or path.is_absolute()
        or any(part in {"", ".", ".."} for part in value.split("/"))
    ):
        raise ValueError(reason)
    return value


def artifact_set_sha256(artifacts):
    content = [
        {"name": row["name"], "digest": row["digest"], "sha256": row["sha256"]}
        for row in sorted(artifacts, key=lambda artifact: artifact["name"])
    ]
    return hashlib.sha256(
        json.dumps(content, sort_keys=True, separators=(",", ":")).encode("ascii")
    ).hexdigest()


def _validate_release_evidence(manifest, now):
    """Shared structural checks; does not grant execution authority."""
    created = _utc(manifest["created_at"], "created-at")
    until = _utc(manifest["valid_until"], "valid-until")
    if created > now or until <= now or until <= created or until - created > MAX_AGE:
        raise ValueError("promotion-window-invalid")
    if now - created > MAX_AGE:
        raise ValueError("promotion-approval-stale")

    artifacts = manifest["artifacts"]
    if not isinstance(artifacts, list) or not artifacts or len(artifacts) > 32:
        raise ValueError("invalid-artifacts")
    seen = set()
    seen_names = set()
    for artifact in artifacts:
        if not isinstance(artifact, dict) or set(artifact) != {"name", "digest", "sha256"}:
            raise ValueError("invalid-artifact-record")
        name = _opaque(artifact["name"], "invalid-artifact-name")
        digest = artifact["digest"]
        if not isinstance(digest, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
            raise ValueError("mutable-or-invalid-artifact-digest")
        if not isinstance(artifact["sha256"], str) or not SHA256.fullmatch(artifact["sha256"]):
            raise ValueError("invalid-artifact-sha256")
        if digest != "sha256:" + artifact["sha256"]:
            raise ValueError("artifact-digest-checksum-mismatch")
        if name in seen_names:
            raise ValueError("duplicate-artifact-name")
        identity = (name, digest)
        if identity in seen:
            raise ValueError("duplicate-artifact")
        seen.add(identity)
        seen_names.add(name)

    preflight = manifest["preflight"]
    if not isinstance(preflight, dict) or set(preflight) != {
        "target_ref_sha256", "evidence_ref", "evidence_sha256", "checked_at",
    }:
        raise ValueError("invalid-target-preflight")
    if not isinstance(preflight["target_ref_sha256"], str) or not SHA256.fullmatch(preflight["target_ref_sha256"]):
        raise ValueError("invalid-target-ref-digest")
    _packet_ref(preflight["evidence_ref"], "invalid-preflight-evidence-ref")
    if not isinstance(preflight["evidence_sha256"], str) or not SHA256.fullmatch(preflight["evidence_sha256"]):
        raise ValueError("invalid-preflight-evidence-sha256")
    preflight_time = _utc(preflight["checked_at"], "preflight-checked-at")
    if preflight_time > now or now - preflight_time > MAX_AGE:
        raise ValueError("target-preflight-stale")

    backup = manifest["backup"]
    if not isinstance(backup, dict) or set(backup) != {
        "restore_test_ref", "restore_test_sha256", "restore_tested_at",
        "target_ref_sha256",
    }:
        raise ValueError("invalid-backup")
    if backup["target_ref_sha256"] != preflight["target_ref_sha256"]:
        raise ValueError("backup-target-mismatch")
    _packet_ref(backup["restore_test_ref"], "invalid-restore-test-ref")
    if not isinstance(backup["restore_test_sha256"], str) or not SHA256.fullmatch(backup["restore_test_sha256"]):
        raise ValueError("invalid-restore-test-sha256")
    restore_time = _utc(backup["restore_tested_at"], "restore-tested-at")
    if restore_time > now or now - restore_time > MAX_AGE:
        raise ValueError("restore-test-evidence-stale")

    rollback = manifest["rollback"]
    if not isinstance(rollback, dict) or set(rollback) != {
        "artifact_name", "artifact_digest", "artifact_sha256", "procedure_ref",
        "tested_at", "evidence_ref", "evidence_sha256", "target_ref_sha256",
    }:
        raise ValueError("invalid-rollback")
    _opaque(rollback["artifact_name"], "invalid-rollback-artifact-name")
    if not isinstance(rollback["artifact_digest"], str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", rollback["artifact_digest"]):
        raise ValueError("invalid-rollback-digest")
    if (
        not isinstance(rollback["artifact_sha256"], str)
        or not SHA256.fullmatch(rollback["artifact_sha256"])
        or rollback["artifact_digest"] != "sha256:" + rollback["artifact_sha256"]
    ):
        raise ValueError("rollback-artifact-checksum-mismatch")
    if rollback["target_ref_sha256"] != preflight["target_ref_sha256"]:
        raise ValueError("rollback-target-mismatch")
    _opaque(rollback["procedure_ref"], "invalid-rollback-ref")
    _packet_ref(rollback["evidence_ref"], "invalid-rollback-evidence-ref")
    if not isinstance(rollback["evidence_sha256"], str) or not SHA256.fullmatch(rollback["evidence_sha256"]):
        raise ValueError("invalid-rollback-evidence-sha256")
    rollback_time = _utc(rollback["tested_at"], "rollback-tested-at")
    if rollback_time > now or now - rollback_time > MAX_AGE:
        raise ValueError("rollback-evidence-stale")

    smoke = manifest["smoke"]
    if not isinstance(smoke, dict) or set(smoke) != {
        "evidence_ref", "sha256", "completed_at", "mutating", "result",
        "artifact_set_sha256",
    }:
        raise ValueError("invalid-smoke-evidence")
    _packet_ref(smoke["evidence_ref"], "invalid-smoke-evidence-ref")
    if not isinstance(smoke["sha256"], str) or not SHA256.fullmatch(smoke["sha256"]):
        raise ValueError("invalid-smoke-evidence-sha256")
    if smoke["artifact_set_sha256"] != artifact_set_sha256(artifacts):
        raise ValueError("smoke-artifact-set-mismatch")
    if smoke["mutating"] is not False:
        raise ValueError("smoke-must-be-read-only")
    if smoke["result"] != "pass":
        raise ValueError("smoke-test-not-passing")
    smoke_time = _utc(smoke["completed_at"], "smoke-completed-at")
    if smoke_time > now or now - smoke_time > MAX_AGE:
        raise ValueError("smoke-evidence-stale")



def validate(manifest, *, now=None):
    """Return sanitized blockers. A passing result is not deployment approval."""
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None or now.utcoffset() != timedelta(0):
        raise ValueError("clock-must-be-utc")
    if not isinstance(manifest, dict) or set(manifest) != {
        "schema", "release_ref", "source", "target", "created_at",
        "valid_until", "artifacts", "preflight", "backup", "rollback",
        "smoke", "gates",
    }:
        raise ValueError("invalid-manifest-schema")
    if manifest["schema"] != "bakata-bpr-promotion-v2":
        raise ValueError("unsupported-schema")
    _opaque(manifest["release_ref"], "invalid-release-ref")

    source = manifest["source"]
    if not isinstance(source, dict) or set(source) != {"environment", "commit"}:
        raise ValueError("invalid-source")
    if source["environment"] != "qa" or not isinstance(source["commit"], str) or not COMMIT.fullmatch(source["commit"]):
        raise ValueError("source-must-be-qa-commit")

    if manifest["target"] != "production":
        raise ValueError("target-must-be-production")
    _validate_release_evidence(manifest, now)
    artifacts = manifest["artifacts"]
    backup = manifest["backup"]

    gates = manifest["gates"]
    if not isinstance(gates, dict) or set(gates) != set(REQUIRED_GATES):
        raise ValueError("invalid-release-gates")
    blockers = ["gate-" + name for name in REQUIRED_GATES if gates[name] != "pass"]
    return {
        "schema": "bakata-bpr-gate-result-v1",
        "decision": "blocked" if blockers else "eligible-for-human-release-decision",
        "blockers": blockers,
        "deployment_performed": False,
        "commit": source["commit"],
        "artifact_count": len(artifacts),
        "restore_test_ref": backup["restore_test_ref"],
        "manifest_sha256": hashlib.sha256(
            json.dumps(manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()
        ).hexdigest(),
    }


def main():
    raw = sys.stdin.buffer.read(MAX_INPUT_BYTES + 1)
    if not 0 < len(raw) <= MAX_INPUT_BYTES:
        print(json.dumps({"decision": "blocked", "blockers": ["invalid-input-size"]}))
        return 1
    try:
        manifest = json.loads(raw.decode("utf-8"), object_pairs_hook=_pairs)
        result = validate(manifest)
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError, TypeError, RecursionError):
        print(json.dumps({"decision": "blocked", "blockers": ["invalid-promotion-manifest"]}))
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0 if result["decision"] != "blocked" else 2


if __name__ == "__main__":
    raise SystemExit(main())
