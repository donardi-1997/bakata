"""Offline durable Intelligence census migration preparation.

Consistent SQLite export (online backup API), inert import into new private
destinations and an explicitly gated archive-identity rebind with auditable
evidence.  This tool never contacts AWS, providers, systemd or production, and
never activates the Intelligence reader.  It only reads the source tree and
writes into a new destination.

Scope of the durable census pair:

* coordinator root: ``coordinator.sqlite`` plus adopted/abandoned window
  evidence (JSON records and the historical pilot ``ledger.sqlite``).
* bridge archive: ``bridge.sqlite`` (catalog pages and observations).

Secrets and PKI material are never copied.  Unknown files fail closed instead
of being silently dropped.
"""
import argparse
from contextlib import closing, contextmanager
import functools
import hashlib
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import sqlite3
import stat
import sys
import tempfile
import time

REPO = Path(__file__).resolve().parents[1]
if str(REPO / "services" / "intelligence") not in sys.path:
    sys.path.insert(0, str(REPO / "services" / "intelligence"))

from intelligence.storage import encode  # canonical JSON, shared with the ledgers
from intelligence.dropify_catalog import unique  # duplicate JSON key rejection

EXPORT_SCHEMA = "bakata-intelligence-migration-export-v2"
IMPORT_SCHEMA = "bakata-intelligence-migration-import-v2"
REBIND_SCHEMA = "bakata-intelligence-migration-rebind-v2"
VERIFY_SCHEMA = "bakata-intelligence-migration-verify-v2"
PENDING_SCHEMA = "bakata-binding-reconciliation-pending-v1"
RECONCILE_SCHEMA = "bakata-binding-reconciliation-v1"

COORDINATOR_APP_ID = 0x424B5233
BRIDGE_APP_ID = 0x424B4432
PILOT_APP_ID = 0x424B4C50

CHECKPOINT_SCHEMA = "bakata-real-census-checkpoint-v1"
CHECKPOINT_KEY = ("OBSERVED#STORE#1", "CENSUS")
WINDOW_PREFIX = "WINDOW#"
RECONCILE_PREFIX = "BINDING#RECONCILE#"
ARCHIVE_IDENTITY_FIELDS = ("archive", "archive_device", "archive_inode")

MAX_JSON = 8192
MAX_PAGE_BYTES = 262144
MAX_RECEIPT = 1024 * 1024
SNAPSHOT_DEADLINE = 120

WINDOW_RECORDS = {
    "run.json", "closed.json", "runtime-receipt.json", "publication-attempt.json",
    "abandoned.json", "abandoned-repair.json",
}
WINDOW_PATTERNS = (
    re.compile(r"attempt-\d{3}\.json"),
    re.compile(r"page-\d{3}\.json"),
)
ROOT_JSON = (
    re.compile(r"retry-hold-cleared-\d+\.json"),
    re.compile(r"binding-reconciliation(-pending)?\.json"),
)
SQLITE_SIDECARS = ("-journal", "-wal", "-shm")
RUNTIME_ARTIFACTS = {".lock"}

SECRET_SUFFIXES = (
    ".pem", ".key", ".crt", ".cer", ".p12", ".pfx", ".jks", ".kdb", ".kdbx",
    ".gpg", ".asc", ".token", ".secret",
)
SECRET_NAMES = {
    "credentials", "credentials.json", "id_rsa", "id_ed25519", "id_ecdsa",
    ".env",
}
SECRET_DIRS = {"pki", "certs", "private", "secrets", ".aws", ".ssh"}

ACTIVATION_NAMES = {
    "active", "reader-active", "reader-activated", "reader-boot.json",
    "boot-receipt.json",
}
ACTIVATION_SUFFIXES = (".service", ".timer", ".socket")
ACTIVATION_DIRS = {"systemd"}


# ---------------------------------------------------------------------------
# Small filesystem / hashing helpers

def _now(value):
    if type(value) is not int or value < 0:
        raise ValueError("Explicit non-negative timestamp required")
    return value


def sha256_file(path):
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def identity(path):
    info = path.stat()
    return {"device": info.st_dev, "inode": info.st_ino,
            "size": info.st_size, "mtime_ns": info.st_mtime_ns,
            "mode": stat.S_IMODE(info.st_mode),
            "uid": getattr(info, "st_uid", 0), "gid": getattr(info, "st_gid", 0),
            "nlink": info.st_nlink}


def _no_symlink(path):
    path = Path(path)
    if path.is_symlink():
        raise ValueError(f"Symlink refused: {path}")
    return path


def _owner_ok(info):
    # Root may read a service-owned private file; nobody else may.
    return os.name != "posix" or info.st_uid == os.getuid() or os.getuid() == 0


def _private_directory(path):
    path = _no_symlink(path)
    info = path.stat()
    if not stat.S_ISDIR(info.st_mode):
        raise ValueError(f"Directory required: {path}")
    if os.name == "posix":
        if not _owner_ok(info) or stat.S_IMODE(info.st_mode) & 0o077:
            raise ValueError(f"Private directory required: {path}")
    return path


def _private_file(path):
    path = _no_symlink(path)
    info = path.stat()
    if not stat.S_ISREG(info.st_mode):
        raise ValueError(f"Regular file required: {path}")
    if info.st_nlink != 1:
        raise ValueError(f"Hardlinked durable record refused: {path}")
    if os.name == "posix":
        if not _owner_ok(info) or stat.S_IMODE(info.st_mode) & 0o077:
            raise ValueError(f"Private regular file required: {path}")
    return path


def _durable_file(path, relpath):
    """Private durable record; the abandoned ledger may keep group read."""
    path = _no_symlink(path)
    info = path.stat()
    if not stat.S_ISREG(info.st_mode):
        raise ValueError(f"Regular file required: {path}")
    if info.st_nlink != 1:
        raise ValueError(f"Hardlinked durable record refused: {path}")
    if os.name == "posix":
        if not _owner_ok(info):
            raise ValueError(f"Private regular file required: {path}")
        target_mode(relpath, info.st_mode)
    return path


MAX_RELPATH = 1024
WINDOWS_RESERVED = {"con", "prn", "aux", "nul", *(
    f"{prefix}{number}" for prefix in ("com", "lpt") for number in range(1, 10))}


def _safe_relpath(value):
    """Closed relative POSIX path; refuses traversal and Windows aliases."""
    if not isinstance(value, str) or not value or len(value) > MAX_RELPATH:
        raise ValueError("Invalid relative path")
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise ValueError(f"Control character in path: {value!r}")
    if value != value.strip():
        raise ValueError(f"Leading or trailing whitespace in path: {value!r}")
    if any(char in value for char in '\\:*?"<>|') or value.startswith(("/", "~")):
        raise ValueError(f"Unsafe path syntax: {value!r}")
    pure = PurePosixPath(value)
    if pure.is_absolute() or str(pure) != value:
        raise ValueError(f"Non-canonical relative path: {value!r}")
    for part in pure.parts:
        if part in ("", ".", ".."):
            raise ValueError(f"Traversal component in path: {value!r}")
        if part.endswith((".", " ")):
            raise ValueError(f"Windows-ambiguous path component: {value!r}")
        if part.split(".")[0].lower() in WINDOWS_RESERVED:
            raise ValueError(f"Windows reserved path component: {value!r}")
    return value


def _no_symlink_ancestors(path, base):
    path, base = Path(path), Path(base)
    try:
        relative = path.relative_to(base)
    except ValueError:
        raise ValueError("Path escapes its base") from None
    current = base
    for part in relative.parts[:-1]:
        current = current / part
        if current.is_symlink():
            raise ValueError(f"Symlink ancestor refused: {current}")
    if path.is_symlink():
        raise ValueError(f"Symlink refused: {path}")
    return path


def _overlaps(left, right):
    left, right = Path(left).resolve(), Path(right).resolve()
    return left == right or left in right.parents or right in left.parents


def _trusted_parent(directory):
    """No symlink ancestor; user-owned ancestors must not be writable by others.

    Root-owned system ancestors are trusted; the destination's own private
    directory is still enforced separately by ``_private_directory``.
    """
    current = Path(directory)
    while True:
        info = current.lstat()
        if stat.S_ISLNK(info.st_mode):
            raise ValueError(f"Symlink ancestor refused: {current}")
        if not stat.S_ISDIR(info.st_mode):
            raise ValueError(f"Directory ancestor required: {current}")
        if os.name == "posix":
            mode = stat.S_IMODE(info.st_mode)
            if info.st_uid == 0:
                # Root ownership alone is not immutability: a world-writable
                # ancestor without the sticky bit can rename a private leaf.
                # Root-owned sticky directories (/tmp 1777) are the explicit
                # protocol exception; 0755/0700 are accepted.
                if mode & 0o022 and not mode & stat.S_ISVTX:
                    raise ValueError(f"Writable-by-others ancestor refused: {current}")
            elif info.st_uid == os.getuid():
                if mode & 0o022:  # no sticky exception for a non-root owner
                    raise ValueError(f"Writable-by-others ancestor refused: {current}")
            else:
                raise ValueError(f"Untrusted directory ancestor: {current}")
        if current.parent == current:
            break
        current = current.parent
    return Path(directory)


@contextmanager
def _operation_lock(path):
    """Exclusive advisory lock per destination; crash-safe on both platforms."""
    path = Path(path)
    parent = path.parent
    _trusted_parent(parent)
    parent_before = (os.stat(parent).st_dev, os.stat(parent).st_ino)
    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags, 0o600)
    except OSError as error:
        raise ValueError(f"Invalid lock path: {path}: {error}") from None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError(f"Lock must be a single regular file: {path}")
        if os.name == "posix" and (
                info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o600):
            raise ValueError(f"Lock must be owned by the operator with mode 0600: {path}")
        current = os.lstat(path)
        if (current.st_dev, current.st_ino) != (info.st_dev, info.st_ino):
            raise ValueError(f"Lock path changed during open: {path}")
        if (os.stat(parent).st_dev, os.stat(parent).st_ino) != parent_before:
            raise ValueError(f"Lock parent changed during open: {parent}")
        if os.name == "posix":
            import fcntl
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                raise ValueError(f"Operation already in progress: {path}") from None
            release = lambda: fcntl.flock(fd, fcntl.LOCK_UN)
        else:
            import msvcrt
            if info.st_size == 0:
                os.write(fd, b"0")
                os.fsync(fd)
            os.lseek(fd, 0, os.SEEK_SET)
            try:
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            except OSError:
                raise ValueError(f"Operation already in progress: {path}") from None
            def release():
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    except BaseException:
        os.close(fd)
        raise
    try:
        yield path
    finally:
        try:
            release()
        except OSError:
            pass
        os.close(fd)


def _locked(lock_path):
    def decorate(function):
        @functools.wraps(function)
        def wrapper(*args, **kwargs):
            with _operation_lock(lock_path(*args, **kwargs)):
                return function(*args, **kwargs)
        return wrapper
    return decorate


