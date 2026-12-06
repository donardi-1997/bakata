#!/usr/bin/env python3
"""QA-only coordinated capture, after an approved operator quiesces writers.
Never stops/restarts services, enables payments, deploys or restores anything.
"""
from __future__ import annotations

import argparse
import base64
import gzip
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import stat
import subprocess
import tarfile
import tempfile
import time
import zlib

try:
    import fcntl
except ImportError:  # Keep pure gate tests importable on Windows; runtime stays fail-closed.
    fcntl = None

HOST = "ip-172-26-4-126"
ROOT = Path("/opt/bakata-qa/candidate")
BASE = Path("/var/backups/bakata-qa")
ENV = Path("/etc/bakata-qa/store.env")
LOCK = Path("/run/lock/bakata-lightsail-qa.lock")
WP = "bakata-lightsail-qa-wordpress-1"
DB = "bakata-lightsail-qa-db-1"
NETWORK = "bakata-lightsail-qa_qa_private"
WP_VOLUME = "bakata-lightsail-qa_wp_data"
DB_VOLUME = "bakata-lightsail-qa_db_data"
TIMER = "bakata-lightsail-qa-wp-cron.timer"
SERVICE = "bakata-lightsail-qa-wp-cron.service"
APPROVAL = "CAPTURE QUIESCED BAKATA QA BACKUP"


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def cmd(args, timeout=25):
    p = subprocess.run(args, capture_output=True, timeout=timeout, check=False)
    require(p.returncode == 0, "inspection-failed")
    return p.stdout


def docker(*args):
    return cmd(["docker", *args])


def inspect(kind, name):
    rows = json.loads(docker(kind, "inspect", name))
    require(isinstance(rows, list) and len(rows) == 1, "inspect-shape")
    return rows[0]


def unit(name):
    require(cmd(["systemctl", "show", "-p", "LoadState", "--value", name]).strip()
            == b"loaded", "cron-unit-missing")
    return cmd(["systemctl", "show", "-p", "ActiveState", "--value", name]).decode().strip()


def secure(path, mode, directory=False):
    s = path.lstat()
    require(path.resolve(strict=True) == path and s.st_uid == 0
            and stat.S_IMODE(s.st_mode) == mode
            and (stat.S_ISDIR(s.st_mode) if directory else stat.S_ISREG(s.st_mode)),
            "private-path-invalid")


def guard_host():
    require(os.geteuid() == 0 and socket.gethostname() == HOST, "wrong-qa-host")
    require(not os.environ.get("DOCKER_HOST") and not os.environ.get("DOCKER_CONTEXT"),
            "docker-override")
    require(docker("context", "inspect", "--format", "{{.Endpoints.docker.Host}}").strip()
            == b"unix:///var/run/docker.sock", "docker-not-local")
    secure(BASE, 0o700, True)
    secure(ENV, 0o600)
    require(ROOT.resolve(strict=True) == ROOT and ROOT.is_dir(), "candidate-path-invalid")


def volume(container, destination, name):
    rows = [x for x in container["Mounts"] if x["Destination"] == destination]
    require(len(rows) == 1, "volume-mount-missing")
    m = rows[0]
    v = inspect("volume", name)
    path = Path("/var/lib/docker/volumes") / name / "_data"
    require(m["Type"] == "volume" and m["Name"] == name and m["RW"] is True
            and m["Source"] == str(path) and v["Name"] == name
            and v["Driver"] == "local" and not v.get("Options")
            and v["Mountpoint"] == str(path) and path.resolve(strict=True) == path
            and path.is_dir(), "volume-identity-mismatch")
    return path


