#!/usr/bin/env python3
"""Restore a candidate backup into disposable, networkless test resources.

No application container or production database is modified. A successful
receipt is about this backup only, never release activation or cutover.
"""
import fcntl
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import sys
import tarfile
import tempfile
import time

import bakata_candidate_identity as identity
import bakata_candidate_wp_drill as candidate
from bakata_candidate_backup import ROOT, LOCK, FILES

RECEIPT = "restore-drill-receipt.json"


def command(*argv, timeout=60):
    p = subprocess.run(argv, capture_output=True, timeout=timeout)
    if p.returncode:
        raise RuntimeError("isolated-restore-step-failed")
    return p.stdout


def sha(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def restore_files(archive, target):
    files = 0
    total = 0
    with tarfile.open(archive, "r:gz") as source:
        for member in source:
            parts = Path(member.name).parts
            if (not parts or parts[0] != "wordpress" or ".." in parts
                    or Path(member.name).is_absolute()
                    or not (member.isfile() or member.isdir())):
                raise ValueError("unsafe-wordpress-member")
            if member.isdir():
                (target / member.name).mkdir(mode=0o700, parents=True, exist_ok=True)
                continue
            total += member.size
            files += 1
            if total > 2 * 1024 ** 3 or files > 30000:
                raise ValueError("archive-over-limit")
            path = target / member.name
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with source.extractfile(member) as stream, path.open("xb") as output:
                while block := stream.read(1024 * 1024):
                    output.write(block)
    if files < 100 or not (target / "wordpress/wp-config.php").is_file():
        raise ValueError("wordpress-restore-incomplete")
    return files


def restore_database_ready(name):
    # mariadb-admin ping can succeed during entrypoint initialization or even
    # when authentication is denied. Require the final daemon as PID 1,
    # initialized InnoDB, and a successful authenticated SQL query.
    try:
        result = subprocess.run(
            ["docker", "exec", name, "sh", "-ec",
             'test "$(cat /proc/1/comm)" = mariadbd; '
             'healthcheck.sh --connect --innodb_initialized >/dev/null; '
             'MYSQL_PWD="$MARIADB_ROOT_PASSWORD" exec mariadb --protocol=socket '
             '-uroot --batch --skip-column-names -e "SELECT 1"'],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=8)
    except subprocess.TimeoutExpired:
        return False
    return result.returncode == 0 and result.stdout.strip() == b"1"


def restore_database(dump):
    token = secrets.token_hex(6)
    name = "bakata-restore-check-" + token
    volume = name + "-db"
    password = secrets.token_hex(24)
    created_volume = False
    created_container = False
    try:
        if subprocess.run(["docker", "volume", "inspect", volume],
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0:
            raise ValueError("disposable-volume-already-exists")
        command("docker", "volume", "create", "--name", volume)
        created_volume = True
        command("docker", "run", "-d", "--name", name, "--network", "none",
                "--label", "bakata.purpose=candidate-backup-restore",
                "--mount", f"type=volume,source={volume},target=/var/lib/mysql",
                "-e", "MARIADB_ROOT_PASSWORD=" + password,
                candidate.MYSQL_IMAGE, timeout=90)
        created_container = True
        ready = False
        for _ in range(40):
            if restore_database_ready(name):
                ready = True
                break
            time.sleep(1)
        if not ready:
            raise RuntimeError("disposable-database-not-ready")
        with gzip.open(dump, "rb") as stream:
            with subprocess.Popen(
                ["docker", "exec", "-i", name, "sh", "-ec",
                 'MYSQL_PWD="$MARIADB_ROOT_PASSWORD" exec mariadb --protocol=socket -uroot'],
                stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            ) as proc:
                try:
                    while block := stream.read(1024 * 1024):
                        proc.stdin.write(block)
                    proc.stdin.close()
                    if proc.wait(timeout=180):
                        raise RuntimeError("isolated-database-import-failed")
                except BrokenPipeError as exc:
                    if proc.poll() is None:
                        proc.kill()
                    proc.wait(timeout=10)
                    # Do not emit SQL errors, which can contain private values.
                    raise RuntimeError("isolated-database-import-pipe-closed") from exc
                except BaseException:
                    if proc.poll() is None:
                        proc.kill()
                    proc.wait()
                    raise
        count = int(command(
            "docker", "exec", name, "sh", "-ec",
            'MYSQL_PWD="$MARIADB_ROOT_PASSWORD" exec mariadb --protocol=socket '
            '-uroot --batch --skip-column-names -e "SELECT COUNT(*) FROM information_schema.tables '
            "WHERE table_schema NOT IN ('mysql','information_schema','performance_schema','sys')\""
        ).decode().strip())
        if count < 72:
            raise ValueError("restored-tables-incomplete")
        return count
    finally:
        cleanup_ok = True
        if created_container:
            cleanup_ok = (subprocess.run(
                ["docker", "rm", "-f", name], stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, timeout=30).returncode == 0)
        if created_volume:
            cleanup_ok = (subprocess.run(
                ["docker", "volume", "rm", volume], stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, timeout=30).returncode == 0 and cleanup_ok)
        if not cleanup_ok:
            raise RuntimeError("disposable-restore-cleanup-failed")


def drill(name):
    if os.geteuid() or re.fullmatch(r"backup-[0-9]{8}T[0-9]{6}Z", name) is None:
        raise ValueError("wrong-candidate-or-backup-name")
    # Exactly the reviewed origin or destination host, never a wildcard.
    try:
        running = identity.host(Path("/proc/sys/kernel/hostname").read_text().strip())
    except ValueError:
        raise ValueError("wrong-candidate-or-backup-name") from None
    os.umask(0o077)
    fd = os.open(LOCK, os.O_RDWR | os.O_NOFOLLOW)
    with os.fdopen(fd, "a+b") as lock:
        if os.fstat(lock.fileno()).st_uid:
            raise ValueError("unsafe-operations-lock")
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        base = ROOT / name
        if base.is_symlink() or not base.is_dir():
            raise ValueError("backup-not-found")
        receipt_file = base / "receipt.json"
        if receipt_file.is_symlink() or stat.S_IMODE(receipt_file.stat().st_mode) & 0o077:
            raise ValueError("unsafe-backup-receipt")
        receipt = json.loads(receipt_file.read_text())
        if (receipt.get("schema") != "bakata-candidate-backup-v1"
                or receipt.get("isolated") is not True
                or receipt.get("production_activated") is not False
                or set(receipt.get("files", {})) != set(FILES)):
            raise ValueError("backup-receipt-mismatch")
        # The backup names the host that produced it; this process runs on a
        # separately pinned host. Origin->destination is the migration path.
        source, running = identity.restore_pair(running.hostname, receipt.get("candidate"))
        for filename in FILES:
            path = base / filename
            if path.is_symlink() or sha(path) != receipt["files"][filename]:
                raise ValueError("backup-bytes-mismatch")
        target_receipt = base / RECEIPT
        if target_receipt.exists() or target_receipt.is_symlink():
            raise ValueError("restore-drill-already-recorded")
        with tempfile.TemporaryDirectory(prefix=".restore-", dir=ROOT) as temporary:
            file_count = restore_files(base / FILES[1], Path(temporary))
            table_count = restore_database(base / FILES[0])
        result = {"schema": "bakata-candidate-backup-restore-v2",
                  "status": "verified-disposable-restore",
                  "source_candidate": source.candidate,
                  "restore_candidate": running.candidate,
                  "restore_hostname": running.hostname,
                  "backup_receipt_sha256": sha(receipt_file),
                  "restored_file_count": file_count, "restored_table_count": table_count,
                  "network": "none", "production_activated": False,
                  "deployment_authorized": False}
        descriptor = os.open(target_receipt,
                             os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(descriptor, "w") as output:
            output.write(json.dumps(result, sort_keys=True) + "\n")
            output.flush()
            os.fsync(output.fileno())
        directory = os.open(base, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
        result["receipt_sha256"] = sha(target_receipt)
        return result


if __name__ == "__main__":
    try:
        print(json.dumps(drill(sys.argv[1]), sort_keys=True))
    except Exception as exc:
        print(json.dumps({"status": "blocked", "error_class": type(exc).__name__}))
        sys.exit(2)
