"""BCO-12: production release executor core (rehearsable, fail-closed).

Shares the persistent operations lock and the installation marker with the
production backup tooling owned by the recovery workstream:
``/run/lock/bakata-candidate-ops.lock`` and
``/var/lib/bakata/production/installation-in-progress``.

The transaction is: lock, exclusive marker, verified backup, verified immutable
release, atomic pointer switch, smoke, receipt; any failure restores the exact
previous pointer. A durable journal allows recovery after an interruption.

Nothing here directly talks to AWS or Docker. A reviewed runtime_apply callback
must recreate and verify the actual consumer after both pointer changes. Without
it this is only a pointer rehearsal, never a production activation mechanism.
"""
import contextlib
import datetime as dt
import gzip
import hashlib
import json
import os
import re
import stat
import subprocess
import tarfile
from pathlib import Path

LOCK = Path("/run/lock/bakata-candidate-ops.lock")
PACKAGE_GUARD = Path("/usr/local/lib/bakata-c1-package-guard/check.py")
PACKAGE_GUARD_SHA256 = "b112c942d6262e91fd7a78b02a7957d10f740454804e6fb52b1fe4f2892820dd"
BACKUP_ROOT = Path("/var/backups/bakata-prod-candidate")
MARKER = Path("/var/lib/bakata/production/installation-in-progress")
JOURNAL = Path("/var/lib/bakata/production/release-journal.json")
RELEASES = Path("/srv/bakata/releases")
CURRENT = Path("/srv/bakata/current")
MAX_BACKUP_AGE = dt.timedelta(hours=24)
# Root-only marker created only after the runtime activation contract is agreed.
ACTIVATION = Path("/etc/bakata/runtime-consumes-current")
LEDGER = Path("/var/lib/bakata/production/release-ledger.jsonl")
CLI_SCHEMA = "bakata-prod-release-cli-v1"
SHA_TEXT = re.compile(r"[a-f0-9]{40}")
CID_TEXT = re.compile(r"[a-f0-9]{64}")
RECEIPT_SCHEMA = "bakata-prod-release-receipt-v1"
RELEASE_SCHEMA = "bakata-release-manifest-v1"
BACKUP_FILES = ("database.sql.gz", "wordpress.tar.gz")
WRITE_CLASSES = ("orders", "payments", "webhooks", "inventory", "refunds",
                 "fulfillment", "customer_changes", "scheduled_jobs", "other")


def assess_data_recovery(*, writes, fence_verified=False):
    """Conservative advisory only: never authorizes a production DB restore.

    Counts must cover the whole post-backup interval and every writer. None or
    missing categories mean unknown, not zero. The caller must independently
    establish those facts; this function neither observes nor fences writers.
    """
    known = (type(writes) is dict and set(writes) == set(WRITE_CLASSES)
             and all(type(count) is int and count >= 0 for count in writes.values()))
    if fence_verified is not True or not known:
        reason = "write-history-or-fence-unverified"
    elif any(writes.values()):
        reason = "post-backup-writes-require-reconciliation"
    else:
        reason = "manual-reviewed-restore-only"
    return {"production_automatic_restore": False,
            "commercial_recovery_verified": False,
            "decision": "reconciliation-required" if reason != "manual-reviewed-restore-only"
                        else "operator-review-required",
            "reason": reason}


def digest(path):
    value = hashlib.sha256()
    with open(path, "rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            value.update(block)
    return value.hexdigest()


def _regular(path):
    path = Path(path)
    return path.is_file() and not path.is_symlink()


def _sync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


@contextlib.contextmanager
def operations_lock(path=LOCK):
    """Exclusive non-blocking lock on the shared persistent operations file."""
    import fcntl
    path = Path(path)
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "a+b") as lock:
        info = os.fstat(lock.fileno())
        if (info.st_uid != os.geteuid() or not stat.S_ISREG(info.st_mode)
                or stat.S_IMODE(info.st_mode) != 0o600):
            raise ValueError("unsafe-lock")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise ValueError("operations-lock-busy")
        yield


class PackageGuardError(ValueError):
    pass


