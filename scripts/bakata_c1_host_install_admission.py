"""Read-only native C1 host-install admission candidate.

No installer dispatch, unit stop/start, mask, daemon-reload or authorization
issuance. The existing shared operations lock is held throughout collection.
The receipt is observation only: it cannot admit live root writes.
"""
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import stat

import build_c1_host_package as package
import bakata_c1_host_containment as host
import bakata_c1_swap_journal as journal
import bakata_prod_release_executor as outer
import bakata_prod_upstream as upstream

AUTH = Path("/etc/bakata-commerce/host-package-admission.json")
SCHEMA = "bakata-c1-host-package-admission-v1"
UNITS = (
    "bakata-prod-runtime.service",
    "bakata-wordpress-upstream-prepare.service",
    "bakata-wordpress-upstream.service",
    "bakata-wordpress-upstream.socket",
    "bakata-scheduler-runner.service",
    "bakata-scheduler-runner.timer",
    "nginx.service",
    "cron.service",
)
GUARDED_UNITS = UNITS[:6]
GUARD_DROPIN = "90-c1-package-barrier.conf"
GUARD_STATE = Path("/var/lib/bakata-c1-package-barrier")
GUARD_CONTENT = ("[Unit]\n"
                 "AssertPathIsDirectory=/var/lib/bakata-c1-package-barrier\n"
                 "AssertPathExists=!/var/lib/bakata-c1-package-barrier/pending.json\n"
                 "AssertPathExists=!/var/lib/bakata-c1-package-barrier/pending.json.bakata-c1-stage\n").encode()
PROPS = ("LoadState", "ActiveState", "SubState", "Job", "UnitFileState",
         "FragmentPath", "DropInPaths", "NeedDaemonReload")
CONTAINER_FORMAT = ('{"id":{{json .Id}},"running":{{json .State.Running}},'
                    '"status":{{json .State.Status}},'
                    '"restart":{{json .HostConfig.RestartPolicy.Name}}}')
MAX_FILE = 2 * 1024 * 1024
SHA = re.compile(r"[0-9a-f]{64}")
COMMIT = re.compile(r"[0-9a-f]{40}")


def require(ok, message):
    if not ok:
        raise ValueError(message)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def parse(raw):
    return json.loads(raw, object_pairs_hook=journal.unique)


def valid_digest(value):
    return isinstance(value, str) and SHA.fullmatch(value) is not None


def validate_authorization(row, *, source, digest, machine, now, recovering=False):
    require(type(row) is dict and set(row) == {
        "schema", "host", "machine_sha256", "review", "source_commit",
        "archive_sha256", "issued_at", "expires_at", "expected"
    } and row["schema"] == SCHEMA and row["host"] == upstream.HOST
        and isinstance(source, str) and COMMIT.fullmatch(source)
        and valid_digest(digest) and valid_digest(machine)
        and row["source_commit"] == source and row["archive_sha256"] == digest
        and row["machine_sha256"] == machine
        and isinstance(row["review"], str) and 0 < len(row["review"].strip()) <= 256
        and type(row["expected"]) is dict, "host-install-admission-binding")
    try:
        issued = dt.datetime.fromisoformat(row["issued_at"])
        expires = dt.datetime.fromisoformat(row["expires_at"])
        valid = (issued.utcoffset() == expires.utcoffset() == now.utcoffset() == dt.timedelta(0)
                 and issued <= now and (recovering or now < expires)
                 and dt.timedelta(0) < expires - issued <= dt.timedelta(hours=24))
    except (TypeError, ValueError, OverflowError, AttributeError):
        valid = False
    require(valid, "host-install-admission-time")
    return row


def unit_row(raw, name, *, guarded=False):
    result = {}
    for line in raw.decode("utf-8").splitlines():
        key, sep, value = line.partition("=")
        require(sep and key in PROPS and key not in result, "host-install-unit-properties")
        result[key] = value
    require(set(result) == set(PROPS), "host-install-unit-properties")
    expected_dropin = ("/etc/systemd/system/" + name + ".d/" + GUARD_DROPIN
                       if guarded and name in GUARDED_UNITS else "")
    known_nginx = "/etc/systemd/system/nginx.service.d/bakata-runtime.conf"
    require(result["LoadState"] == "loaded"
            and result["ActiveState"] == "inactive"
            and result["SubState"] == "dead"
            and result["Job"] in ("", "0")
            and result["NeedDaemonReload"] == "no"
            and result["UnitFileState"] in ("disabled", "static", "enabled", "indirect")
            and result["FragmentPath"].startswith("/")
            and (result["DropInPaths"] == expected_dropin or
                 (name == "nginx.service" and result["DropInPaths"] == known_nginx)),
            "host-install-unit-not-quiescent")
    return result


def container_row(raw, ident):
    row = parse(raw)
    require(type(row) is dict and set(row) == {"id", "running", "status", "restart"}
            and row["id"] == ident and valid_digest(ident)
            and row["running"] is False and row["status"] in ("exited", "created")
            and row["restart"] == "no", "host-install-container-not-quiescent")
    return row


def collect_containers(command):
    def ids():
        values = command("/usr/bin/docker", "ps", "-aq", "--no-trunc").decode("ascii").splitlines()
        require(len(values) <= 64 and len(set(values)) == len(values)
                and all(valid_digest(v) for v in values), "host-install-container-inventory")
        return sorted(values)
    before = ids()
    require(bool(before), "host-install-container-inventory-empty")
    rows = {ident: container_row(command("/usr/bin/docker", "inspect", "--type=container",
                                        "--format", CONTAINER_FORMAT, ident), ident)
            for ident in before}
    require(ids() == before, "host-install-container-inventory-drift")
    return rows


