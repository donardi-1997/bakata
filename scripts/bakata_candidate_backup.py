#!/usr/bin/env python3
"""Private, candidate-only recovery point; never uploads to the Dev bucket.

Stop the isolated WordPress writer, dump the still-running isolated database
and archive its named WordPress volume. A distinct restore drill must validate
the recovery point before any timer can be enabled.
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
import tarfile
import tempfile

import bakata_candidate_wp_drill as candidate
import bakata_prod_upstream as upstream
from bakata_candidate_runtime_layer import verify_runtime_release

ROOT = Path("/var/backups/bakata-prod-candidate")
LOCK = Path("/run/lock/bakata-candidate-ops.lock")
FILES = ("database.sql.gz", "wordpress.tar.gz")


def run(*argv, timeout=30):
    p = subprocess.run(argv, capture_output=True, timeout=timeout)
    if p.returncode:
        raise RuntimeError("candidate-backup-step-failed")
    return p.stdout


def mounted_identity(mounts, release, verified):
    """Require exact verified runtime identity and read-only code mounts."""
    release = Path(release)
    commit, digest = release.name.split("-")
    if (verified.get("source_commit") != commit
            or verified.get("manifest_sha256") != digest):
        raise ValueError("backup-runtime-identity-mismatch")
    rows = {m["Destination"]: m for m in mounts}
    if len(rows) != len(mounts):
        raise ValueError("backup-duplicate-mount")
    expected = set(upstream.CODE_MOUNTS)
    expected.update(path for path in upstream.OPTIONAL_MOUNTS if (release / path).is_dir())
    for relative in expected:
        m = rows.get("/var/www/html/" + relative, {})
        if (m.get("Type") != "bind" or m.get("Source") != str(release / relative)
                or m.get("RW") is not False):
            raise ValueError("backup-runtime-mount-mismatch")
    for relative in upstream.OPTIONAL_MOUNTS:
        if relative not in expected and "/var/www/html/" + relative in rows:
            raise ValueError("backup-runtime-mount-mismatch")
    return commit, digest


def inspect():
    rows = json.loads(run("docker", "inspect", candidate.WP, candidate.DB))
    if len(rows) != 2:
        raise ValueError("wrong-containers")
    for row in rows:
        if (row["HostConfig"]["NetworkMode"] != candidate.NETWORK
                or row["HostConfig"]["PortBindings"] != {}
                or row["Config"]["Labels"].get("bakata.purpose") != "isolated-wp-recovery"
                or not row["State"]["Running"]):
            raise ValueError("candidate-not-isolated")
    wp = rows[0]
    mounts = [m for m in wp["Mounts"] if m["Destination"] == "/var/www/html"]
    if len(mounts) != 1 or mounts[0]["Type"] != "volume" or mounts[0]["Name"] != candidate.WP_VOLUME:
        raise ValueError("wp-volume-mismatch")
    path = Path(mounts[0]["Source"])
    expected = Path("/var/lib/docker/volumes") / candidate.WP_VOLUME / "_data"
    if path != expected or path.is_symlink() or not path.is_dir():
        raise ValueError("wp-volume-path-mismatch")
    release = upstream.resolve_release()
    identity = mounted_identity(wp["Mounts"], release, verify_runtime_release(release))
    return path, identity


def application_database():
    """The isolated restored database may lack the bootstrap env variable."""
    sql = ("SELECT schema_name FROM information_schema.schemata "
           "WHERE schema_name NOT IN ('mysql','information_schema','performance_schema','sys')")
    raw = candidate.db_sql(sql)
    names = raw.splitlines()
    if len(names) != 1 or names[0] != "bakata":
        raise ValueError("ambiguous-application-database")
    return names[0]


def dump_database(target):
    command = ["docker", "exec", candidate.DB, "sh", "-ec",
               'test -n "$MARIADB_ROOT_PASSWORD"; export MYSQL_PWD="$MARIADB_ROOT_PASSWORD"; '
               'exec mariadb-dump --protocol=socket --user=root --single-transaction '
               '--quick --routines --events --triggers --databases "$1"',
               "sh", application_database()]
    with subprocess.Popen(command, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE) as proc:
        import threading
        errors = []
        reader = threading.Thread(target=lambda: errors.append(proc.stderr.read(4096)))
        reader.start()
        try:
            with gzip.open(target, "wb", compresslevel=6) as zipped:
                shutil.copyfileobj(proc.stdout, zipped, 1024 * 1024)
            if proc.wait(timeout=180) != 0:
                raise RuntimeError("candidate-dump-failed")
            reader.join(timeout=5)
            if reader.is_alive():
                raise RuntimeError("candidate-dump-diagnostics-unavailable")
        except BaseException:
            proc.kill()
            proc.wait()
            raise


def backup():
    if os.geteuid() or Path("/proc/sys/kernel/hostname").read_text().strip() != "ip-172-26-0-229":
        raise ValueError("wrong-candidate")
    os.umask(0o077)
    if ROOT.is_symlink() or (ROOT.exists() and not ROOT.is_dir()):
        raise ValueError("unsafe-backup-directory")
    ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    if ROOT.stat().st_uid or stat.S_IMODE(ROOT.stat().st_mode) != 0o700:
        raise ValueError("unsafe-backup-permissions")
    if shutil.disk_usage(ROOT).free < 2 * 1024 ** 3:
        raise ValueError("insufficient-space")
    marker = Path("/var/lib/bakata/production/installation-in-progress")
    if marker.exists() or marker.is_symlink():
        raise ValueError("candidate-installation-unreconciled")
    fd = os.open(LOCK, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "a+b") as lock:
        info = os.fstat(lock.fileno())
        if info.st_uid or not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600:
            raise ValueError("unsafe-lock")
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if marker.exists() or marker.is_symlink():
            raise ValueError("candidate-installation-unreconciled")
        volume, identity = inspect()
        destination = ROOT / ("backup-" + dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ"))
        if destination.exists() or destination.is_symlink():
            raise ValueError("backup-already-exists")
        with tempfile.TemporaryDirectory(prefix=".partial-", dir=ROOT) as temporary:
            stage = Path(temporary)
            stopped = False
            try:
                run("docker", "stop", "--time", "30", candidate.WP, timeout=45)
                stopped = True
                dump_database(stage / FILES[0])
                with tarfile.open(stage / FILES[1], "w:gz") as archive:
                    archive.add(volume, arcname="wordpress", recursive=True)
            finally:
                if stopped:
                    run("docker", "start", candidate.WP, timeout=60)
            if inspect() != (volume, identity):
                raise ValueError("backup-runtime-changed")
            with gzip.open(stage / FILES[0], "rb") as stream:
                if b"CREATE TABLE" not in stream.read(1024 * 1024):
                    raise ValueError("database-dump-invalid")
            with tarfile.open(stage / FILES[1], "r:gz") as archive:
                if not any(m.name == "wordpress/wp-config.php" for m in archive):
                    raise ValueError("wordpress-archive-invalid")
            checksums = {}
            for name in FILES:
                digest = hashlib.sha256()
                with (stage / name).open("rb") as stream:
                    for block in iter(lambda: stream.read(1024 * 1024), b""):
                        digest.update(block)
                checksums[name] = digest.hexdigest()
            receipt = {"schema": "bakata-candidate-backup-v1",
                       "candidate": "bakata-prod-2gb", "isolated": True,
                       "production_activated": False,
                       "source_commit": identity[0],
                       "runtime_digest": identity[1],
                       "files": checksums}
            with (stage / "receipt.json").open("x") as stream:
                json.dump(receipt, stream, sort_keys=True)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            with (stage / "SHA256SUMS").open("x", encoding="ascii") as stream:
                stream.write("".join(f"{checksums[name]}  {name}\n" for name in FILES))
                stream.flush()
                os.fsync(stream.fileno())
            for name in FILES:
                with (stage / name).open("rb") as stream:
                    os.fsync(stream.fileno())
            os.replace(stage, destination)
            directory = os.open(ROOT, os.O_DIRECTORY | os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        return {"status": "isolated-backup-created", "receipt_sha256":
                hashlib.sha256((destination / "receipt.json").read_bytes()).hexdigest(),
                "backup_name": destination.name, "restore_verified": False}


if __name__ == "__main__":
    try:
        print(json.dumps(backup(), sort_keys=True))
    except Exception as exc:
        print(json.dumps({"status": "blocked", "error_class": type(exc).__name__}))
        sys.exit(2)