def require_package_clear():
    """Fail closed on missing, unsafe or refusing independent guard.

    Execute the exact bytes read from a root-owned file, not a path resolved
    a second time. The digest is pinned here; provisioning is a separate native gate.
    """
    try:
        if os.geteuid() != 0 or os.getegid() != 0:
            raise ValueError("package-guard-root-required")
        for parent in reversed(PACKAGE_GUARD.parents):
            info = parent.lstat()
            if (not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_gid != 0
                    or info.st_mode & 0o022 or os.listxattr(parent, follow_symlinks=False)):
                raise ValueError("package-guard-custody")
        fd = os.open(PACKAGE_GUARD, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_gid != 0
                    or stat.S_IMODE(info.st_mode) != 0o644 or info.st_nlink != 1
                    or not 0 < info.st_size <= 8192 or os.listxattr(stream.fileno())):
                raise ValueError("package-guard-custody")
            raw = stream.read(8193)
            if len(raw) != info.st_size or hashlib.sha256(raw).hexdigest() != PACKAGE_GUARD_SHA256:
                raise ValueError("package-guard-drift")
        result = subprocess.run(("/usr/bin/python3", "-I", "-B", "-"), input=raw,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                timeout=10, env={"PATH": "/usr/bin:/bin", "LANG": "C"})
        if result.returncode != 0:
            raise ValueError("package-guard-refused")
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise PackageGuardError("c1-package-guard-blocked") from exc


def require_package_clear_for(*, current=None, journal=None, marker=None):
    """Native-path transactions cannot skip the guard; fixtures are separate."""
    if any(value is not None and Path(value) == expected for value, expected in
           ((current, Path("/srv/bakata/current")),
            (journal, Path("/var/lib/bakata/production/release-journal.json")),
            (marker, Path("/var/lib/bakata/production/installation-in-progress")))):
        require_package_clear()


def _stamp(name):
    match = re.fullmatch(r"backup-([0-9]{8}T[0-9]{6}Z)", name)
    if not match:
        return None
    try:
        return dt.datetime.strptime(match.group(1), "%Y%m%dT%H%M%SZ").replace(tzinfo=dt.timezone.utc)
    except ValueError:
        return None


def verify_backup(folder, now=None, max_age=MAX_BACKUP_AGE):
    """A recovery point counts only with complete, matching and fresh bytes."""
    folder = Path(folder)
    if folder.is_symlink() or not folder.is_dir():
        raise ValueError("invalid-backup")
    captured = _stamp(folder.name)
    if captured is None:
        raise ValueError("invalid-backup")
    if now is not None and (now.astimezone(dt.timezone.utc) - captured > max_age
                            or captured > now.astimezone(dt.timezone.utc) + dt.timedelta(minutes=5)):
        raise ValueError("backup-too-old")
    manifest = folder / "SHA256SUMS"
    if not _regular(manifest):
        raise ValueError("invalid-backup-manifest")
    rows = {}
    for line in manifest.read_text(encoding="ascii").splitlines():
        match = re.fullmatch(r"([a-f0-9]{64})  (\S+)", line)
        if not match or match.group(2) in rows or match.group(2) not in BACKUP_FILES:
            raise ValueError("invalid-backup-manifest")
        rows[match.group(2)] = match.group(1)
    if set(rows) != set(BACKUP_FILES):
        raise ValueError("incomplete-backup")
    for name, expected in rows.items():
        path = folder / name
        if not _regular(path) or path.stat().st_size <= 0 or digest(path) != expected:
            raise ValueError("backup-checksum-mismatch")
    with gzip.open(folder / BACKUP_FILES[0], "rb") as stream:
        if b"CREATE TABLE" not in stream.read(1024 * 1024):
            raise ValueError("database-dump-invalid")
    with tarfile.open(folder / BACKUP_FILES[1], "r:gz") as archive:
        if not any(member.name.endswith("wp-config.php") for member in archive):
            raise ValueError("wordpress-archive-invalid")
    return {"captured": captured.isoformat(),
            "database_sha256": rows[BACKUP_FILES[0]],
            "wordpress_sha256": rows[BACKUP_FILES[1]]}