def blockers(state):
    result = []
    for key, expected, reason in (
        ("wp_running", False, "wordpress-writer-not-stopped"),
        ("db_healthy", True, "database-not-healthy"),
        ("timer", "inactive", "cron-timer-not-stopped"),
        ("service", "inactive", "cron-service-not-drained"),
        ("other_volume_writers", 0, "other-volume-writer"),
        ("network_db_only", True, "database-network-not-quiescent"),
        ("db_connections", 0, "database-client-not-drained"),
        ("event_scheduler", "OFF", "database-events-enabled"),
        ("non_innodb", 0, "non-transactional-tables"),
    ):
        if type(state.get(key)) is not type(expected) or state.get(key) != expected:
            result.append(reason)
    return result


def snapshot():
    wp, db = inspect("container", WP), inspect("container", DB)
    wp_path = volume(wp, "/var/www/html", WP_VOLUME)
    db_path = volume(db, "/var/lib/mysql", DB_VOLUME)
    require(wp["Id"] != db["Id"] and wp_path != db_path, "runtime-identity-mismatch")
    require(not db["HostConfig"].get("PortBindings")
            and set(db["NetworkSettings"]["Networks"]) == {NETWORK},
            "database-network-invalid")
    n = inspect("network", NETWORK)
    require(n["Internal"] is True and n["Driver"] == "bridge", "private-network-invalid")
    running = docker("ps", "-q", "--no-trunc").decode().splitlines()
    writers = 0
    for cid in running:
        if cid in (wp["Id"], db["Id"]):
            continue
        c = inspect("container", cid)
        for mount in c["Mounts"]:
            source = Path(mount["Source"])
            if mount.get("RW") is True and any(
                source == p or source.is_relative_to(p) or p.is_relative_to(source)
                for p in (wp_path, db_path)
            ):
                writers += 1
    sql = (
        'export MYSQL_PWD="$MARIADB_ROOT_PASSWORD"; '
        'exec mariadb --user=root --batch --skip-column-names '
        '--database "$MARIADB_DATABASE" --execute '
        "'SELECT @@GLOBAL.event_scheduler;"
        "SELECT COUNT(*) FROM information_schema.TABLES WHERE TABLE_SCHEMA=DATABASE() "
        "AND TABLE_TYPE=\"BASE TABLE\" AND ENGINE<>\"InnoDB\";"
        "SELECT COUNT(*) FROM information_schema.PROCESSLIST WHERE ID<>CONNECTION_ID() "
        "AND USER NOT IN (\"system user\",\"event_scheduler\");'"
    )
    event, engines, connections = docker("exec", DB, "sh", "-ec", sql).decode().splitlines()
    git = ["git", "--no-optional-locks", "-C", str(ROOT)]
    head = cmd(git + ["rev-parse", "HEAD"]).decode().strip()
    status = cmd(git + ["-c", "core.fsmonitor=false", "status", "--porcelain=v1", "-z",
                        "--untracked-files=all"])
    state = {
        "wp_running": wp["State"]["Running"],
        "db_healthy": db["State"]["Running"] and db["State"].get("Health", {}).get("Status") == "healthy",
        "timer": unit(TIMER), "service": unit(SERVICE),
        "other_volume_writers": writers,
        "network_db_only": set(n.get("Containers", {})) == {db["Id"]},
        "db_connections": int(connections), "event_scheduler": event, "non_innodb": int(engines),
        "wp_id": wp["Id"], "db_id": db["Id"], "head": head,
        "status_sha256": hashlib.sha256(status).hexdigest(),
        "dirty_entries": len(status.split(b"\0")[:-1]),
        "wp_image": wp["Image"], "db_image": db["Image"],
    }
    return state, wp_path


def archive(destination, *args):
    # Do not print paths, contents or subprocess diagnostics from private archives.
    p = subprocess.run(["tar", "--one-file-system", "-czf", str(destination), *args],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=180)
    require(p.returncode == 0, "archive-failed")
    p = subprocess.run(["tar", "-tzf", str(destination)], stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, timeout=180)
    require(p.returncode == 0, "archive-verification-failed")


def _tree_stat_key(value):
    return (value.st_dev, value.st_ino, value.st_mode, value.st_size,
            value.st_mtime_ns, value.st_ctime_ns)


