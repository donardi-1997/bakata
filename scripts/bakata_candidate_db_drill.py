#!/usr/bin/env python3
"""Candidate-only isolated MariaDB restore drill. Never connect to production.

Run as root on the verified candidate through an authorized SSM command.
Prints only operational metadata and aggregate schema/check results.
On failure the isolated container and volume are preserved for diagnosis.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import time

BACKUP = Path("/var/lib/bakata/restore-staging/backup-20261208T080144Z")
STATE = Path("/var/lib/bakata/restore-staging/rehearsal-20261208")
IMAGE = "mariadb@sha256:3142de550b6cd60c30636e2b260eb2f923fe10a5675e88dc86a8ea09eacda8c5"
CONTAINER = "bakata-restore-drill-v2-20261208"
VOLUME = "bakata-restore-drill-data-v2-20261208"
EXPECTED_HOST = "ip-172-26-0-229"
FILES = {"database.sql.gz", "wordpress.tar.gz", "host-config.tar.gz", "git-commit", "image-ids"}


def run(*args, timeout=90, input_stream=None):
    if input_stream is not None:
        with subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL) as process:
            try:
                for chunk in iter(lambda: input_stream.read(1024 * 1024), b""):
                    process.stdin.write(chunk)
                process.stdin.close()
                rc = process.wait(timeout=timeout)
            except BaseException:
                process.kill()
                process.wait()
                raise
        if rc:
            raise RuntimeError("import-failed")
        return ""
    result = subprocess.run(args, capture_output=True, timeout=timeout)
    if result.returncode:
        raise RuntimeError("command-failed:" + args[0] + ":" + str(result.returncode))
    return result.stdout.decode("utf-8", "replace")


def docker_sql(query):
    return run("docker", "exec", CONTAINER, "sh", "-ec",
               'MYSQL_PWD="$MARIADB_ROOT_PASSWORD" exec mariadb --batch --skip-column-names '
               '--protocol=socket -uroot -e "$1"', "sh", query, timeout=120).strip()


def durable_receipt(report):
    target = STATE / "db-v2-restore-receipt.json"
    if target.exists() or target.is_symlink():
        raise RuntimeError("receipt-already-exists")
    payload = (json.dumps(report, sort_keys=True, separators=(",", ":")) + "\n").encode("ascii")
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(payload)
        stream.flush()
        os.fsync(stream.fileno())
    directory = os.open(STATE, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def verify_backup():
    if Path("/proc/sys/kernel/hostname").read_text().strip() != EXPECTED_HOST:
        raise RuntimeError("wrong-candidate")
    if os.geteuid() != 0 or BACKUP.is_symlink() or STATE.is_symlink():
        raise RuntimeError("unsafe-identity-or-path")
    if not BACKUP.is_dir() or not STATE.is_dir():
        raise RuntimeError("missing-backup-or-staging")
    entries = {}
    for line in (BACKUP / "SHA256SUMS").read_text("ascii").splitlines():
        match = re.fullmatch(r"([0-9a-f]{64})  ([A-Za-z0-9.-]+)", line)
        if not match or match[2] in entries:
            raise RuntimeError("invalid-checksum-manifest")
        entries[match[2]] = match[1]
    if entries.keys() != FILES:
        raise RuntimeError("backup-file-set-mismatch")
    for name, expected in entries.items():
        path = BACKUP / name
        if path.is_symlink() or not path.is_file():
            raise RuntimeError("unsafe-backup-member")
        sha = hashlib.sha256()
        with path.open("rb") as stream:
            for part in iter(lambda: stream.read(1024 * 1024), b""):
                sha.update(part)
        if sha.hexdigest() != expected:
            raise RuntimeError("backup-checksum-mismatch")
    if (BACKUP / "git-commit").read_text("ascii").strip() != "ee6bccce3425ece18f3a9e4f3415e0e05377e47c":
        raise RuntimeError("backup-commit-mismatch")
    return entries["database.sql.gz"]


def main():
    report = {"schema": "bakata-candidate-db-restore-drill-v1",
              "candidate": "bakata-prod-2gb", "commercial_traffic": False}
    try:
        report["database_archive_sha256"] = verify_backup()
        if run("docker", "ps", "-a", "--filter", f"name=^/{CONTAINER}$",
               "--format", "{{.ID}}").strip():
            raise RuntimeError("drill-container-already-exists")
        if run("docker", "volume", "ls", "--filter", f"name=^/{VOLUME}$",
               "--format", "{{.Name}}").strip():
            raise RuntimeError("drill-volume-already-exists")
        # Password lives in a root-only file on the candidate, never in SSM command
        # output or a command-line argument. This file is removed after validation.
        password_file = STATE / "db-v2.env"
        descriptor = os.open(password_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(descriptor, "w") as stream:
            stream.write("MARIADB_ROOT_PASSWORD=" + secrets.token_hex(32) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        try:
            run("docker", "volume", "create", "--label",
                "bakata.purpose=isolated-restore-rehearsal", VOLUME)
            run("docker", "run", "-d", "--name", CONTAINER, "--network", "none",
                "--restart", "no", "--no-healthcheck", "--memory", "768m", "--cpus", "1.5",
                "--label", "bakata.purpose=isolated-restore-rehearsal",
                "--env-file", str(password_file), "-v", VOLUME + ":/var/lib/mysql",
                IMAGE, "--event-scheduler=OFF")
            for attempt in range(90):
                try:
                    if docker_sql("SELECT 1") == "1":
                        break
                except RuntimeError:
                    pass
                time.sleep(2)
            else:
                raise RuntimeError("db-start-timeout")
            if docker_sql("SELECT @@global.event_scheduler") != "OFF":
                raise RuntimeError("scheduler-not-off")
            report["scheduler"] = "OFF"
            with gzip.open(BACKUP / "database.sql.gz", "rb") as source:
                run("docker", "exec", "-i", CONTAINER, "sh", "-ec",
                    'MYSQL_PWD="$MARIADB_ROOT_PASSWORD" exec mariadb --protocol=socket -uroot',
                    input_stream=source, timeout=900)
            report["import_exit_code"] = 0
            # No raw rows, dump text, orders or personally identifiable data logged.
            rows = docker_sql(
                "SELECT COUNT(*),SUM(table_name LIKE '%woocommerce%'),"
                "SUM(table_name LIKE '%wc_orders%') "
                "FROM information_schema.tables WHERE table_schema NOT IN "
                "('mysql','sys','performance_schema','information_schema')")
            counts = [int(x) for x in rows.split("\t")]
            if counts[0] < 10:
                raise RuntimeError("too-few-restored-tables")
            report["schema_table_count"] = counts[0]
            report["woocommerce_table_count"] = counts[1]
            report["hpos_named_table_count"] = counts[2]
            report["schema_names_count"] = int(docker_sql(
                "SELECT COUNT(*) FROM information_schema.schemata WHERE schema_name NOT IN "
                "('mysql','sys','performance_schema','information_schema')"))
            run("docker", "exec", CONTAINER, "sh", "-ec",
                'MYSQL_PWD="$MARIADB_ROOT_PASSWORD" exec mariadb-check --all-databases --check '
                '--silent -uroot', timeout=600)
            report["logical_check_exit_code"] = 0
            run("docker", "restart", CONTAINER, timeout=180)
            for attempt in range(60):
                try:
                    if docker_sql("SELECT 1") == "1":
                        break
                except RuntimeError:
                    pass
                time.sleep(2)
            else:
                raise RuntimeError("restart-timeout")
            if docker_sql("SELECT @@global.event_scheduler") != "OFF":
                raise RuntimeError("scheduler-after-restart")
            if int(docker_sql(
                    "SELECT COUNT(*) FROM information_schema.tables WHERE table_schema NOT IN "
                    "('mysql','sys','performance_schema','information_schema')")) != counts[0]:
                raise RuntimeError("table-count-after-restart")
            report["restart_read_exit_code"] = 0
            report["hpos_core_table_names_present"] = int(docker_sql(
                "SELECT COUNT(*) FROM information_schema.tables WHERE table_schema NOT IN "
                "('mysql','sys','performance_schema','information_schema') "
                "AND table_name IN ('wp_wc_orders','wp_wc_order_addresses',"
                "'wp_wc_order_operational_data','wp_wc_orders_meta')"))
            run("docker", "stop", CONTAINER, timeout=180)
            run("docker", "rm", CONTAINER)
            run("docker", "volume", "rm", VOLUME)
            report["isolated_resources_cleaned"] = True
            report["status"] = "passed"
            durable_receipt(report)
            return 0
        finally:
            password_file.unlink(missing_ok=True)
    except Exception as error:
        report["status"] = "blocked"
        report["error_class"] = type(error).__name__
        report["reason"] = str(error) if isinstance(error, RuntimeError) else "drill-error"
        # Preserve the isolated data volume, not the temporary password held
        # by the container configuration. Never remove an unrelated container.
        try:
            inspected = subprocess.run(["docker", "inspect", CONTAINER],
                                       capture_output=True, timeout=15)
            if inspected.returncode == 0:
                container = json.loads(inspected.stdout)[0]
                if (container["Config"]["Labels"].get("bakata.purpose")
                        == "isolated-restore-rehearsal"
                        and container["HostConfig"]["NetworkMode"] == "none"
                        and any(m.get("Name") == VOLUME and m.get("Destination") == "/var/lib/mysql"
                                for m in container["Mounts"])):
                    subprocess.run(["docker", "rm", "-f", CONTAINER],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   check=True, timeout=30)
                    report["failed_container_credentials_removed"] = True
        except (OSError, ValueError, KeyError, subprocess.SubprocessError):
            report["failed_container_credentials_removed"] = False
        return 2
    finally:
        print(json.dumps(report, sort_keys=True), flush=True)


if __name__ == "__main__":
    sys.exit(main())