def verify_release(release):
    """Every file in the immutable release must match its manifest digest."""
    release = Path(release)
    if release.is_symlink() or not release.is_dir():
        raise ValueError("invalid-release")
    if (release / "runtime-manifest.json").exists() or (release / "runtime-manifest.json").is_symlink():
        from bakata_candidate_runtime_layer import verify_runtime_release
        return verify_runtime_release(release)
    manifest = release / "release-manifest.json"
    if not _regular(manifest):
        raise ValueError("invalid-release-manifest")
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        raise ValueError("invalid-release-manifest")
    files = data.get("files") if type(data) is dict else None
    if (type(data) is not dict or data.get("schema") != RELEASE_SCHEMA
            or type(files) is not dict or not 0 < len(files) <= 5000):
        raise ValueError("invalid-release-manifest")
    for name, expected in files.items():
        relative = Path(name)
        if (relative.is_absolute() or ".." in relative.parts or not isinstance(expected, str)
                or not re.fullmatch(r"[a-f0-9]{64}", expected)):
            raise ValueError("unsafe-release-path")
        path = release / relative
        if not _regular(path) or digest(path) != expected:
            raise ValueError("release-file-mismatch")
    return {"files": len(files), "manifest_sha256": digest(manifest)}


def _point(current, target):
    current = Path(current)
    target = Path(target)
    if not target.is_absolute() or target.is_symlink() or not target.is_dir():
        raise ValueError("invalid-release-target")
    if current.is_symlink():
        previous = Path(os.readlink(current))
        if not previous.is_absolute():
            raise ValueError("invalid-previous-pointer")
    elif current.exists() or current.is_symlink():
        raise ValueError("current-not-symlink")
    else:
        previous = None
    staging = current.with_name(current.name + ".next")
    if staging.exists() or staging.is_symlink():
        raise ValueError("staging-pointer-exists")
    os.symlink(str(target), staging)
    os.replace(staging, current)
    _sync_directory(current.parent)
    return previous


def write_journal(path, row):
    path = Path(path)
    parent = path.parent
    if parent.is_symlink() or (parent.exists() and not parent.is_dir()):
        raise ValueError("unsafe-journal-directory")
    parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    raw = json.dumps(row, sort_keys=True, separators=(",", ":")).encode()
    staging = path.with_name(path.name + ".tmp")
    fd = os.open(staging, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    try:
        os.write(fd, raw)
        os.fsync(fd)
    finally:
        os.close(fd)
    os.replace(staging, path)
    _sync_directory(parent)


def read_journal(path):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return {"schema": RECEIPT_SCHEMA, "state": "reconciliation-required"}
    return data if type(data) is dict and data.get("schema") == RECEIPT_SCHEMA else {
        "schema": RECEIPT_SCHEMA, "state": "reconciliation-required"}


def c1_marker_bytes(transaction):
    if not isinstance(transaction, str) or not CID_TEXT.fullmatch(transaction):
        raise ValueError("invalid-c1-marker-transaction")
    return ("bakata-c1-installation-v1:" + transaction + "\n").encode("ascii")


def read_installation_marker(path):
    """Read only bounded, private marker bytes; never follow links."""
    path = Path(path)
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1
            or info.st_size > 128):
        raise ValueError("installation-marker-unsafe")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as stream:
        actual = os.fstat(stream.fileno())
        if (actual.st_dev, actual.st_ino, actual.st_size) != (info.st_dev, info.st_ino, info.st_size):
            raise ValueError("installation-marker-changed")
        raw = stream.read(129)
    if len(raw) != info.st_size:
        raise ValueError("installation-marker-changed")
    return raw


def require_c1_marker(path, transaction):
    if read_installation_marker(path) != c1_marker_bytes(transaction):
        raise ValueError("c1-installation-marker-transaction-drift")