def _mount_id(fd):
    """Return Linux's mount ID for an open descriptor; fail closed without procfs."""
    try:
        with open(f"/proc/self/fdinfo/{fd}", encoding="ascii") as stream:
            for line in stream:
                if line.startswith("mnt_id:"):
                    return int(line.partition(":")[2].strip())
    except (OSError, UnicodeError, ValueError) as error:
        raise ValueError("candidate-mount-id-unavailable") from error
    raise ValueError("candidate-mount-id-unavailable")


def inventory_tree(root):
    """Hash a candidate tree without following symlinks or directory races."""
    require(root.resolve(strict=True) == root and root.is_dir()
            and not root.is_symlink(), "candidate-path-invalid")
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    directory = getattr(os, "O_DIRECTORY", 0)
    path_only = getattr(os, "O_PATH", 0)
    require(nofollow and directory and path_only,
            "candidate-no-follow-unavailable")
    rows = []
    observations = []
    file_count = 0
    file_bytes = 0
    root_device = None
    root_mount_id = None

    def record_observation(relative, value):
        observations.append((relative, {
            "path_b64": base64.b64encode(relative).decode("ascii"),
            "device": value.st_dev,
            "inode": value.st_ino,
            "mode": value.st_mode,
            "bytes": value.st_size,
            "mtime_ns": value.st_mtime_ns,
            "ctime_ns": value.st_ctime_ns,
        }))

    def visit(directory_fd, relative, expected_stat):
        nonlocal file_count, file_bytes
        opened_directory = os.fstat(directory_fd)
        require(stat.S_ISDIR(opened_directory.st_mode)
                and opened_directory.st_dev == root_device
                and _tree_stat_key(opened_directory) == _tree_stat_key(expected_stat),
                "candidate-directory-drift")
        with os.scandir(directory_fd) as iterator:
            names = sorted(os.fsencode(entry.name) for entry in iterator)
        for name in names:
            child = relative + (b"/" if relative else b"") + name
            if not relative and name == b".git":
                # GNU tar uses --exclude=./.git for the root checkout metadata.
                continue
            before = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
            require(before.st_dev == root_device, "candidate-cross-device")
            record_observation(child, before)
            row = {
                "path_b64": base64.b64encode(child).decode("ascii"),
                "mode": stat.S_IMODE(before.st_mode),
                "bytes": 0,
            }
            if stat.S_ISDIR(before.st_mode):
                row["type"] = "directory"
                child_fd = os.open(
                    name, os.O_RDONLY | directory | nofollow | getattr(os, "O_CLOEXEC", 0),
                    dir_fd=directory_fd,
                )
                try:
                    opened = os.fstat(child_fd)
                    require(_mount_id(child_fd) == root_mount_id,
                            "candidate-nested-mount")
                    require(_tree_stat_key(opened) == _tree_stat_key(before),
                            "candidate-directory-drift")
                    rows.append((child, row))
                    visit(child_fd, child, opened)
                    after = os.fstat(child_fd)
                    named_after = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
                    require(_tree_stat_key(after) == _tree_stat_key(before)
                            and _tree_stat_key(named_after) == _tree_stat_key(before),
                            "candidate-directory-drift")
                finally:
                    os.close(child_fd)
            elif stat.S_ISREG(before.st_mode):
                row["type"] = "file"
                fd = os.open(
                    name,
                    os.O_RDONLY | nofollow | getattr(os, "O_CLOEXEC", 0)
                    | getattr(os, "O_NONBLOCK", 0),
                    dir_fd=directory_fd,
                )
                try:
                    require(_mount_id(fd) == root_mount_id,
                            "candidate-nested-mount")
                    opened = os.fstat(fd)
                    require(stat.S_ISREG(opened.st_mode)
                            and _tree_stat_key(opened) == _tree_stat_key(before),
                            "candidate-file-drift")
                    digest = hashlib.sha256()
                    size = 0
                    while chunk := os.read(fd, 1024 * 1024):
                        digest.update(chunk)
                        size += len(chunk)
                    after = os.fstat(fd)
                    named_after = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
                    require(size == before.st_size
                            and _tree_stat_key(after) == _tree_stat_key(before)
                            and _tree_stat_key(named_after) == _tree_stat_key(before),
                            "candidate-file-drift")
                    row["bytes"] = size
                    row["sha256"] = digest.hexdigest()
                    file_count += 1
                    file_bytes += size
                    rows.append((child, row))
                finally:
                    os.close(fd)
            elif stat.S_ISLNK(before.st_mode):
                link_fd = os.open(
                    name, path_only | nofollow | getattr(os, "O_CLOEXEC", 0),
                    dir_fd=directory_fd,
                )
                try:
                    require(_mount_id(link_fd) == root_mount_id,
                            "candidate-nested-mount")
                    opened = os.fstat(link_fd)
                    require(stat.S_ISLNK(opened.st_mode)
                            and _tree_stat_key(opened) == _tree_stat_key(before),
                            "candidate-symlink-drift")
                    row["type"] = "symlink"
                    target = os.readlink(name, dir_fd=directory_fd)
                    target_bytes = os.fsencode(target)
                    named_after = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
                    target_after = os.fsencode(os.readlink(name, dir_fd=directory_fd))
                    require(_tree_stat_key(named_after) == _tree_stat_key(before)
                            and target_after == target_bytes,
                            "candidate-symlink-drift")
                    row["bytes"] = len(target_bytes)
                    row["sha256"] = hashlib.sha256(target_bytes).hexdigest()
                    rows.append((child, row))
                finally:
                    os.close(link_fd)
            else:
                raise ValueError("candidate-special-file")
        after_directory = os.fstat(directory_fd)
        require(_tree_stat_key(after_directory) == _tree_stat_key(opened_directory),
                "candidate-directory-drift")

    root_fd = os.open(
        os.fsencode(root),
        os.O_RDONLY | directory | nofollow | getattr(os, "O_CLOEXEC", 0),
    )
    try:
        root_stat = os.fstat(root_fd)
        root_device = root_stat.st_dev
        root_mount_id = _mount_id(root_fd)
        named_root = root.lstat()
        require(_tree_stat_key(root_stat) == _tree_stat_key(named_root),
                "candidate-directory-drift")
        record_observation(b"", root_stat)
        rows.append((b"", {
            "path_b64": "",
            "type": "directory",
            "mode": stat.S_IMODE(root_stat.st_mode),
            "bytes": 0,
        }))
        visit(root_fd, b"", root_stat)
        require(_tree_stat_key(os.fstat(root_fd)) == _tree_stat_key(root_stat)
                and _tree_stat_key(root.lstat()) == _tree_stat_key(root_stat),
                "candidate-directory-drift")
    finally:
        os.close(root_fd)

    entries = [row for _, row in sorted(rows, key=lambda item: item[0])]
    stable_entries = [row for _, row in sorted(observations, key=lambda item: item[0])]
    canonical = (json.dumps(entries, sort_keys=True, separators=(",", ":"),
                            ensure_ascii=True) + "\n").encode("ascii")
    stable_canonical = (json.dumps(stable_entries, sort_keys=True, separators=(",", ":"),
                                   ensure_ascii=True) + "\n").encode("ascii")
    return {
        "schema": "bakata-candidate-tree-sha256-v1",
        "tree_sha256": hashlib.sha256(canonical).hexdigest(),
        "observation_sha256": hashlib.sha256(stable_canonical).hexdigest(),
        "entry_count": len(entries),
        "file_count": file_count,
        "file_bytes": file_bytes,
        "entries": entries,
    }