def _cleanup_stale_staging(final, *, keep=None):
    """Under the destination lock: only stale staging of this exact target."""
    final = Path(final)
    for path in sorted(final.parent.glob(f".{final.name}.staging-*")):
        if keep is not None and path == Path(keep):
            continue
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path, ignore_errors=True)


def _staging_directory(final):
    """Private sibling staging directory; the final path must not exist."""
    final = Path(final)
    if os.path.lexists(final):
        raise ValueError("Fresh final destination required")
    _private_directory(final.parent)
    staging = Path(tempfile.mkdtemp(prefix=f".{final.name}.staging-", dir=final.parent))
    _apply_mode(staging, 0o700)
    return _private_directory(staging)


def _publish_directory(staging, final):
    staging, final = Path(staging), Path(final)
    if os.path.lexists(final):
        raise ValueError("Final destination appeared; refusing to replace it")
    os.rename(staging, final)
    _fsync_directory(final.parent)


def _discard_staging(staging):
    if staging is not None and os.path.lexists(staging):
        shutil.rmtree(staging, ignore_errors=True)


def _apply_mode(path, mode):
    """POSIX exact mode or explicit non-POSIX degradation (never silent)."""
    if os.name != "posix":
        return False
    os.chmod(path, mode)
    if stat.S_IMODE(Path(path).stat().st_mode) != mode:
        raise ValueError(f"Cannot preserve exact mode {mode:04o}: {path}")
    return True


def _fsync_directory(path):
    if os.name != "posix":
        return
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _write_new(path, raw, mode):
    path = Path(path)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags, mode)
    try:
        with os.fdopen(fd, "wb", closefd=False) as handle:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
    finally:
        os.close(fd)
    _apply_mode(path, mode)
    _fsync_directory(path.parent)


def _copy_new(source, destination, mode):
    destination = Path(destination)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(destination, flags, mode)
    try:
        with source.open("rb") as reader, os.fdopen(fd, "wb", closefd=False) as writer:
            for block in iter(lambda: reader.read(1024 * 1024), b""):
                writer.write(block)
            writer.flush()
            os.fsync(writer.fileno())
    finally:
        os.close(fd)
    _apply_mode(destination, mode)
    _fsync_directory(destination.parent)


def _load_json(path, limit=MAX_JSON):
    try:
        path = _private_file(path)
        with path.open("rb") as handle:
            raw = handle.read(limit + 1)
    except OSError as error:
        raise ValueError(f"Unreadable JSON record: {path}: {error}") from None
    if len(raw) > limit:
        raise ValueError(f"JSON record too large: {path}")
    text = raw.decode("utf-8")
    value = json.loads(raw, object_pairs_hook=unique,
                       parse_constant=_reject_constant, parse_float=_finite_float)
    canonical = encode(value)
    if not isinstance(value, dict) or text not in (canonical, canonical + "\n"):
        raise ValueError(f"Non-canonical JSON record: {path}")
    return value


def _reject_constant(value):
    raise ValueError(f"Non-finite JSON number: {value}")


def _finite_float(value):
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"Non-finite JSON number: {value}")
    return number


def _validate_json_record(path, relpath):
    """Safe JSON evidence contract shared by export and import.

    Accepts valid whitespace/reordered JSON, rejects duplicate keys and
    non-finite numbers, and returns the exact bytes so callers copy evidence
    verbatim instead of reserializing historical receipts.
    """
    path = _private_file(path)
    page = re.fullmatch(r"page-\d{3}\.json", Path(relpath).name) is not None
    limit = MAX_PAGE_BYTES if page else MAX_JSON
    with path.open("rb") as handle:
        raw = handle.read(limit + 1)
    if len(raw) > limit:
        raise ValueError(f"JSON record too large: {relpath}")
    try:
        text = raw.decode("utf-8")
        value = json.loads(text, object_pairs_hook=unique,
                           parse_constant=_reject_constant,
                           parse_float=_finite_float)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError(f"Invalid JSON record: {relpath}: {error}") from None
    if not isinstance(value, dict):
        raise ValueError(f"JSON record is not an object: {relpath}")
    return raw, value


def _canonical(value):
    return encode(value).encode("utf-8")


def _digest(value):
    return hashlib.sha256(_canonical(value)).hexdigest()


def _write_receipt(path, value):
    """Write a receipt into a private staging tree (not yet published)."""
    raw = _canonical(value) + b"\n"
    _write_new(path, raw, 0o600)
    return hashlib.sha256(raw).hexdigest()


def _publish_record(path, value):
    """Atomically publish one immutable receipt without overwriting evidence."""
    path = Path(path)
    raw = _canonical(value) + b"\n"
    fd, temporary = tempfile.mkstemp(prefix=".publish-", dir=path.parent)
    temporary = Path(temporary)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        _apply_mode(temporary, 0o600)
        os.link(temporary, path)
        _fsync_directory(path.parent)
    finally:
        temporary.unlink(missing_ok=True)
    return hashlib.sha256(raw).hexdigest()


def _cleanup_publish_temps(root):
    """Remove only uncommitted atomic-publish temporaries from a crash."""
    root = Path(root)
    removed = []
    for path in sorted(root.glob(".publish-*")):
        if path.is_file() and not path.is_symlink():
            path.unlink()
            removed.append(path.name)
    if removed:
        _fsync_directory(root)
    return removed


def _tree_inventory(root, archive):
    """Exact path/identity inventory; content is hashed only for allowlisted data.

    Excluded secrets/PKI keep metadata stability (size, mtime, mode, inode) but
    their bytes are never opened or hashed into the published receipt digest.
    Unknown paths fail closed before any content read.
    """
    root, archive = Path(root), Path(archive)
    inventory = {}
    for current, directories, files in os.walk(root, followlinks=False):
        directories.sort()
        files.sort()
        current_path = Path(current)
        if current_path.is_symlink():
            raise ValueError(f"Symlink refused: {current_path}")
        relative = current_path.relative_to(root).as_posix()
        inventory["root/" + ("" if relative == "." else relative + "/")] = identity(current_path)
        for name in directories:
            if (current_path / name).is_symlink():
                raise ValueError(f"Symlink refused: {current_path / name}")
        for name in files:
            path = current_path / name
            if path.is_symlink():
                raise ValueError(f"Symlink refused: {path}")
            relpath = path.relative_to(root).as_posix()
            kind, detail = _classify(relpath)
            metadata = identity(path)
            if kind == "excluded":
                inventory["root/" + relpath] = {
                    "metadata": metadata, "excluded": detail}
            else:
                inventory["root/" + relpath] = {
                    "metadata": metadata, "sha256": sha256_file(path)}
    inventory["archive/" + archive.name] = {
        "metadata": identity(archive), "sha256": sha256_file(archive)}
    return inventory


# ---------------------------------------------------------------------------
# SQLite consistency

def _open_read_only(path):
    path = _no_symlink(Path(path))
    path = path.resolve()
    return sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=5)


def _sqlite_header(db):
    return {
        "application_id": db.execute("PRAGMA application_id").fetchone()[0],
        "user_version": db.execute("PRAGMA user_version").fetchone()[0],
        "journal_mode": db.execute("PRAGMA journal_mode").fetchone()[0],
        "page_size": db.execute("PRAGMA page_size").fetchone()[0],
        "page_count": db.execute("PRAGMA page_count").fetchone()[0],
        "integrity": db.execute("PRAGMA integrity_check").fetchone()[0],
    }


def _value_bytes(value):
    if value is None:
        return b"n"
    if isinstance(value, bool):
        raise TypeError("Unexpected boolean in SQLite row")
    if isinstance(value, int):
        return b"i" + str(value).encode("ascii")
    if isinstance(value, float):
        return b"f" + repr(value).encode("ascii")
    if isinstance(value, str):
        return b"s" + value.encode("utf-8")
    if isinstance(value, bytes):
        return b"b" + value
    raise TypeError("Unsupported SQLite value")


def _row_bytes(row):
    parts = [_value_bytes(value) for value in row]
    return b"\x1f".join(len(part).to_bytes(8, "big") + part for part in parts)


def _table_digest(db, name):
    total = 0
    rows = 0
    for row in db.execute('SELECT * FROM "' + name.replace('"', '""') + '"'):
        total = (total + int.from_bytes(
            hashlib.sha256(_row_bytes(row)).digest(), "big")) % (1 << 256)
        rows += 1
    return {"rows": rows, "multiset_sha256": f"{total:064x}"}


def logical_digest(db):
    """Order-independent content digest (multiset sum), including schema.

    ``sqlite_sequence`` is internal but it is durable content: the
    AUTOINCREMENT high-water mark must not be lost by a migration.
    """
    objects = db.execute(
        "SELECT type,name,tbl_name,sql FROM sqlite_master "
        "WHERE name NOT LIKE 'sqlite_%' ORDER BY type,name").fetchall()
    schema = hashlib.sha256(_canonical([list(row) for row in objects])).hexdigest()
    tables = {}
    for (name,) in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%' ORDER BY name").fetchall():
        tables[name] = _table_digest(db, name)
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                  "AND name='sqlite_sequence'").fetchone():
        tables["sqlite_sequence"] = _table_digest(db, "sqlite_sequence")
    return {"schema_sha256": schema, "tables": tables}


def _snapshot(source, destination, *, relpath="record"):
    """Copy one SQLite database with the online backup API.

    The source is opened read-only and must be quiesced (no hot journal/WAL).
    The destination must not exist.  Logical content is re-verified after the
    copy, so a different file layout is expected but different data is not.
    """
    source = _durable_file(source, relpath)
    info = source.stat()
    for suffix in SQLITE_SIDECARS:
        if os.path.lexists(str(source) + suffix):
            raise ValueError(f"Quiesce the source first; found {suffix} sidecar")
    source_identity = identity(source)
    destination = Path(destination)
    if os.path.lexists(destination):
        raise ValueError("Fresh SQLite destination required")
    fd = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL
                 | getattr(os, "O_NOFOLLOW", 0), 0o600)
    os.close(fd)
    with closing(_open_read_only(source)) as src:
        src.execute("PRAGMA query_only=ON")
        if src.execute("PRAGMA journal_mode").fetchone()[0] != "delete":
            raise ValueError("Unexpected source journal mode")
        source_digest = logical_digest(src)
        source_header = _sqlite_header(src)
        if source_header["integrity"] != "ok":
            raise ValueError("Source SQLite integrity failure")
        with closing(sqlite3.connect(destination, timeout=5)) as dst:
            deadline = time.monotonic() + SNAPSHOT_DEADLINE
            def progress(status, remaining, total):
                if time.monotonic() >= deadline:
                    raise TimeoutError("SQLite snapshot deadline")
            src.backup(dst, pages=256, progress=progress, sleep=0.05)
    if identity(source) != source_identity:
        raise ValueError("Source changed during SQLite snapshot")
    for suffix in SQLITE_SIDECARS:
        if os.path.lexists(str(source) + suffix):
            raise ValueError(f"Source sidecar appeared during snapshot: {suffix}")
    with closing(_open_read_only(destination)) as check:
        check.execute("PRAGMA query_only=ON")
        destination_header = _sqlite_header(check)
        if (destination_header["integrity"] != "ok"
                or logical_digest(check) != source_digest
                or (destination_header["application_id"], destination_header["user_version"],
                    destination_header["journal_mode"])
                != (source_header["application_id"], source_header["user_version"],
                    source_header["journal_mode"])):
            raise ValueError("SQLite snapshot differs from its source")
    _apply_mode(destination, target_mode(relpath, info.st_mode))
    _fsync_directory(destination.parent)
    return {"source": source_header, "destination": destination_header,
            "logical_digest": source_digest}