def install(*, release, backup, current=CURRENT, journal=JOURNAL, marker=MARKER,
            lock_factory=operations_lock, smoke, now=None, runtime_apply=None,
            migration_policy="unknown", activation=None, runtime_preflight=None,
            c1_transaction=None, c1_finalize=None):
    """One release transaction. Raises on any unmet gate; never half-claims success."""
    now = now or dt.datetime.now(dt.timezone.utc)
    marker = Path(marker)
    receipt = {"schema": RECEIPT_SCHEMA, "state": "starting", "release": str(release),
               "created": now.isoformat(), "verified": False,
               "commercial_recovery_verified": False,
               "migration_policy": migration_policy,
               "verification_scope": "runtime-callback" if runtime_apply else "pointer-only"}
    with lock_factory():
        require_package_clear_for(current=current, journal=journal, marker=marker)
        if c1_transaction is not None and (
                not isinstance(c1_transaction, str) or not CID_TEXT.fullmatch(c1_transaction)
                or runtime_apply is None or runtime_preflight is None or not callable(c1_finalize)):
            raise ValueError("invalid-c1-release-transaction")
        if c1_transaction is None and c1_finalize is not None:
            raise ValueError("unbound-c1-finalizer")
        if c1_transaction is not None and activation is not None and activation_state(activation) != "active":
            raise ValueError("c1-requires-existing-release-activation")
        bound = False
        finalized = False
        def persist(row):
            nonlocal bound
            if c1_transaction is not None:
                row = dict(row, c1_transaction=c1_transaction)
                # Conservatively retain marker if the durable write is interrupted.
                bound = True
            write_journal(journal, row)
        def finalize():
            nonlocal finalized
            if c1_transaction is not None:
                _finalize_c1(journal, c1_finalize, c1_transaction)
                finalized = True
        if runtime_preflight is not None:
            runtime_preflight()
        if runtime_apply is not None and migration_policy not in ("no-data-change", "backward-compatible"):
            raise ValueError("migration-compatibility-unverified")
        if journal_block(journal):
            raise ValueError("reconciliation-required")
        if marker.exists() or marker.is_symlink():
            raise ValueError("installation-marker-present")
        marker.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(marker, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as stream:
            if c1_transaction is not None:
                stream.write(c1_marker_bytes(c1_transaction))
            stream.flush()
            os.fsync(stream.fileno())
        _sync_directory(marker.parent)
        try:
            backup_receipt = verify_backup(backup, now)
            release_receipt = verify_release(release)
            receipt.update(backup=backup_receipt, release=release_receipt)
            previous = Path(os.readlink(current)) if Path(current).is_symlink() else None
            if runtime_apply is not None:
                if previous is None or not previous.is_absolute():
                    raise ValueError("runtime-previous-release-required")
                verify_release(previous)
            persist({"schema": RECEIPT_SCHEMA, "state": "switching",
                                    "target": str(Path(release).resolve()),
                                    "previous": str(Path(os.readlink(current))) if Path(current).is_symlink() else None,
                                    "created": now.isoformat(),
                                    "runtime_required": runtime_apply is not None,
                                    "migration_policy": migration_policy})
            previous = _point(current, Path(release))
            persist({"schema": RECEIPT_SCHEMA, "state": "verifying",
                                    "target": str(Path(release).resolve()),
                                    "previous": str(previous) if previous else None,
                                    "created": now.isoformat(),
                                    "runtime_required": runtime_apply is not None,
                                    "migration_policy": migration_policy})
            try:
                if runtime_apply is not None:
                    runtime_apply(Path(release))
                smoke()
            except Exception:
                try:
                    if previous is None:
                        Path(current).unlink()
                        _sync_directory(Path(current).parent)
                    else:
                        _point(current, previous)
                    if runtime_apply is not None:
                        runtime_apply(previous)
                        smoke()
                except Exception as failure:
                    persist({
                        "schema": RECEIPT_SCHEMA, "state": "reconciliation-required",
                        "target": str(Path(release).resolve()),
                        "previous": str(previous) if previous else None,
                        "runtime_required": runtime_apply is not None,
                        "migration_policy": migration_policy,
                        "commercial_recovery_verified": False})
                    raise ValueError("runtime-rollback-unverified") from failure
                persist({"schema": RECEIPT_SCHEMA, "state": "rolled-back",
                                        "target": str(Path(release).resolve()),
                                        "previous": str(previous) if previous else None,
                                        "created": now.isoformat(),
                                        "runtime_required": runtime_apply is not None,
                                        "recovery_scope": "runtime-only" if runtime_apply else "pointer-only",
                                        "migration_policy": migration_policy,
                                        "commercial_recovery_verified": False})
                finalize()
                raise ValueError("smoke-failed-rolled-back")
            persist({"schema": RECEIPT_SCHEMA, "state": "succeeded",
                                    "target": str(Path(release).resolve()),
                                    "previous": str(previous) if previous else None,
                                    "created": now.isoformat(),
                                    "runtime_required": runtime_apply is not None,
                                    "migration_policy": migration_policy,
                                    "commercial_recovery_verified": False})
            if activation is not None and activation_state(activation) != "active":
                try:
                    _create_activation(activation)
                except OSError:
                    # The runtime change succeeded but permanent enablement
                    # could not be recorded: never report a clean success.
                    persist({
                        "schema": RECEIPT_SCHEMA, "state": "reconciliation-required",
                        "reason": "activation-record-failed",
                        "target": str(Path(release).resolve()),
                        "previous": str(previous) if previous else None,
                        "runtime_required": runtime_apply is not None,
                        "migration_policy": migration_policy})
                    raise ValueError("activation-record-failed")
            finalize()
            receipt.update(state="succeeded", verified=True, previous=str(previous) if previous else None)
        finally:
            if not journal_block(journal) and (not bound or finalized):
                marker.unlink(missing_ok=True)
                _sync_directory(marker.parent)
    return receipt


def _finalize_c1(journal, callback, transaction):
    """Outer terminal receipt remains authoritative; retry rather than reverse it."""
    row = read_journal(journal)
    if (row is None or row.get("c1_transaction") != transaction
            or row.get("state") not in ("succeeded", "rolled-back")):
        raise ValueError("c1-terminal-receipt-unverified")
    expected = "committed" if row["state"] == "succeeded" else "rolled-back"
    try:
        result = callback(dict(row))
        if (type(result) is not dict or result.get("state") != expected
                or result.get("transaction") != transaction):
            raise ValueError("c1-finalization-evidence-unverified")
        if read_journal(journal) != row:
            raise ValueError("c1-outer-receipt-drift")
    except Exception as exc:
        # Keep the outer decision intact. In particular never mark a confirmed
        # release rolled back merely because old-container retirement failed.
        raise ValueError("c1-finalization-required") from exc
    return result


def recover(*, current=CURRENT, journal=JOURNAL, smoke=None, runtime_apply=None,
            lock_factory=None, marker=None, runtime_preflight=None, c1_finalize=None):
    """Reconcile an interrupted transaction; never promotes on ambiguity."""
    if runtime_apply is not None and (lock_factory is None or smoke is None or marker is None):
        raise ValueError("runtime-recovery-lock-smoke-marker-required")
    with (lock_factory or contextlib.nullcontext)():
        require_package_clear_for(current=current, journal=journal, marker=marker)
        row = read_journal(journal)
        transaction = row.get("c1_transaction") if row else None
        if transaction is not None:
            if (not isinstance(transaction, str) or not CID_TEXT.fullmatch(transaction)
                    or not callable(c1_finalize) or runtime_apply is None
                    or runtime_preflight is None or lock_factory is None or marker is None):
                raise ValueError("c1-recovery-finalizer-required")
            if Path(marker).exists() or Path(marker).is_symlink():
                require_c1_marker(marker, transaction)
            elif row.get("state") not in ("succeeded", "rolled-back"):
                raise ValueError("c1-installation-marker-missing")
        elif c1_finalize is not None:
            raise ValueError("unbound-c1-finalizer")
        elif marker is not None and (Path(marker).exists() or Path(marker).is_symlink()):
            if read_installation_marker(marker) != b"":
                raise ValueError("unbound-installation-marker")
        if runtime_preflight is not None:
            runtime_preflight()
        result = _recover(current=current, journal=journal, smoke=smoke,
                          runtime_apply=runtime_apply, marker=marker,
                          defer_marker=transaction is not None)
        if transaction is not None and result["state"] in ("succeeded", "rolled-back"):
            _finalize_c1(journal, c1_finalize, transaction)
            Path(marker).unlink(missing_ok=True)
            _sync_directory(Path(marker).parent)
        return result


def _recover(*, current, journal, smoke, runtime_apply, marker, defer_marker=False):
    row = read_journal(journal)
    if row is None:
        return {"state": "nothing-to-recover"}
    state = row.get("state")
    if state in ("succeeded", "rolled-back"):
        return {"state": state, "recovery_scope": row.get("recovery_scope", "unverified"),
                "commercial_recovery_verified": False}
    if row.get("runtime_required") and runtime_apply is None:
        return {"state": "reconciliation-required", "reason": "runtime-adapter-required"}
    if row.get("runtime_required") and row.get("migration_policy") not in (
            "no-data-change", "backward-compatible"):
        write_journal(journal, dict(row, state="reconciliation-required"))
        return {"state": "reconciliation-required", "reason": "migration-compatibility-unverified"}
    target, previous = row.get("target"), row.get("previous")
    if row.get("runtime_required") and (
            not isinstance(previous, str) or not Path(previous).is_absolute()):
        write_journal(journal, dict(row, state="reconciliation-required"))
        return {"state": "reconciliation-required"}
    pointer = str(Path(os.readlink(current))) if Path(current).is_symlink() else None
    if state not in ("switching", "verifying") or not isinstance(target, str):
        write_journal(journal, dict(row, state="reconciliation-required"))
        return {"state": "reconciliation-required"}
    if pointer == target and isinstance(previous, str):
        _point(current, Path(previous))
        pointer = previous
    if pointer == previous and isinstance(previous, str) and row.get("runtime_required"):
        try:
            verify_release(Path(previous))
            runtime_apply(Path(previous))
            smoke()
        except Exception:
            write_journal(journal, dict(row, state="reconciliation-required"))
            return {"state": "reconciliation-required"}
        write_journal(journal, dict(row, state="rolled-back", recovered=True,
                                   recovery_scope="runtime-only", commercial_recovery_verified=False))
        if not defer_marker:
            Path(marker).unlink(missing_ok=True)
            _sync_directory(Path(marker).parent)
        return {"state": "rolled-back", "previous": previous, "recovery_scope": "runtime-only",
                "commercial_recovery_verified": False}
    if pointer == previous or pointer is None:
        write_journal(journal, dict(row, state="rolled-back", recovered=True,
                                   recovery_scope="pointer-only", commercial_recovery_verified=False))
        return {"state": "rolled-back", "previous": previous, "recovery_scope": "pointer-only",
                "commercial_recovery_verified": False}
    # Ambiguity is latched durably: later operations stay blocked after reboot.
    write_journal(journal, dict(row, state="reconciliation-required"))
    return {"state": "reconciliation-required", "observed": pointer}


BLOCKING_JOURNAL_STATES = ("switching", "verifying", "reconciliation-required")


def journal_block(journal):
    row = read_journal(journal)
    if row is not None and row.get("state") in BLOCKING_JOURNAL_STATES:
        return "reconciliation-required"
    return None

def activation_state(path=ACTIVATION):
    path = Path(path)
    return "active" if path.is_file() and not path.is_symlink() else "pending"


def _create_activation(path=ACTIVATION):
    """Record verified consumption only after a successful runtime transaction."""
    path = Path(path)
    parent = path.parent
    if parent.is_symlink() or (parent.exists() and not parent.is_dir()):
        raise ValueError("unsafe-activation-directory")
    parent.mkdir(mode=0o755, parents=True, exist_ok=True)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o400)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
    directory = os.open(parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def default_smoke(url="http://127.0.0.1:8080/"):
    import urllib.error
    import urllib.request
    class EndpointOnly(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None

    # Probe the pinned proxy, not a different server reached via WordPress's
    # canonical redirect. Application/inventory/DB checks belong to the adapter.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), EndpointOnly())
    try:
        response = opener.open(urllib.request.Request(url, headers={"Host": "localhost"}), timeout=5)
    except urllib.error.HTTPError as exc:
        status = exc.code
        exc.close()
        raise ValueError("smoke-redirect" if 300 <= status < 400 else "smoke-http") from None
    with response:
        # A self-redirect is not evidence of a usable application either.
        if response.code != 200:
            raise ValueError("smoke-http")


def _append_ledger(path, row):
    path = Path(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    raw = json.dumps(row, sort_keys=True, separators=(",", ":")).encode() + b"\n"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
    try:
        os.write(fd, raw)
        os.fsync(fd)
    finally:
        os.close(fd)


def cli_install(*, sha, correlation_id, base=None, smoke=None, now=None, runtime_apply=None,
                migration_policy="unknown", runtime_preflight=None):
    """One fixed-path transaction; refuses until the runtime activation contract exists."""
    if not isinstance(sha, str) or not SHA_TEXT.fullmatch(sha):
        raise ValueError("invalid-sha")
    if not isinstance(correlation_id, str) or not CID_TEXT.fullmatch(correlation_id):
        raise ValueError("invalid-correlation")
    now = now or dt.datetime.now(dt.timezone.utc)
    root = Path(base) if base else None
    releases = root / "releases" if root else RELEASES
    backups = root / "backups" if root else BACKUP_ROOT
    current = root / "current" if root else CURRENT
    journal = root / "journal.json" if root else JOURNAL
    marker = root / "installation-in-progress" if root else MARKER
    ledger = root / "ledger.jsonl" if root else LEDGER
    activation = root / "runtime-consumes-current" if root else ACTIVATION
    receipt = {"schema": CLI_SCHEMA, "sha": sha, "correlation_id": correlation_id,
               "activation": activation_state(activation), "created": now.isoformat()}
    blocked = journal_block(journal)
    if blocked:
        return dict(receipt, state="blocked", reason=blocked)
    if activation_state(activation) != "active":
        if runtime_apply is None:
            return dict(receipt, state="blocked", reason="runtime-activation-pending")
        # A runtime callback verifies the actual consumers. It may start from a
        # verified current pointer, and the marker is written only on success.
        pointer = Path(current)
        if not pointer.is_symlink():
            return dict(receipt, state="blocked", reason="runtime-current-unverified")
        target = Path(os.readlink(pointer))
        try:
            if not target.is_absolute():
                raise ValueError("runtime-current-unverified")
            verify_release(target)
        except (OSError, ValueError):
            return dict(receipt, state="blocked", reason="runtime-current-unverified")
    if root is None and runtime_apply is None:
        return dict(receipt, state="blocked", reason="runtime-adapter-required")
    matches = sorted(p for p in releases.glob(sha + "-*") if p.is_dir() and not p.is_symlink())
    if len(matches) != 1:
        return dict(receipt, state="blocked", reason="release-selection-ambiguous")
    try:
        policy = migration_policy(matches[0]) if callable(migration_policy) else migration_policy
    except (OSError, ValueError, KeyError, TypeError):
        return dict(receipt, state="blocked", reason="migration-policy-unverified")
    if runtime_apply is not None and policy not in ("no-data-change", "backward-compatible"):
        return dict(receipt, state="blocked", reason="migration-policy-unverified")
    candidates = sorted((p for p in backups.glob("backup-*") if p.is_dir() and not p.is_symlink()),
                        reverse=True)
    if not candidates:
        return dict(receipt, state="blocked", reason="no-backup")
    was_active = activation_state(activation) == "active"
    try:
        result = install(release=matches[0], backup=candidates[0], current=current,
                         journal=journal, marker=marker, smoke=smoke or default_smoke, now=now,
                         lock_factory=(lambda: operations_lock(root / "ops.lock")) if root else operations_lock,
                         migration_policy=policy,
                         activation=activation if runtime_apply is not None else None,
                         runtime_apply=runtime_apply, runtime_preflight=runtime_preflight)
    except PackageGuardError:
        raise
    except ValueError as exc:
        _append_ledger(ledger, dict(receipt, state="failed", reason=str(exc)[:60]))
        raise
    row = dict(receipt, state=result["state"], verified=result["verified"],
               release=str(matches[0]), commercial_recovery_verified=False,
               marker_created=(runtime_apply is not None and not was_active
                               and activation_state(activation) == "active"),
               verification_scope=result["verification_scope"])
    _append_ledger(ledger, row)
    return row


def main(argv=None, *, runtime_apply=None, migration_policy="unknown", smoke=None,
         runtime_preflight=None):
    import argparse
    parser = argparse.ArgumentParser(description="Fixed production release executor; no arbitrary commands.")
    parser.add_argument("--sha", required=True)
    parser.add_argument("--correlation-id", required=True)
    parser.add_argument("--base")
    args = parser.parse_args(argv)
    try:
        row = cli_install(sha=args.sha, correlation_id=args.correlation_id, base=args.base,
                          runtime_apply=runtime_apply, migration_policy=migration_policy,
                          smoke=smoke, runtime_preflight=runtime_preflight)
    except (ValueError, OSError) as exc:
        reason = str(exc)[:60] if isinstance(exc, ValueError) else "io-error"
        print(json.dumps({"schema": CLI_SCHEMA, "state": "blocked", "reason": reason}, sort_keys=True))
        return 2
    print(json.dumps(row, sort_keys=True))
    return 0 if row["state"] == "succeeded" else 2


if __name__ == "__main__":
    raise SystemExit(main())