def _archive_relative_path(name):
    raw = os.fsencode(name)
    if raw in (b".", b"./"):
        return b""
    require(not raw.startswith(b"/"), "candidate-archive-path-invalid")
    if raw.startswith(b"./"):
        raw = raw[2:]
    if raw.endswith(b"/"):
        raw = raw[:-1]
    require(raw
            and all(part not in (b"", b".", b"..") for part in raw.split(b"/")),
            "candidate-archive-path-invalid")
    return raw


def verify_candidate_archive(archive_path, inventory):
    """Hash the actual archive entries and require an exact inventory match."""
    entries = []
    seen = set()
    try:
        with tarfile.open(archive_path, mode="r:gz") as archive_file:
            for member in archive_file:
                relative = _archive_relative_path(member.name)
                require(relative not in seen, "candidate-archive-duplicate-path")
                seen.add(relative)
                row = {
                    "path_b64": base64.b64encode(relative).decode("ascii"),
                    "mode": stat.S_IMODE(member.mode),
                    "bytes": 0,
                }
                if member.isdir():
                    row["type"] = "directory"
                elif member.isfile():
                    stream = archive_file.extractfile(member)
                    require(stream is not None, "candidate-archive-file-unreadable")
                    digest = hashlib.sha256()
                    size = 0
                    with stream:
                        while chunk := stream.read(1024 * 1024):
                            digest.update(chunk)
                            size += len(chunk)
                    require(size == member.size, "candidate-archive-file-size-mismatch")
                    row.update(type="file", bytes=size, sha256=digest.hexdigest())
                elif member.issym():
                    target = os.fsencode(member.linkname)
                    row.update(type="symlink", bytes=len(target),
                               sha256=hashlib.sha256(target).hexdigest())
                else:
                    raise ValueError("candidate-archive-special-file")
                entries.append((relative, row))
    except (tarfile.TarError, OSError, EOFError, zlib.error) as error:
        raise ValueError("candidate-archive-invalid") from error

    actual = [row for _, row in sorted(entries, key=lambda item: item[0])]
    canonical = (json.dumps(actual, sort_keys=True, separators=(",", ":"),
                            ensure_ascii=True) + "\n").encode("ascii")
    archive_tree_sha256 = hashlib.sha256(canonical).hexdigest()
    require(archive_tree_sha256 == inventory["tree_sha256"],
            "candidate-archive-content-mismatch")
    return archive_tree_sha256