def _require_tables(db, names):
    actual = {row[0] for row in db.execute(
        "SELECT name FROM sqlite_master WHERE type='table'")}
    if not set(names) <= actual:
        raise ValueError("Required durable tables are missing")


def _expected_sqlite(relpath):
    name = Path(relpath).name
    if name == "coordinator.sqlite":
        return COORDINATOR_APP_ID, (1,)
    if name == "bridge.sqlite":
        return BRIDGE_APP_ID, (1,)
    if name == "ledger.sqlite":
        return PILOT_APP_ID, (1, 2)
    raise ValueError(f"Unknown SQLite role: {relpath}")


def inspect_sqlite(path, relpath):
    with closing(_open_read_only(path)) as db:
        db.execute("PRAGMA query_only=ON")
        header = _sqlite_header(db)
        if header["integrity"] != "ok":
            raise ValueError(f"SQLite integrity failure: {relpath}")
        app, versions = _expected_sqlite(relpath)
        if header["application_id"] != app or header["user_version"] not in versions:
            raise ValueError(f"Unexpected SQLite identity: {relpath}")
        _require_tables(db, {COORDINATOR_APP_ID: ("ledger", "evidence"),
                             BRIDGE_APP_ID: ("pages", "observations"),
                             PILOT_APP_ID: ("pilot",)}[app])
        if header["journal_mode"] != "delete":
            raise ValueError(f"Unexpected journal mode: {relpath}")
        return {**header, "logical_digest": logical_digest(db)}


# ---------------------------------------------------------------------------
# Durable record classification

def _parts(relpath):
    return Path(relpath).parts


def _classify(relpath):
    """Return ('sqlite'|'json', kind) or ('excluded', reason); fail on unknown."""
    relpath = Path(relpath).as_posix()
    name = Path(relpath).name
    lowered = name.lower()
    parts = [part.lower() for part in _parts(relpath)]

    if any(lowered.endswith(suffix) for suffix in SQLITE_SIDECARS):
        raise ValueError(f"Hot SQLite sidecar present; quiesce first: {relpath}")
    if name in RUNTIME_ARTIFACTS:
        return "excluded", "runtime-artifact"
    if any(part in ACTIVATION_DIRS for part in parts) or name in ACTIVATION_NAMES \
            or lowered.endswith(ACTIVATION_SUFFIXES):
        raise ValueError(f"Activation artifact refused: {relpath}")
    if (any(part in SECRET_DIRS for part in parts[:-1]) or name in SECRET_NAMES
            or lowered.endswith(SECRET_SUFFIXES)):
        return "excluded", "secret-or-pki"

    if relpath == "coordinator.sqlite":
        return "sqlite", "coordinator"
    if any(pattern.fullmatch(relpath) for pattern in ROOT_JSON):
        return "json", "root-record"

    top = parts[0]
    if re.fullmatch(r"window-\d{4}", top) or re.fullmatch(r"abandoned-\d{4}-\d+", top):
        inner = "/".join(Path(relpath).parts[1:])
        if inner in WINDOW_RECORDS or inner in ("abandoned.json", "abandoned-repair.json"):
            return "json", "window-record"
        if any(pattern.fullmatch(inner) for pattern in WINDOW_PATTERNS):
            return "json", "window-record"
        if inner == "live/egress/current.json":
            return "json", "egress-intent"
        if re.fullmatch(r"live/runs/[A-Za-z0-9_-]{1,64}/ledger\.sqlite", inner):
            return "sqlite", "pilot-ledger"
    raise ValueError(f"Unexpected durable file; inspect before migrating: {relpath}")


def _classify_package(relpath):
    """Classify a package path (root/... or archive/bridge.sqlite)."""
    if relpath == "archive/bridge.sqlite":
        return "sqlite", "bridge"
    if relpath.startswith("root/"):
        return _classify(relpath[len("root/"):])
    raise ValueError(f"Package path outside root/archive: {relpath}")


def _refuse_hot_sidecars(path):
    path = Path(path)
    if path.is_dir():
        for _, _, files in os.walk(path):
            for name in files:
                if name.endswith(SQLITE_SIDECARS):
                    raise ValueError(
                        f"Quiesce the source first; found SQLite sidecar: {name}")
    else:
        for suffix in SQLITE_SIDECARS:
            if os.path.lexists(str(path) + suffix):
                raise ValueError(
                    f"Quiesce the source first; found {suffix} sidecar")


def _scan_tree(root):
    """Deterministic allowlisted inventory; rejects symlinks and unknown files."""
    root = _private_directory(root)
    allowed, excluded = [], []
    for current, directories, files in os.walk(root, followlinks=False):
        directories.sort()
        files.sort()
        current_path = Path(current)
        for name in directories:
            path = current_path / name
            if path.is_symlink():
                raise ValueError(f"Symlink refused: {path.relative_to(root).as_posix()}")
        for name in files:
            path = current_path / name
            relpath = path.relative_to(root).as_posix()
            if path.is_symlink():
                raise ValueError(f"Symlink refused: {relpath}")
            kind, detail = _classify(relpath)
            if kind == "excluded":
                excluded.append({"path": relpath, "reason": detail})
            else:
                allowed.append({"path": relpath, "kind": kind, "detail": detail})
    return allowed, excluded


ABANDONED_LEDGER = re.compile(
    r"abandoned-\d{4}-\d+/live/runs/pilot-[A-Za-z0-9_-]{1,58}/ledger\.sqlite")


def _abandoned_ledger(relpath):
    """Closed grammar with at most one root/ or archive/ boundary prefix."""
    parts = PurePosixPath(relpath).parts
    if parts[:1] in (("root",), ("archive",)):
        parts = parts[1:]
    return ABANDONED_LEDGER.fullmatch("/".join(parts)) is not None


def target_mode(relpath, source_mode, *, posix=None):
    """Private mode policy.

    The historical abandoned pilot ledger keeps its 0640 group-read exactly.
    Everything else must be 0600; no general 0640 exception is accepted.
    """
    posix = os.name == "posix" if posix is None else posix
    perm = stat.S_IMODE(source_mode)
    abandoned = _abandoned_ledger(relpath)
    if not posix:
        return 0o640 if abandoned else 0o600
    if abandoned:
        if perm not in (0o600, 0o640):
            raise ValueError(f"Unsafe historical ledger mode: {relpath}")
    elif perm != 0o600:
        raise ValueError(f"Private durable record required: {relpath}")
    return perm


# ---------------------------------------------------------------------------
# Census checkpoint inspection (read-only, no reader activation)

def _checkpoint_rows(db):
    rows = db.execute("SELECT pk,sk,payload FROM ledger ORDER BY sk").fetchall()
    result = {}
    for pk, sk, payload in rows:
        if not isinstance(payload, str):
            raise ValueError("Invalid checkpoint payload")
        value = json.loads(payload, object_pairs_hook=unique)
        if not isinstance(value, dict) or encode(value) != payload:
            raise ValueError("Non-canonical checkpoint payload")
        result[(pk, sk)] = (payload, value)
    return result


def _required_state(state):
    required = {"schema", "archive", "archive_device", "archive_inode", "windows",
                "active", "state", "next_page", "pages_completed", "unique_products",
                "budget_charged"}
    if not required <= set(state):
        raise ValueError("Incomplete census checkpoint")
    if state["schema"] != CHECKPOINT_SCHEMA:
        raise ValueError("Unknown census checkpoint schema")
    for name in ("archive_device", "archive_inode", "windows", "pages_completed",
                 "unique_products", "budget_charged"):
        if type(state[name]) is not int or state[name] < 0:
            raise ValueError(f"Invalid checkpoint field: {name}")
    if not isinstance(state["archive"], str) or not state["archive"]:
        raise ValueError("Invalid checkpoint archive path")
    if state["active"] is not None and not isinstance(state["active"], dict):
        raise ValueError("Invalid active claim")
    if state["next_page"] is not None and (type(state["next_page"]) is not int
                                           or state["next_page"] < 1):
        raise ValueError("Invalid next page")
    if not isinstance(state["state"], str):
        raise ValueError("Invalid checkpoint state")
    return state


def read_checkpoint(coordinator):
    with closing(_open_read_only(coordinator)) as db:
        db.execute("PRAGMA query_only=ON")
        header = _sqlite_header(db)
        if header["application_id"] != COORDINATOR_APP_ID or header["user_version"] != 1:
            raise ValueError("Unknown coordinator ledger")
        _require_tables(db, ("ledger", "evidence"))
        rows = _checkpoint_rows(db)
    raw, state = rows.get(CHECKPOINT_KEY, (None, None))
    if state is None:
        raise ValueError("Missing real census checkpoint")
    _required_state(state)
    windows = {}
    reconciliations = []
    for (pk, sk), (payload, value) in rows.items():
        if pk != CHECKPOINT_KEY[0]:
            continue
        if sk.startswith(WINDOW_PREFIX):
            match = re.fullmatch(r"WINDOW#(\d{4})", sk)
            if not match:
                raise ValueError("Invalid window receipt key")
            windows[int(match.group(1))] = (payload, value)
        elif sk.startswith(RECONCILE_PREFIX):
            reconciliations.append((sk, payload, value))
    return {"raw": raw, "state": state, "windows": windows,
            "reconciliations": reconciliations, "header": header}


def _window_store(root, numbers):
    stores = set()
    for number in numbers:
        plan = _load_json(root / f"window-{number:04d}" / "run.json")
        if not isinstance(plan.get("store"), str):
            raise ValueError("Window manifest lacks store identity")
        stores.add(plan["store"])
    if len(stores) > 1:
        raise ValueError("Windows disagree on store identity")
    return stores.pop() if stores else None


