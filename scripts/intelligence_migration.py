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
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import sys
import time

REPO = Path(__file__).resolve().parents[1]
if str(REPO / "services" / "intelligence") not in sys.path:
    sys.path.insert(0, str(REPO / "services" / "intelligence"))

from intelligence.storage import encode  # canonical JSON, shared with the ledgers
from intelligence.dropify_catalog import unique  # duplicate JSON key rejection

EXPORT_SCHEMA = "bakata-intelligence-migration-export-v1"
IMPORT_SCHEMA = "bakata-intelligence-migration-import-v1"
REBIND_SCHEMA = "bakata-intelligence-migration-rebind-v1"
VERIFY_SCHEMA = "bakata-intelligence-migration-verify-v1"

COORDINATOR_APP_ID = 0x424B5233
BRIDGE_APP_ID = 0x424B4432
PILOT_APP_ID = 0x424B4C50

CHECKPOINT_SCHEMA = "bakata-real-census-checkpoint-v1"
CHECKPOINT_KEY = ("OBSERVED#STORE#1", "CENSUS")
WINDOW_PREFIX = "WINDOW#"
RECONCILE_PREFIX = "BINDING#RECONCILE#"
ARCHIVE_IDENTITY_FIELDS = ("archive", "archive_device", "archive_inode")

MAX_JSON = 8192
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
    re.compile(r"binding-reconciliation\.json"),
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
            "mode": stat.S_IMODE(info.st_mode)}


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
    if os.name == "posix":
        if (not _owner_ok(info) or stat.S_IMODE(info.st_mode) & 0o077
                or info.st_nlink != 1):
            raise ValueError(f"Private regular file required: {path}")
    return path


def _overlaps(left, right):
    left, right = Path(left).resolve(), Path(right).resolve()
    return left == right or left in right.parents or right in left.parents


def _fresh_directory(path):
    path = Path(path)
    if path.is_symlink():
        raise ValueError("Private output directory required")
    if path.exists():
        if not path.is_dir() or any(path.iterdir()):
            raise ValueError("Fresh empty output directory required")
    else:
        path.mkdir(mode=0o700)
    if os.name == "posix":
        os.chmod(path, 0o700)
    return _private_directory(path)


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
    if os.name == "posix":
        os.chmod(path, mode)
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
    if os.name == "posix":
        os.chmod(destination, mode)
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
    value = json.loads(raw, object_pairs_hook=unique)
    canonical = encode(value)
    if not isinstance(value, dict) or text not in (canonical, canonical + "\n"):
        raise ValueError(f"Non-canonical JSON record: {path}")
    return value


def _canonical(value):
    return encode(value).encode("utf-8")


def _digest(value):
    return hashlib.sha256(_canonical(value)).hexdigest()


def _write_receipt(path, value):
    raw = _canonical(value) + b"\n"
    _write_new(path, raw, 0o600)
    return hashlib.sha256(raw).hexdigest()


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


def logical_digest(db):
    """Order-independent content digest (multiset sum), including schema."""
    objects = db.execute(
        "SELECT type,name,tbl_name,sql FROM sqlite_master "
        "WHERE name NOT LIKE 'sqlite_%' ORDER BY type,name").fetchall()
    schema = hashlib.sha256(_canonical([list(row) for row in objects])).hexdigest()
    tables = {}
    for (name,) in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%' ORDER BY name").fetchall():
        total = 0
        rows = 0
        for row in db.execute('SELECT * FROM "' + name.replace('"', '""') + '"'):
            total = (total + int.from_bytes(
                hashlib.sha256(_row_bytes(row)).digest(), "big")) % (1 << 256)
            rows += 1
        tables[name] = {"rows": rows, "multiset_sha256": f"{total:064x}"}
    return {"schema_sha256": schema, "tables": tables}


def _snapshot(source, destination, *, ledger=False):
    """Copy one SQLite database with the online backup API.

    The source is opened read-only and must be quiesced (no hot journal/WAL).
    The destination must not exist.  Logical content is re-verified after the
    copy, so a different file layout is expected but different data is not.
    """
    source = _no_symlink(source)
    info = source.stat()
    if not stat.S_ISREG(info.st_mode):
        raise ValueError(f"Regular file required: {source}")
    if os.name == "posix":
        if not _owner_ok(info) or info.st_nlink != 1:
            raise ValueError(f"Private regular file required: {source}")
        target_mode("ledger.sqlite" if ledger else "record", info.st_mode)
    for suffix in SQLITE_SIDECARS:
        if os.path.lexists(str(source) + suffix):
            raise ValueError(f"Quiesce the source first; found {suffix} sidecar")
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
    if os.name == "posix":
        os.chmod(destination, 0o600)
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


