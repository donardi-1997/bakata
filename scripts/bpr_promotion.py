#!/usr/bin/env python3
"""Fail-closed promotion packet planner and adapter-driven transaction contract.

The CLI only builds a plan. No production target, credentials, deploy adapter or
execution switch is shipped or configured in this repository.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import sys
import tempfile

from bpr_release_gate import MAX_INPUT_BYTES, validate
from bpr_durable_lease import LeaseReconciliationRequired

MAX_PACKET_FILE_BYTES = 2 * 1024 * 1024 * 1024
ARTIFACT_NAME = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._-]{0,120}\Z")
OPAQUE_REF = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._:/-]{0,191}\Z")
SHA256 = re.compile(r"\A[0-9a-f]{64}\Z")
EVIDENCE_REFS = (
    ("preflight", "evidence_ref", "evidence_sha256"),
    ("backup", "restore_test_ref", "restore_test_sha256"),
    ("rollback", "evidence_ref", "evidence_sha256"),
    ("smoke", "evidence_ref", "sha256"),
)
PROMOTION_STEPS = (
    "verify-qa-commit-and-immutable-artifact-bytes",
    "acquire-single-release-lock",
    "read-only-target-preflight",
    "create-and-verify-backup-and-restore-evidence",
    "claim-target-scoped-durable-lease-after-backup-verification",
    "promote-exact-verified-artifacts",
    "run-non-mutating-smoke-tests",
    "rollback-exact-prior-artifact-on-failure",
    "release-single-release-lock",
)
PREFLIGHT_CHECKS = frozenset((
    "identity",
    "configuration",
    "permissions",
    "resources",
    "services",
    "compatibility",
))
APPLICATION_SMOKE_CHECKS = frozenset((
    "wordpress",
    "woocommerce",
    "mariadb",
    "bakata_core",
    "security",
))


class PromotionError(RuntimeError):
    """Sanitized promotion failure code."""

    def __init__(
        self,
        reason: str,
        *,
        reconciliation_ref: str | None = None,
        cleanup_error: str | None = None,
    ):
        super().__init__(reason)
        self.reconciliation_ref = reconciliation_ref
        self.cleanup_error = cleanup_error


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    total = 0
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            total += len(chunk)
            if total > MAX_PACKET_FILE_BYTES:
                raise ValueError("packet-file-too-large")
            digest.update(chunk)
    return digest.hexdigest()


def _safe_packet_file(root: Path, relative: str) -> Path:
    ref = PurePosixPath(relative)
    if (
        not relative
        or "\\" in relative
        or ref.is_absolute()
        or any(part in {"", ".", ".."} for part in relative.split("/"))
    ):
        raise ValueError("invalid-packet-file-ref")

    current = root
    for part in ref.parts:
        current = current / part
        if current.is_symlink():
            raise ValueError("packet-file-symlink")
    resolved = current.resolve(strict=True)
    if root not in resolved.parents or not stat.S_ISREG(resolved.stat().st_mode):
        raise ValueError("invalid-packet-file")
    if resolved.stat().st_size > MAX_PACKET_FILE_BYTES:
        raise ValueError("packet-file-too-large")
    return resolved


def verify_packet_files(manifest: dict, packet_root: Path) -> list[dict]:
    """Verify all deploy artifacts and referenced evidence bytes in a packet."""
    root_input = Path(packet_root)
    if root_input.is_symlink() or not root_input.is_dir():
        raise ValueError("invalid-packet-root")
    root = root_input.resolve(strict=True)
    verified = []

    deploy_names = set()
    for artifact in manifest["artifacts"]:
        name = artifact["name"]
        if not isinstance(name, str) or not ARTIFACT_NAME.fullmatch(name):
            raise ValueError("invalid-artifact-name")
        deploy_names.add(name)
        path = _safe_packet_file(root, "artifacts/" + name)
        digest = _sha256(path)
        if digest != artifact["sha256"] or "sha256:" + digest != artifact["digest"]:
            raise ValueError("artifact-content-mismatch")
        verified.append({"name": name, "sha256": digest, "role": "deploy"})

    rollback = manifest["rollback"]
    rollback_name = rollback["artifact_name"]
    if (
        not isinstance(rollback_name, str)
        or not ARTIFACT_NAME.fullmatch(rollback_name)
        or rollback_name in deploy_names
    ):
        raise ValueError("invalid-rollback-artifact-name")
    rollback_path = _safe_packet_file(root, "artifacts/" + rollback_name)
    rollback_sha = _sha256(rollback_path)
    if (
        rollback_sha != rollback["artifact_sha256"]
        or "sha256:" + rollback_sha != rollback["artifact_digest"]
    ):
        raise ValueError("rollback-artifact-content-mismatch")
    verified.append({
        "name": rollback_name,
        "sha256": rollback_sha,
        "role": "rollback",
    })

    seen_evidence = set()
    for section, ref_key, hash_key in EVIDENCE_REFS:
        reference = manifest[section][ref_key]
        if reference in seen_evidence:
            raise ValueError("duplicate-evidence-ref")
        seen_evidence.add(reference)
        path = _safe_packet_file(root, reference)
        if _sha256(path) != manifest[section][hash_key]:
            raise ValueError("evidence-content-mismatch")
        verified.append({
            "name": reference,
            "sha256": manifest[section][hash_key],
            "role": "evidence",
        })
    return verified


def _stage_deploy_artifacts(manifest: dict, packet_root: Path, stage_root: Path) -> list[dict]:
    """Copy and re-hash artifacts into a private, read-only staging directory."""
    root_input = Path(packet_root)
    if root_input.is_symlink() or not root_input.is_dir():
        raise ValueError("invalid-packet-root")
    root = root_input.resolve(strict=True)
    staged = []
    artifacts = [
        {**artifact, "role": "deploy"}
        for artifact in manifest["artifacts"]
    ]
    rollback = manifest["rollback"]
    artifacts.append({
        "name": rollback["artifact_name"],
        "sha256": rollback["artifact_sha256"],
        "digest": rollback["artifact_digest"],
        "role": "rollback",
    })
    for artifact in artifacts:
        name = artifact["name"]
        if not isinstance(name, str) or not ARTIFACT_NAME.fullmatch(name):
            raise ValueError("invalid-artifact-name")
        source = _safe_packet_file(root, "artifacts/" + name)
        target = stage_root / name
        digest = hashlib.sha256()
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        descriptor = os.open(source, flags)
        try:
            with os.fdopen(descriptor, "rb", closefd=False) as reader, target.open("xb") as writer:
                if not stat.S_ISREG(os.fstat(reader.fileno()).st_mode):
                    raise ValueError("invalid-artifact-file")
                total = 0
                while chunk := reader.read(1024 * 1024):
                    total += len(chunk)
                    if total > MAX_PACKET_FILE_BYTES:
                        raise ValueError("packet-file-too-large")
                    digest.update(chunk)
                    writer.write(chunk)
        finally:
            os.close(descriptor)
        actual = digest.hexdigest()
        if actual != artifact["sha256"] or "sha256:" + actual != artifact["digest"]:
            raise ValueError("artifact-content-mismatch")
        target.chmod(0o400)
        staged.append({
            "name": name,
            "sha256": actual,
            "path": target,
            "role": artifact["role"],
        })
    return staged


def _verify_staged_file(item: dict, expected: dict) -> None:
    path = Path(item["path"])
    if (
        path.is_symlink()
        or not path.is_file()
        or not stat.S_ISREG(path.stat().st_mode)
        or path.stat().st_mode & 0o222
        or item.get("name") != expected.get("name")
    ):
        raise ValueError("staged-artifact-not-immutable")
    digest = _sha256(path)
    if (
        digest != expected.get("sha256")
        or "sha256:" + digest != expected.get("digest")
    ):
        raise ValueError("staged-artifact-content-mismatch")


def build_plan(
    manifest: dict,
    packet_root: Path,
    *,
    now=None,
    production_target_configured: bool = False,
    production_adapter_configured: bool = False,
    request_execution: bool = False,
) -> dict:
    """Validate a release packet; the CLI intentionally has no production target."""
    gate = validate(manifest, now=now)
    blockers = list(gate["blockers"])
    verified_files = []
    try:
        verified_files = verify_packet_files(manifest, packet_root)
    except (OSError, ValueError, TypeError):
        blockers.append("packet-files-not-verified")

    if not production_target_configured:
        blockers.append("production-destination-not-configured")
    if not production_adapter_configured:
        blockers.append("production-deployment-adapter-not-configured")
    if request_execution:
        blockers.append("execution-disabled-in-this-build")

    unique_blockers = list(dict.fromkeys(blockers))
    return {
        "schema": "bakata-bpr-promotion-plan-v1",
        "decision": "blocked" if unique_blockers else "eligible-for-protected-manual-execution",
        "release_ref": manifest["release_ref"],
        "source_commit": manifest["source"]["commit"],
        "manifest_sha256": gate["manifest_sha256"],
        "verified_file_count": len(verified_files),
        "verified_files": verified_files,
        "steps": [
            {"name": name, "mode": "planned-only"}
            for name in PROMOTION_STEPS
        ],
        "execution_enabled": False,
        "deployment_performed": False,
        "blockers": unique_blockers,
    }


def _require_pass_checks(
    result,
    *,
    fields: frozenset[str],
    expected: dict,
    checks: frozenset[str],
    reason: str,
):
    if not isinstance(result, dict) or set(result) != fields | {"checks"}:
        raise PromotionError(reason)
    if any(result.get(field) != value for field, value in expected.items()):
        raise PromotionError(reason)
    observed = result.get("checks")
    if (
        not isinstance(observed, dict)
        or set(observed) != checks
        or any(observed[name] != "pass" for name in checks)
    ):
        raise PromotionError(reason)


def _validate_private_staging_root(packet_root: Path, stage_parent: Path) -> Path:
    if stage_parent.is_symlink() or not stage_parent.is_dir():
        raise PromotionError("invalid-private-staging-directory")
    try:
        resolved = stage_parent.resolve(strict=True)
        packet = packet_root.resolve(strict=True)
        info = resolved.stat()
    except OSError:
        raise PromotionError("invalid-private-staging-directory") from None
    if (
        not stat.S_ISDIR(info.st_mode)
        or packet == resolved
        or packet in resolved.parents
    ):
        raise PromotionError("invalid-private-staging-directory")
    if os.name != "posix":
        raise PromotionError("private-staging-platform-unsupported")
    if (
        info.st_uid != os.geteuid()
        or info.st_mode & 0o077
        or info.st_mode & (stat.S_ISUID | stat.S_ISGID | stat.S_ISVTX)
    ):
        raise PromotionError("private-staging-permissions-invalid")
    for ancestor in resolved.parents:
        if ancestor == Path(ancestor.anchor):
            break
        try:
            ancestor_mode = ancestor.stat().st_mode
        except OSError:
            raise PromotionError("invalid-private-staging-directory") from None
        if ancestor_mode & 0o022 and not ancestor_mode & stat.S_ISVTX:
            raise PromotionError("private-staging-ancestor-permissions-invalid")
    return resolved


def _cleanup_private_stage(stage: Path) -> None:
    """Remove disposable staging, adding owner write only after unlink fails."""
    root = os.path.normcase(os.path.abspath(os.fspath(stage)))

    def repair_and_retry(function, path, error):
        original_error = error[1]
        candidate = os.path.normcase(os.path.abspath(os.fspath(path)))
        try:
            if os.path.commonpath((root, candidate)) != root:
                raise original_error
            info = os.lstat(path)
            if stat.S_ISLNK(info.st_mode):
                # Never chmod through a link, even during cleanup.
                raise original_error
            mode = stat.S_IMODE(info.st_mode) | stat.S_IWUSR
            if stat.S_ISDIR(info.st_mode):
                mode |= stat.S_IXUSR
            os.chmod(path, mode)
            function(path)
        except (OSError, ValueError):
            raise original_error

    shutil.rmtree(stage, onerror=repair_and_retry)


def execute_transaction(
    manifest: dict,
    packet_root: Path,
    adapter,
    *,
    execution_enabled: bool = False,
    private_staging_root: Path | None = None,
    lease_store=None,
    run_ref: str | None = None,
    now=None,
) -> dict:
    """Run the transaction only with an explicitly injected, approved adapter.

    This repository contains no such adapter. Tests use an in-memory fixture to
    exercise ordering and rollback behavior without contacting a real service.
    """
    if execution_enabled is not True:
        raise PromotionError("execution-disabled")
    if private_staging_root is None:
        raise PromotionError("private-staging-directory-not-configured")
    if lease_store is None:
        raise PromotionError("durable-lease-not-configured")
    gate = validate(manifest, now=now)
    if gate["decision"] != "eligible-for-human-release-decision":
        raise PromotionError("release-gates-blocked")
    return _execute_validated_transaction(
        manifest, packet_root, adapter, private_staging_root=private_staging_root,
        lease_store=lease_store, run_ref=run_ref,
    )


def _execute_validated_transaction(
    manifest, packet_root, adapter, *, private_staging_root, lease_store, run_ref
):
    """Internal transaction primitive, not an authorization or public entrypoint.

    Callers must validate their specific contract before invoking this function.
    Never accept an adapter or authority from a remote request.
    """
    verify_packet_files(manifest, packet_root)
    target_ref = manifest["preflight"]["target_ref_sha256"]
    if getattr(adapter, "target_ref_sha256", None) != target_ref:
        raise PromotionError("adapter-target-mismatch")
    if getattr(lease_store, "target_ref", None) != target_ref:
        raise PromotionError("durable-lease-target-mismatch")
    if (
        not isinstance(run_ref, str)
        or not OPAQUE_REF.fullmatch(run_ref)
        or not callable(getattr(lease_store, "inspect", None))
        or not callable(getattr(lease_store, "acquire", None))
    ):
        raise PromotionError("durable-lease-configuration-invalid")
    stage_parent = _validate_private_staging_root(
        Path(packet_root), Path(private_staging_root)
    )

    try:
        lock = adapter.acquire_lock(manifest["release_ref"])
    except Exception:
        raise PromotionError("release-lock-failed") from None
    if not lock:
        raise PromotionError("release-lock-unavailable")

    deployed = False
    backup_result = None
    stage = None
    retain_stage = False
    lease = None
    previous_fingerprint = None
    candidate_fingerprint = manifest["smoke"]["artifact_set_sha256"]
    try:
        preflight = adapter.preflight(copy.deepcopy(manifest))
        _require_pass_checks(
            preflight,
            fields=frozenset((
                "status", "target_ref_sha256", "observed_fingerprint_sha256"
            )),
            expected={"status": "pass", "target_ref_sha256": target_ref},
            checks=PREFLIGHT_CHECKS,
            reason="target-preflight-failed",
        )
        previous_fingerprint = preflight["observed_fingerprint_sha256"]
        if (
            not isinstance(previous_fingerprint, str)
            or not SHA256.fullmatch(previous_fingerprint)
            or previous_fingerprint == candidate_fingerprint
        ):
            raise PromotionError("target-fingerprint-invalid")
        try:
            existing_lease = lease_store.inspect()
        except Exception:
            raise PromotionError("durable-lease-state-unavailable") from None
        if existing_lease is not None and existing_lease.get("status") == "active":
            raise PromotionError("durable-lease-reconciliation-required")
        stage = Path(tempfile.mkdtemp(prefix="bpr-promotion-", dir=stage_parent))
        staged_files = _stage_deploy_artifacts(
            manifest, packet_root, stage
        )
        backup_result = adapter.create_backup(copy.deepcopy(manifest))
        if (
            not isinstance(backup_result, dict)
            or set(backup_result) != {
                "snapshot_ref", "sha256", "target_ref_sha256", "restore_status",
                "pre_backup_fingerprint_sha256",
            }
            or not isinstance(backup_result.get("snapshot_ref"), str)
            or not OPAQUE_REF.fullmatch(backup_result["snapshot_ref"])
            or not isinstance(backup_result.get("sha256"), str)
            or not SHA256.fullmatch(backup_result["sha256"])
            or backup_result.get("target_ref_sha256") != target_ref
            or backup_result.get("restore_status") != "pass"
            or backup_result.get("pre_backup_fingerprint_sha256")
            != previous_fingerprint
        ):
            raise PromotionError("backup-verification-failed")
        try:
            lease = lease_store.acquire(
                release_ref=manifest["release_ref"],
                run_ref=run_ref,
                previous_fingerprint=previous_fingerprint,
                candidate_fingerprint=candidate_fingerprint,
            )
        except LeaseReconciliationRequired:
            raise PromotionError("durable-lease-reconciliation-required") from None
        except Exception:
            raise PromotionError("durable-lease-claim-failed") from None
        lease.checkpoint("preflight")
        lease.checkpoint("backup")
        lease.checkpoint("deploy")
        deployed = True
        deploy_files = [item for item in staged_files if item["role"] == "deploy"]
        for staged, expected in zip(
            deploy_files, manifest["artifacts"], strict=True
        ):
            _verify_staged_file(staged, expected)
        adapter.deploy(
            [dict(item) for item in deploy_files],
            copy.deepcopy(manifest["artifacts"]),
        )
        for staged, expected in zip(
            deploy_files, manifest["artifacts"], strict=True
        ):
            _verify_staged_file(staged, expected)
        lease.checkpoint("smoke")
        smoke = adapter.read_only_smoke(copy.deepcopy(manifest))
        _require_pass_checks(
            smoke,
            fields=frozenset((
                "result", "mutating", "target_ref_sha256", "artifact_set_sha256",
                "observed_fingerprint_sha256",
            )),
            expected={
                "result": "pass",
                "mutating": False,
                "target_ref_sha256": target_ref,
                "artifact_set_sha256": manifest["smoke"]["artifact_set_sha256"],
                "observed_fingerprint_sha256": candidate_fingerprint,
            },
            checks=APPLICATION_SMOKE_CHECKS,
            reason="read-only-smoke-failed",
        )
        lease_result = lease.finish(
            observed_fingerprint=candidate_fingerprint
        )
        return {
            "decision": "completed",
            "deployment_performed": True,
            "release_ref": manifest["release_ref"],
            "lease_generation": lease_result["generation"],
            "lease_status": lease_result["status"],
        }
    # An interrupt can arrive after the target has been partially changed.
    except BaseException as error:
        if deployed:
            try:
                lease.checkpoint("rollback")
                rollback_files = [
                    item for item in staged_files if item["role"] == "rollback"
                ]
                if len(rollback_files) != 1:
                    raise PromotionError("rollback-artifact-not-verified")
                _verify_staged_file(
                    rollback_files[0],
                    {
                        "name": manifest["rollback"]["artifact_name"],
                        "digest": manifest["rollback"]["artifact_digest"],
                        "sha256": manifest["rollback"]["artifact_sha256"],
                    },
                )
                rollback = adapter.rollback(
                    copy.deepcopy(backup_result),
                    copy.deepcopy(manifest["rollback"]),
                    [dict(item) for item in rollback_files],
                )
                _require_pass_checks(
                    rollback,
                    fields=frozenset((
                        "result", "target_ref_sha256", "artifact_sha256",
                        "observed_fingerprint_sha256",
                    )),
                    expected={
                        "result": "pass",
                        "target_ref_sha256": target_ref,
                        "artifact_sha256": manifest["rollback"]["artifact_sha256"],
                        "observed_fingerprint_sha256": previous_fingerprint,
                    },
                    checks=APPLICATION_SMOKE_CHECKS,
                    reason="rollback-verification-failed",
                )
                lease_result = lease.finish(
                    observed_fingerprint=previous_fingerprint
                )
            except BaseException:
                # Retain exact bytes and the active journal until reconciliation.
                retain_stage = True
                raise PromotionError(
                    "promotion-failed-rollback-failed",
                    reconciliation_ref=stage.name,
                ) from None
            raise PromotionError("promotion-failed-rolled-back") from None
        if lease is not None:
            try:
                state = lease_store.inspect()
            except Exception:
                state = {"status": "active"}
            if state is not None and state.get("status") == "active":
                retain_stage = stage is not None
                raise PromotionError(
                    "promotion-failed-before-deploy-lease-active",
                    reconciliation_ref=stage.name if retain_stage else None,
                ) from None
        if isinstance(error, PromotionError):
            raise
        raise PromotionError("promotion-failed-before-deploy") from None
    finally:
        active_error = sys.exc_info()[1]
        cleanup_errors = []
        if stage is not None and not retain_stage:
            try:
                _cleanup_private_stage(stage)
            except Exception:
                cleanup_errors.append("private-staging-cleanup-failed")
        if lease is not None:
            try:
                lease.close()
            except Exception:
                cleanup_errors.append("durable-lease-close-failed")
        try:
            adapter.release_lock(lock)
        except Exception:
            cleanup_errors.append("release-lock-release-failed")
        if cleanup_errors:
            detail = ",".join(cleanup_errors)
            reconciliation_ref = stage.name if stage is not None else None
            if isinstance(active_error, PromotionError):
                active_error.cleanup_error = detail
                if (
                    active_error.reconciliation_ref is None
                    and reconciliation_ref is not None
                ):
                    active_error.reconciliation_ref = reconciliation_ref
            else:
                raise PromotionError(
                    cleanup_errors[0],
                    reconciliation_ref=reconciliation_ref,
                    cleanup_error=detail,
                ) from None


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate-json-key")
        result[key] = value
    return result


def _load_packet(repo_root: Path, packet_path: str) -> tuple[dict, Path]:
    relative = PurePosixPath(packet_path)
    if (
        not packet_path
        or "\\" in packet_path
        or relative.is_absolute()
        or any(part in {"", ".", ".."} for part in packet_path.split("/"))
    ):
        raise ValueError("invalid-packet-path")
    root = repo_root.resolve(strict=True)
    packet = root
    for part in relative.parts:
        packet = packet / part
        if packet.is_symlink():
            raise ValueError("invalid-packet-path")
    packet = packet.resolve(strict=True)
    if root not in packet.parents or not packet.is_dir():
        raise ValueError("invalid-packet-path")
    manifest_path = packet / "manifest.json"
    if manifest_path.is_symlink() or not manifest_path.is_file():
        raise ValueError("manifest-not-found")
    if manifest_path.stat().st_size > MAX_INPUT_BYTES:
        raise ValueError("invalid-manifest-size")
    raw = manifest_path.read_bytes()
    if not 0 < len(raw) <= MAX_INPUT_BYTES:
        raise ValueError("invalid-manifest-size")
    return json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_pairs), packet


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository-root", type=Path, default=Path.cwd())
    parser.add_argument("--packet-path", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--request-execution",
        action="store_true",
        help="Record an execution request as blocked; this build has no deploy switch.",
    )
    args = parser.parse_args(argv)
    try:
        manifest, packet = _load_packet(args.repository_root, args.packet_path)
        plan = build_plan(
            manifest,
            packet,
            request_execution=args.request_execution,
        )
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError, TypeError, RecursionError):
        plan = {
            "schema": "bakata-bpr-promotion-plan-v1",
            "decision": "blocked",
            "execution_enabled": False,
            "deployment_performed": False,
            "blockers": ["invalid-promotion-packet"],
        }
    encoded = json.dumps(plan, sort_keys=True, separators=(",", ":")) + "\n"
    args.output.parent.mkdir(parents=True, exist_ok=True)
    temporary = args.output.with_name(args.output.name + ".tmp")
    temporary.write_text(encoded, encoding="utf-8")
    os.replace(temporary, args.output)
    print(encoded, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
