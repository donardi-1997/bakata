#!/usr/bin/env python3
"""Read-only QA handoff verification and fail-closed fixture acceptance contract.

This consumer validates the exact successful BPR handoff run and emits a blocked
QA plan. Its shared fetch primitive is also used by a separate local disposable
rehearsal; this module has no QA host adapter, OIDC grant, or deploy path.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess
import tempfile
import zipfile
import zlib

from bpr_provenance import (
    HANDOFF_WORKFLOW,
    MAX_API_BYTES,
    MAX_BUNDLE_BYTES,
    MAX_PROVENANCE_BYTES,
    RECEIPT_SCHEMA,
    COMMIT,
    SHA256,
    GitHubApi,
    ProvenanceError,
    _json_bytes,
    _positive_int,
    _unique_pairs,
    _validate_provenance,
    _validate_repo,
    _validate_run_identity,
    _write_exclusive,
    checkout_head,
    is_main_ancestor,
)
from bpr_qa_artifact import inspect as inspect_release_artifact

REPOSITORY = "donardi-1997/bakata"
QA_CONSUMER_WORKFLOW = ".github/workflows/bpr-qa-consumer.yml"
QA_PLAN_SCHEMA = "bakata-bpr-qa-consumer-plan-v1"
QA_FIXTURE_SCHEMA = "bakata-bpr-qa-fixture-acceptance-v2"
PACKAGE_MEMBERS = {
    "bakata-release.zip": 20 * 1024 * 1024,
    "provenance.json": MAX_PROVENANCE_BYTES,
    "verification-receipt.json": MAX_API_BYTES,
}
HANDOFF_ARTIFACT = re.compile(
    r"\Abpr-verified-handoff-([1-9][0-9]*)-([1-9][0-9]*)\Z"
)
PREFLIGHT_CHECKS = frozenset({
    "identity",
    "configuration",
    "permissions",
    "resources",
    "services",
    "compatibility",
})
APPLICATION_CHECKS = frozenset({
    "wordpress",
    "woocommerce",
    "mariadb",
    "bakata_core",
    "security",
})
RESTORE_COMPONENTS = frozenset({
    "application",
    "database",
    "configuration",
    "uploads",
})


def _sha(value) -> bool:
    return isinstance(value, str) and bool(SHA256.fullmatch(value))


def _read_package(raw: bytes) -> dict[str, bytes]:
    if not isinstance(raw, bytes) or not 0 < len(raw) <= MAX_BUNDLE_BYTES:
        raise ProvenanceError("qa-handoff-size-invalid")
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            infos = archive.infolist()
            names = [item.filename for item in infos]
            if len(infos) != len(PACKAGE_MEMBERS) or set(names) != set(
                PACKAGE_MEMBERS
            ) or len(names) != len(set(names)):
                raise ProvenanceError("qa-handoff-members-invalid")
            files = {}
            total = 0
            for info in infos:
                path = PurePosixPath(info.filename)
                mode = info.external_attr >> 16
                if (
                    info.filename not in PACKAGE_MEMBERS
                    or info.orig_filename != info.filename
                    or path.is_absolute()
                    or "\\" in info.filename
                    or any(part in {"", ".", ".."} for part in path.parts)
                    or info.is_dir()
                    or (mode and not stat.S_ISREG(mode))
                    or info.flag_bits & 1
                    or not 0 < info.file_size <= PACKAGE_MEMBERS[info.filename]
                ):
                    raise ProvenanceError("qa-handoff-member-unsafe")
                total += info.file_size
                if total > sum(PACKAGE_MEMBERS.values()):
                    raise ProvenanceError("qa-handoff-content-too-large")
                files[info.filename] = archive.read(info)
            return files
    except ProvenanceError:
        raise
    except (
        OSError,
        ValueError,
        EOFError,
        NotImplementedError,
        RuntimeError,
        zipfile.BadZipFile,
        zlib.error,
    ):
        raise ProvenanceError("qa-handoff-archive-invalid") from None


def _load_json(raw: bytes, reason: str):
    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_pairs)
    except (UnicodeError, json.JSONDecodeError, TypeError):
        raise ProvenanceError(reason) from None


def _validate_receipt(receipt):
    expected = {
        "schema",
        "decision",
        "repository",
        "source_commit",
        "artifact_sha256",
        "manifest_sha256",
        "file_count",
        "builder_run_id",
        "builder_run_attempt",
        "builder_commit",
        "ci_run_id",
        "ci_run_attempt",
        "github_artifact_id",
        "github_artifact_name",
        "github_artifact_sha256",
        "deployment_authorized",
        "deployment_performed",
        "verifier",
    }
    if not isinstance(receipt, dict) or set(receipt) != expected:
        raise ProvenanceError("qa-handoff-receipt-invalid")
    verifier = receipt.get("verifier")
    if (
        receipt.get("schema") != RECEIPT_SCHEMA
        or receipt.get("decision") != "verified"
        or receipt.get("repository") != REPOSITORY
        or not isinstance(receipt.get("source_commit"), str)
        or not COMMIT.fullmatch(receipt["source_commit"])
        or not _sha(receipt.get("artifact_sha256"))
        or not _sha(receipt.get("manifest_sha256"))
        or type(receipt.get("file_count")) is not int
        or receipt["file_count"] < 1
        or not _positive_int(receipt.get("builder_run_id"))
        or not _positive_int(receipt.get("builder_run_attempt"))
        or not isinstance(receipt.get("builder_commit"), str)
        or not COMMIT.fullmatch(receipt["builder_commit"])
        or not _positive_int(receipt.get("ci_run_id"))
        or not _positive_int(receipt.get("ci_run_attempt"))
        or not _positive_int(receipt.get("github_artifact_id"))
        or not _sha(receipt.get("github_artifact_sha256"))
        or receipt.get("github_artifact_name")
        != (
            f"bpr-release-{receipt.get('source_commit')}-"
            f"{receipt.get('builder_run_id')}-"
            f"{receipt.get('builder_run_attempt')}"
        )
        or receipt.get("deployment_authorized") is not False
        or receipt.get("deployment_performed") is not False
        or not isinstance(verifier, dict)
        or set(verifier) != {"workflow", "run_id", "run_attempt", "commit"}
        or verifier.get("workflow") != HANDOFF_WORKFLOW
        or not _positive_int(verifier.get("run_id"))
        or not _positive_int(verifier.get("run_attempt"))
        or not isinstance(verifier.get("commit"), str)
        or not COMMIT.fullmatch(verifier["commit"])
    ):
        raise ProvenanceError("qa-handoff-receipt-invalid")
    return receipt


def validate_handoff_package(
    raw: bytes,
    *,
    repository: str,
    handoff_run: dict,
    remote_artifact: dict,
    run_id: int,
    run_attempt: int,
    handoff_commit_is_main_ancestor: bool,
    source_commit_is_main_ancestor,
) -> tuple[dict, dict[str, bytes]]:
    """Validate the exact handoff artifact before any QA plan is emitted."""
    _validate_repo(repository)
    _validate_run_identity(
        handoff_run,
        workflow=HANDOFF_WORKFLOW,
        run_id=run_id,
        run_attempt=run_attempt,
    )
    if not handoff_commit_is_main_ancestor:
        raise ProvenanceError("qa-handoff-commit-not-on-main")
    artifact_name = f"bpr-verified-handoff-{run_id}-{run_attempt}"
    if not isinstance(remote_artifact, dict):
        raise ProvenanceError("qa-handoff-artifact-invalid")
    workflow_run = remote_artifact.get("workflow_run")
    if (
        remote_artifact.get("name") != artifact_name
        or remote_artifact.get("expired") is not False
        or not _positive_int(remote_artifact.get("id"))
        or type(remote_artifact.get("size_in_bytes")) is not int
        or not 0 < remote_artifact["size_in_bytes"] <= MAX_BUNDLE_BYTES
        or not isinstance(workflow_run, dict)
        or workflow_run.get("id") != run_id
    ):
        raise ProvenanceError("qa-handoff-artifact-run-mismatch")
    if len(raw) != remote_artifact["size_in_bytes"]:
        raise ProvenanceError("qa-handoff-artifact-size-mismatch")
    remote_digest = remote_artifact.get("digest")
    raw_digest = hashlib.sha256(raw).hexdigest()
    if remote_digest is not None and remote_digest not in {
        raw_digest,
        "sha256:" + raw_digest,
    }:
        raise ProvenanceError("qa-handoff-artifact-digest-mismatch")

    files = _read_package(raw)
    provenance = _load_json(files["provenance.json"], "qa-handoff-provenance-invalid")
    receipt = _validate_receipt(
        _load_json(
            files["verification-receipt.json"],
            "qa-handoff-receipt-invalid",
        )
    )
    _validate_provenance(provenance)
    verifier = receipt["verifier"]
    if (
        verifier["run_id"] != run_id
        or verifier["run_attempt"] != run_attempt
        or verifier["commit"] != handoff_run["head_sha"]
        or receipt["source_commit"] != provenance["source_commit"]
        or receipt["builder_commit"] != provenance["builder"]["commit"]
        or receipt["builder_run_id"] != provenance["builder"]["run_id"]
        or receipt["builder_run_attempt"] != provenance["builder"]["run_attempt"]
        or receipt["ci_run_id"] != provenance["ci"]["run_id"]
        or receipt["ci_run_attempt"] != provenance["ci"]["run_attempt"]
        or not source_commit_is_main_ancestor(provenance["source_commit"])
        or not source_commit_is_main_ancestor(provenance["builder"]["commit"])
    ):
        raise ProvenanceError("qa-handoff-run-binding-mismatch")

    release_bytes = files["bakata-release.zip"]
    release_sha = hashlib.sha256(release_bytes).hexdigest()
    if release_sha != receipt["artifact_sha256"]:
        raise ProvenanceError("qa-release-digest-mismatch")
    with tempfile.TemporaryDirectory(prefix="bpr-qa-consumer-") as temporary:
        release_path = Path(temporary) / "bakata-release.zip"
        release_path.write_bytes(release_bytes)
        try:
            release_report = inspect_release_artifact(
                release_path, release_sha, receipt["source_commit"]
            )
        except (
            OSError,
            ValueError,
            EOFError,
            NotImplementedError,
            RuntimeError,
            zipfile.BadZipFile,
            zlib.error,
        ):
            raise ProvenanceError("qa-release-content-invalid") from None
    if (
        release_report["manifest_sha256"] != receipt["manifest_sha256"]
        or release_report["files"] != receipt["file_count"]
        or release_report["manifest_sha256"]
        != provenance["artifact"]["manifest_sha256"]
        or release_report["artifact_sha256"] != provenance["artifact"]["sha256"]
        or release_report["artifact_sha256"] != receipt["artifact_sha256"]
        or release_report["files"] != provenance["artifact"]["file_count"]
        or release_report["scope"] != provenance["artifact"]["scope"]
    ):
        raise ProvenanceError("qa-release-manifest-binding-mismatch")
    return receipt, files


def validate_qa_fixture_evidence(
    evidence,
    *,
    artifact_sha256: str,
    target_ref_sha256: str,
) -> dict:
    """Validate synthetic QA gates; a pass is fixture evidence, never live GO."""
    if (
        not isinstance(evidence, dict)
        or set(evidence)
        != {
            "schema",
            "environment",
            "target_ref_sha256",
            "candidate_artifact_sha256",
            "previous_artifact_sha256",
            "preflight",
            "backup",
            "smoke",
            "rollback",
            "transaction",
        }
        or evidence.get("schema") != QA_FIXTURE_SCHEMA
        or evidence.get("environment") != "qa-fixture"
        or not _sha(artifact_sha256)
        or not _sha(target_ref_sha256)
        or evidence.get("target_ref_sha256") != target_ref_sha256
        or evidence.get("candidate_artifact_sha256") != artifact_sha256
        or not _sha(evidence.get("previous_artifact_sha256"))
        or evidence["previous_artifact_sha256"] == artifact_sha256
    ):
        raise ProvenanceError("qa-fixture-identity-invalid")

    previous_artifact = evidence["previous_artifact_sha256"]
    preflight = evidence["preflight"]
    if (
        not isinstance(preflight, dict)
        or set(preflight)
        != {
            "status",
            "target_ref_sha256",
            "observed_fingerprint_sha256",
            "checks",
        }
        or preflight.get("status") != "pass"
        or preflight.get("target_ref_sha256") != target_ref_sha256
        or not _sha(preflight.get("observed_fingerprint_sha256"))
        or preflight["observed_fingerprint_sha256"] == artifact_sha256
        or not _checks_pass(preflight.get("checks"), PREFLIGHT_CHECKS)
    ):
        raise ProvenanceError("qa-fixture-preflight-failed")
    previous_fingerprint = preflight["observed_fingerprint_sha256"]

    backup = evidence["backup"]
    if (
        not isinstance(backup, dict)
        or set(backup)
        != {
            "status",
            "target_ref_sha256",
            "snapshot_sha256",
            "pre_backup_fingerprint_sha256",
            "restore",
        }
        or backup.get("status") != "pass"
        or backup.get("target_ref_sha256") != target_ref_sha256
        or not _sha(backup.get("snapshot_sha256"))
        or backup.get("pre_backup_fingerprint_sha256") != previous_fingerprint
    ):
        raise ProvenanceError("qa-fixture-backup-failed")
    restore = backup.get("restore")
    if (
        not isinstance(restore, dict)
        or set(restore)
        != {
            "status",
            "isolated",
            "target_ref_sha256",
            "backup_sha256",
            "evidence_sha256",
            "components",
        }
        or restore.get("status") != "pass"
        or restore.get("isolated") is not True
        or restore.get("target_ref_sha256") != target_ref_sha256
        or restore.get("backup_sha256") != backup["snapshot_sha256"]
        or not _sha(restore.get("evidence_sha256"))
        or not _checks_pass(restore.get("components"), RESTORE_COMPONENTS)
    ):
        raise ProvenanceError("qa-fixture-isolated-restore-failed")

    smoke = evidence["smoke"]
    if (
        not isinstance(smoke, dict)
        or set(smoke)
        != {
            "result",
            "mutating",
            "target_ref_sha256",
            "artifact_sha256",
            "candidate_fingerprint_sha256",
            "observed_fingerprint_sha256",
            "checks",
        }
        or smoke.get("result") != "pass"
        or smoke.get("mutating") is not False
        or smoke.get("target_ref_sha256") != target_ref_sha256
        or smoke.get("artifact_sha256") != artifact_sha256
        or not _sha(smoke.get("candidate_fingerprint_sha256"))
        or smoke.get("candidate_fingerprint_sha256") == previous_fingerprint
        or smoke.get("observed_fingerprint_sha256")
        != smoke.get("candidate_fingerprint_sha256")
        or not _checks_pass(smoke.get("checks"), APPLICATION_CHECKS)
    ):
        raise ProvenanceError("qa-fixture-read-only-smoke-failed")

    rollback = evidence["rollback"]
    if (
        not isinstance(rollback, dict)
        or set(rollback)
        != {
            "result",
            "scope",
            "target_ref_sha256",
            "artifact_sha256",
            "observed_fingerprint_sha256",
            "database_restore_performed",
            "checks",
        }
        or rollback.get("result") != "pass"
        or rollback.get("scope") != "application-only"
        or rollback.get("target_ref_sha256") != target_ref_sha256
        or rollback.get("artifact_sha256") != previous_artifact
        or rollback.get("observed_fingerprint_sha256") != previous_fingerprint
        or rollback.get("database_restore_performed") is not False
        or not _checks_pass(rollback.get("checks"), APPLICATION_CHECKS)
    ):
        raise ProvenanceError("qa-fixture-application-rollback-failed")

    transaction = evidence["transaction"]
    if (
        not isinstance(transaction, dict)
        or set(transaction)
        != {
            "result",
            "target_kind",
            "target_ref_sha256",
            "candidate_switch_simulated",
            "live_target_accessed",
            "deployment_authorized",
            "live_deployment_performed",
            "database_restore_performed",
            "initial_fingerprint_sha256",
            "observed_fingerprint_sha256",
            "database_before_sha256",
            "database_after_sha256",
        }
        or transaction.get("result") != "fixture-rolled-back"
        or transaction.get("target_kind") != "qa-fixture"
        or transaction.get("target_ref_sha256") != target_ref_sha256
        or transaction.get("candidate_switch_simulated") is not True
        or transaction.get("live_target_accessed") is not False
        or transaction.get("deployment_authorized") is not False
        or transaction.get("live_deployment_performed") is not False
        or transaction.get("database_restore_performed") is not False
        or transaction.get("initial_fingerprint_sha256") != previous_fingerprint
        or transaction.get("observed_fingerprint_sha256") != previous_fingerprint
        or not _sha(transaction.get("database_before_sha256"))
        or transaction.get("database_after_sha256")
        != transaction.get("database_before_sha256")
    ):
        raise ProvenanceError("qa-fixture-transaction-boundary-invalid")

    return {
        "schema": QA_FIXTURE_SCHEMA,
        "decision": "fixture-contract-pass",
        "target_ref_sha256": target_ref_sha256,
        "candidate_artifact_sha256": artifact_sha256,
        "previous_artifact_sha256": previous_artifact,
        "isolated_restore_verified": True,
        "read_only_smoke_verified": True,
        "application_rollback_verified": True,
        "fixture_transaction_verified": True,
        "live_target_accessed": False,
        "database_restore_performed": False,
        "deployment_authorized": False,
        "deployment_performed": False,
    }


def _checks_pass(value, required) -> bool:
    return (
        isinstance(value, dict)
        and set(value) == set(required)
        and all(result == "pass" for result in value.values())
    )


def build_qa_plan(receipt: dict, *, consumer_run_id, consumer_run_attempt, consumer_commit):
    return {
        "schema": QA_PLAN_SCHEMA,
        "decision": "blocked",
        "target": "qa",
        "release": {
            "source_commit": receipt["source_commit"],
            "artifact_sha256": receipt["artifact_sha256"],
            "manifest_sha256": receipt["manifest_sha256"],
        },
        "handoff": {
            "workflow": HANDOFF_WORKFLOW,
            "run_id": receipt["verifier"]["run_id"],
            "run_attempt": receipt["verifier"]["run_attempt"],
            "commit": receipt["verifier"]["commit"],
        },
        "consumer": {
            "workflow": QA_CONSUMER_WORKFLOW,
            "run_id": consumer_run_id,
            "run_attempt": consumer_run_attempt,
            "commit": consumer_commit,
            "environment": "bpr-qa-review",
        },
        "blockers": [
            "qa-environment-reviewer-protection-not-verified",
            "oc2-window-and-active-qa-approval-required",
            "qa-target-preflight-not-authorized",
            "qa-backup-and-isolated-restore-not-attested",
            "qa-deployment-adapter-not-enabled",
            "qa-smoke-and-rollback-not-attested",
        ],
        "deployment_authorized": False,
        "deployment_performed": False,
    }


def verify_from_api(
    *,
    repository: str,
    handoff_run_id: int,
    handoff_run_attempt: int,
    consumer_run_id: int,
    consumer_run_attempt: int,
    consumer_commit: str,
    api: GitHubApi,
    output_dir: Path,
    repository_root: Path,
) -> dict:
    _validate_repo(repository)
    if (
        not _positive_int(handoff_run_id)
        or not _positive_int(handoff_run_attempt)
        or not _positive_int(consumer_run_id)
        or not _positive_int(consumer_run_attempt)
        or not isinstance(consumer_commit, str)
        or not COMMIT.fullmatch(consumer_commit)
        or checkout_head(repository_root) != consumer_commit
        or not is_main_ancestor(repository_root, consumer_commit)
    ):
        raise ProvenanceError("qa-consumer-run-reference-invalid")
    if output_dir.is_symlink() or not output_dir.is_dir() or any(output_dir.iterdir()):
        raise ProvenanceError("qa-consumer-output-directory-unsafe")

    receipt, _files, _handoff = fetch_verified_handoff(
        repository=repository,
        handoff_run_id=handoff_run_id,
        handoff_run_attempt=handoff_run_attempt,
        api=api,
        repository_root=repository_root,
    )
    plan = build_qa_plan(
        receipt,
        consumer_run_id=consumer_run_id,
        consumer_run_attempt=consumer_run_attempt,
        consumer_commit=consumer_commit,
    )
    _write_exclusive(output_dir / "qa-consumer-plan.json", _json_bytes(plan))
    return plan


def fetch_verified_handoff(
    *,
    repository: str,
    handoff_run_id: int,
    handoff_run_attempt: int,
    api: GitHubApi,
    repository_root: Path,
) -> tuple[dict, dict[str, bytes], dict]:
    """Return only bytes from the exact authenticated, successful handoff.

    This is a read-only primitive shared by the plan-only workflow and the
    explicitly local disposable rehearsal. It never writes an artifact or
    authorizes deployment.
    """
    _validate_repo(repository)
    if (
        not _positive_int(handoff_run_id)
        or not _positive_int(handoff_run_attempt)
    ):
        raise ProvenanceError("qa-handoff-run-reference-invalid")

    handoff_run = api.json(f"actions/runs/{handoff_run_id}")
    _validate_run_identity(
        handoff_run,
        workflow=HANDOFF_WORKFLOW,
        run_id=handoff_run_id,
        run_attempt=handoff_run_attempt,
    )
    handoff_commit_is_main = is_main_ancestor(
        repository_root, handoff_run["head_sha"]
    )
    if not handoff_commit_is_main:
        raise ProvenanceError("qa-handoff-commit-not-on-main")

    jobs = api.pages(
        f"actions/runs/{handoff_run_id}/attempts/{handoff_run_attempt}/jobs",
        "jobs",
    )
    verify_jobs = [
        job for job in jobs
        if isinstance(job, dict) and job.get("name") == "verify"
    ]
    if (
        len(verify_jobs) != 1
        or verify_jobs[0].get("status") != "completed"
        or verify_jobs[0].get("conclusion") != "success"
    ):
        raise ProvenanceError("qa-handoff-verifier-job-unsuccessful")

    artifact_name = (
        f"bpr-verified-handoff-{handoff_run_id}-{handoff_run_attempt}"
    )
    artifacts = api.pages(
        f"actions/runs/{handoff_run_id}/artifacts", "artifacts"
    )
    if not isinstance(artifacts, list):
        raise ProvenanceError("qa-handoff-artifact-list-invalid")
    candidates = [
        item for item in artifacts
        if isinstance(item, dict) and item.get("name") == artifact_name
    ]
    if len(candidates) != 1:
        raise ProvenanceError("qa-handoff-artifact-not-unique")
    artifact = candidates[0]
    if (
        not _positive_int(artifact.get("id"))
        or artifact.get("expired") is not False
        or not isinstance(artifact.get("name"), str)
        or artifact.get("name") != artifact_name
    ):
        raise ProvenanceError("qa-handoff-artifact-run-mismatch")
    raw = api.download(f"actions/artifacts/{artifact.get('id')}/zip")
    receipt, files = validate_handoff_package(
        raw,
        repository=repository,
        handoff_run=handoff_run,
        remote_artifact=artifact,
        run_id=handoff_run_id,
        run_attempt=handoff_run_attempt,
        handoff_commit_is_main_ancestor=handoff_commit_is_main,
        source_commit_is_main_ancestor=lambda commit: is_main_ancestor(
            repository_root, commit
        ),
    )
    handoff = {
        "workflow": HANDOFF_WORKFLOW,
        "run_id": handoff_run_id,
        "run_attempt": handoff_run_attempt,
        "commit": handoff_run["head_sha"],
        "package_sha256": hashlib.sha256(raw).hexdigest(),
    }
    return receipt, files, handoff


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository-root", type=Path, default=Path.cwd())
    parser.add_argument("--repository", required=True)
    parser.add_argument("--handoff-run-id", type=int, required=True)
    parser.add_argument("--handoff-run-attempt", type=int, required=True)
    parser.add_argument("--consumer-run-id", type=int, required=True)
    parser.add_argument("--consumer-run-attempt", type=int, required=True)
    parser.add_argument("--consumer-commit", required=True)
    parser.add_argument("--api-url", required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        api = GitHubApi(
            args.repository, os.environ.get("GITHUB_TOKEN"), args.api_url
        )
        plan = verify_from_api(
            repository=args.repository,
            handoff_run_id=args.handoff_run_id,
            handoff_run_attempt=args.handoff_run_attempt,
            consumer_run_id=args.consumer_run_id,
            consumer_run_attempt=args.consumer_run_attempt,
            consumer_commit=args.consumer_commit,
            api=api,
            output_dir=args.output_dir,
            repository_root=args.repository_root,
        )
    except (
        OSError,
        ValueError,
        ProvenanceError,
        RuntimeError,
        subprocess.SubprocessError,
        zipfile.BadZipFile,
    ):
        print(
            '{"decision":"blocked","deployment_authorized":false,'
            '"deployment_performed":false,"reason":"qa-handoff-or-consumer-validation-failed"}'
        )
        return 2
    print(json.dumps(plan, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
