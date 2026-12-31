#!/usr/bin/env python3
"""One reproducible, verified production recovery point (root on the host).

Takes the shared operations lock, refuses an unreconciled installation, stops
the running WordPress writer (graceful stop, 30 s), dumps the application
database and archives the WordPress volume, restarts WordPress on every path
and fails loudly if it cannot, then writes a receipt and SHA256SUMS inside a
staging directory, verifies them with the release executor's own
``verify_backup`` and renames the directory atomically to
``/var/backups/bakata-prod-candidate/backup-<UTC stamp>``. WordPress is down
for the dump plus the archive: the receipt records the measured seconds.

The result is accepted by the release executor's own ``verify_backup``: fresh
folder name, exactly ``database.sql.gz`` and ``wordpress.tar.gz`` with matching
SHA-256, a dump that contains table definitions and an archive that contains
``wp-config.php``. Credentials never leave the database container: the dump
runs inside it with ``MYSQL_PWD`` from its own environment.

Nothing here touches the release pointer, the latch or the slot.
"""
import datetime as dt
import fcntl
import gzip
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time

ROOT = Path("/var/backups/bakata-prod-candidate")
LOCK = Path("/run/lock/bakata-candidate-ops.lock")
MARKER = Path("/var/lib/bakata/production/installation-in-progress")
DOCKER = "docker"
WP = "bakata-cutover-wp"
DB = "bakata-cutover-db"
VOLUME = "bakata-cutover-wp-data-v1"
VOLUME_ROOT = Path("/var/lib/docker/volumes")
FILES = ("database.sql.gz", "wordpress.tar.gz")
MIN_FREE = 2 * 1024 ** 3


class BackupError(RuntimeError):
    """Sanitized refusal; never carries payload text."""


def run(*argv, timeout=60, stdout=None):
    result = subprocess.run(argv, capture_output=stdout is None, timeout=timeout,
                            stdout=stdout)
    if result.returncode:
        raise BackupError("step-failed: " + argv[0])
    return result


def _fsync(path):
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def verify_backup(folder, *, now):
    from bakata_prod_release_executor import verify_backup as executor_verify
    return executor_verify(folder, now=now)


def _checksums(stage):
    rows = {}
    for name in FILES:
        digest = hashlib.sha256()
        with (stage / name).open("rb") as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(block)
        rows[name] = digest.hexdigest()
    return rows


def dump_database(target):
    """Stream one consistent dump; the password stays inside the container."""
    command = [DOCKER, "exec", DB, "sh", "-ec",
               'test -n "$MARIADB_ROOT_PASSWORD"; export MYSQL_PWD="$MARIADB_ROOT_PASSWORD"; '
               'exec mariadb-dump --protocol=socket --user=root --single-transaction '
               '--quick --routines --events --triggers --databases bakata']
    deadline = time.monotonic() + 180
    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
        errors = []
        reader = threading.Thread(target=lambda: errors.append(proc.stderr.read(4096)))
        reader.start()
        try:
            with gzip.open(target, "wb", compresslevel=6) as zipped:
                while True:
                    block = proc.stdout.read(1024 * 1024)
                    if not block:
                        break
                    if time.monotonic() > deadline:
                        raise BackupError("database-dump-timeout")
                    zipped.write(block)
            if proc.wait(timeout=max(1, deadline - time.monotonic())) != 0:
                raise BackupError("database-dump-failed")
            reader.join(timeout=5)
        except BaseException:
            proc.kill()
            proc.wait()
            raise


def container_running(name=WP):
    result = run(DOCKER, "inspect", "--format", "{{.State.Running}}", name, timeout=15)
    return result.stdout.decode().strip() == "true"


def archive_wordpress(target, volume_data):
    # Private WhatsApp media is deleted with its chat and after 180 days; a
    # backup copy would outlive both.
    version = run("tar", "--version").stdout
    private_path = "./wp-content/bakata-private-media"
    if version.startswith(b"tar (GNU tar)"):
        exclusion = ("--anchored", "--exclude=" + private_path)
    elif version.startswith(b"bsdtar "):
        exclusion = ("--exclude=^" + private_path,)
    else:
        raise BackupError("unsupported-wordpress-archive-tar")
    run("tar", "-C", str(volume_data), *exclusion, "-czf", str(target), ".",
        timeout=600, stdout=subprocess.DEVNULL)


