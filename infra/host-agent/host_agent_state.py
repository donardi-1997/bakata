"""Durable local custody for the Host Agent: guard, entry mark, high-water.

Everything here runs under one exclusive non-blocking local lock. Before the
first effect the agent creates an entry mark with ``O_EXCL``, fsyncs the file
and the directory, and only then proceeds. A mark from a previous process can
never be reused: a restart loses the cache, not the consumption
(``sol-host-agent-design.md`` §4.4-4.6).

``lock_factory`` and ``fsync_dir`` are injectable only for offline tests; the
defaults are the real POSIX primitives and fail closed elsewhere.

Shared state root<->executor (runbook §2.3/§3.7): the root staging unit and
the unprivileged executor unit share the executor state directory.
Provisioning fixes that directory (and the pre-created ``lock`` file) to
the executor user (``bakata-executor``); the poller's state is private
to ``bakata-poller`` with only the signal/confirmation files shared.
In root mode (euid 0 only) every directory/file this
process creates or replaces is handed to that provisioned owner with
``chown`` before it is relied on, so root staging can never strand
root-owned ``0600`` custody the agent cannot read. The delivery uid/gid are
injectable only by provisioning/test code (``delivery_uid``/``delivery_gid``)
or, by default in root mode, derived from the provisioned state directory's
own ownership; there is intentionally no CLI flag for them, and no flag can
downgrade root custody of policy documents. In normal agent use (euid != 0)
nothing is chowned and behaviour is unchanged.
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
ENTRY_SCHEMA_V1 = "bakata-host-agent-entry-mark-v1"
ENTRY_SCHEMA = "bakata-host-agent-entry-mark-v2"
CLAIM_SCHEMA = "bakata-host-agent-claim-confirmed-v1"
INSTALL_CID_SCHEMA = "bakata-host-agent-install-cid-v1"
QUARANTINE_SCHEMA = "bakata-host-agent-quarantine-v1"
POLLER_SIGNAL_SCHEMA = "bakata-host-agent-poller-signal-v1"
SIGNAL_SCHEMA = "bakata-host-agent-local-signal-v1"
CONSUMED_SIGNAL_SCHEMA_V1 = "bakata-host-agent-consumed-signal-v1"
CONSUMED_SIGNAL_SCHEMA = "bakata-host-agent-consumed-signal-v2"
EFFECT_SCHEMA = "bakata-host-agent-effect-mark-v1"
EFFECT_CONFIRMED_SCHEMA = "bakata-host-agent-effect-confirmed-v1"
EFFECT_NONE_SCHEMA = "bakata-host-agent-effect-none-v1"
EFFECT_NONE_CONFIRMED_SCHEMA = "bakata-host-agent-effect-none-confirmed-v1"
EFFECT_UNKNOWN_SCHEMA = "bakata-host-agent-effect-unknown-v1"
REASON = re.compile(r"[a-z0-9-]{1,64}")
_ETAG = re.compile(r'"[0-9a-f]{32}"')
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
    try:
        fd = os.open(path, os.O_RDWR | os.O_CREAT
                     | getattr(os, "O_NOFOLLOW", 0), 0o600)
    except OSError:
        # A symlinked lock (ELOOP under O_NOFOLLOW) or any other open
        # failure is invalid local state, never a raw OSError escaping.
        raise StateInvalid("local-state-invalid") from None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) & 0o077:
            raise StateInvalid("unsafe-guard-file")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise GuardBusy("guard-busy") from None
        except OSError:
            raise StateInvalid("local-state-invalid") from None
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
    def __init__(self, root=DEFAULT_ROOT, *, lock_factory=None, fsync_dir=None,
                 delivery_uid=None, delivery_gid=None, geteuid=None, chown=None,
                 signal_dir=None, consumed_signal_dir=None):
        self.root = Path(root)
        # Poller<->executor separation: the signal and the consumed
        # confirmation may live in shared directories outside this
        # service's private state root (provisioned per runbook §2.3:
        # poller writes only the signal directory, executor writes
        # only the consumed directory, each reads the other file
        # group-read-only). Without explicit dirs both files stay in
        # the private root exactly as before.
        self._signal_dir = Path(signal_dir) if signal_dir else self.root
        self._consumed_signal_dir = (
            Path(consumed_signal_dir) if consumed_signal_dir else self.root)
        self._signal_shared = signal_dir is not None
        self._consumed_signal_shared = consumed_signal_dir is not None
        self.signal_path = self._signal_dir / "signal.json"
        self.consumed_signal_path = (
            self._consumed_signal_dir / "consumed-signal.json")
        self._lock_factory = lock_factory or _flock
        self._fsync_dir = fsync_dir or _fsync_dir
        self._chown = chown or getattr(os, "chown", None)
        self._chown_injected = chown is not None
        # Root-mode delivery only: a non-root agent never chowns anything,
        # and a root process with no provisioned delivery owner simply
        # keeps its own ownership (the agent then fails closed, mapped to
        # StateInvalid, until provisioning fixes the state directory).
        self._delivery_uid = None
        self._delivery_gid = delivery_gid
        self._root_delivery = False
        euid_fn = geteuid or getattr(os, "geteuid", None)
        if euid_fn is not None:
            self._root_delivery = euid_fn() == 0
        if self._root_delivery and delivery_uid is not None:
            self._delivery_uid = delivery_uid
            self._validate_delivery_uid(delivery_uid)
            self._ensure(self.root)
        else:
            self._ensure(self.root)
            if self._root_delivery:
                # Provisioning fixed the state directory's owner (runbook
                # §2.3: bakata-executor); root mode delivers to that owner.
                info = self.root.stat()
                self._delivery_uid = info.st_uid
                if self._delivery_gid is None:
                    self._delivery_gid = info.st_gid
        for name in ("claims", "consumed", "quarantine"):
            self._ensure(self.root / name)
        if self._signal_shared:
            self._ensure(self._signal_dir)
        if self._consumed_signal_shared:
            self._ensure(self._consumed_signal_dir)

    def _validate_delivery_uid(self, uid):
        # With the real chown the delivery uid must be a real account;
        # injected test doubles declare their own (fake) owner instead.
        if self._chown_injected or os.name != "posix":
            return
        import pwd
        try:
            info = pwd.getpwuid(uid)
        except (KeyError, OverflowError):
            raise StateInvalid("unsafe-state-directory") from None
        if self._delivery_gid is None:
            self._delivery_gid = info.pw_gid

    def _deliver(self, path):
        """Hand ``path`` to the provisioned agent owner in root mode only.

        No-op for the agent's own use (euid != 0), when no delivery owner
        is fixed, when the object is already correctly owned, or when the
        object does not exist (injected lock factories may not create it).
        """
        if not self._root_delivery or self._delivery_uid is None:
            return
        if self._chown is None:
            raise StateInvalid("unsafe-state-directory")
        try:
            info = os.stat(path)
        except FileNotFoundError:
            return
        gid = (self._delivery_gid if self._delivery_gid is not None
               else info.st_gid)
        if info.st_uid == self._delivery_uid and info.st_gid == gid:
            return
        self._chown(path, self._delivery_uid, gid)

    @staticmethod
    def _reject_redirected_ancestors(path):
        """Refuse a path whose existing prefix resolves through a redirect.

        ``_ensure`` creates directories with ``parents=True``; an ancestor
        symlink/junction would redirect that creation outside the intended
        state root (A5 HA-NEW-01). ``abspath`` keeps the caller's components
        while ``resolve`` follows redirects, so any difference means an
        existing ancestor is not a real directory. Case and separators are
        normalized on Windows. The check runs before and after ``mkdir``; a
        swap between both remains a residual race left to descriptor-based
        custody.
        """
        expected = Path(os.path.abspath(str(path)))
        try:
            resolved = path.resolve(strict=False)
        except OSError:
            raise StateInvalid("unsafe-state-directory") from None
        if os.path.normcase(str(resolved)) != os.path.normcase(str(expected)):
            raise StateInvalid("unsafe-state-directory")

    def _ensure(self, path):
        self._reject_redirected_ancestors(path)
        if path.is_symlink():
            raise StateInvalid("unsafe-state-directory")
        try:
            path.mkdir(mode=0o700, parents=True, exist_ok=True)
            self._reject_redirected_ancestors(path)
            info = path.stat()
        except OSError:
            raise StateInvalid("unsafe-state-directory") from None
        if not stat.S_ISDIR(info.st_mode) or (os.name == "posix"
                                              and stat.S_IMODE(info.st_mode) & 0o022):
            raise StateInvalid("unsafe-state-directory")
        # Shared directories must stay usable by both units: in root mode
        # hand a just-ensured directory to the provisioned agent owner
        # (mode checks above are unchanged; policy custody lives outside
        # this state tree and is never relaxed here).
        try:
            self._deliver(path)
        except StateInvalid:
            raise
        except OSError:
            raise StateInvalid("unsafe-state-directory") from None

    @contextlib.contextmanager
    def guard(self):
        """Exclusive local guard; busy is a refusal, never a wait."""
        try:
            handle = self._lock_factory(str(self.root / "lock"))
        except BlockingIOError:
            # Non-blocking flock contention stays busy, never invalid.
            raise GuardBusy("guard-busy") from None
        except OSError:
            # A lock file the caller cannot open (ELOOP from a symlinked
            # lock under O_NOFOLLOW, EACCES from stranded root-owned 0600
            # custody, or any other open failure) is invalid local state,
            # never a raw OSError escaping process(). StateError
            # subclasses raised by the factory (GuardBusy/StateInvalid)
            # are not OSError and pass through unchanged.
            raise StateInvalid("local-state-invalid") from None
        try:
            try:
                self._deliver(self.root / "lock")
            except StateInvalid:
                raise
            except OSError:
                raise StateInvalid("local-state-invalid") from None
            yield
        finally:
            handle.release()

    def _read(self, path):
        # Custody illegibility is pending, never absence: EVERY
        # open/read failure other than a provably missing entry
        # (FileNotFoundError on open) is StateInvalid -- PermissionError
        # (root-owned 0600 high-water seen by the agent), EIO, ELOOP
        # (symlink under O_NOFOLLOW), a directory at the custody path
        # and mid-read transport errors alike. Absence is reserved for
        # the entry that provably does not exist.
        try:
            fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        except FileNotFoundError:
            return None
        except OSError:
            raise StateInvalid("local-state-invalid") from None
        try:
            with os.fdopen(fd, "rb") as stream:
                try:
                    info = os.fstat(stream.fileno())
                except OSError:
                    raise StateInvalid("local-state-invalid") from None
                if (not stat.S_ISREG(info.st_mode)
                        or not 0 < info.st_size <= MAX_LOCAL_BYTES):
                    raise StateInvalid("invalid-local-object")
                try:
                    raw = stream.read(MAX_LOCAL_BYTES + 1)
                except OSError:
                    raise StateInvalid("local-state-invalid") from None
                if len(raw) != info.st_size:
                    raise StateInvalid("invalid-local-object")
        except StateInvalid:
            raise
        except OSError:
            raise StateInvalid("local-state-invalid") from None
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
            self._deliver(path)
            self._fsync_dir(str(path.parent))
        except StateError:
            raise
        except OSError:
            raise StateInvalid("local-custody-failed") from None

    def _durable_replace(self, path, row, *, mode=0o600):
        raw = envelope.canonical(row)
        temp = path.with_name("." + path.name + ".new")
        fd = None
        # An orphaned temp from an interrupted replace is removed and the
        # create retried once; it must never escape as a raw FileExistsError.
        for attempt in range(2):
            try:
                fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL
                             | getattr(os, "O_NOFOLLOW", 0), mode)
                if os.name == "posix":
                    # The unit UMask (0077) would strip the group-read
                    # bit the shared signal/confirmation files need;
                    # pin the exact requested mode on the temp file.
                    os.fchmod(fd, mode)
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
            self._deliver(path)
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

    def _row(self, path, schema, fields, *, legacy=None):
        raw = self._read(path)
        if raw is None:
            return None
        try:
            row = envelope.json_object(raw)
        except envelope.Invalid:
            # Truncated/corrupt custody (signal, consumed-signal,
            # high-water, ...) is invalid local state, never a raw
            # envelope.Invalid escaping to callers that only map
            # StateError to a closed local outcome.
            raise StateInvalid("invalid-local-object") from None
        shape = (row.get("schema"), set(row))
        if shape != (schema, set(fields)) and shape != legacy:
            raise StateInvalid("invalid-local-object")
        try:
            canonical = envelope.canonical(row)
        except envelope.Invalid:
            raise StateInvalid("invalid-local-object") from None
        if canonical != raw:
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

    # --- install correlation custody (release.install) ---
    # One create-only record per correlation id: the CID is consumed before
    # the fixed installer can run, so a crash or a second operation carrying
    # the same CID can never install it twice on this host. The cross-host
    # barrier is the dispatch latch CAS in ``host_agent_install``; this is
    # the durable local half, using the same file+directory fsync custody as
    # the entry marks (never the agent-writable signal files).

    def _install_cid_path(self, correlation_id):
        if not envelope._matches(correlation_id, envelope.HEX64):
            raise StateInvalid("invalid-correlation-id")
        return self.root / "install-cids" / (correlation_id + ".json")

    def read_install_cid(self, correlation_id):
        path = self._install_cid_path(correlation_id)
        if not path.parent.exists():
            return None
        row = self._row(path, INSTALL_CID_SCHEMA, _install_cid_fields())
        if row is None:
            return None
        _validate_install_cid_row(row, correlation_id)
        return row

    def record_install_cid(self, correlation_id, operation_id, consumed_at):
        """Consume one CID durably; ``AlreadyConsumed`` on any second use."""
        if not envelope._matches(operation_id, envelope.HEX64):
            raise StateInvalid("invalid-operation-id")
        row = {"schema": INSTALL_CID_SCHEMA, "correlation_id": correlation_id,
               "operation_id": operation_id, "consumed_at": consumed_at}
        _validate_install_cid_row(row, correlation_id)
        self._ensure(self.root / "install-cids")
        self._durable_create(self._install_cid_path(correlation_id), row)

    def record_consumed(self, operation_id, row):
        """Durable entry mark, created before the first effect."""
        if type(row) is not dict or set(row) not in (
                _entry_fields() - {"schema"}, _entry_fields()):
            raise StateInvalid("invalid-entry-record")
        clean = dict(row, schema=ENTRY_SCHEMA)
        _validate_entry_row(clean, operation_id)
        self._durable_create(self._operation_path("consumed", operation_id), clean)

    def read_consumed(self, operation_id):
        row = self._row(self._operation_path("consumed", operation_id),
                        ENTRY_SCHEMA, _entry_fields(),
                        legacy=(ENTRY_SCHEMA_V1, _entry_fields() - {"slot_etag"}))
        if row is None:
            return None
        # A present-but-malformed entry is invalid custody, never a
        # usable mark and never absence: every value is type-checked
        # (bool is not int) and the row must name the operation in
        # its custody filename. Callers map StateInvalid to pending
        # without consulting any alternative source or opening a claim.
        _validate_entry_row(row, operation_id)
        return row

    def reconcile_entry(self, operation_id, original, etag):
        """Upgrade the exact v1 entry under the guard after claim verification."""
        path = self._operation_path("consumed", operation_id)
        if original["schema"] != ENTRY_SCHEMA_V1 or self.read_consumed(operation_id) != original:
            raise StateInvalid("legacy-entry-changed")
        clean = dict(original, schema=ENTRY_SCHEMA, slot_etag=etag)
        _validate_entry_row(clean, operation_id)
        self._durable_replace(path, clean)
        return clean

    def confirm_entry(self, operation_id, expected):
        if (expected.get("schema") != ENTRY_SCHEMA
                or self.read_consumed(operation_id) != expected):
            raise StateInvalid("unverified-entry-mark")
        self._fsync_existing_file(self._operation_path("consumed", operation_id),
                                  expected=envelope.canonical(expected))

    def consumed(self, operation_id):
        path = self._operation_path("consumed", operation_id)
        try:
            info = os.lstat(path)
        except FileNotFoundError:
            return False
        except OSError:
            # Any other lstat failure (EIO, EACCES, ...) is illegible
            # custody, never a provable absence.
            raise StateInvalid("local-state-invalid") from None
        if not stat.S_ISREG(info.st_mode):
            raise StateInvalid("invalid-entry-mark")
        return True

    def quarantine(self, reason, *, version_id=None, sha256=None, at=None,
                   object_class=None):
        """Create-only, deduplicated by class + version + digest triple.

        A quarantine is accreditable ONLY with the complete triple:
        an explicit valid object class, a valid VersionId and a
        valid SHA-256 -- a version without digest (or the reverse,
        or a missing class) raises StateInvalid (pending) BEFORE
        any file is accredited, never a terminal quarantine. The
        record identity (filename) covers ONLY that triple; the
        reason is stored metadata, so the same triple under another
        reason is one durable row (accredited duplicate), never a
        second row. A duplicate is admitted (``False``) only after
        the existing row has been read back, shown to be a valid row
        accrediting exactly this class/version/digest triple, and
        file+directory fsynced; any other duplicate (tampered row,
        failed fsync) raises StateInvalid (pending), never a silent
        "already quarantined" for a pair this row does not prove.
        Returns True when created, False when an accredited duplicate
        already existed.
        """
        _reason(reason)
        if object_class not in ("slot", "receipt"):
            raise StateInvalid("invalid-quarantine-class")
        obj_class = object_class
        if not envelope._matches(sha256, envelope.HEX64):
            raise StateInvalid("invalid-quarantine-digest")
        try:
            envelope.opaque_version(version_id)
        except envelope.Invalid:
            raise StateInvalid("invalid-quarantine-version") from None
        if at is None:
            recorded_at = dt.datetime.now(dt.timezone.utc).isoformat()
        elif isinstance(at, dt.datetime):
            recorded_at = at.isoformat()
        elif isinstance(at, str):
            try:
                envelope._stamp(at, "recorded-at")
            except envelope.Invalid:
                raise StateInvalid("invalid-quarantine-record") from None
            recorded_at = at
        else:
            raise StateInvalid("invalid-quarantine-record")
        row = {"schema": QUARANTINE_SCHEMA, "object_class": obj_class,
               "reason": reason, "version_id": version_id, "sha256": sha256,
               "recorded_at": recorded_at}
        path = self._quarantine_path(obj_class, version_id, sha256)
        try:
            self._durable_create(path, row)
        except AlreadyConsumed:
            self.confirm_quarantine(obj_class, version_id, sha256)
            return False
        return True

    def _quarantine_path(self, object_class, version_id, sha256):
        digest = hashlib.sha256(envelope.canonical({
            "object_class": object_class, "version_id": version_id, "sha256": sha256}))
        return self.root / "quarantine" / (digest.hexdigest() + ".json")

    def confirm_quarantine(self, object_class, version_id, sha256):
        """Reaccredit the durable row for this exact class/version/digest."""
        path = self._quarantine_path(object_class, version_id, sha256)
        row = self._row(path, QUARANTINE_SCHEMA, _quarantine_fields())
        if (row is None or (row["object_class"], row["version_id"], row["sha256"])
                != (object_class, version_id, sha256)):
            raise StateInvalid("invalid-quarantine-record")
        _reason(row["reason"])
        _stamp_string(row["recorded_at"])
        self._fsync_existing_file(path, expected=envelope.canonical(row))

    # --- signal-only poller custody (host_agent_poll_signal.py) ---
    # The poller writes only these two local files. ``poller-signal.json``
    # is its durable last-seen / last-signaled record; ``signal.json`` is
    # the local signal the systemd ``.path`` unit watches to start the
    # executor unit. Neither carries operation parameters. Both use the
    # same atomic replace (0600 create, file fsync, directory fsync) as
    # the high-water mark. The executor side adds ``consumed-signal.json``
    # below: the durable mark that one exact signal identity has already
    # been consumed by a definitive poll outcome, so a re-fired path
    # trigger for the same unchanged signal is a no-op before any S3
    # session is built. ``signal.json`` itself is never deleted or touched
    # by the executor: replacing/deleting it is itself a PathChanged event
    # and would re-trigger the path unit in a loop; the PollSignaler only
    # rewrites it for a new ready identity.

    def poller_signal(self):
        row = self._row(self.root / "poller-signal.json", POLLER_SIGNAL_SCHEMA,
                        _poller_fields())
        if row is None:
            return None
        _validate_poller_row(row)
        return row

    def record_poller_signal(self, row):
        if type(row) is not dict or set(row) not in (
                _poller_fields() - {"schema"}, _poller_fields()):
            raise StateInvalid("invalid-poller-signal-record")
        clean = dict(row, schema=POLLER_SIGNAL_SCHEMA)
        _validate_poller_row(clean)
        self._durable_replace(self.root / "poller-signal.json", clean)

    def local_signal(self):
        row = self._row(self.signal_path, SIGNAL_SCHEMA,
                        _signal_fields())
        if row is None:
            return None
        _validate_signal_row(row)
        return row

    def record_local_signal(self, row):
        if type(row) is not dict or set(row) not in (
                _signal_fields() - {"schema"}, _signal_fields()):
            raise StateInvalid("invalid-local-signal-record")
        clean = dict(row, schema=SIGNAL_SCHEMA)
        _validate_signal_row(clean)
        # Shared signal file: world-readable (0644) so the executor
        # UID can read it through the signal directory's other-x bit
        # without any supplementary-group membership (which would
        # also have to be denied on private configs). The content is
        # identifiers/hashes only, never parameters or secrets.
        # Private layout keeps the usual 0600.
        self._durable_replace(
            self.signal_path, clean,
            mode=0o644 if self._signal_shared else 0o600)

    # --- executor-side consumed-signal custody (path-trigger gate) ---
    # ``consumed-signal.json`` mirrors the exact identity of the last
    # signal the executor definitively consumed. It reuses the same
    # atomic replace (0600, file fsync, directory fsync) and the same
    # identity fields as ``signal.json``; it carries no parameters and
    # is never proof of delivery -- the executor still re-reads and
    # re-validates the slot from S3 under its own session.

    def consumed_signal(self):
        row = self._row(self.consumed_signal_path,
                        CONSUMED_SIGNAL_SCHEMA, _consumed_signal_fields(),
                        legacy=(CONSUMED_SIGNAL_SCHEMA_V1, _consumed_signal_fields()))
        if row is None:
            return None
        _validate_consumed_signal_row(row)
        # The former gate could accept result dictionaries without proof.
        # Rearm those old confirmations through the current gate.
        return row if row["schema"] == CONSUMED_SIGNAL_SCHEMA else None

    def signal_consumed(self, signal):
        """True only when the durable mark names this exact signal."""
        if type(signal) is not dict or set(signal) != _signal_fields():
            return False
        _validate_signal_row(signal)
        row = self.consumed_signal()
        if row is None:
            return False
        return all(row.get(name) == signal.get(name)
                   for name in _signal_identity_fields())

    def mark_signal_consumed(self, signal, consumed_at):
        """Serialize a confirmation publication with the executor guard."""
        with self.guard():
            return self.confirm_signal_locked(signal, consumed_at)

    def confirm_signal_locked(self, signal, consumed_at):
        """Publish only a synced acceptance, after recotejar the current signal."""
        if type(signal) is not dict or set(signal) != set(_signal_fields()):
            raise StateInvalid("invalid-local-signal-record")
        _validate_signal_row(signal)
        clean = {name: signal[name] for name in _signal_identity_fields()}
        clean["schema"] = CONSUMED_SIGNAL_SCHEMA
        clean["consumed_at"] = consumed_at
        _validate_consumed_signal_row(clean)
        current = self.local_signal()
        if current is None or any(current[name] != signal[name] for name in _signal_identity_fields()):
            return False
        if self.signal_consumed(signal):
            return True
        # Once the public rename is visible, its predecessor has already
        # been file- and directory-synced. The poller needs no read access
        # to private executor state and never sees a partially written row.
        self._durable_replace(self.root / "signal-acceptance.json", clean)
        current = self.local_signal()
        if current is None or any(current[name] != signal[name] for name in _signal_identity_fields()):
            return False
        self._durable_replace(
            self.consumed_signal_path, clean,
            mode=0o644 if self._consumed_signal_shared else 0o600)
        return True

    # --- post-effect mark (receipt reconciliation diagnostic) ---
    # Written by the runtime after the observe/stage effect returns
    # and before the receipt is published. A later invocation that
    # finds the entry mark can therefore tell "effect already
    # happened" apart from "marked but never executed" when it
    # reconciles the receipt, instead of guessing. Create-only and
    # idempotent: an existing mark is never rewritten.

    def _effect_path(self, operation_id):
        if not envelope._matches(operation_id, envelope.HEX64):
            raise StateInvalid("invalid-operation-id")
        return self.root / "consumed" / ("effect-" + operation_id + ".json")

    def _effect_confirmed_path(self, operation_id):
        if not envelope._matches(operation_id, envelope.HEX64):
            raise StateInvalid("invalid-operation-id")
        return self.root / "consumed" / (
            "effect-" + operation_id + ".confirmed.json")

    # Visibility is not durability (ALTA-1/2): a record file
    # becomes visible the moment it is created, long before its
    # fsyncs complete and even if they then fail, and a
    # confirmation file renamed into place is likewise visible
    # before its directory fsync completes. A confirmed record
    # therefore takes three ordered steps: (1) the record file,
    # file- and directory-fsynced; (2) the confirmation, published
    # from a synced temp (file fsync, rename under the caller's
    # guard, directory fsync); (3) the record durably replaced
    # with the confirmation's digest, registering that step (2)
    # completed. Readers accept a mark only when step (3)
    # registered exactly this confirmation AND they have verified
    # synchronization themselves (file+directory fsync of record
    # and confirmation); a visible record/confirmation pair from a
    # writer that failed between steps is unconfirmed custody:
    # readers raise StateInvalid, which callers map to the unknown
    # (None) diagnostic, never to True/False, until a writer retry
    # under the guard completes all three steps.
    def _fsync_existing_file(self, path, *, expected=None):
        try:
            # O_RDWR: fsync on a read-only descriptor is rejected
            # on some platforms (Windows) though the file is ours.
            fd = os.open(path, os.O_RDWR
                         | getattr(os, "O_NOFOLLOW", 0))
        except OSError:
            raise StateInvalid("local-state-invalid") from None
        try:
            def check():
                if expected is not None:
                    info = os.fstat(fd)
                    entry = os.lstat(path)
                    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                            or (info.st_dev, info.st_ino) != (entry.st_dev, entry.st_ino)
                            or (os.name == "posix" and (stat.S_IMODE(info.st_mode) != 0o600
                                                       or info.st_uid != path.parent.stat().st_uid))
                            or os.read(fd, len(expected) + 1) != expected):
                        raise StateInvalid("local-state-changed")
                    os.lseek(fd, 0, os.SEEK_SET)
            try:
                check()
                os.fsync(fd)
                self._fsync_dir(str(path.parent))
                check()
            except OSError:
                raise StateInvalid("local-custody-failed") from None
        finally:
            os.close(fd)

    def _record_row(self, path, schema):
        """Effect record row, allowing the pre-acceptance shape.

        Phase 1 rows carry only schema/operation/recorded_at; the
        accepted row additionally carries ``confirmation_sha256``,
        the digest of the confirmation file, written only after the
        confirmation was published from a synced temp and its
        directory fsynced. Any other shape is invalid custody.
        """
        raw = self._read(path)
        if raw is None:
            return None
        try:
            row = envelope.json_object(raw)
        except envelope.Invalid:
            raise StateInvalid("invalid-effect-mark") from None
        base = {"schema", "operation_id", "recorded_at"}
        if row.get("schema") != schema \
                or set(row) not in (base, base | {"confirmation_sha256"}):
            raise StateInvalid("invalid-effect-mark")
        try:
            canonical = envelope.canonical(row)
        except envelope.Invalid:
            raise StateInvalid("invalid-effect-mark") from None
        if canonical != raw:
            raise StateInvalid("invalid-effect-mark")
        if not envelope._matches(row.get("operation_id"), envelope.HEX64):
            raise StateInvalid("invalid-effect-mark")
        if "confirmation_sha256" in row and not envelope._matches(
                row.get("confirmation_sha256"), envelope.HEX64):
            raise StateInvalid("invalid-effect-mark")
        try:
            envelope._stamp(row.get("recorded_at"), "recorded-at")
        except envelope.Invalid:
            raise StateInvalid("invalid-effect-mark") from None
        return row

    def _publish_confirmation(self, confirmed_path, confirmed_row):
        """Publish the confirmation from a synced temp, or verify it.

        A pre-existing confirmation is never trusted merely for
        being readable: it must equal the expected row and be
        file+directory fsynced here (under the caller's guard)
        before it counts. A new confirmation goes through the
        durable replace primitive: temp file fsynced before the
        rename, rename, then directory fsync -- a failed file fsync
        leaves no final confirmation at all, and a failed directory
        fsync leaves a visible file the record does not yet accept.
        """
        fields = ("schema", "operation_id", "recorded_at")
        existing = self._row(confirmed_path, confirmed_row["schema"], fields)
        if existing is not None:
            if existing != confirmed_row:
                raise StateInvalid("invalid-effect-mark")
            self._fsync_existing_file(confirmed_path)
            return
        self._durable_replace(confirmed_path, confirmed_row)

    def _create_confirmed(self, path, row, confirmed_path, confirmed_row):
        """Create ``row`` durably, confirm it, then register acceptance.

        Three ordered steps, all before success is reported:
        (1) the record, file+directory fsynced; (2) the
        confirmation, published from a synced temp (file fsync,
        rename under the serialization the caller holds, directory
        fsync); (3) the record is durably replaced with the
        confirmation's SHA-256, registering that step (2) completed.
        Returns True when the record was created by this call,
        False when an equivalent record already existed (its
        confirmation/acceptance is then completed/verified). Any
        fsync or custody failure raises StateInvalid and the mark
        stays unaccepted: readers answer unknown, never True/False.
        """
        try:
            self._durable_create(path, row)
            created = True
            effective = dict(row)
        except AlreadyConsumed:
            created = False
            effective = self._record_row(path, row["schema"])
            if effective is None or effective.get("operation_id") \
                    != row.get("operation_id"):
                raise StateInvalid("invalid-effect-mark")
            # Phase 1 for a pre-existing visible record: make the
            # record itself durable before any confirmation counts.
            self._fsync_existing_file(path)
            confirmed_row = dict(
                confirmed_row, recorded_at=effective["recorded_at"])
            registered = effective.get("confirmation_sha256")
            if registered is not None:
                # A digest is ALREADY registered: this is not an
                # intermediate state of the protocol that may be
                # completed by substitution. Completion happens
                # ONLY for a record WITHOUT a digest. With one, the
                # conserved confirmation must exist, match this
                # record exactly, digest to the registered value,
                # and be synced here (file+directory) -- a missing
                # confirmation or any discordance is StateInvalid
                # (unknown, executed=None upstream, zero receipts
                # sealed), never an overwrite of the registration.
                fields = ("schema", "operation_id", "recorded_at")
                conserved = self._row(
                    confirmed_path, confirmed_row["schema"], fields)
                if (conserved is None
                        or conserved != confirmed_row
                        or hashlib.sha256(
                            envelope.canonical(conserved)).hexdigest()
                        != registered):
                    raise StateInvalid("invalid-effect-mark")
                self._fsync_existing_file(confirmed_path)
                return False
        self._publish_confirmation(confirmed_path, confirmed_row)
        digest = hashlib.sha256(envelope.canonical(confirmed_row)).hexdigest()
        if effective.get("confirmation_sha256") != digest:
            accepted = {
                "schema": effective["schema"],
                "operation_id": effective["operation_id"],
                "recorded_at": effective["recorded_at"],
                "confirmation_sha256": digest}
            self._durable_replace(path, accepted)
        else:
            self._fsync_existing_file(path)
            self._fsync_existing_file(confirmed_path)
        return created

    def _read_confirmed(self, path, confirmed_path, schema,
                        confirmed_schema):
        fields = ("schema", "operation_id", "recorded_at")
        row = self._record_row(path, schema)
        if row is None:
            return None
        confirmed = self._row(confirmed_path, confirmed_schema, fields)
        if confirmed is None:
            # Visible but unconfirmed: a previous writer never
            # completed the durability phases. Never True/False
            # from another process -- unknown (StateInvalid).
            raise StateInvalid("unconfirmed-effect-mark")
        if (confirmed.get("operation_id") != row.get("operation_id")
                or confirmed.get("recorded_at") != row.get("recorded_at")):
            raise StateInvalid("invalid-effect-mark")
        # Visibility is not acceptance: only a record that registers
        # the confirmation's digest -- written after the
        # confirmation's own file+directory fsyncs completed --
        # counts, and even then only after this reader has verified
        # synchronization by fsyncing record, confirmation and
        # directory itself. A doubtful publication (writer fsync
        # failed at any step) stays unknown until a writer retry
        # under the guard completes and syncs all three.
        digest = row.get("confirmation_sha256")
        if (not envelope._matches(digest, envelope.HEX64)
                or digest != hashlib.sha256(
                    envelope.canonical(confirmed)).hexdigest()):
            raise StateInvalid("unconfirmed-effect-mark")
        self._fsync_existing_file(path, expected=envelope.canonical(row))
        self._fsync_existing_file(confirmed_path, expected=envelope.canonical(confirmed))
        return row

    def complete_effect_marks(self, operation_id):
        """Complete a doubtful confirmed-mark publication, if any.

        Called by the runtime sealing path (under the local guard)
        when the diagnostic reads unknown purely because a previous
        writer failed between phases: the visible record's
        confirmation/acceptance is finished and synced here before
        anything is sealed. Returns True when a mark existed and is
        now fully confirmed, False when neither mark exists. A
        corrupt or contradictory custody raises StateInvalid.
        """
        effect_row = self._record_row(
            self._effect_path(operation_id), EFFECT_SCHEMA)
        none_row = self._record_row(
            self._effect_none_path(operation_id), EFFECT_NONE_SCHEMA)
        if effect_row is not None and none_row is not None:
            raise StateInvalid("invalid-effect-mark")
        if effect_row is not None:
            if effect_row.get("operation_id") != operation_id:
                raise StateInvalid("invalid-effect-mark")
            self._create_confirmed(
                self._effect_path(operation_id),
                {"schema": EFFECT_SCHEMA, "operation_id": operation_id,
                 "recorded_at": effect_row["recorded_at"]},
                self._effect_confirmed_path(operation_id),
                {"schema": EFFECT_CONFIRMED_SCHEMA,
                 "operation_id": operation_id,
                 "recorded_at": effect_row["recorded_at"]})
            return True
        if none_row is not None:
            if none_row.get("operation_id") != operation_id:
                raise StateInvalid("invalid-effect-none-mark")
            self._create_confirmed(
                self._effect_none_path(operation_id),
                {"schema": EFFECT_NONE_SCHEMA, "operation_id": operation_id,
                 "recorded_at": none_row["recorded_at"]},
                self._effect_none_confirmed_path(operation_id),
                {"schema": EFFECT_NONE_CONFIRMED_SCHEMA,
                 "operation_id": operation_id,
                 "recorded_at": none_row["recorded_at"]})
            return True
        return False

    def record_effect(self, operation_id, recorded_at):
        _stamp_string(recorded_at)
        return self._create_confirmed(
            self._effect_path(operation_id),
            {"schema": EFFECT_SCHEMA, "operation_id": operation_id,
             "recorded_at": recorded_at},
            self._effect_confirmed_path(operation_id),
            {"schema": EFFECT_CONFIRMED_SCHEMA,
             "operation_id": operation_id, "recorded_at": recorded_at})

    def effect_recorded(self, operation_id):
        row = self._read_confirmed(
            self._effect_path(operation_id),
            self._effect_confirmed_path(operation_id),
            EFFECT_SCHEMA, EFFECT_CONFIRMED_SCHEMA)
        if row is None:
            return False
        if row.get("operation_id") != operation_id:
            raise StateInvalid("invalid-effect-mark")
        _stamp_string(row.get("recorded_at"))
        return True

    # Durable "promotion explicitly mutated nothing" record,
    # written by the runtime BEFORE sealing a no-mutation stage
    # receipt. Same two-phase durability as the effect mark: only
    # a confirmed record may downgrade the pre-effect pending
    # marker's unknown (None) back to a durable False in a later
    # process; a visible-but-unconfirmed record stays unknown.
    def _effect_none_path(self, operation_id):
        if not envelope._matches(operation_id, envelope.HEX64):
            raise StateInvalid("invalid-operation-id")
        return self.root / "consumed" / (
            "effect-none-" + operation_id + ".json")

    def _effect_none_confirmed_path(self, operation_id):
        if not envelope._matches(operation_id, envelope.HEX64):
            raise StateInvalid("invalid-operation-id")
        return self.root / "consumed" / (
            "effect-none-" + operation_id + ".confirmed.json")

    def record_effect_none(self, operation_id, recorded_at):
        _stamp_string(recorded_at)
        return self._create_confirmed(
            self._effect_none_path(operation_id),
            {"schema": EFFECT_NONE_SCHEMA, "operation_id": operation_id,
             "recorded_at": recorded_at},
            self._effect_none_confirmed_path(operation_id),
            {"schema": EFFECT_NONE_CONFIRMED_SCHEMA,
             "operation_id": operation_id, "recorded_at": recorded_at})

    def effect_none(self, operation_id):
        row = self._read_confirmed(
            self._effect_none_path(operation_id),
            self._effect_none_confirmed_path(operation_id),
            EFFECT_NONE_SCHEMA, EFFECT_NONE_CONFIRMED_SCHEMA)
        if row is None:
            return False
        if row.get("operation_id") != operation_id:
            raise StateInvalid("invalid-effect-none-mark")
        _stamp_string(row.get("recorded_at"))
        return True

    # Durable "effect happened but its mark is unconfirmed" marker.
    # Written by the runtime only after an effect returned and the
    # effect-mark write failed, so a restarted Agent can tell that
    # durable absence apart from "marked but never executed" --
    # the former is unknown (never sealed as False), the latter is
    # a confirmed False. Create-only and idempotent like the mark.
    def _effect_unknown_path(self, operation_id):
        if not envelope._matches(operation_id, envelope.HEX64):
            raise StateInvalid("invalid-operation-id")
        return self.root / "consumed" / (
            "effect-unknown-" + operation_id + ".json")

    def record_effect_unknown(self, operation_id, recorded_at):
        _stamp_string(recorded_at)
        try:
            self._durable_create(self._effect_unknown_path(operation_id), {
                "schema": EFFECT_UNKNOWN_SCHEMA,
                "operation_id": operation_id, "recorded_at": recorded_at})
        except AlreadyConsumed:
            return False
        return True

    def record_effect_pending(self, operation_id, recorded_at):
        """Pre-effect durable mark: written *before* the effect runs.

        Same durable file/schema as the effect-unknown marker: once
        this create (file fsync + directory fsync) has succeeded, a
        later restart can never seal ``executed=False`` over an
        operation whose effect may already have happened -- without a
        confirmed effect mark the answer stays unknown (``None``)
        until durable proof exists. The runtime calls this after the
        entry mark and immediately before dispatching the effect; a
        failure here must block the effect entirely. Create-only and
        idempotent like the other marks (``False`` = already present).
        """
        _stamp_string(recorded_at)
        try:
            self._durable_create(self._effect_unknown_path(operation_id), {
                "schema": EFFECT_UNKNOWN_SCHEMA,
                "operation_id": operation_id, "recorded_at": recorded_at})
        except AlreadyConsumed:
            return False
        return True

    def effect_unknown(self, operation_id):
        row = self._row(self._effect_unknown_path(operation_id),
                        EFFECT_UNKNOWN_SCHEMA,
                        ("schema", "operation_id", "recorded_at"))
        if row is None:
            return False
        if row.get("operation_id") != operation_id:
            raise StateInvalid("invalid-effect-unknown-mark")
        _stamp_string(row.get("recorded_at"))
        return True


def _poller_fields():
    return frozenset((
        "schema", "host_id", "state", "reason", "version_id", "etag",
        "sha256", "host_epoch", "sequence", "operation_id",
        "signaled_version_id", "signaled_etag", "signaled_sha256",
        "signaled_host_epoch", "signaled_sequence", "signaled_operation_id",
        "updated_at"))


def _signal_identity_fields():
    return ("host_id", "host_epoch", "sequence", "operation_id",
            "version_id", "etag", "sha256")


def _signal_fields():
    return frozenset((
        "schema", "host_id", "host_epoch", "sequence", "operation_id",
        "version_id", "etag", "sha256", "signaled_at"))


def _consumed_signal_fields():
    return frozenset((
        "schema", "host_id", "host_epoch", "sequence", "operation_id",
        "version_id", "etag", "sha256", "consumed_at"))


def _nullable_positive(value):
    if value is None:
        return None
    try:
        return envelope.positive(value, "value")
    except envelope.Invalid:
        raise StateInvalid("invalid-poller-signal-record") from None


def _nullable_version(value):
    if value is None:
        return None
    try:
        return envelope.opaque_version(value)
    except envelope.Invalid:
        raise StateInvalid("invalid-poller-signal-record") from None


def _nullable_hex64(value):
    if value is None:
        return None
    if not envelope._matches(value, envelope.HEX64):
        raise StateInvalid("invalid-poller-signal-record")
    return value


def _nullable_etag(value):
    if value is None:
        return None
    if not isinstance(value, str) or _ETAG.fullmatch(value) is None:
        raise StateInvalid("invalid-poller-signal-record")
    return value


def _stamp_string(value):
    try:
        envelope._stamp(value, "time")
    except envelope.Invalid:
        raise StateInvalid("invalid-poller-signal-record") from None
    return value


def _validate_poller_row(row):
    if row.get("state") not in ("ready", "idle", "suspended", "blocked"):
        raise StateInvalid("invalid-poller-signal-record")
    if not envelope._matches(row.get("host_id"), envelope.HOST_ID):
        raise StateInvalid("invalid-poller-signal-record")
    reason = row.get("reason")
    if reason is not None:
        _reason(reason)
    for name in ("version_id", "signaled_version_id"):
        _nullable_version(row.get(name))
    for name in ("etag", "signaled_etag"):
        _nullable_etag(row.get(name))
    for name in ("sha256", "operation_id", "signaled_sha256",
                 "signaled_operation_id"):
        _nullable_hex64(row.get(name))
    for name in ("host_epoch", "sequence", "signaled_host_epoch",
                 "signaled_sequence"):
        _nullable_positive(row.get(name))
    _stamp_string(row.get("updated_at"))


def _validate_signal_row(row):
    if not envelope._matches(row.get("host_id"), envelope.HOST_ID):
        raise StateInvalid("invalid-local-signal-record")
    if not envelope._matches(row.get("operation_id"), envelope.HEX64):
        raise StateInvalid("invalid-local-signal-record")
    if not envelope._matches(row.get("sha256"), envelope.HEX64):
        raise StateInvalid("invalid-local-signal-record")
    if not isinstance(row.get("etag"), str) or _ETAG.fullmatch(row["etag"]) is None:
        raise StateInvalid("invalid-local-signal-record")
    try:
        envelope.opaque_version(row.get("version_id"))
        envelope.positive(row.get("host_epoch"), "host-epoch")
        envelope.positive(row.get("sequence"), "sequence")
        envelope._stamp(row.get("signaled_at"), "time")
    except envelope.Invalid:
        raise StateInvalid("invalid-local-signal-record") from None


def _validate_consumed_signal_row(row):
    if not envelope._matches(row.get("host_id"), envelope.HOST_ID):
        raise StateInvalid("invalid-consumed-signal-record")
    if not envelope._matches(row.get("operation_id"), envelope.HEX64):
        raise StateInvalid("invalid-consumed-signal-record")
    if not envelope._matches(row.get("sha256"), envelope.HEX64):
        raise StateInvalid("invalid-consumed-signal-record")
    if not isinstance(row.get("etag"), str) or _ETAG.fullmatch(row["etag"]) is None:
        raise StateInvalid("invalid-consumed-signal-record")
    try:
        envelope.opaque_version(row.get("version_id"))
        envelope.positive(row.get("host_epoch"), "host-epoch")
        envelope.positive(row.get("sequence"), "sequence")
        envelope._stamp(row.get("consumed_at"), "time")
    except envelope.Invalid:
        raise StateInvalid("invalid-consumed-signal-record") from None


def _validate_entry_row(row, operation_id):
    """Full type/identity validation of a consumed entry mark.

    Every value is checked with exact types (``bool`` is not an
    ``int`` for epoch/sequence), identifiers, versions and digests
    must be well-formed, ``marked_at`` must be a canonical stamp,
    and the row must name the operation of its custody filename.
    Any failure is StateInvalid: a present-but-malformed entry is
    pending custody, never absence and never a usable binding.
    """
    if row.get("operation_id") != operation_id \
            or not envelope._matches(row.get("operation_id"), envelope.HEX64) \
            or not envelope._matches(row.get("nonce"), envelope.HEX64) \
            or not envelope._matches(row.get("host_id"), envelope.HOST_ID):
        raise StateInvalid("invalid-entry-mark")
    for name in ("slot_sha256", "claim_sha256", "approval_sha256"):
        if not envelope._matches(row.get(name), envelope.HEX64):
            raise StateInvalid("invalid-entry-mark")
    if row["schema"] == ENTRY_SCHEMA and not envelope._matches(row.get("slot_etag"), _ETAG):
        raise StateInvalid("invalid-entry-mark")
    try:
        envelope.positive(row.get("host_epoch"), "host-epoch")
        envelope.positive(row.get("sequence"), "sequence")
        envelope.opaque_version(row.get("slot_version_id"))
        envelope.opaque_version(row.get("claim_version_id"))
        envelope.opaque_version(row.get("approval_version_id"))
        envelope._stamp(row.get("marked_at"), "marked-at")
    except envelope.Invalid:
        raise StateInvalid("invalid-entry-mark") from None


def _quarantine_fields():
    return frozenset((
        "schema", "object_class", "reason", "version_id", "sha256",
        "recorded_at"))


def _entry_fields():
    return frozenset((
        "schema", "operation_id", "nonce", "host_id", "host_epoch", "sequence",
        "slot_version_id", "slot_etag", "slot_sha256", "claim_version_id", "claim_sha256",
        "approval_version_id", "approval_sha256", "marked_at"))


def _claim_fields():
    return frozenset((
        "schema", "operation_id", "nonce", "host_id", "host_epoch", "sequence",
        "type", "parameters_sha256", "slot_version_id", "slot_etag",
        "slot_sha256", "approval_version_id", "approval_sha256", "claimed_at",
        "not_before", "claim_before", "execution_deadline", "claimed_by"))


def _install_cid_fields():
    return frozenset((
        "schema", "correlation_id", "operation_id", "consumed_at"))


def _validate_install_cid_row(row, correlation_id):
    if (row.get("correlation_id") != correlation_id
            or not envelope._matches(row.get("correlation_id"), envelope.HEX64)
            or not envelope._matches(row.get("operation_id"), envelope.HEX64)):
        raise StateInvalid("invalid-install-cid-record")
    try:
        envelope._stamp(row.get("consumed_at"), "consumed-at")
    except envelope.Invalid:
        raise StateInvalid("invalid-install-cid-record") from None