def target_mode(relpath, source_mode, *, posix=None):
    """Private mode policy; the historical pilot ledger keeps 0640 exactly."""
    posix = os.name == "posix" if posix is None else posix
    perm = stat.S_IMODE(source_mode)
    if not posix:
        return 0o640 if Path(relpath).name == "ledger.sqlite" else 0o600
    if perm & 0o111:
        raise ValueError(f"Executable durable record refused: {relpath}")
    if Path(relpath).name == "ledger.sqlite":
        if perm & 0o020 or perm & 0o007:
            raise ValueError(f"Unsafe historical ledger mode: {relpath}")
    elif perm & 0o077:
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

def export_package(root, archive, output, *, now, expect=None):
    now = _now(now)
    source = inspect_source(root, archive, expect=expect)
    if _overlaps(output, root) or _overlaps(output, archive.parent):
        raise ValueError("Output must be disjoint from the source")
    output = _fresh_directory(output)
    package_root = output / "root"
    package_archive = output / "archive"
    package_root.mkdir(mode=0o700)
    package_archive.mkdir(mode=0o700)
    files = []

    records, excluded = _scan_tree(root)
    for record in records:
        source_path = root / record["path"]
        destination = package_root / record["path"]
        destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if record["kind"] == "sqlite":
            result = _snapshot(source_path, destination,
                               ledger=record["detail"] == "pilot-ledger")
            mode = target_mode(record["path"], source_path.stat().st_mode)
            if os.name == "posix":
                os.chmod(destination, mode)
            files.append({"path": "root/" + record["path"], "kind": "sqlite",
                          "detail": record["detail"], "size": destination.stat().st_size,
                          "sha256": sha256_file(destination), "mode": f"{mode:04o}",
                          "source_sha256": sha256_file(source_path),
                          "source_identity": identity(source_path),
                          "logical_digest": result["logical_digest"]})
        else:
            raw = source_path.read_bytes()
            mode = target_mode(record["path"], source_path.stat().st_mode)
            _write_new(destination, raw, mode)
            files.append({"path": "root/" + record["path"], "kind": "json",
                          "detail": record["detail"], "size": len(raw),
                          "sha256": hashlib.sha256(raw).hexdigest(),
                          "mode": f"{mode:04o}",
                          "source_sha256": hashlib.sha256(raw).hexdigest(),
                          "source_identity": identity(source_path)})

    bridge_destination = package_archive / "bridge.sqlite"
    bridge_result = _snapshot(archive, bridge_destination)
    bridge_mode = target_mode("bridge.sqlite", archive.stat().st_mode)
    if os.name == "posix":
        os.chmod(bridge_destination, bridge_mode)
    files.append({"path": "archive/bridge.sqlite", "kind": "sqlite", "detail": "bridge",
                  "size": bridge_destination.stat().st_size,
                  "sha256": sha256_file(bridge_destination),
                  "mode": f"{bridge_mode:04o}", "source_sha256": sha256_file(archive),
                  "source_identity": identity(archive),
                  "logical_digest": bridge_result["logical_digest"]})

    receipt = {
        "schema": EXPORT_SCHEMA, "created_at": now,
        "tool": {"name": "intelligence_migration", "version": 1},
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
        "preserved": source["preserved"],
        "windows": {"adopted": source["adopted"], "abandoned": source["abandoned"]},
        "files": files, "excluded": excluded,
        "inert": {"reader_activated": False, "timer_touched": False,
                  "service_touched": False, "policy_touched": False,
                  "provider_calls": 0, "intelligence_transferred": False},
    }
    receipt_sha = _write_receipt(output / "export-receipt.json", receipt)
    return {**receipt, "receipt_sha256": receipt_sha}


# ---------------------------------------------------------------------------
# Import

def _read_receipt(path, schema):
    receipt = _load_json(path, MAX_RECEIPT)
    if receipt.get("schema") != schema:
        raise ValueError("Unexpected receipt schema")
    return receipt