def backup(*, now=None, root=ROOT, lock=LOCK, marker=MARKER, volume_data=None):
    if os.geteuid() != 0:
        raise BackupError("root-required")
    now = now or dt.datetime.now(dt.timezone.utc)
    root = Path(root)
    if root.is_symlink() or (root.exists() and not root.is_dir()):
        raise BackupError("unsafe-backup-directory")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if root.stat().st_uid != 0 or stat.S_IMODE(root.stat().st_mode) != 0o700:
        raise BackupError("unsafe-backup-permissions")
    if shutil.disk_usage(root).free < MIN_FREE:
        raise BackupError("insufficient-space")
    marker = Path(marker)
    if marker.exists() or marker.is_symlink():
        raise BackupError("installation-unreconciled")
    volume_data = Path(volume_data) if volume_data else VOLUME_ROOT / VOLUME / "_data"
    if volume_data.is_symlink() or not volume_data.is_dir():
        raise BackupError("wordpress-volume-unavailable")
    fd = os.open(lock, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "a+b") as held:
        info = os.fstat(held.fileno())
        if (info.st_uid != 0 or not stat.S_ISREG(info.st_mode)
                or stat.S_IMODE(info.st_mode) != 0o600):
            raise BackupError("unsafe-lock")
        try:
            fcntl.flock(held.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise BackupError("operations-lock-busy") from None
        if marker.exists() or marker.is_symlink():
            raise BackupError("installation-unreconciled")
        destination = root / ("backup-" + now.strftime("%Y%m%dT%H%M%SZ"))
        if destination.exists() or destination.is_symlink():
            raise BackupError("backup-already-exists")
        with tempfile.TemporaryDirectory(prefix=".partial-", dir=root) as temporary:
            stage = Path(temporary) / destination.name
            stage.mkdir(mode=0o700)
            was_running = container_running()
            restart_failed = False
            began = None
            try:
                if was_running:
                    began = time.monotonic()
                    try:
                        run(DOCKER, "stop", "--time", "30", WP, timeout=45)
                    except subprocess.TimeoutExpired:
                        # The stop was issued; the container may already be down.
                        pass
                dump_database(stage / FILES[0])
                archive_wordpress(stage / FILES[1], volume_data)
            finally:
                if was_running:
                    try:
                        run(DOCKER, "start", WP, timeout=60)
                    except (BackupError, subprocess.TimeoutExpired):
                        restart_failed = True
            stopped_seconds = None if began is None else round(time.monotonic() - began, 1)
            if restart_failed:
                # Never report a recovery point while the storefront may be down.
                raise BackupError("wordpress-restart-failed")
            sums = _checksums(stage)
            for name in FILES:
                _fsync(stage / name)
            (stage / "SHA256SUMS").write_text(
                "".join(f"{sums[name]}  {name}\n" for name in FILES), encoding="ascii")
            receipt = {"schema": "bakata-prod-backup-receipt-v1",
                       "captured_at": now.isoformat(),
                       "files": sums,
                       "wordpress_stopped_seconds": stopped_seconds}
            (stage / "receipt.json").write_text(json.dumps(receipt, sort_keys=True) + "\n",
                                                encoding="utf-8")
            for name in ("SHA256SUMS", "receipt.json"):
                _fsync(stage / name)
            _fsync(stage)
            # The executor is the authority on what a recovery point is.
            verify_backup(stage, now=now)
            os.replace(stage, destination)
            _fsync(root)
        return {"status": "backup-created", "backup_name": destination.name,
                "database_sha256": sums[FILES[0]],
                "wordpress_sha256": sums[FILES[1]],
                "wordpress_stopped_seconds": stopped_seconds}


if __name__ == "__main__":
    try:
        print(json.dumps(backup(), sort_keys=True))
    except BackupError as exc:
        print(json.dumps({"status": "blocked", "reason": str(exc)}, sort_keys=True))
        sys.exit(2)
    except Exception as exc:  # noqa: BLE001 - sanitized, never payload text
        print(json.dumps({"status": "blocked", "reason": "unexpected",
                          "error_class": type(exc).__name__}, sort_keys=True))
        sys.exit(2)
