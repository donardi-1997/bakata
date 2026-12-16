"""Durable local custody for the Host Agent: guard, entry mark, high-water.

Everything here runs under one exclusive non-blocking local lock. Before the
first effect the agent creates an entry mark with ``O_EXCL``, fsyncs the file
and the directory, and only then proceeds. A mark from a previous process can
never be reused: a restart loses the cache, not the consumption
(``sol-host-agent-design.md`` §4.4-4.6).

``lock_factory`` and ``fsync_dir`` are injectable only for offline tests; the
defaults are the real POSIX primitives and fail closed elsewhere.
"""
import contextlib
import datetime as dt
import hashlib
import os
from pathlib import Path
import re
import stat

import host_agent_envelope as envelope

DEFAULT_ROOT = "/var/lib/bakata/host-agent"
HIGH_WATER_SCHEMA = "bakata-host-agent-high-water-v1"
ENTRY_SCHEMA = "bakata-host-agent-entry-mark-v1"
CLAIM_SCHEMA = "bakata-host-agent-claim-confirmed-v1"
QUARANTINE_SCHEMA = "bakata-host-agent-quarantine-v1"
REASON = re.compile(r"[a-z0-9-]{1,64}")
MAX_LOCAL_BYTES = 8192


class StateError(RuntimeError):
    """Fail closed; the caller must not execute on any local-state error."""


class GuardBusy(StateError):
    """Another poller/executor holds the local guard."""


class GuardUnavailable(StateError):
    """The platform cannot provide the required lock or durability."""


class AlreadyConsumed(StateError):
    """This operation was already marked before a possible effect."""


class StateInvalid(StateError):
    """Corrupt, unsafe or regressive local custody."""


def _flock(path):
    import fcntl
    fd = os.open(path, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) & 0o077:
            raise StateInvalid("unsafe-guard-file")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise GuardBusy("guard-busy") from None
    except BaseException:
        os.close(fd)
        raise
    return _Handle(fd)


class _Handle:
    def __init__(self, fd):
        self.fd = fd

    def release(self):
        os.close(self.fd)


def _fsync_dir(path):
    if os.name != "posix":
        raise GuardUnavailable("directory-fsync-unavailable")
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _reason(value):
    if not isinstance(value, str) or not REASON.fullmatch(value):
        raise StateInvalid("invalid-reason")
    return value