def collect_units(command, *, guarded=False):
    return {name: unit_row(command("/usr/bin/systemctl", "show",
                                  *("--property=" + p for p in PROPS), name), name, guarded=guarded)
            for name in UNITS}


def private_directory(path):
    row = path.lstat()
    require(stat.S_ISDIR(row.st_mode) and row.st_uid == row.st_gid == 0
            and not row.st_mode & 0o022, "host-install-unsafe-parent:" + str(path))
    require(not os.listxattr(path, follow_symlinks=False),
            "host-install-unsupported-parent-metadata:" + str(path))


def installed_file(path):
    # Never follow directory aliases or dangling symlinks. A reviewed host
    # with ACLs, xattrs, hardlinks or special ownership needs a different
    # restoration contract, not silent stripping of metadata.
    for parent in reversed(path.parents):
        private_directory(parent)
    if not os.path.lexists(path):
        return None
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        mode = stat.S_IMODE(info.st_mode)
        require(stat.S_ISREG(info.st_mode) and info.st_uid == info.st_gid == 0
                and info.st_nlink == 1 and not mode & 0o7022
                and info.st_size <= MAX_FILE and not os.listxattr(stream.fileno()),
                "host-install-unsupported-file:" + str(path))
        raw = stream.read(MAX_FILE + 1)
        after = os.fstat(stream.fileno())
        named = path.lstat()
        identity = lambda s: (s.st_dev, s.st_ino, s.st_size, s.st_mode,
                              s.st_uid, s.st_gid, s.st_nlink, s.st_mtime_ns, s.st_ctime_ns)
        require(identity(info) == identity(after) == identity(named)
                and len(raw) == info.st_size, "host-install-file-drift:" + str(path))
    return {"sha256": sha(raw), "bytes": len(raw), "mode": format(mode, "04o"),
            "uid": 0, "gid": 0}


def verify_guard_files():
    """Native read-only fresh admission; never provision or remove guards."""
    for parent in reversed(GUARD_STATE.parents):
        private_directory(parent)
    private_directory(GUARD_STATE)
    require(stat.S_IMODE(GUARD_STATE.lstat().st_mode) == 0o700,
            "host-install-guard-state-mode")
    for name in ("pending.json", "pending.json.bakata-c1-stage"):
        try:
            (GUARD_STATE / name).lstat()
        except FileNotFoundError:
            continue
        raise ValueError("host-install-guard-pending")
    expected = {"sha256": sha(GUARD_CONTENT), "bytes": len(GUARD_CONTENT),
                "mode": "0644", "uid": 0, "gid": 0}
    for unit in GUARDED_UNITS:
        path = Path("/etc/systemd/system") / (unit + ".d") / GUARD_DROPIN
        require(installed_file(path) == expected, "host-install-guard-file-drift:" + unit)


def collect_files():
    result = {}
    for name, _ in sorted(package.sources().values()):
        path = Path(name)
        require(not os.path.lexists(path.with_name(path.name + ".bakata-c1-stage")),
                "host-install-stage-present")
        result[name] = installed_file(path)
    return result


def require_match(row, actual):
    require(set(actual) == {"units", "containers", "files"}
            and row["expected"] == actual, "host-install-reviewed-inventory-drift")


def require_identity():
    require(os.geteuid() == os.getegid() == 0
            and Path("/proc/sys/kernel/hostname").read_text().strip() == upstream.HOST,
            "host-install-wrong-host")
    machine = host.read_private(Path("/etc/machine-id")).strip()
    require(re.fullmatch(rb"[0-9a-f]{32}", machine) and machine != b"0" * 32,
            "host-install-machine-id-invalid")
    return sha(machine)


def observe(*, repository, source, archive, digest, guarded=False):
    """Collect only after a separately reviewed admission exists.

    The stopped state must be established independently before obtaining
    this lock. Stopping the runtime unit while holding the lock deadlocks
    its existing ExecStop. This function never stops anything.
    """
    machine = require_identity()
    lock = outer.LOCK.lstat()
    require(stat.S_ISREG(lock.st_mode) and lock.st_uid == lock.st_gid == 0
            and lock.st_nlink == 1 and stat.S_IMODE(lock.st_mode) == 0o600,
            "host-install-lock-unavailable")
    require(sha(archive) == digest, "host-install-archive-digest")
    package.verify_archive(repository, source, archive)
    with outer.operations_lock():
        raw = host.read_private(AUTH, private=True)
        row = parse(raw)
        validate_authorization(row, source=source, digest=digest, machine=machine,
                               now=dt.datetime.now(dt.timezone.utc))
        def collect():
            if guarded:
                verify_guard_files()
            units = (collect_units(host.command, guarded=True) if guarded
                     else collect_units(host.command))
            return {"units": units,
                    "containers": collect_containers(host.command),
                    "files": collect_files()}
        actual = collect()
        require_match(row, actual)
        require_match(row, collect())
        require(require_identity() == machine and host.read_private(AUTH, private=True) == raw,
                "host-install-admission-drift")
        validate_authorization(row, source=source, digest=digest, machine=machine,
                               now=dt.datetime.now(dt.timezone.utc))
        return {"schema": "bakata-c1-host-package-observation-v1",
                "source_commit": source, "archive_sha256": digest,
                "admission_sha256": sha(raw), "inventory_sha256": sha(
                    json.dumps(actual, sort_keys=True, separators=(",", ":")).encode()),
                "state": "reviewed-stopped-inventory-observed",
                "guarded": guarded,
                "installation_authorized": False, "installation_performed": False,
                "deployment_authorized": False, "activation_authorized": False}
