#!/usr/bin/env python3
"""Build and rehearse a BPR release artifact in an isolated QA-only area.

This tool never installs into the QA candidate or WordPress plugin directories.
The QA host path, container, and HTTPS smoke target are deliberately fixed.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import socket
import stat
import subprocess
import tempfile
import urllib.error
import urllib.request
import uuid
import zipfile

QA_ROOT = Path("/opt/bakata-qa")
QA_CANDIDATE = QA_ROOT / "candidate"
QA_CONTAINER = "bakata-lightsail-qa-wordpress-1"
QA_URL = "https://qa.bakata.store/"
LOCK_PATH = Path("/run/lock/bakata-bpr-qa-promotion-rehearsal.lock")
MAX_MEMBER_BYTES = 2 * 1024 * 1024
SHA256 = re.compile(r"\A[0-9a-f]{64}\Z")
COMMIT = re.compile(r"\A[0-9a-f]{40}\Z")

SMOKE_FILES = (
    "wp-content/plugins/bakata-core/src/Payments/ReconciliationPolicy.php",
    "wp-content/plugins/bakata-core/src/Payments/MercadoPagoWebhookSignature.php",
    "wp-content/plugins/bakata-core/src/Payments/MercadoPagoWebhookReceipt.php",
    "wp-content/plugins/bakata-core/src/Payments/MercadoPagoWebhookReceiver.php",
    "wp-content/plugins/bakata-core/src/Payments/MercadoPagoWebhookRuntime.php",
    "wp-content/plugins/bakata-core/src/Payments/MercadoPagoWebhookWorkQueue.php",
    "wp-content/plugins/bakata-core/src/Payments/MercadoPagoWebhookWorker.php",
    "wp-content/plugins/bakata-core/src/Payments/PreferenceRecovery.php",
    "wp-content/plugins/bakata-core/src/Webhooks/ReceiptLedger.php",
    "scripts/test-bpr-reconciliation-policy.php",
    "scripts/test-bpr-mercadopago-signature.php",
    "scripts/test-mp-preference-recovery.php",
    "scripts/test-mp-webhook-runtime.php",
)
# The MariaDB queue integration test writes fixtures and is reserved for disposable CI.
PACKAGE_FILES = SMOKE_FILES
COMMIT_MEMBER = "BPR_SOURCE_COMMIT"
PACKAGE_MEMBERS = frozenset((*PACKAGE_FILES, COMMIT_MEMBER))


class RehearsalError(RuntimeError):
    """Sanitized QA rehearsal failure reason."""


def _chmod_if_posix(path: Path, mode: int) -> None:
    if os.name == "posix":
        path.chmod(mode)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _git_blob(repository_root: Path, commit: str, relative: str) -> bytes:
    try:
        entry = subprocess.run(
            [
                "git",
                "-C",
                str(repository_root),
                "ls-tree",
                "-z",
                commit,
                "--",
                relative,
            ],
            check=False,
            capture_output=True,
            timeout=15,
        )
        if entry.returncode != 0:
            raise ValueError("source-commit-not-found")
        record = entry.stdout.removesuffix(b"\0")
        metadata, path = record.split(b"\t", 1)
        mode, object_type, object_id = metadata.split(b" ", 2)
        if (
            path != relative.encode("utf-8")
            or mode not in {b"100644", b"100755"}
            or object_type != b"blob"
            or not re.fullmatch(rb"[0-9a-f]{40,64}", object_id)
        ):
            raise ValueError("source-commit-file-not-regular")
        blob = subprocess.run(
            ["git", "-C", str(repository_root), "cat-file", "blob", object_id.decode("ascii")],
            check=False,
            capture_output=True,
            timeout=15,
        )
        if blob.returncode != 0 or len(blob.stdout) > MAX_MEMBER_BYTES:
            raise ValueError("source-commit-blob-invalid")
        return blob.stdout
    except (OSError, subprocess.TimeoutExpired, ValueError) as error:
        if isinstance(error, ValueError):
            raise
        raise ValueError("source-commit-read-failed") from None


def build_package(repository_root: Path, output: Path, source_commit: str) -> str:
    """Create a deterministic ZIP of BPR PHP tests and their exact runtime dependencies."""
    if not isinstance(source_commit, str) or not COMMIT.fullmatch(source_commit):
        raise ValueError("invalid-source-commit")
    root = Path(repository_root)
    if root.is_symlink() or not root.is_dir():
        raise ValueError("invalid-repository-root")
    root = root.resolve(strict=True)
    target = Path(output)
    if target.exists() or target.is_symlink():
        raise ValueError("artifact-output-already-exists")
    target.parent.mkdir(parents=True, exist_ok=True)

    entries = []
    for relative in PACKAGE_FILES:
        entries.append((relative, _git_blob(root, source_commit, relative)))
    entries.append((COMMIT_MEMBER, (source_commit + "\n").encode("ascii")))

    descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(descriptor, "wb") as raw:
            with zipfile.ZipFile(
                raw, mode="w", compression=zipfile.ZIP_DEFLATED, compresslevel=9
            ) as archive:
                for name, content in sorted(entries):
                    info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
                    info.create_system = 3
                    info.compress_type = zipfile.ZIP_DEFLATED
                    info.external_attr = (stat.S_IFREG | 0o444) << 16
                    archive.writestr(info, content, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
            raw.flush()
            os.fsync(raw.fileno())
    except Exception:
        target.unlink(missing_ok=True)
        raise
    _chmod_if_posix(target, 0o400)
    return sha256_file(target)


def inspect_package(path: Path, expected_sha256: str) -> dict[str, bytes]:
    """Validate immutable package bytes, exact member allowlist, and size bounds."""
    if not isinstance(expected_sha256, str) or not SHA256.fullmatch(expected_sha256):
        raise ValueError("invalid-artifact-sha256")
    if path.is_symlink() or not path.is_file() or sha256_file(path) != expected_sha256:
        raise ValueError("artifact-sha256-mismatch")
    try:
        with zipfile.ZipFile(path, "r") as archive:
            infos = archive.infolist()
            names = [item.filename for item in infos]
            if len(names) != len(set(names)) or set(names) != PACKAGE_MEMBERS:
                raise ValueError("unexpected-package-members")
            files = {}
            total = 0
            for info in infos:
                name = info.filename
                ref = PurePosixPath(name)
                mode = info.external_attr >> 16
                kind = stat.S_IFMT(mode)
                if (
                    not name
                    or "\\" in name
                    or ref.is_absolute()
                    or any(part in {"", ".", ".."} for part in name.split("/"))
                    or (kind and kind != stat.S_IFREG)
                    or info.is_dir()
                    or info.file_size > MAX_MEMBER_BYTES
                ):
                    raise ValueError("unsafe-package-member")
                content = archive.read(info)
                if len(content) != info.file_size:
                    raise ValueError("package-member-size-mismatch")
                total += len(content)
                if total > len(PACKAGE_MEMBERS) * MAX_MEMBER_BYTES:
                    raise ValueError("package-too-large")
                files[name] = content
    except (OSError, zipfile.BadZipFile, RuntimeError) as error:
        raise ValueError("invalid-package-archive") from error
    return files


def extract_package(files: dict[str, bytes], destination: Path) -> None:
    """Extract only previously verified allowlisted regular files."""
    if destination.exists() or destination.is_symlink():
        raise ValueError("staging-path-already-exists")
    destination.mkdir(mode=0o700, parents=True)
    for name in sorted(PACKAGE_FILES):
        if name not in files:
            raise ValueError("package-member-missing")
        relative = PurePosixPath(name)
        target = destination.joinpath(*relative.parts)
        target.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
        with target.open("xb") as stream:
            stream.write(files[name])
        _chmod_if_posix(target, 0o444)


def _atomic_write(path: Path, content: bytes) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, temporary_name = tempfile.mkstemp(prefix=".bpr-pointer-", dir=path.parent)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise


def exercise_release_pointer(
    state_root: Path,
    release_ref: str,
    artifact_sha256: str,
    smoke,
) -> dict:
    """Test a backup, injected post-smoke failure, exact rollback, then success.

    The state directory is a disposable QA rehearsal slot, not application state.
    """
    if not SHA256.fullmatch(artifact_sha256):
        raise ValueError("invalid-artifact-sha256")
    if not re.fullmatch(r"bpr-qa-[0-9a-f]{12}", release_ref):
        raise ValueError("invalid-release-ref")
    root = Path(state_root)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    current = root / "current.json"
    backups = root / "backups"
    backups.mkdir(mode=0o700)
    baseline_bytes = (
        json.dumps(
            {
                "schema": "bpr-qa-rehearsal-pointer-v1",
                "release_ref": "baseline",
                "artifact_sha256": hashlib.sha256(
                    b"isolated QA rehearsal baseline\n"
                ).hexdigest(),
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        + "\n"
    ).encode("ascii")
    _atomic_write(current, baseline_bytes)
    prior_sha256 = hashlib.sha256(baseline_bytes).hexdigest()
    candidate_bytes = (
        json.dumps(
            {
                "schema": "bpr-qa-rehearsal-pointer-v1",
                "release_ref": release_ref,
                "artifact_sha256": artifact_sha256,
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        + "\n"
    ).encode("ascii")

    def attempt(name: str, *, inject_failure: bool) -> bool:
        backup = backups / f"{name}.json"
        previous = current.read_bytes()
        _atomic_write(backup, previous)
        if hashlib.sha256(backup.read_bytes()).hexdigest() != prior_sha256:
            raise RehearsalError("backup-verification-failed")
        _atomic_write(current, candidate_bytes)
        try:
            smoke()
            if inject_failure:
                raise RehearsalError("injected-smoke-failure")
        except Exception as error:
            _atomic_write(current, previous)
            if current.read_bytes() != previous:
                raise RehearsalError("rollback-verification-failed") from None
            if isinstance(error, RehearsalError) and str(error) == "injected-smoke-failure":
                return True
            raise RehearsalError("smoke-failed-and-rolled-back") from None
        if current.read_bytes() != candidate_bytes:
            raise RehearsalError("current-release-pointer-mismatch")
        return False

    rollback_verified = attempt("injected-failure", inject_failure=True)
    if not rollback_verified or current.read_bytes() != baseline_bytes:
        raise RehearsalError("rollback-not-proven")
    successful_attempt_rolled_back = attempt("successful-smoke", inject_failure=False)
    if successful_attempt_rolled_back:
        raise RehearsalError("unexpected-rollback-after-success")
    current_record = json.loads(current.read_text(encoding="ascii"))
    if (
        current_record.get("release_ref") != release_ref
        or current_record.get("artifact_sha256") != artifact_sha256
    ):
        raise RehearsalError("successful-release-pointer-mismatch")
    return {
        "backup_sha256": prior_sha256,
        "injected_failure_rollback_verified": True,
        "successful_smoke_promoted_exact_artifact": True,
    }


def _run(args: list[str], *, timeout: int = 45) -> str:
    try:
        result = subprocess.run(
            args,
            check=False,
            capture_output=True,
            text=True,
            timeout=timeout,
            env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"},
        )
    except (OSError, subprocess.TimeoutExpired):
        raise RehearsalError("qa-command-failed") from None
    if result.returncode != 0:
        raise RehearsalError("qa-command-failed")
    return result.stdout.strip()


def _candidate_fingerprint() -> dict:
    if QA_CANDIDATE.is_symlink() or not QA_CANDIDATE.is_dir():
        raise RehearsalError("qa-candidate-not-found")
    commit = _run(
        ["git", "-C", str(QA_CANDIDATE), "rev-parse", "--verify", "HEAD"]
    )
    if not COMMIT.fullmatch(commit):
        raise RehearsalError("qa-candidate-commit-invalid")
    status = _run(
        [
            "git",
            "-C",
            str(QA_CANDIDATE),
            "-c",
            "core.fsmonitor=false",
            "--no-optional-locks",
            "status",
            "--porcelain=v1",
            "--untracked-files=all",
        ]
    )
    entries = status.splitlines() if status else []
    return {
        "head": commit,
        "dirty_entry_count": len(entries),
        "dirty_status_sha256": hashlib.sha256(status.encode("utf-8")).hexdigest(),
    }


def _assert_qa_host() -> None:
    if os.name != "posix" or os.geteuid() != 0:
        raise RehearsalError("must-run-as-root-on-qa-host")
    if socket.gethostname() != "ip-172-26-4-126":
        raise RehearsalError("unexpected-qa-host")
    try:
        root_stat = QA_ROOT.lstat()
        if (
            not stat.S_ISDIR(root_stat.st_mode)
            or root_stat.st_uid != 0
            or root_stat.st_mode & 0o077
        ):
            raise RehearsalError("qa-root-permissions-invalid")
    except OSError:
        raise RehearsalError("qa-root-not-found") from None
    if _run(["docker", "inspect", "--format", "{{.State.Running}}", QA_CONTAINER]) != "true":
        raise RehearsalError("qa-wordpress-container-not-running")


def _check_basic_auth_challenge() -> dict:
    request = urllib.request.Request(
        QA_URL,
        method="GET",
        headers={"User-Agent": "BPR-QA-read-only-promotion-smoke/1"},
    )
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            status = response.status
            challenge = response.headers.get("WWW-Authenticate", "")
    except urllib.error.HTTPError as error:
        status = error.code
        challenge = error.headers.get("WWW-Authenticate", "")
    except (OSError, urllib.error.URLError):
        raise RehearsalError("qa-http-smoke-unavailable") from None
    if status != 401 or not challenge.lower().startswith("basic"):
        raise RehearsalError("qa-basic-auth-challenge-missing")
    return {"status": status, "basic_auth_challenge": True}


def _php_smoke(release_dir: Path, run_id: str, artifact_sha256: str) -> dict:
    container_path = f"/tmp/bpr-qa-promotion-{run_id}"
    _run(["docker", "exec", QA_CONTAINER, "mkdir", "-m", "0755", container_path])
    try:
        _run(["docker", "cp", str(release_dir) + "/.", f"{QA_CONTAINER}:{container_path}/"])
        php_files = SMOKE_FILES
        for relative in php_files:
            _run(
                [
                    "docker",
                    "exec",
                    "--user",
                    "33:33",
                    QA_CONTAINER,
                    "php",
                    "-l",
                    f"{container_path}/{relative}",
                ]
            )
        _run(
            [
                "docker",
                "exec",
                "--user",
                "33:33",
                QA_CONTAINER,
                "php",
                f"{container_path}/scripts/test-bpr-reconciliation-policy.php",
            ]
        )
        _run(
            [
                "docker",
                "exec",
                "--user",
                "33:33",
                QA_CONTAINER,
                "php",
                f"{container_path}/scripts/test-bpr-mercadopago-signature.php",
            ]
        )
        _run(
            [
                "docker",
                "exec",
                "--user",
                "33:33",
                QA_CONTAINER,
                "php",
                f"{container_path}/scripts/test-mp-preference-recovery.php",
            ]
        )
        _run(
            [
                "docker",
                "exec",
                "--user",
                "33:33",
                QA_CONTAINER,
                "php",
                f"{container_path}/scripts/test-mp-webhook-runtime.php",
            ]
        )
        if sha256_file(release_dir.parent.parent / "artifacts" / f"{artifact_sha256}.zip") != artifact_sha256:
            raise RehearsalError("staged-artifact-digest-mismatch")
        return {
            "php_lint_files": len(php_files),
            "reconciliation_policy": "passed",
            "mercado_pago_signature": "passed",
            "mercado_pago_receipt": "passed",
            "preference_recovery": "passed",
            "mercado_pago_webhook_runtime": "passed",
            "artifact_sha256_verified": True,
        }
    finally:
        _run(["docker", "exec", QA_CONTAINER, "rm", "-rf", "--", container_path])


def _acquire_lock():
    import fcntl

    LOCK_PATH.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
    descriptor = os.open(
        LOCK_PATH,
        os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0),
        0o600,
    )
    lock_stat = os.fstat(descriptor)
    if (
        not stat.S_ISREG(lock_stat.st_mode)
        or lock_stat.st_uid != 0
        or lock_stat.st_mode & 0o077
    ):
        os.close(descriptor)
        raise RehearsalError("qa-release-lock-invalid")
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(descriptor)
        raise RehearsalError("qa-release-lock-unavailable") from None
    return descriptor


def _release_lock(descriptor: int) -> None:
    import fcntl

    fcntl.flock(descriptor, fcntl.LOCK_UN)
    os.close(descriptor)


def run_qa_rehearsal(artifact: Path, expected_sha256: str, source_commit: str) -> dict:
    _assert_qa_host()
    if not COMMIT.fullmatch(source_commit):
        raise RehearsalError("invalid-source-commit")
    files = inspect_package(Path(artifact), expected_sha256)
    if files.get(COMMIT_MEMBER) != (source_commit + "\n").encode("ascii"):
        raise RehearsalError("source-commit-mismatch")
    candidate_before = _candidate_fingerprint()
    basic_auth = _check_basic_auth_challenge()
    lock_fd = _acquire_lock()
    run_id = uuid.uuid4().hex
    work_root = None
    try:
        work_root = Path(
            tempfile.mkdtemp(prefix=".bpr-promotion-rehearsal-", dir=QA_ROOT)
        )
        artifact_dir = work_root / "artifacts"
        release_dir = work_root / "releases" / expected_sha256
        artifact_dir.mkdir(mode=0o700)
        copied_artifact = artifact_dir / f"{expected_sha256}.zip"
        with Path(artifact).open("rb") as reader, copied_artifact.open("xb") as writer:
            shutil.copyfileobj(reader, writer)
            writer.flush()
            os.fsync(writer.fileno())
        _chmod_if_posix(copied_artifact, 0o400)
        if sha256_file(copied_artifact) != expected_sha256:
            raise RehearsalError("transferred-artifact-digest-mismatch")
        extract_package(files, release_dir)

        smoke_results = []

        def smoke():
            smoke_results.append(
                _php_smoke(release_dir, run_id, expected_sha256)
            )

        transaction = exercise_release_pointer(
            work_root / "transaction",
            "bpr-qa-" + expected_sha256[:12],
            expected_sha256,
            smoke,
        )
        candidate_after = _candidate_fingerprint()
        if candidate_after != candidate_before:
            raise RehearsalError("qa-candidate-changed-during-rehearsal")
        return {
            "schema": "bakata-bpr-qa-promotion-rehearsal-v1",
            "status": "passed",
            "source_commit": source_commit,
            "artifact_sha256": expected_sha256,
            "qa_target": "ip-172-26-4-126:/opt/bakata-qa/candidate",
            "candidate_head": candidate_before["head"],
            "candidate_dirty_entry_count": candidate_before["dirty_entry_count"],
            "candidate_dirty_status_sha256": candidate_before["dirty_status_sha256"],
            "candidate_unchanged": True,
            "active_wordpress_modified": False,
            "qa_http_smoke": basic_auth,
            "container_smoke_runs": len(smoke_results),
            "container_smoke": smoke_results[-1],
            "transaction": transaction,
            "backup_scope": "isolated-rehearsal-pointer-only-not-site-or-database-backup",
            "rollback_scope": "isolated-rehearsal-pointer-only",
            "production_deployment_performed": False,
            "temporary_workspace_removed": True,
        }
    finally:
        try:
            if work_root is not None:
                resolved_root = QA_ROOT.resolve(strict=True)
                resolved_work = work_root.resolve(strict=True)
                if (
                    resolved_work.parent != resolved_root
                    or not resolved_work.name.startswith(".bpr-promotion-rehearsal-")
                    or work_root.is_symlink()
                ):
                    raise RehearsalError("unsafe-rehearsal-cleanup-path")
                shutil.rmtree(resolved_work)
        finally:
            _release_lock(lock_fd)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    package_parser = subparsers.add_parser("package")
    package_parser.add_argument("--repository-root", type=Path, default=Path.cwd())
    package_parser.add_argument("--output", type=Path, required=True)
    package_parser.add_argument("--source-commit", required=True)
    run_parser = subparsers.add_parser("run")
    run_parser.add_argument("--artifact", type=Path, required=True)
    run_parser.add_argument("--sha256", required=True)
    run_parser.add_argument("--source-commit", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "package":
            result = {
                "artifact_sha256": build_package(
                    args.repository_root, args.output, args.source_commit
                ),
                "source_commit": args.source_commit,
                "artifact_file_count": len(PACKAGE_MEMBERS),
            }
        else:
            result = run_qa_rehearsal(args.artifact, args.sha256, args.source_commit)
    except (OSError, ValueError, RehearsalError, zipfile.BadZipFile):
        result = {"status": "blocked", "reason": "bpr-qa-rehearsal-precondition-failed"}
        print(json.dumps(result, sort_keys=True))
        return 2
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