class LocalState:
    def __init__(self, root=DEFAULT_ROOT, *, lock_factory=None, fsync_dir=None):
        self.root = Path(root)
        self._lock_factory = lock_factory or _flock
        self._fsync_dir = fsync_dir or _fsync_dir
        self._ensure(self.root)
        for name in ("claims", "consumed", "quarantine"):
            self._ensure(self.root / name)

    @staticmethod
    def _ensure(path):
        if path.is_symlink():
            raise StateInvalid("unsafe-state-directory")
        try:
            path.mkdir(mode=0o700, parents=True, exist_ok=True)
            info = path.stat()
        except OSError:
            raise StateInvalid("unsafe-state-directory") from None
        if not stat.S_ISDIR(info.st_mode) or (os.name == "posix"
                                              and stat.S_IMODE(info.st_mode) & 0o022):
            raise StateInvalid("unsafe-state-directory")

    @contextlib.contextmanager
    def guard(self):
        """Exclusive local guard; busy is a refusal, never a wait."""
        handle = self._lock_factory(str(self.root / "lock"))
        try:
            yield
        finally:
            handle.release()

    def _read(self, path):
        try:
            fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        except FileNotFoundError:
            return None
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode)
                    or not 0 < info.st_size <= MAX_LOCAL_BYTES):
                raise StateInvalid("invalid-local-object")
            raw = stream.read(MAX_LOCAL_BYTES + 1)
            if len(raw) != info.st_size:
                raise StateInvalid("invalid-local-object")
        return raw

    def _durable_create(self, path, row):
        raw = envelope.canonical(row)
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL
                         | getattr(os, "O_NOFOLLOW", 0), 0o600)
        except FileExistsError:
            raise AlreadyConsumed(str(path.name)) from None
        except OSError:
            raise StateInvalid("local-custody-failed") from None
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            self._fsync_dir(str(path.parent))
        except StateError:
            raise
        except OSError:
            raise StateInvalid("local-custody-failed") from None

    def _durable_replace(self, path, row):
        raw = envelope.canonical(row)
        temp = path.with_name("." + path.name + ".new")
        fd = None
        # An orphaned temp from an interrupted replace is removed and the
        # create retried once; it must never escape as a raw FileExistsError.
        for attempt in range(2):
            try:
                fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL
                             | getattr(os, "O_NOFOLLOW", 0), 0o600)
                break
            except FileExistsError:
                if attempt == 1:
                    raise StateInvalid("local-custody-failed") from None
                try:
                    temp.unlink()
                except OSError:
                    raise StateInvalid("local-custody-failed") from None
            except OSError:
                raise StateInvalid("local-custody-failed") from None
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temp, path)
            self._fsync_dir(str(path.parent))
        except StateError:
            raise
        except OSError:
            raise StateInvalid("local-custody-failed") from None
        finally:
            try:
                if os.path.lexists(temp):
                    temp.unlink()
            except OSError:
                pass

    def _row(self, path, schema, fields):
        raw = self._read(path)
        if raw is None:
            return None
        row = envelope.json_object(raw)
        if set(row) != set(fields) or row.get("schema") != schema:
            raise StateInvalid("invalid-local-object")
        if envelope.canonical(row) != raw:
            raise StateInvalid("invalid-local-object")
        return row

    def high_water(self):
        row = self._row(self.root / "high-water.json", HIGH_WATER_SCHEMA,
                        ("schema", "host_epoch", "sequence"))
        if row is None:
            return None
        try:
            envelope.positive(row["host_epoch"], "host-epoch")
            envelope.positive(row["sequence"], "sequence")
        except envelope.Invalid:
            raise StateInvalid("invalid-local-object") from None
        return row["host_epoch"], row["sequence"]

    def advance_high_water(self, host_epoch, sequence):
        try:
            envelope.positive(host_epoch, "host-epoch")
            envelope.positive(sequence, "sequence")
        except envelope.Invalid:
            raise StateInvalid("invalid-high-water") from None
        current = self.high_water()
        if current is not None and (host_epoch, sequence) <= current:
            raise StateInvalid("high-water-regression")
        self._durable_replace(self.root / "high-water.json", {
            "schema": HIGH_WATER_SCHEMA, "host_epoch": host_epoch,
            "sequence": sequence})

    def _operation_path(self, directory, operation_id):
        if not envelope._matches(operation_id, envelope.HEX64):
            raise StateInvalid("invalid-operation-id")
        return self.root / directory / (operation_id + ".json")

    def record_claim(self, operation_id, row):
        """Claim-confirmed custody, written only after a verified CAS."""
        if type(row) is not dict or set(row) not in (
                _claim_fields() - {"schema"}, _claim_fields()):
            raise StateInvalid("invalid-claim-record")
        clean = dict(row, schema=CLAIM_SCHEMA)
        self._durable_create(self._operation_path("claims", operation_id), clean)

    def read_claim(self, operation_id):
        return self._row(self._operation_path("claims", operation_id),
                         CLAIM_SCHEMA, _claim_fields())

    def record_consumed(self, operation_id, row):
        """Durable entry mark, created before the first effect."""
        if type(row) is not dict or set(row) not in (
                _entry_fields() - {"schema"}, _entry_fields()):
            raise StateInvalid("invalid-entry-record")
        clean = dict(row, schema=ENTRY_SCHEMA)
        self._durable_create(self._operation_path("consumed", operation_id), clean)

    def read_consumed(self, operation_id):
        return self._row(self._operation_path("consumed", operation_id),
                         ENTRY_SCHEMA, _entry_fields())

    def consumed(self, operation_id):
        path = self._operation_path("consumed", operation_id)
        try:
            info = os.lstat(path)
        except FileNotFoundError:
            return False
        if not stat.S_ISREG(info.st_mode):
            raise StateInvalid("invalid-entry-mark")
        return True

    def quarantine(self, reason, *, version_id=None, sha256=None, at=None):
        """Create-only, deduplicated by version/hash. Never rewrites or deletes."""
        _reason(reason)
        if sha256 is not None and not envelope._matches(sha256, envelope.HEX64):
            raise StateInvalid("invalid-quarantine-digest")
        if version_id is not None:
            envelope.opaque_version(version_id)
        identity = sha256 or hashlib.sha256(
            envelope.canonical({"reason": reason, "version_id": version_id})).hexdigest()
        row = {"schema": QUARANTINE_SCHEMA, "reason": reason,
               "version_id": version_id, "sha256": sha256,
               "recorded_at": (at or dt.datetime.now(dt.timezone.utc)).isoformat()}
        try:
            self._durable_create(self.root / "quarantine" / (identity + ".json"), row)
        except AlreadyConsumed:
            return False
        return True


def _entry_fields():
    return frozenset((
        "schema", "operation_id", "nonce", "host_id", "host_epoch", "sequence",
        "slot_version_id", "slot_sha256", "claim_version_id", "claim_sha256",
        "approval_version_id", "approval_sha256", "marked_at"))


def _claim_fields():
    return frozenset((
        "schema", "operation_id", "nonce", "host_id", "host_epoch", "sequence",
        "type", "parameters_sha256", "slot_version_id", "slot_etag",
        "slot_sha256", "approval_version_id", "approval_sha256", "claimed_at",
        "not_before", "claim_before", "execution_deadline", "claimed_by"))
