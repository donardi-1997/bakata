#!/usr/bin/env python3
"""Evidence-only proof on an exclusive GitHub-hosted runner, synthetic data."""
import datetime as dt
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tarfile
import tempfile
from unittest.mock import patch

SOURCE = "d7a4bffbf12e4ec2c2d4b6576b6b09d5ddc1bd28"
ROOT = Path(sys.argv[1]).resolve()
assert os.geteuid() == 0
assert os.environ.get("GITHUB_ACTIONS") == "true"
assert os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
assert subprocess.check_output(["git", "-c", "safe.directory=" + str(ROOT),
    "-C", str(ROOT), "rev-parse", "HEAD"], text=True).strip() == SOURCE
sys.path.insert(0, str(ROOT / "scripts"))

import bakata_checksum_restore_drill as drill
import bakata_candidate_backup_restore_drill as legacy

def command(*args):
    return subprocess.check_output(["docker", *args], text=True, timeout=30).strip()

def inventory():
    return (set(command("ps", "-aq", "--no-trunc").splitlines()),
            set(command("volume", "ls", "-q").splitlines()),
            set(command("network", "ls", "-q", "--no-trunc").splitlines()))

def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()

def fixture(root, name, broken=False):
    backup = root / name
    backup.mkdir(mode=0o700)
    sql = ["CREATE DATABASE c1_synthetic;", "USE c1_synthetic;"]
    for n in range(72):
        sql += [f"CREATE TABLE t{n} (id INT PRIMARY KEY, value VARCHAR(32));",
                f"INSERT INTO t{n} VALUES (1,'synthetic-only');"]
    if broken:
        sql.append("INVALID SQL MUST FAIL;")
    with gzip.open(backup / "database.sql.gz", "wb") as output:
        output.write(("\n".join(sql) + "\n").encode())
    with tarfile.open(backup / "wordpress.tar.gz", "w:gz") as archive:
        for name in ["wp-config.php"] + [f"fixture-{n}.txt" for n in range(100)]:
            data = b"synthetic-only\n"
            row = tarfile.TarInfo("wordpress/" + name)
            row.size = len(data)
            archive.addfile(row, io.BytesIO(data))
    raw = "".join(sha(backup / name) + "  " + name + "\n" for name in drill.FILES[:2])
    (backup / "SHA256SUMS").write_text(raw, encoding="ascii")
    for filename in drill.FILES:
        (backup / filename).chmod(0o600)
    return backup, sha(backup / "SHA256SUMS")

def main():
    os.umask(0o077)
    assert not Path("/var/backups/bakata-prod-candidate").exists()
    assert not Path("/etc/bakata-commerce").exists()
    assert not {drill.up.WP, drill.up.DB} & set(command("ps", "-a", "--format", "{{.Names}}").splitlines())
    command("image", "inspect", legacy.candidate.MYSQL_IMAGE)
    baseline = inventory()
    with tempfile.TemporaryDirectory(prefix="c1-checksum-proof-", dir="/var/lib") as tmp:
        root = Path(tmp)
        lock = root / "ops.lock"
        lock.touch(mode=0o600)
        original_lock = drill.outer.operations_lock
        timestamp = dt.datetime.now(dt.timezone.utc)
        # Only host identity and filesystem locations are substituted.
        # Real locks, custody, checksums, extraction, Docker and SQL import.
        with patch.object(drill.up, "HOST", Path("/proc/sys/kernel/hostname").read_text().strip()), \
             patch.object(drill.outer, "BACKUP_ROOT", root), \
             patch.object(drill.outer, "LOCK", lock), \
             patch.object(drill.outer, "operations_lock", lambda: original_lock(lock)):
            name = "backup-" + (timestamp-dt.timedelta(seconds=2)).strftime("%Y%m%dT%H%M%SZ")
            good, pin = fixture(root, name)
            result = drill.drill(name, pin)
            assert result["restored_file_count"] == 101 and result["restored_table_count"] == 72
            assert result["network"] == "none" and result["wordpress_bootstrapped"] is False
            assert result["deployment_authorized"] is False and result["production_activated"] is False
            assert json.loads((good/drill.RECEIPT).read_text()) == result
            assert (good/drill.RECEIPT).stat().st_mode & 0o777 == 0o600
            assert inventory() == baseline
            print("C1_CHECKSUM_RESTORE_NATIVE_SUCCESS PASS", flush=True)
            try:
                drill.drill(name, pin)
            except ValueError as exc:
                assert str(exc) == "restore-receipt-already-exists"
            else:
                raise AssertionError("duplicate receipt accepted")
            bad_name = "backup-" + timestamp.strftime("%Y%m%dT%H%M%SZ")
            bad, bad_pin = fixture(root, bad_name, broken=True)
            try:
                drill.drill(bad_name, bad_pin)
            except RuntimeError:
                pass
            else:
                raise AssertionError("invalid SQL accepted")
            assert not (bad/drill.RECEIPT).exists()
            assert inventory() == baseline
            assert not list(root.glob(".checksum-restore-*"))
            print("C1_CHECKSUM_RESTORE_NATIVE_FAILURE_CLEANUP PASS", flush=True)
    assert inventory() == baseline
    print(json.dumps({"source":SOURCE,"synthetic":True,"production_access":False,
        "restored_files":101,"restored_tables":72,"cleanup_verified":True}), flush=True)

if __name__ == "__main__":
    main()