def _verify_package(package, receipt):
    package = _private_directory(package)
    expected = {}
    for item in receipt["files"]:
        relpath = item.get("path")
        if not isinstance(relpath, str):
            raise ValueError("Invalid package file entry")
        path = package / relpath
        if not path.is_file() or path.is_symlink():
            raise ValueError(f"Package file missing: {relpath}")
        raw_sha = sha256_file(path)
        if raw_sha != item["sha256"] or path.stat().st_size != item["size"]:
            raise ValueError(f"Package file changed: {relpath}")
        expected[relpath] = item
    for current, directories, files in os.walk(package, followlinks=False):
        for name in directories:
            if (Path(current) / name).is_symlink():
                raise ValueError("Package symlink refused")
        for name in files:
            relpath = (Path(current) / name).relative_to(package).as_posix()
            if relpath == "export-receipt.json":
                continue
            if relpath not in expected:
                raise ValueError(f"Unexpected package file: {relpath}")
    return expected


def import_package(package, destination, *, now):
    now = _now(now)
    package = _private_directory(package)
    receipt_path = package / "export-receipt.json"
    receipt = _read_receipt(receipt_path, EXPORT_SCHEMA)
    receipt_sha = sha256_file(receipt_path)
    expected = _verify_package(package, receipt)
    if (_overlaps(destination, package)
            or _overlaps(destination, receipt["source"]["root"])
            or _overlaps(destination, Path(receipt["source"]["archive"]).parent)):
        raise ValueError("Destination must be disjoint from package and source")
    destination = _fresh_directory(destination)
    destination_root = destination / "root"
    destination_archive = destination / "archive"
    destination_root.mkdir(mode=0o700)
    destination_archive.mkdir(mode=0o700)

    copied = []
    for relpath, item in sorted(expected.items()):
        source = package / relpath
        target = destination / relpath
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        mode = int(item["mode"], 8)
        _copy_new(source, target, mode)
        if sha256_file(target) != item["sha256"]:
            raise ValueError(f"Imported file differs: {relpath}")
        copied.append({"path": relpath, "sha256": item["sha256"],
                       "size": item["size"], "mode": item["mode"],
                       "source_identity": identity(source),
                       "destination_identity": identity(target)})

    coordinator = destination_root / "coordinator.sqlite"
    bridge = destination_archive / "bridge.sqlite"
    checkpoint = read_checkpoint(coordinator)
    if checkpoint["raw"] != _checkpoint_raw(package / "root" / "coordinator.sqlite"):
        raise ValueError("Imported checkpoint payload changed")
    if checkpoint["state"]["archive"] != receipt["binding"]["checkpoint_archive"] \
            or (checkpoint["state"]["archive_device"], checkpoint["state"]["archive_inode"]) \
            != (receipt["binding"]["checkpoint_device"], receipt["binding"]["checkpoint_inode"]):
        raise ValueError("Imported binding is not the recorded source binding")
    if checkpoint["reconciliations"]:
        raise ValueError("Imported ledger already contains a binding reconciliation")

    adopted, abandoned = _window_inventory(destination_root, checkpoint)
    store = _window_store(destination_root, [item["window"] for item in adopted])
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
                        "archive": str(bridge.resolve()),
                        "coordinator_identity": identity(coordinator),
                        "archive_identity": identity(bridge)},
        "preserved": preserved,
        "checkpoint_sha256": hashlib.sha256(checkpoint["raw"].encode("utf-8")).hexdigest(),
        "binding": {"checkpoint_archive": checkpoint["state"]["archive"],
                    "checkpoint_device": checkpoint["state"]["archive_device"],
                    "checkpoint_inode": checkpoint["state"]["archive_inode"],
                    "observed_device": identity(bridge)["device"],
                    "observed_inode": identity(bridge)["inode"],
                    "state": "pending-rebind"},
        "files": copied,
        "inert": {"reader_activated": False, "timer_touched": False,
                  "service_touched": False, "policy_touched": False,
                  "provider_calls": 0, "intelligence_transferred": False},
        "source_identity": receipt["source"],
        "excluded": receipt["excluded"],
    }
    receipt_out = destination / "import-receipt.json"
    result["receipt_sha256"] = _write_receipt(receipt_out, result)
    return result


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
        "schema": "bakata-binding-reconciliation-v1",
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
    checkpoint = read_checkpoint(coordinator)
    if checkpoint["reconciliations"]:
        raise ValueError("Binding already reconciled; never rebind twice")
    if hashlib.sha256(checkpoint["raw"].encode("utf-8")).hexdigest() != receipt["checkpoint_sha256"]:
        raise ValueError("Checkpoint changed since import")
    for item in receipt["files"]:
        path = destination / item["path"]
        if not path.is_file() or path.is_symlink() or sha256_file(path) != item["sha256"]:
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
    with closing(sqlite3.connect(coordinator, timeout=5, isolation_level=None)) as db:
        db.execute("PRAGMA busy_timeout=5000")
        db.execute("BEGIN IMMEDIATE")
        try:
            cursor = db.execute(
                "UPDATE ledger SET payload=? WHERE pk=? AND sk=? AND payload=?",
                (updated_raw, CHECKPOINT_KEY[0], CHECKPOINT_KEY[1], checkpoint["raw"]))
            if cursor.rowcount != 1:
                raise ValueError("Checkpoint CAS failed")
            if db.execute("SELECT 1 FROM ledger WHERE pk=? AND sk LIKE ?",
                          (CHECKPOINT_KEY[0], RECONCILE_PREFIX + "%")).fetchone():
                raise ValueError("Binding already reconciled")
            db.execute("INSERT INTO ledger VALUES (?,?,?)", (key[0], key[1], raw))
            db.commit()
        except BaseException:
            db.rollback()
            raise
    _fsync_directory(coordinator.parent)

    after_checkpoint = read_checkpoint(coordinator)
    if (after_checkpoint["state"]["archive"],
        after_checkpoint["state"]["archive_device"],
        after_checkpoint["state"]["archive_inode"]) != (
            after["archive"], after["device"], after["inode"]):
        raise ValueError("Rebind did not persist")
    if after_checkpoint["state"]["unique_products"] != preserved["unique_products"] \
            or after_checkpoint["state"]["pages_completed"] != preserved["pages_completed"] \
            or after_checkpoint["state"]["next_page"] != preserved["next_page"] \
            or after_checkpoint["state"]["budget_charged"] != preserved["budget_charged"] \
            or (after_checkpoint["state"].get("retry_hold") is not None) \
            != preserved["retry_hold_present"]:
        raise ValueError("Rebind changed preserved census fields")

    result = {
        "schema": REBIND_SCHEMA, "created_at": now, "approval_ref": approval_ref,
        "import_receipt_sha256": import_sha,
        "export_receipt_sha256": receipt["export_receipt_sha256"],
        "binding_before": before, "binding_after": after,
        "checkpoint_sha256_before": hashlib.sha256(
            checkpoint["raw"].encode("utf-8")).hexdigest(),
        "checkpoint_sha256_after": hashlib.sha256(
            after_checkpoint["raw"].encode("utf-8")).hexdigest(),
        "changed_fields": list(ARCHIVE_IDENTITY_FIELDS),
        "ledger_reconciliation_key": key[1],
        "reconciliation_sha256": hashlib.sha256(raw.encode("utf-8")).hexdigest(),
        "archive_sha256": bridge_sha,
        "archive_logical_digest": bridge_meta["logical_digest"],
        "preserved": preserved,
        "destination": {"root": str((destination / "root").resolve()),
                        "archive": after["archive"],
                        "coordinator_identity": identity(coordinator),
                        "archive_identity": identity(bridge)},
        "inert": {"reader_activated": False, "timer_touched": False,
                  "service_touched": False, "policy_touched": False,
                  "provider_calls": 0, "intelligence_transferred": False},
    }
    result["receipt_sha256"] = _write_receipt(
        destination / "root" / "binding-reconciliation.json", result)
    return result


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
    if reconciliations:
        sk, payload, _ = reconciliations[0]
        evidence = _load_json(evidence_path, MAX_RECEIPT)
        if (evidence.get("ledger_reconciliation_key") != sk
                or evidence.get("reconciliation_sha256")
                != hashlib.sha256(payload.encode("utf-8")).hexdigest()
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
    imp.add_argument("--now", type=int)

    bind = sub.add_parser("rebind", help="gated archive identity reconciliation")
    bind.add_argument("--destination", required=True, type=Path)
    bind.add_argument("--import-receipt", required=True, type=Path)
    bind.add_argument("--approval-ref", required=True)
    bind.add_argument("--now", type=int)

    check = sub.add_parser("verify", help="read-only destination verification")
    check.add_argument("--destination", required=True, type=Path)
    _expect_arguments(check)

    args = parser.parse_args(argv)
    now = args.now if getattr(args, "now", None) is not None else int(time.time())
    if args.action == "export":
        result = export_package(args.root, args.archive, args.output, now=now,
                                expect=_expectations(args))
    elif args.action == "import":
        result = import_package(args.package, args.destination, now=now)
    elif args.action == "rebind":
        result = rebind(args.destination, args.import_receipt, args.approval_ref, now=now)
    else:
        result = verify_destination(args.destination, expect=_expectations(args))
    print(json.dumps(result, sort_keys=True, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