def _archive_summary(bridge, store=None):
    with closing(_open_read_only(bridge)) as db:
        db.execute("PRAGMA query_only=ON")
        header = _sqlite_header(db)
        if header["application_id"] != BRIDGE_APP_ID or header["user_version"] != 1:
            raise ValueError("Unknown bridge archive")
        _require_tables(db, ("pages", "observations"))
        if header["integrity"] != "ok":
            raise ValueError("Archive integrity failure")
        clause, values = ("", ()) if store is None else (" WHERE store=?", (store,))
        pages = db.execute("SELECT COUNT(*) FROM pages" + clause, values).fetchone()[0]
        observations = db.execute(
            "SELECT COUNT(*) FROM observations" + clause, values).fetchone()[0]
        identities = db.execute(
            "SELECT COUNT(DISTINCT id) FROM observations" + clause, values).fetchone()[0]
        page_rows = db.execute(
            "SELECT page FROM pages" + clause + " ORDER BY page", values).fetchall()
        numbers = [row[0] for row in page_rows]
        if numbers != sorted(set(numbers)):
            raise ValueError("Archive page numbers are not unique and ordered")
        return {"store": store, "pages": pages, "observations": observations,
                "identities": identities,
                "first_page": numbers[0] if numbers else None,
                "last_page": numbers[-1] if numbers else None,
                "next_page": numbers[-1] + 1 if numbers else 1,
                "contiguous": numbers == list(range(numbers[0], numbers[-1] + 1)) if numbers else True,
                "header": header}


def _window_inventory(root, checkpoint):
    state = checkpoint["state"]
    windows = checkpoint["windows"]
    numbers = sorted(windows)
    if numbers != list(range(1, len(numbers) + 1)):
        raise ValueError("Window receipts are not contiguous")
    if state["windows"] > len(numbers):
        raise ValueError("Checkpoint window count exceeds its receipts")
    adopted, abandoned = [], []
    for number in numbers:
        _, receipt = windows[number]
        if not isinstance(receipt, dict) or not isinstance(receipt.get("state"), str):
            raise ValueError("Invalid window receipt")
        directory = root / f"window-{number:04d}"
        if receipt["state"] == "adopted":
            if number > state["windows"]:
                raise ValueError("Adopted receipt beyond the checkpoint boundary")
            if receipt.get("directory") != directory.name or not directory.is_dir() \
                    or directory.is_symlink():
                raise ValueError("Adopted window directory missing or changed")
            hashes = receipt.get("page_hashes")
            if not isinstance(hashes, list) or any(
                    not isinstance(item, str) or not re.fullmatch(r"[0-9a-f]{64}", item)
                    for item in hashes):
                raise ValueError("Invalid adopted page hashes")
            actual = sorted(sha256_file(path) for path in directory.glob("page-*.json"))
            if actual != sorted(hashes):
                raise ValueError("Adopted page evidence differs from its receipt")
            attempts = sorted(path.name for path in directory.glob("attempt-*.json"))
            if len(attempts) != len(hashes):
                raise ValueError("Adopted attempt markers differ from page count")
            adopted.append({"window": number, "directory": directory.name,
                            "pages": len(hashes), "run": receipt.get("run"),
                            "kind": receipt.get("kind"),
                            "reader_state": receipt.get("reader_state")})
        elif receipt["state"] == "abandoned":
            if number <= state["windows"]:
                raise ValueError("Abandoned receipt inside the checkpoint boundary")
            if receipt.get("directory") != directory.name:
                raise ValueError("Abandoned receipt does not name its original window")
            preserved = sorted(root.glob(f"abandoned-{number:04d}-*"))
            if len(preserved) > 1:
                raise ValueError("Ambiguous abandoned evidence directories")
            if preserved:
                directory = preserved[0]
                if not directory.is_dir() or directory.is_symlink():
                    raise ValueError("Abandoned window directory missing or changed")
                abandoned_record = _load_json(directory / "abandoned.json")
                if abandoned_record.get("state") != "aborted-before-provider" \
                        or abandoned_record.get("receipt_fabricated") is not False:
                    raise ValueError("Abandoned window lacks verified evidence")
                ledgers = sorted(directory.rglob("ledger.sqlite"))
                if len(ledgers) != 1:
                    raise ValueError("Abandoned window must retain exactly one pilot ledger")
                ledger = ledgers[0].relative_to(root).as_posix()
            else:
                if os.path.lexists(directory):
                    raise ValueError("Unrecorded abandoned window directory")
                ledger = None
            abandoned.append({"window": number,
                              "directory": preserved[0].name if preserved else None,
                              "run": receipt.get("run"), "reason": receipt.get("reason"),
                              "ledger": ledger})
        else:
            raise ValueError("Unresolved window receipt; reconcile before migrating")
    if state["active"] is not None:
        raise ValueError("Active claim present; reconcile before migrating")
    return adopted, abandoned


def _checkpoint_summary(checkpoint, archive, adopted, abandoned):
    state = checkpoint["state"]
    hold = state.get("retry_hold")
    return {
        "state": state["state"], "active": state["active"],
        "windows": state["windows"], "window_receipts": len(checkpoint["windows"]),
        "adopted_windows": len(adopted), "abandoned_windows": len(abandoned),
        "next_page": state["next_page"], "pages_completed": state["pages_completed"],
        "unique_products": state["unique_products"],
        "budget_charged": state["budget_charged"],
        "requests_observed": state.get("requests_observed"),
        "retry_hold_present": hold is not None,
        "retry_hold_reason": hold.get("reason") if isinstance(hold, dict) else None,
        "archive_pages": archive["pages"], "archive_observations": archive["observations"],
        "archive_identities": archive["identities"],
        "archive_next_page": archive["next_page"], "store": archive["store"],
    }


def _check_invariants(summary):
    if summary["pages_completed"] != summary["archive_pages"]:
        raise ValueError("Checkpoint pages differ from the archive")
    if summary["unique_products"] != summary["archive_identities"]:
        raise ValueError("Checkpoint unique products differ from the archive")
    if summary["next_page"] is not None and summary["next_page"] != summary["archive_next_page"]:
        raise ValueError("Checkpoint next page differs from the archive")
    if summary["budget_charged"] < summary["pages_completed"]:
        raise ValueError("Budget is less than already captured pages")
    if summary["adopted_windows"] != summary["windows"]:
        raise ValueError("Adopted windows differ from the checkpoint")
    if summary["window_receipts"] != summary["windows"] + summary["abandoned_windows"]:
        raise ValueError("Unexpected window receipt inventory")
    return summary


def _apply_expectations(summary, expect):
    checks = {
        "unique_products": "unique_products", "pages": "pages_completed",
        "next_page": "next_page", "budget_charged": "budget_charged",
        "windows": "windows", "window_receipts": "window_receipts",
        "retry_hold": "retry_hold_present",
    }
    for key, field in checks.items():
        if key not in expect:
            continue
        if summary[field] != expect[key]:
            raise ValueError(f"Expected {key}={expect[key]!r}, observed {summary[field]!r}")
    return summary


def inspect_source(root, archive, *, expect=None):
    """Read-only audit of the durable source pair and its binding."""
    expect = dict(expect or {})
    root = _private_directory(root)
    archive = _private_file(archive)
    if archive.is_symlink():
        raise ValueError("Archive symlink refused")
    _refuse_hot_sidecars(root)
    _refuse_hot_sidecars(archive)
    checkpoint = read_checkpoint(root / "coordinator.sqlite")
    state = checkpoint["state"]
    info = archive.stat()
    if (Path(state["archive"]).resolve() != archive.resolve()
            or (info.st_dev, info.st_ino) != (state["archive_device"], state["archive_inode"])):
        raise ValueError("Archive identity changed")
    adopted, abandoned = _window_inventory(root, checkpoint)
    store = _window_store(root, [item["window"] for item in adopted])
    summary = _archive_summary(archive, store)
    preserved = _check_invariants(_checkpoint_summary(checkpoint, summary, adopted, abandoned))
    _apply_expectations(preserved, expect)
    return {"checkpoint": checkpoint, "archive": summary, "preserved": preserved,
            "adopted": adopted, "abandoned": abandoned,
            "archive_identity": identity(archive),
            "coordinator_identity": identity(root / "coordinator.sqlite")}


# ---------------------------------------------------------------------------
# Export

def _stable_inventory(before, root, archive):
    after = _tree_inventory(root, archive)
    if after != before:
        changed = sorted(set(before) ^ set(after)) or [
            key for key in before if before[key] != after.get(key)]
        raise ValueError("Source tree changed during export: "
                         + ", ".join(changed[:5]))
    return after


def export_package(root, archive, output, *, now, expect=None):
    now = _now(now)
    if _overlaps(output, root) or _overlaps(output, archive.parent):
        raise ValueError("Output must be disjoint from the source")
    inventory_before = _tree_inventory(root, archive)
    source = inspect_source(root, archive, expect=expect)
    lock = _operation_lock(output.parent / f".{output.name}.lock")
    lock.__enter__()
    staging = None
    try:
        _cleanup_stale_staging(output)
        staging = _staging_directory(output)
        package_root = staging / "root"
        package_archive = staging / "archive"
        package_root.mkdir(mode=0o700)
        package_archive.mkdir(mode=0o700)
        files = []

        records, excluded = _scan_tree(root)
        for record in records:
            source_path = root / record["path"]
            metadata_before = identity(source_path)
            destination = package_root / record["path"]
            destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            if record["kind"] == "sqlite":
                result = _snapshot(source_path, destination,
                                   relpath=record["path"])
                mode = target_mode(record["path"], metadata_before["mode"])
                _apply_mode(destination, mode)
                entry = {"path": "root/" + record["path"], "kind": "sqlite",
                         "detail": record["detail"],
                         "size": destination.stat().st_size,
                         "sha256": sha256_file(destination), "mode": f"{mode:04o}",
                         "source_sha256": sha256_file(source_path),
                         "logical_digest": result["logical_digest"]}
            else:
                raw, _ = _validate_json_record(source_path, record["path"])
                mode = target_mode(record["path"], metadata_before["mode"])
                _write_new(destination, raw, mode)
                entry = {"path": "root/" + record["path"], "kind": "json",
                         "detail": record["detail"], "size": len(raw),
                         "sha256": hashlib.sha256(raw).hexdigest(),
                         "mode": f"{mode:04o}",
                         "source_sha256": hashlib.sha256(raw).hexdigest()}
            metadata_after = identity(source_path)
            if metadata_after != metadata_before:
                raise ValueError(f"Source record changed during export: {record['path']}")
            entry["source_identity_before"] = metadata_before
            entry["source_identity_after"] = metadata_after
            files.append(entry)

        bridge_metadata_before = identity(archive)
        bridge_destination = package_archive / "bridge.sqlite"
        bridge_result = _snapshot(archive, bridge_destination)
        bridge_mode = target_mode("bridge.sqlite", bridge_metadata_before["mode"])
        _apply_mode(bridge_destination, bridge_mode)
        if identity(archive) != bridge_metadata_before:
            raise ValueError("Archive changed during export")
        files.append({"path": "archive/bridge.sqlite", "kind": "sqlite",
                      "detail": "bridge",
                      "size": bridge_destination.stat().st_size,
                      "sha256": sha256_file(bridge_destination),
                      "mode": f"{bridge_mode:04o}",
                      "source_sha256": sha256_file(archive),
                      "source_identity_before": bridge_metadata_before,
                      "source_identity_after": identity(archive),
                      "logical_digest": bridge_result["logical_digest"]})

        inventory_mid = _stable_inventory(inventory_before, root, archive)
        source_after = inspect_source(root, archive, expect=expect)
        if (source_after["checkpoint"]["raw"] != source["checkpoint"]["raw"]
                or source_after["preserved"] != source["preserved"]
                or source_after["archive"] != source["archive"]
                or source_after["archive_identity"] != source["archive_identity"]):
            raise ValueError("Source census changed during export")
        inventory_after = _stable_inventory(inventory_mid, root, archive)
        receipt = {
            "schema": EXPORT_SCHEMA, "created_at": now,
            "tool": {"name": "intelligence_migration", "version": 2},
            "source": {
                "root": str(root.resolve()), "archive": str(archive.resolve()),
                "coordinator_identity": source["coordinator_identity"],
                "archive_identity": source["archive_identity"],
                "checkpoint_sha256": hashlib.sha256(
                    source["checkpoint"]["raw"].encode("utf-8")).hexdigest(),
                "archive_logical_digest": bridge_result["logical_digest"],
                "archive_file_sha256": sha256_file(archive),
            },
            "binding": {
                "checkpoint_archive": source["checkpoint"]["state"]["archive"],
                "checkpoint_device": source["checkpoint"]["state"]["archive_device"],
                "checkpoint_inode": source["checkpoint"]["state"]["archive_inode"],
                "observed_device": source["archive_identity"]["device"],
                "observed_inode": source["archive_identity"]["inode"],
                "source_verified": True,
            },
            "source_stability": {
                "stable": True, "entries": len(inventory_before),
                "before_sha256": _digest(inventory_before),
                "after_sha256": _digest(inventory_after),
            },
            "platform": {"mode_exact": os.name == "posix"},
            "preserved": source["preserved"],
            "windows": {"adopted": source["adopted"],
                        "abandoned": source["abandoned"]},
            "files": files, "excluded": excluded,
            "inert": {"reader_activated": False, "timer_touched": False,
                      "service_touched": False, "policy_touched": False,
                      "provider_calls": 0, "intelligence_transferred": False},
        }
        receipt_sha = _write_receipt(staging / "export-receipt.json", receipt)
        _publish_directory(staging, output)
        staging = None
        return {**receipt, "receipt_sha256": receipt_sha}
    finally:
        _discard_staging(staging)
        lock.__exit__(None, None, None)


