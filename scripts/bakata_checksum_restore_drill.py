#!/usr/bin/env python3
"""Restore the exact current checksum-format backup into disposable resources.

Not a release executor. Does not bootstrap WordPress, change production
containers, restore a live database or authorize deployment. Requires explicit
operator invocation, the independent SHA256SUMS pin and the operations lock.
"""
import argparse
import datetime as dt
import json
import os
from pathlib import Path
import re
import stat
import tempfile

import bakata_prod_release_executor as outer
import bakata_prod_upstream as up
import bakata_c1_host_containment as host

RECEIPT = "checksum-restore-drill-receipt.json"
SCHEMA = "bakata-prod-checksum-restore-v1"
FILES = ("database.sql.gz", "wordpress.tar.gz", "SHA256SUMS")


def check_custody(base):
    for directory in (base, *base.parents):
        info = directory.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise ValueError("backup-directory-custody")
    for name in FILES:
        info = (base / name).lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) not in (0o400, 0o600) or info.st_size <= 0):
            raise ValueError("backup-file-custody")


def admit(name, manifest_sha, now):
    if not isinstance(name, str) or outer._stamp(name) is None:
        raise ValueError("backup-name-invalid")
    if not isinstance(manifest_sha, str) or not re.fullmatch("[0-9a-f]{64}", manifest_sha):
        raise ValueError("independent-manifest-pin-required")
    base = outer.BACKUP_ROOT / name
    check_custody(base)
    latest = sorted(p.name for p in outer.BACKUP_ROOT.iterdir() if outer._stamp(p.name) is not None)
    if not latest or latest[-1] != name:
        raise ValueError("backup-not-latest")
    if host.sha(host.read_private(base / "SHA256SUMS", private=True)) != manifest_sha:
        raise ValueError("backup-manifest-pin-mismatch")
    evidence = outer.verify_backup(base, now)
    return base, evidence


def drill(name, manifest_sha):
    if os.geteuid() != 0 or Path("/proc/sys/kernel/hostname").read_text().strip() != up.HOST:
        raise ValueError("wrong-host")
    # The legacy restore functions are imported only when actually invoked.
    from bakata_candidate_backup_restore_drill import restore_files, restore_database

    if not outer.LOCK.is_file() or outer.LOCK.is_symlink():
        raise ValueError("operations-lock-unavailable")
    with outer.operations_lock():
        base, evidence = admit(name, manifest_sha, dt.datetime.now(dt.timezone.utc))
        target = base / RECEIPT
        if os.path.lexists(target):
            raise ValueError("restore-receipt-already-exists")
        with tempfile.TemporaryDirectory(prefix=".checksum-restore-", dir=outer.BACKUP_ROOT) as tmp:
            file_count = restore_files(base / FILES[1], Path(tmp))
            table_count = restore_database(base / FILES[0], bounded=True)
        after, verified = admit(name, manifest_sha, dt.datetime.now(dt.timezone.utc))
        if after != base or verified != evidence:
            raise ValueError("backup-changed-during-restore")
        result = dict(schema=SCHEMA, status="verified-disposable-restore",
                      backup=name, manifest_sha256=manifest_sha, **evidence,
                      restored_file_count=file_count, restored_table_count=table_count,
                      verified_at=dt.datetime.now(dt.timezone.utc).isoformat(),
                      network="none", wordpress_bootstrapped=False,
                      production_activated=False, deployment_authorized=False)
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w") as output:
            output.write(json.dumps(result, sort_keys=True) + "\n")
            output.flush()
            os.fsync(output.fileno())
        outer._sync_directory(base)
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backup", required=True)
    parser.add_argument("--manifest-sha256", required=True)
    parser.add_argument("--execute-isolated-restore", action="store_true", required=True)
    args = parser.parse_args()
    os.umask(0o077)
    try:
        print(json.dumps(drill(args.backup, args.manifest_sha256), sort_keys=True))
    except Exception as exc:
        # Do not expose SQL, file names within the archive or credentials.
        print(json.dumps({"status": "blocked", "error_class": type(exc).__name__}))
        raise SystemExit(2) from None


if __name__ == "__main__":
    main()