def archive_candidate(root, destination):
    """Archive the candidate only if its content inventory is stable."""
    before = inventory_tree(root)
    archive(destination, "--hard-dereference", "--exclude=./.git", "-C", str(root), ".")
    after = inventory_tree(root)
    require(before == after, "candidate-content-drift")
    archive_tree_sha256 = verify_candidate_archive(destination, before)
    return {"inventory": before, "archive_tree_sha256": archive_tree_sha256}


def sha(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def capture(before, wp_path):
    require(not blockers(before), "writers-not-quiesced")
    # A conservative disk floor, not a full capacity forecast.
    require(shutil.disk_usage(BASE).free >= 4 * 1024**3, "insufficient-backup-space")
    work = Path(tempfile.mkdtemp(prefix=".blv-coordinated-", dir=BASE))
    try:
        raw = work / "database.sql"
        with raw.open("xb") as output:
            p = subprocess.run(["docker", "exec", DB, "sh", "-ec",
                'export MYSQL_PWD="$MARIADB_ROOT_PASSWORD"; exec mariadb-dump --user=root '
                '--single-transaction --quick --routines --events --triggers --databases "$MARIADB_DATABASE"'],
                stdout=output, stderr=subprocess.DEVNULL, timeout=180)
        require(p.returncode == 0 and raw.stat().st_size > 0, "database-dump-failed")
        with raw.open("rb") as src, gzip.open(work / "database.sql.gz", "wb") as dst:
            shutil.copyfileobj(src, dst, 1024 * 1024)
        raw.unlink()
        with gzip.open(work / "database.sql.gz", "rb") as stream:
            while stream.read(1024 * 1024):
                pass
        archive(work / "wordpress-volume.tar.gz", "-C", str(wp_path), ".")
        archive(work / "qa-store-config.tar.gz", "-C", str(ENV.parent), ENV.name)
        candidate_archive = archive_candidate(
            ROOT, work / "candidate-worktree.tar.gz"
        )
        candidate_inventory = candidate_archive["inventory"]
        after, after_path = snapshot()
        candidate_final = inventory_tree(ROOT)
        require(not blockers(after) and before == after and wp_path == after_path,
                "quiescence-or-identity-drift")
        require(candidate_inventory == candidate_final, "candidate-content-drift")
        inventory_path = work / "candidate-tree-inventory.json"
        with inventory_path.open("x", encoding="ascii") as stream:
            stream.write(json.dumps(candidate_inventory, sort_keys=True,
                                    separators=(",", ":"), ensure_ascii=True) + "\n")
        files = {p.name: {"sha256": sha(p), "bytes": p.stat().st_size}
                 for p in sorted(work.iterdir())}
        receipt = {"schema": "bakata-blv-coordinated-qa-backup-v1",
                   "state": before, "files": files,
                   "candidate_tree": {
                       "schema": candidate_inventory["schema"],
                       "before_sha256": candidate_inventory["tree_sha256"],
                        "after_archive_sha256": candidate_archive["archive_tree_sha256"],
                       "after_snapshot_sha256": candidate_final["tree_sha256"],
                       "before_observation_sha256": candidate_inventory["observation_sha256"],
                       "after_archive_observation_sha256": candidate_inventory["observation_sha256"],
                       "after_snapshot_observation_sha256": candidate_final["observation_sha256"],
                       "entry_count": candidate_inventory["entry_count"],
                       "file_count": candidate_inventory["file_count"],
                       "file_bytes": candidate_inventory["file_bytes"],
                       "inventory_file": inventory_path.name,
                   },
                   "local_only": True, "restoration_verified": False,
                   "deployment_authorized": False}
        (work / "manifest.json").write_text(json.dumps(receipt, sort_keys=True) + "\n")
        require(all(sha(work / name) == row["sha256"] for name, row in files.items()),
                "backup-digest-drift")
        final = BASE / ("blv-coordinated-" + sha(work / "manifest.json")[:20])
        require(not final.exists() and not final.is_symlink(), "backup-already-exists")
        work.rename(final)
        return {"backup": final.name, "archive_count": len(files),
                "manifest_sha256": sha(final / "manifest.json"), "local_only": True,
                "restoration_verified": False, "deployment_authorized": False}
    finally:
        if work.exists():
            shutil.rmtree(work)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--capture", action="store_true")
    parser.add_argument("--authorization", default="")
    args = parser.parse_args(argv)
    os.umask(0o077)
    try:
        require(fcntl is not None and hasattr(os, "geteuid"), "unsupported-platform")
        require(not args.capture or args.authorization == APPROVAL, "explicit-capture-approval-required")
        guard_host()
        fd = os.open(LOCK, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as lock:
            s = os.fstat(lock.fileno())
            require(stat.S_ISREG(s.st_mode) and s.st_uid == 0 and not s.st_mode & 0o022,
                    "unsafe-lifecycle-lock")
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            state, path = snapshot()
            reasons = blockers(state)
            if args.capture:
                require(not reasons, "writers-not-quiesced")
                print(json.dumps(capture(state, path), sort_keys=True))
                return 0
            print(json.dumps({"decision": "blocked" if reasons else "quiesced-observed",
                              "blockers": reasons, "state": state,
                              "deployment_authorized": False}, sort_keys=True))
            return 2 if reasons else 0
    except (OSError, ValueError, RuntimeError, KeyError, TypeError, subprocess.SubprocessError):
        print('{"decision":"blocked","reason":"qa-backup-preflight-or-capture-failed","deployment_authorized":false}')
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