# ---------------------------------------------------------------------------
# Import

def _read_receipt(path, schema):
    receipt = _load_json(path, MAX_RECEIPT)
    if receipt.get("schema") != schema:
        raise ValueError("Unexpected receipt schema")
    return receipt


IDENTITY_FIELDS = {"device", "inode", "size", "mtime_ns", "mode", "uid", "gid", "nlink"}
FILE_BASE_FIELDS = {"path", "kind", "detail", "size", "sha256", "mode",
                    "source_sha256", "source_identity_before", "source_identity_after"}
EXPORT_TOP_FIELDS = {"schema", "created_at", "tool", "source", "binding",
                     "source_stability", "platform", "preserved", "windows",
                     "files", "excluded", "inert"}
PRESERVED_FIELDS = {"state", "active", "windows", "window_receipts",
                    "adopted_windows", "abandoned_windows", "next_page",
                    "pages_completed", "unique_products", "budget_charged",
                    "requests_observed", "retry_hold_present", "retry_hold_reason",
                    "archive_pages", "archive_observations", "archive_identities",
                    "archive_next_page", "store"}
INERT_FIELDS = {"reader_activated", "timer_touched", "service_touched",
                "policy_touched", "provider_calls", "intelligence_transferred"}


def _hex64(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def _validate_identity(value):
    if not isinstance(value, dict) or set(value) != IDENTITY_FIELDS:
        raise ValueError("Invalid identity metadata")
    if any(type(value[name]) is not int or value[name] < 0 for name in IDENTITY_FIELDS):
        raise ValueError("Invalid identity metadata")
    return value


def _validate_export_receipt(receipt):
    if not isinstance(receipt, dict) or set(receipt) != EXPORT_TOP_FIELDS:
        raise ValueError("Unexpected export receipt schema")
    if receipt["schema"] != EXPORT_SCHEMA:
        raise ValueError("Unexpected export receipt version")
    if type(receipt["created_at"]) is not int or receipt["created_at"] < 0:
        raise ValueError("Invalid export timestamp")
    if receipt["tool"] != {"name": "intelligence_migration", "version": 2}:
        raise ValueError("Unexpected export tool identity")
    source = receipt["source"]
    if not isinstance(source, dict) or set(source) != {
            "root", "archive", "coordinator_identity", "archive_identity",
            "checkpoint_sha256", "archive_logical_digest", "archive_file_sha256"}:
        raise ValueError("Invalid export source record")
    if not all(isinstance(source[name], str) for name in ("root", "archive")) \
            or not Path(source["root"]).is_absolute() or not Path(source["archive"]).is_absolute():
        raise ValueError("Absolute source paths required")
    for name in ("checkpoint_sha256", "archive_file_sha256"):
        if not _hex64(source[name]):
            raise ValueError("Invalid source digest")
    if not isinstance(source["archive_logical_digest"], dict):
        raise ValueError("Invalid archive logical digest")
    _validate_identity(source["coordinator_identity"])
    _validate_identity(source["archive_identity"])

    binding = receipt["binding"]
    if not isinstance(binding, dict) or set(binding) != {
            "checkpoint_archive", "checkpoint_device", "checkpoint_inode",
            "observed_device", "observed_inode", "source_verified"}:
        raise ValueError("Invalid binding record")
    if not isinstance(binding["checkpoint_archive"], str) \
            or any(type(binding[name]) is not int or binding[name] < 0 for name in (
                "checkpoint_device", "checkpoint_inode", "observed_device", "observed_inode")) \
            or binding["source_verified"] is not True:
        raise ValueError("Invalid binding record")

    stability = receipt["source_stability"]
    if not isinstance(stability, dict) or set(stability) != {
            "stable", "entries", "before_sha256", "after_sha256"} \
            or stability["stable"] is not True \
            or type(stability["entries"]) is not int or stability["entries"] < 1 \
            or not _hex64(stability["before_sha256"]) \
            or stability["before_sha256"] != stability["after_sha256"]:
        raise ValueError("Invalid source stability record")

    platform = receipt["platform"]
    if not isinstance(platform, dict) or set(platform) != {"mode_exact"} \
            or type(platform["mode_exact"]) is not bool:
        raise ValueError("Invalid platform capability record")

    preserved = receipt["preserved"]
    if not isinstance(preserved, dict) or set(preserved) != PRESERVED_FIELDS:
        raise ValueError("Invalid preserved census summary")
    if preserved["active"] is not None or not isinstance(preserved["state"], str):
        raise ValueError("Invalid preserved census state")
    for name in ("windows", "window_receipts", "adopted_windows", "abandoned_windows",
                 "pages_completed", "unique_products", "budget_charged",
                 "archive_pages", "archive_observations", "archive_identities",
                 "archive_next_page"):
        if type(preserved[name]) is not int or preserved[name] < 0:
            raise ValueError("Invalid preserved census count")
    if preserved["next_page"] is not None and (
            type(preserved["next_page"]) is not int or preserved["next_page"] < 1):
        raise ValueError("Invalid preserved next page")
    if type(preserved["retry_hold_present"]) is not bool \
            or (preserved["retry_hold_reason"] is not None
                and not isinstance(preserved["retry_hold_reason"], str)) \
            or (preserved["store"] is not None and not isinstance(preserved["store"], str)) \
            or (preserved["requests_observed"] is not None
                and type(preserved["requests_observed"]) is not int):
        raise ValueError("Invalid preserved census fields")

    windows = receipt["windows"]
    if not isinstance(windows, dict) or set(windows) != {"adopted", "abandoned"} \
            or not isinstance(windows["adopted"], list) \
            or not isinstance(windows["abandoned"], list) \
            or len(windows["adopted"]) != preserved["adopted_windows"] \
            or len(windows["abandoned"]) != preserved["abandoned_windows"]:
        raise ValueError("Invalid window inventory")
    if not isinstance(receipt["files"], list) or not receipt["files"]:
        raise ValueError("Export receipt has no files")
    if not isinstance(receipt["excluded"], list):
        raise ValueError("Invalid exclusions")
    inert = receipt["inert"]
    if not isinstance(inert, dict) or set(inert) != INERT_FIELDS \
            or any(value is not False and value != 0 for value in inert.values()):
        raise ValueError("Export receipt is not inert")
    return receipt


def _package_inventory(package):
    inventory = {}
    for current, directories, files in os.walk(package, followlinks=False):
        directories.sort()
        files.sort()
        for name in files:
            path = _no_symlink(Path(current) / name)
            relpath = path.relative_to(package).as_posix()
            metadata = identity(path)
            if metadata["nlink"] != 1:
                raise ValueError(f"Hardlinked package record: {relpath}")
            inventory[relpath] = {"metadata": metadata,
                                  "sha256": sha256_file(path)}
    return inventory


def _verify_package(package, receipt):
    """Closed-path, hardened package verification; performs no writes."""
    package = _private_directory(package)
    _validate_export_receipt(receipt)
    expected = {}
    seen_inodes = set()
    for item in receipt["files"]:
        if not isinstance(item, dict) or not FILE_BASE_FIELDS <= set(item):
            raise ValueError("Invalid package file entry")
        extra = set(item) - FILE_BASE_FIELDS
        if item.get("kind") == "sqlite":
            if extra != {"logical_digest"}:
                raise ValueError("Invalid SQLite package entry")
        elif extra:
            raise ValueError("Invalid package file entry")
        relpath = _safe_relpath(item["path"])
        if relpath in expected:
            raise ValueError(f"Duplicate package path: {relpath}")
        kind, detail = _classify_package(relpath)
        if kind == "excluded" or kind != item["kind"] or detail != item["detail"]:
            raise ValueError(f"Package path does not match its declared role: {relpath}")
        if not _hex64(item["sha256"]) or not _hex64(item["source_sha256"]):
            raise ValueError("Invalid package digest")
        if type(item["size"]) is not int or item["size"] < 0:
            raise ValueError("Invalid package size")
        if not isinstance(item["mode"], str) or re.fullmatch(r"[0-7]{4}", item["mode"]) is None:
            raise ValueError("Invalid package mode metadata")
        before = _validate_identity(item["source_identity_before"])
        after = _validate_identity(item["source_identity_after"])
        if before != after:
            raise ValueError(f"Source record changed during export: {relpath}")
        path = package / relpath
        _no_symlink_ancestors(path, package)
        _durable_file(path, relpath)
        info = path.stat()
        inode = (info.st_dev, info.st_ino)
        if inode in seen_inodes:
            raise ValueError("Hardlinked package entries are ambiguous")
        seen_inodes.add(inode)
        mode = target_mode(relpath, info.st_mode)
        if os.name == "posix" and item["mode"] != f"{mode:04o}":
            raise ValueError(f"Receipt mode differs from package policy: {relpath}")
        if info.st_size != item["size"] or sha256_file(path) != item["sha256"]:
            raise ValueError(f"Package file changed: {relpath}")
        if item["kind"] == "sqlite":
            metadata = inspect_sqlite(path, relpath)
            if metadata["logical_digest"] != item["logical_digest"]:
                raise ValueError(f"Package SQLite content differs: {relpath}")
        else:
            _validate_json_record(path, relpath)
        expected[relpath] = item

    allowed_directories = {Path(".")}
    for relpath in expected:
        for parent in PurePosixPath(relpath).parents:
            allowed_directories.add(Path(str(parent)))
    for current, directories, files in os.walk(package, followlinks=False):
        relative = Path(current).relative_to(package)
        if relative not in allowed_directories:
            raise ValueError(f"Unexpected package directory: {relative.as_posix()}")
        for name in directories:
            if (Path(current) / name).is_symlink():
                raise ValueError("Package symlink refused")
        for name in files:
            relpath = (Path(current) / name).relative_to(package).as_posix()
            if relpath == "export-receipt.json":
                continue
            if relpath not in expected:
                raise ValueError(f"Unexpected package file: {relpath}")

    receipt_path = package / "export-receipt.json"
    _private_file(receipt_path)
    if receipt_path.stat().st_nlink != 1:
        raise ValueError("Hardlinked manifest refused")

    excluded = set()
    for entry in receipt["excluded"]:
        if not isinstance(entry, dict) or set(entry) != {"path", "reason"}:
            raise ValueError("Invalid exclusion record")
        relpath = _safe_relpath(entry["path"])
        if relpath in excluded:
            raise ValueError("Duplicate exclusion record")
        excluded.add(relpath)
        kind, reason = _classify(relpath)
        if kind != "excluded" or reason != entry["reason"]:
            raise ValueError("Exclusion record does not match policy")
        if os.path.lexists(package / relpath):
            raise ValueError(f"Excluded secret/PKI present in package: {relpath}")
    return expected


def import_package(package, destination, *, now, expect_export_sha256):
    """Inert import into a new destination, staged and atomically published.

    ``expect_export_sha256`` is the externally pinned digest of
    ``export-receipt.json`` (approval/BAB), never taken from the package itself.
    """
    now = _now(now)
    if not _hex64(expect_export_sha256):
        raise ValueError("Explicit externally pinned manifest sha256 required")
    package = _private_directory(package)
    receipt_path = package / "export-receipt.json"
    receipt_sha = sha256_file(receipt_path)
    if receipt_sha != expect_export_sha256:
        raise ValueError("Externally pinned manifest differs from the package receipt")
    receipt = _read_receipt(receipt_path, EXPORT_SCHEMA)
    expected = _verify_package(package, receipt)
    if (_overlaps(destination, package)
            or _overlaps(destination, receipt["source"]["root"])
            or _overlaps(destination, Path(receipt["source"]["archive"]).parent)):
        raise ValueError("Destination must be disjoint from package and source")
    if os.path.lexists(destination):
        raise ValueError("Fresh final destination required")
    package_inventory = _package_inventory(package)
    lock = _operation_lock(destination.parent / f".{destination.name}.lock")
    lock.__enter__()
    staging = None
    try:
        _cleanup_stale_staging(destination)
        staging = _staging_directory(destination)
        staging_root = staging / "root"
        staging_archive = staging / "archive"
        staging_root.mkdir(mode=0o700)
        staging_archive.mkdir(mode=0o700)
        copied = []
        for relpath, item in sorted(expected.items()):
            source = package / relpath
            before = identity(source)
            target = staging / relpath
            target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            _no_symlink_ancestors(target, staging)
            mode = target_mode(relpath, before["mode"])
            _copy_new(source, target, mode)
            if identity(source) != before:
                raise ValueError(f"Package record changed during import: {relpath}")
            if sha256_file(target) != item["sha256"]:
                raise ValueError(f"Imported file differs: {relpath}")
            destination_identity = identity(target)
            if os.name == "posix" and destination_identity["mode"] != mode:
                raise ValueError(f"Imported mode differs from policy: {relpath}")
            copied.append({"path": relpath, "sha256": item["sha256"],
                           "size": item["size"], "mode": f"{mode:04o}",
                           "source_identity": before,
                           "destination_identity": destination_identity})
        if _package_inventory(package) != package_inventory:
            raise ValueError("Package tree changed during import")

        coordinator = staging_root / "coordinator.sqlite"
        bridge = staging_archive / "bridge.sqlite"
        checkpoint = read_checkpoint(coordinator)
        if checkpoint["raw"] != _checkpoint_raw(package / "root" / "coordinator.sqlite"):
            raise ValueError("Imported checkpoint payload changed")
        if checkpoint["state"]["archive"] != receipt["binding"]["checkpoint_archive"] \
                or (checkpoint["state"]["archive_device"],
                    checkpoint["state"]["archive_inode"]) \
                != (receipt["binding"]["checkpoint_device"],
                    receipt["binding"]["checkpoint_inode"]):
            raise ValueError("Imported binding is not the recorded source binding")
        if checkpoint["reconciliations"]:
            raise ValueError("Imported ledger already contains a binding reconciliation")

        adopted, abandoned = _window_inventory(staging_root, checkpoint)
        store = _window_store(staging_root, [item["window"] for item in adopted])
        archive_summary = _archive_summary(bridge, store)
        preserved = _check_invariants(
            _checkpoint_summary(checkpoint, archive_summary, adopted, abandoned))
        if preserved != receipt["preserved"]:
            raise ValueError("Imported census summary differs from the export receipt")
        coordinator_meta = inspect_sqlite(coordinator, "coordinator.sqlite")
        exported = {item["path"]: item for item in receipt["files"]}
        if coordinator_meta["logical_digest"] != exported["root/coordinator.sqlite"]["logical_digest"]:
            raise ValueError("Imported checkpoint ledger content differs from the export")
        bridge_meta = inspect_sqlite(bridge, "bridge.sqlite")
        if bridge_meta["logical_digest"] != receipt["source"]["archive_logical_digest"]:
            raise ValueError("Imported archive content differs from the source")

        destination_root = destination / "root"
        destination_archive = destination / "archive"
        result = {
            "schema": IMPORT_SCHEMA, "created_at": now,
            "export_receipt_sha256": receipt_sha,
            "package": {"root": str(package.resolve()),
                        "export_created_at": receipt["created_at"],
                        "source_root": receipt["source"]["root"],
                        "source_archive": receipt["source"]["archive"],
                        "source_archive_file_sha256": receipt["source"]["archive_file_sha256"],
                        "source_archive_logical_digest": receipt["source"]["archive_logical_digest"]},
            "destination": {"root": str(destination_root.resolve()),
                            "archive": str((destination_archive / "bridge.sqlite").resolve()),
                            "coordinator_identity": identity(coordinator),
                            "archive_identity": identity(bridge)},
            "preserved": preserved,
            "checkpoint_sha256": hashlib.sha256(
                checkpoint["raw"].encode("utf-8")).hexdigest(),
            "binding": {"checkpoint_archive": checkpoint["state"]["archive"],
                        "checkpoint_device": checkpoint["state"]["archive_device"],
                        "checkpoint_inode": checkpoint["state"]["archive_inode"],
                        "observed_device": identity(bridge)["device"],
                        "observed_inode": identity(bridge)["inode"],
                        "state": "pending-rebind"},
            "files": copied,
            "platform": {"mode_exact": os.name == "posix"},
            "inert": {"reader_activated": False, "timer_touched": False,
                      "service_touched": False, "policy_touched": False,
                      "provider_calls": 0, "intelligence_transferred": False},
            "source_identity": receipt["source"],
            "excluded": receipt["excluded"],
        }
        result["receipt_sha256"] = _write_receipt(
            staging / "import-receipt.json", result)
        _publish_directory(staging, destination)
        staging = None
        return result
    finally:
        _discard_staging(staging)
        lock.__exit__(None, None, None)


def _checkpoint_raw(coordinator):
    with closing(_open_read_only(coordinator)) as db:
        row = db.execute("SELECT payload FROM ledger WHERE pk=? AND sk=?",
                         CHECKPOINT_KEY).fetchone()
    if row is None or not isinstance(row[0], str):
        raise ValueError("Missing checkpoint payload")
    return row[0]


# ---------------------------------------------------------------------------
# Gated rebind

def _reconcile_payload(*, before, after, approval_ref, import_sha, archive_sha,
                       logical_digest, now, preserved):
    return {
        "schema": RECONCILE_SCHEMA,
        "created_at": now,
        "approval_ref": approval_ref,
        "import_receipt_sha256": import_sha,
        "binding_before": before,
        "binding_after": after,
        "archive_sha256": archive_sha,
        "archive_logical_digest": logical_digest,
        "preserved": preserved,
        "provider_calls": 0,
        "reader_activated": False,
    }


PENDING_FIELDS = {
    "schema", "created_at", "approval_ref", "import_receipt_sha256",
    "export_receipt_sha256", "binding_before", "binding_after",
    "checkpoint_sha256_before", "checkpoint_sha256_after",
    "ledger_reconciliation_key", "ledger_reconciliation_sha256",
    "ledger_reconciliation", "archive_sha256", "archive_logical_digest",
    "preserved", "destination_root", "destination_archive",
}


def _binding_record(value):
    if not isinstance(value, dict) or set(value) != {"archive", "device", "inode"} \
            or not isinstance(value["archive"], str) or not value["archive"] \
            or any(type(value[name]) is not int or value[name] < 0
                   for name in ("device", "inode")):
        raise ValueError("Invalid archive binding record")
    return value


def _validate_pending(pending):
    if not isinstance(pending, dict) or set(pending) != PENDING_FIELDS:
        raise ValueError("Unexpected pending reconciliation schema")
    if pending["schema"] != PENDING_SCHEMA:
        raise ValueError("Unexpected pending reconciliation version")
    if type(pending["created_at"]) is not int or pending["created_at"] < 0:
        raise ValueError("Invalid pending timestamp")
    if not isinstance(pending["approval_ref"], str) or not re.fullmatch(
            r"[A-Za-z0-9._-]{1,100}", pending["approval_ref"]):
        raise ValueError("Invalid pending approval reference")
    for name in ("import_receipt_sha256", "export_receipt_sha256",
                 "checkpoint_sha256_before", "checkpoint_sha256_after",
                 "ledger_reconciliation_sha256", "archive_sha256"):
        if not _hex64(pending[name]):
            raise ValueError(f"Invalid pending digest: {name}")
    _binding_record(pending["binding_before"])
    _binding_record(pending["binding_after"])
    if not isinstance(pending["ledger_reconciliation_key"], str) \
            or not pending["ledger_reconciliation_key"].startswith(RECONCILE_PREFIX):
        raise ValueError("Invalid reconciliation key")
    reconciliation = pending["ledger_reconciliation"]
    if not isinstance(reconciliation, dict) or reconciliation.get("schema") != RECONCILE_SCHEMA \
            or hashlib.sha256(encode(reconciliation).encode()).hexdigest() \
            != pending["ledger_reconciliation_sha256"]:
        raise ValueError("Invalid reconciliation payload")
    if (reconciliation.get("approval_ref") != pending["approval_ref"]
            or reconciliation.get("import_receipt_sha256")
            != pending["import_receipt_sha256"]
            or reconciliation.get("binding_before") != pending["binding_before"]
            or reconciliation.get("binding_after") != pending["binding_after"]
            or reconciliation.get("archive_sha256") != pending["archive_sha256"]
            or reconciliation.get("archive_logical_digest")
            != pending["archive_logical_digest"]
            or reconciliation.get("preserved") != pending["preserved"]):
        raise ValueError("Pending intent and reconciliation payload differ")
    if not isinstance(pending["archive_logical_digest"], dict) \
            or not isinstance(pending["preserved"], dict) \
            or set(pending["preserved"]) != PRESERVED_FIELDS:
        raise ValueError("Invalid pending evidence")
    if not Path(pending["destination_root"]).is_absolute() \
            or not Path(pending["destination_archive"]).is_absolute() \
            or pending["destination_archive"] != pending["binding_after"]["archive"]:
        raise ValueError("Absolute destination paths required")
    return pending


def _pending_record(*, now, approval_ref, import_sha, export_sha, before, after,
                    checkpoint_before_sha, checkpoint_after_sha, key,
                    reconciliation_raw, archive_sha, logical_digest, preserved,
                    destination_root, destination_archive):
    return {
        "schema": PENDING_SCHEMA, "created_at": now, "approval_ref": approval_ref,
        "import_receipt_sha256": import_sha,
        "export_receipt_sha256": export_sha,
        "binding_before": before, "binding_after": after,
        "checkpoint_sha256_before": checkpoint_before_sha,
        "checkpoint_sha256_after": checkpoint_after_sha,
        "ledger_reconciliation_key": key,
        "ledger_reconciliation_sha256": hashlib.sha256(
            reconciliation_raw.encode("utf-8")).hexdigest(),
        "ledger_reconciliation": json.loads(reconciliation_raw),
        "archive_sha256": archive_sha,
        "archive_logical_digest": logical_digest,
        "preserved": preserved,
        "destination_root": destination_root,
        "destination_archive": destination_archive,
    }


def _apply_rebind(coordinator, checkpoint_raw, updated_raw, key, reconciliation_raw):
    """Exact CAS plus audit row in one SQLite transaction; no rollback of data."""
    with closing(sqlite3.connect(coordinator, timeout=5, isolation_level=None)) as db:
        db.execute("PRAGMA busy_timeout=5000")
        db.execute("BEGIN IMMEDIATE")
        try:
            cursor = db.execute(
                "UPDATE ledger SET payload=? WHERE pk=? AND sk=? AND payload=?",
                (updated_raw, CHECKPOINT_KEY[0], CHECKPOINT_KEY[1], checkpoint_raw))
            if cursor.rowcount != 1:
                raise ValueError("Checkpoint CAS failed")
            if db.execute("SELECT 1 FROM ledger WHERE pk=? AND sk LIKE ?",
                          (CHECKPOINT_KEY[0], RECONCILE_PREFIX + "%")).fetchone():
                raise ValueError("Binding already reconciled")
            db.execute("INSERT INTO ledger VALUES (?,?,?)",
                       (key[0], key[1], reconciliation_raw))
            db.commit()
        except BaseException:
            db.rollback()
            raise
    _fsync_directory(coordinator.parent)


def _revalidate_destination(destination, pending, *, skip_coordinator):
    receipt_path = destination / "import-receipt.json"
    if sha256_file(receipt_path) != pending["import_receipt_sha256"]:
        raise ValueError("Import receipt changed since pending intent")
    receipt = _read_receipt(receipt_path, IMPORT_SCHEMA)
    for item in receipt["files"]:
        if skip_coordinator and item["path"] == "root/coordinator.sqlite":
            continue
        path = destination / item["path"]
        _durable_file(path, item["path"])
        if sha256_file(path) != item["sha256"]:
            raise ValueError(f"Destination file changed: {item['path']}")
    bridge = destination / "archive" / "bridge.sqlite"
    if sha256_file(bridge) != pending["archive_sha256"]:
        raise ValueError("Destination archive changed since pending intent")
    metadata = inspect_sqlite(bridge, "bridge.sqlite")
    if metadata["logical_digest"] != pending["archive_logical_digest"]:
        raise ValueError("Destination archive content changed")
    checkpoint = read_checkpoint(destination / "root" / "coordinator.sqlite")
    adopted, abandoned = _window_inventory(destination / "root", checkpoint)
    store = _window_store(destination / "root", [item["window"] for item in adopted])
    preserved = _check_invariants(_checkpoint_summary(
        checkpoint, _archive_summary(bridge, store), adopted, abandoned))
    if preserved != pending["preserved"]:
        raise ValueError("Census summary changed since pending intent")
    return checkpoint


def _final_record(pending, checkpoint, coordinator, bridge, pending_path):
    return {
        "schema": REBIND_SCHEMA, "created_at": pending["created_at"],
        "approval_ref": pending["approval_ref"],
        "import_receipt_sha256": pending["import_receipt_sha256"],
        "export_receipt_sha256": pending["export_receipt_sha256"],
        "binding_before": pending["binding_before"],
        "binding_after": pending["binding_after"],
        "checkpoint_sha256_before": pending["checkpoint_sha256_before"],
        "checkpoint_sha256_after": pending["checkpoint_sha256_after"],
        "changed_fields": list(ARCHIVE_IDENTITY_FIELDS),
        "ledger_reconciliation_key": pending["ledger_reconciliation_key"],
        "reconciliation_sha256": pending["ledger_reconciliation_sha256"],
        "pending_receipt_sha256": sha256_file(pending_path),
        "archive_sha256": pending["archive_sha256"],
        "archive_logical_digest": pending["archive_logical_digest"],
        "preserved": pending["preserved"],
        "destination": {"root": str(Path(pending["destination_root"]).resolve()),
                        "archive": pending["binding_after"]["archive"],
                        "coordinator_identity": identity(coordinator),
                        "archive_identity": identity(bridge)},
        "inert": {"reader_activated": False, "timer_touched": False,
                  "service_touched": False, "policy_touched": False,
                  "provider_calls": 0, "intelligence_transferred": False},
    }


def _finalize_pending(destination, pending_path, *, now, approval_ref=None):
    """Complete or resume a pending intent; never blindly retries."""
    pending = _validate_pending(_load_json(pending_path, MAX_RECEIPT))
    root = destination / "root"
    coordinator = root / "coordinator.sqlite"
    bridge = destination / "archive" / "bridge.sqlite"
    final_path = root / "binding-reconciliation.json"
    checkpoint = read_checkpoint(coordinator)
    current_sha = hashlib.sha256(checkpoint["raw"].encode("utf-8")).hexdigest()
    rows = [(sk, payload) for sk, payload, _ in checkpoint["reconciliations"]]
    key = pending["ledger_reconciliation_key"]
    reconciliation_sha = pending["ledger_reconciliation_sha256"]

    if current_sha == pending["checkpoint_sha256_after"]:
        if [item[0] for item in rows] != [key] \
                or hashlib.sha256(rows[0][1].encode("utf-8")).hexdigest() != reconciliation_sha:
            raise ValueError("Pending intent does not match the ledger row")
        if {"archive": checkpoint["state"]["archive"],
            "device": checkpoint["state"]["archive_device"],
            "inode": checkpoint["state"]["archive_inode"]} != pending["binding_after"]:
            raise ValueError("Pending intent binding does not match the ledger")
        _revalidate_destination(destination, pending, skip_coordinator=True)
        result = _final_record(pending, checkpoint, coordinator, bridge, pending_path)
        if os.path.lexists(final_path):
            existing = _load_json(final_path, MAX_RECEIPT)
            if existing != result:
                raise ValueError("Existing final reconciliation differs")
            result = existing
        else:
            receipt_sha = _publish_record(final_path, result)
            result = {**result, "receipt_sha256": receipt_sha}
        if os.path.lexists(pending_path):
            pending_path.unlink()
            _fsync_directory(root)
        return result

    if current_sha == pending["checkpoint_sha256_before"]:
        if rows:
            raise ValueError("Pending intent ledger is inconsistent")
        if approval_ref != pending["approval_ref"]:
            raise ValueError("Exact approval reference required to resume")
        _revalidate_destination(destination, pending, skip_coordinator=False)
        updated = dict(checkpoint["state"],
                       archive=pending["binding_after"]["archive"],
                       archive_device=pending["binding_after"]["device"],
                       archive_inode=pending["binding_after"]["inode"])
        updated_raw = encode(updated)
        if hashlib.sha256(updated_raw.encode("utf-8")).hexdigest() \
                != pending["checkpoint_sha256_after"]:
            raise ValueError("Pending intent checkpoint no longer matches")
        reconciliation_raw = encode(pending["ledger_reconciliation"])
        _apply_rebind(coordinator, checkpoint["raw"], updated_raw,
                      (CHECKPOINT_KEY[0], key), reconciliation_raw)
        return _finalize_pending(destination, pending_path, now=now)
    raise ValueError("Pending intent does not match the ledger; no blind retry")


def _verify_existing_final(destination, final_path):
    final = _load_json(final_path, MAX_RECEIPT)
    if final.get("schema") != REBIND_SCHEMA:
        raise ValueError("Unexpected final reconciliation schema")
    root = destination / "root"
    coordinator = root / "coordinator.sqlite"
    bridge = destination / "archive" / "bridge.sqlite"
    checkpoint = read_checkpoint(coordinator)
    if hashlib.sha256(checkpoint["raw"].encode("utf-8")).hexdigest() \
            != final.get("checkpoint_sha256_after"):
        raise ValueError("Final reconciliation does not match the ledger")
    rows = [(sk, payload) for sk, payload, _ in checkpoint["reconciliations"]]
    if [item[0] for item in rows] != [final.get("ledger_reconciliation_key")] \
            or hashlib.sha256(rows[0][1].encode("utf-8")).hexdigest() \
            != final.get("reconciliation_sha256"):
        raise ValueError("Final reconciliation ledger row differs")
    if {"archive": checkpoint["state"]["archive"],
        "device": checkpoint["state"]["archive_device"],
        "inode": checkpoint["state"]["archive_inode"]} != final.get("binding_after"):
        raise ValueError("Final reconciliation binding differs")
    if sha256_file(bridge) != final.get("archive_sha256"):
        raise ValueError("Final reconciliation archive differs")
    return final


@_locked(lambda destination, **kwargs: Path(destination) / ".rebind.lock")
def reconcile(destination, *, now, approval_ref=None):
    """Idempotent recovery of a pending rebind; verified state only."""
    now = _now(now)
    destination = _private_directory(destination)
    root = destination / "root"
    _cleanup_publish_temps(root)
    pending_path = root / "binding-reconciliation-pending.json"
    final_path = root / "binding-reconciliation.json"
    if not os.path.lexists(pending_path):
        if os.path.lexists(final_path):
            return _verify_existing_final(destination, final_path)
        raise ValueError("No pending binding reconciliation")
    if os.path.lexists(final_path):
        existing = _load_json(final_path, MAX_RECEIPT)
        if existing.get("pending_receipt_sha256") != sha256_file(pending_path):
            raise ValueError("Final and pending reconciliation differ")
        result = _verify_existing_final(destination, final_path)
        pending_path.unlink()
        _fsync_directory(root)
        return result
    return _finalize_pending(destination, pending_path, now=now,
                             approval_ref=approval_ref)


@_locked(lambda destination, import_receipt, approval_ref, **kwargs:
         Path(destination) / ".rebind.lock")
def rebind(destination, import_receipt, approval_ref, *, now):
    now = _now(now)
    if not isinstance(approval_ref, str) or not re.fullmatch(
            r"[A-Za-z0-9._-]{1,100}", approval_ref):
        raise ValueError("Explicit approval reference required")
    destination = _private_directory(destination)
    receipt = _read_receipt(import_receipt, IMPORT_SCHEMA)
    import_sha = sha256_file(Path(import_receipt))

    coordinator = destination / "root" / "coordinator.sqlite"
    bridge = destination / "archive" / "bridge.sqlite"
    _cleanup_publish_temps(coordinator.parent)
    pending_path = coordinator.parent / "binding-reconciliation-pending.json"
    final_path = coordinator.parent / "binding-reconciliation.json"
    if os.path.lexists(pending_path) or os.path.lexists(final_path):
        raise ValueError("Preexisting reconciliation evidence; run reconcile")
    checkpoint = read_checkpoint(coordinator)
    if checkpoint["reconciliations"]:
        raise ValueError("Binding already reconciled; never rebind twice")
    if hashlib.sha256(checkpoint["raw"].encode("utf-8")).hexdigest() != receipt["checkpoint_sha256"]:
        raise ValueError("Checkpoint changed since import")
    for item in receipt["files"]:
        path = destination / item["path"]
        _durable_file(path, item["path"])
        if sha256_file(path) != item["sha256"]:
            raise ValueError(f"Destination file changed since import: {item['path']}")
    state = checkpoint["state"]
    if state["archive"] != receipt["binding"]["checkpoint_archive"] \
            or (state["archive_device"], state["archive_inode"]) \
            != (receipt["binding"]["checkpoint_device"], receipt["binding"]["checkpoint_inode"]):
        raise ValueError("Binding no longer matches the imported source identity")
    archive_info = identity(bridge)
    if (archive_info["device"], archive_info["inode"]) != (
            receipt["binding"]["observed_device"], receipt["binding"]["observed_inode"]):
        raise ValueError("Destination archive identity changed")
    adopted, abandoned = _window_inventory(destination / "root", checkpoint)
    store = _window_store(destination / "root", [item["window"] for item in adopted])
    archive_summary = _archive_summary(bridge, store)
    preserved = _check_invariants(
        _checkpoint_summary(checkpoint, archive_summary, adopted, abandoned))
    if preserved != receipt["preserved"]:
        raise ValueError("Census summary changed since import")
    bridge_sha = sha256_file(bridge)
    bridge_meta = inspect_sqlite(bridge, "bridge.sqlite")
    if bridge_meta["logical_digest"] != receipt["package"]["source_archive_logical_digest"]:
        raise ValueError("Destination archive does not match the exported source")

    before = {"archive": state["archive"], "device": state["archive_device"],
              "inode": state["archive_inode"]}
    after = {"archive": str(bridge.resolve()), "device": archive_info["device"],
             "inode": archive_info["inode"]}
    if before == after:
        raise ValueError("Binding already current; nothing to gate")
    reconciliation = _reconcile_payload(
        before=before, after=after, approval_ref=approval_ref, import_sha=import_sha,
        archive_sha=bridge_sha, logical_digest=bridge_meta["logical_digest"],
        now=now, preserved=preserved)
    raw = encode(reconciliation)
    updated = dict(state, archive=after["archive"],
                   archive_device=after["device"], archive_inode=after["inode"])
    updated_raw = encode(updated)

    key = (CHECKPOINT_KEY[0], RECONCILE_PREFIX + str(now))
    pending = _pending_record(
        now=now, approval_ref=approval_ref, import_sha=import_sha,
        export_sha=receipt["export_receipt_sha256"], before=before, after=after,
        checkpoint_before_sha=hashlib.sha256(
            checkpoint["raw"].encode("utf-8")).hexdigest(),
        checkpoint_after_sha=hashlib.sha256(updated_raw.encode("utf-8")).hexdigest(),
        key=key[1], reconciliation_raw=raw,
        archive_sha=bridge_sha, logical_digest=bridge_meta["logical_digest"],
        preserved=preserved,
        destination_root=str((destination / "root").resolve()),
        destination_archive=after["archive"])
    _validate_pending(pending)
    # Durable intent first: a crash after the DB commit is recoverable by
    # `reconcile`, and a crash before it is resumed only with the exact CAS.
    _publish_record(pending_path, pending)
    _apply_rebind(coordinator, checkpoint["raw"], updated_raw, key, raw)
    return _finalize_pending(destination, pending_path, now=now)




# ---------------------------------------------------------------------------
# Read-only verification after import/rebind

def verify_destination(destination, *, expect=None):
    destination = _private_directory(destination)
    root = destination / "root"
    bridge = destination / "archive" / "bridge.sqlite"
    _, excluded = _scan_tree(root)
    if excluded:
        raise ValueError(
            "Unexpected excluded records in destination: "
            + ", ".join(item["path"] for item in excluded))
    checkpoint = read_checkpoint(root / "coordinator.sqlite")
    state = checkpoint["state"]
    reconciliations = checkpoint["reconciliations"]
    if len(reconciliations) > 1:
        raise ValueError("Multiple binding reconciliations")
    evidence_path = root / "binding-reconciliation.json"
    pending_path = root / "binding-reconciliation-pending.json"
    if os.path.lexists(pending_path):
        _validate_pending(_load_json(pending_path, MAX_RECEIPT))
        if not os.path.lexists(evidence_path):
            raise ValueError("Pending binding reconciliation; run reconcile")
        if _load_json(evidence_path, MAX_RECEIPT).get("pending_receipt_sha256") \
                != sha256_file(pending_path):
            raise ValueError("Final and pending reconciliation differ")
    if reconciliations:
        sk, payload, _ = reconciliations[0]
        evidence = _load_json(evidence_path, MAX_RECEIPT)
        if (evidence.get("ledger_reconciliation_key") != sk
                or evidence.get("reconciliation_sha256")
                != hashlib.sha256(payload.encode("utf-8")).hexdigest()
                or evidence.get("checkpoint_sha256_after")
                != hashlib.sha256(checkpoint["raw"].encode("utf-8")).hexdigest()
                or evidence.get("binding_after") != {
                    "archive": state["archive"],
                    "device": state["archive_device"],
                    "inode": state["archive_inode"]}):
            raise ValueError("Binding reconciliation evidence differs from the ledger")
    elif os.path.lexists(evidence_path):
        raise ValueError("Orphan binding reconciliation evidence")
    info = bridge.stat()
    bound = (Path(state["archive"]).resolve() == bridge.resolve()
             and (info.st_dev, info.st_ino) == (state["archive_device"], state["archive_inode"]))
    adopted, abandoned = _window_inventory(root, checkpoint)
    store = _window_store(root, [item["window"] for item in adopted])
    archive_summary = _archive_summary(bridge, store)
    preserved = _apply_expectations(_check_invariants(
        _checkpoint_summary(checkpoint, archive_summary, adopted, abandoned)), expect or {})
    if not bound:
        raise ValueError("Archive identity is not rebound to the destination")
    return {"schema": VERIFY_SCHEMA, "destination": str(destination.resolve()),
            "binding": "verified", "preserved": preserved,
            "reconciliations": len(checkpoint["reconciliations"]),
            "reader_activated": False, "policy_touched": False,
            "provider_calls": 0}


# ---------------------------------------------------------------------------
# CLI

def _expectations(args):
    expect = {}
    for name in ("unique_products", "pages", "next_page", "budget_charged",
                 "windows", "window_receipts"):
        value = getattr(args, "expect_" + name, None)
        if value is not None:
            expect[name] = value
    if args.expect_retry_hold:
        expect["retry_hold"] = True
    if args.expect_no_retry_hold:
        expect["retry_hold"] = False
    return expect


def _expect_arguments(parser):
    parser.add_argument("--expect-unique-products", type=int)
    parser.add_argument("--expect-pages", type=int)
    parser.add_argument("--expect-next-page", type=int)
    parser.add_argument("--expect-budget-charged", type=int)
    parser.add_argument("--expect-windows", type=int)
    parser.add_argument("--expect-window-receipts", type=int)
    hold = parser.add_mutually_exclusive_group()
    hold.add_argument("--expect-retry-hold", action="store_true")
    hold.add_argument("--expect-no-retry-hold", action="store_true")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)

    export = sub.add_parser("export", help="consistent read-only export package")
    export.add_argument("--root", required=True, type=Path)
    export.add_argument("--archive", required=True, type=Path)
    export.add_argument("--output", required=True, type=Path)
    export.add_argument("--now", type=int)
    _expect_arguments(export)

    imp = sub.add_parser("import", help="inert import into a new destination")
    imp.add_argument("--package", required=True, type=Path)
    imp.add_argument("--destination", required=True, type=Path)
    imp.add_argument("--expect-export-sha256", required=True,
                     help="externally approved sha256 of export-receipt.json")
    imp.add_argument("--now", type=int)

    bind = sub.add_parser("rebind", help="gated archive identity reconciliation")
    bind.add_argument("--destination", required=True, type=Path)
    bind.add_argument("--import-receipt", required=True, type=Path)
    bind.add_argument("--approval-ref", required=True)
    bind.add_argument("--now", type=int)

    recover = sub.add_parser("reconcile",
                             help="recover a pending rebind by verified CAS only")
    recover.add_argument("--destination", required=True, type=Path)
    recover.add_argument("--approval-ref")
    recover.add_argument("--now", type=int)

    check = sub.add_parser("verify", help="read-only destination verification")
    check.add_argument("--destination", required=True, type=Path)
    _expect_arguments(check)

    args = parser.parse_args(argv)
    now = args.now if getattr(args, "now", None) is not None else int(time.time())
    if args.action == "export":
        result = export_package(args.root, args.archive, args.output, now=now,
                                expect=_expectations(args))
    elif args.action == "import":
        result = import_package(args.package, args.destination, now=now,
                                expect_export_sha256=args.expect_export_sha256)
    elif args.action == "rebind":
        result = rebind(args.destination, args.import_receipt, args.approval_ref, now=now)
    elif args.action == "reconcile":
        result = reconcile(args.destination, now=now,
                           approval_ref=args.approval_ref)
    else:
        result = verify_destination(args.destination, expect=_expectations(args))
    print(json.dumps(result, sort_keys=True, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
