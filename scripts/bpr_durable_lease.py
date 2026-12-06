#!/usr/bin/env python3
"""Crash-persistent, target-scoped lease state for a future BPR host adapter.

The file lock serializes live processes. The durable journal deliberately
survives process exit; an abandoned active lease blocks new work until an
operator reconciles the observed target fingerprint.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat
import tempfile
from datetime import datetime, timezone

try:
    import fcntl
except ImportError:  # pragma: no cover - exercised only on non-POSIX hosts
    fcntl = None


SCHEMA = "bakata-bpr-durable-lease-v1"
MAX_STATE_BYTES = 16 * 1024
OPAQUE_REF = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._:/@-]{0,191}\Z")
SHA256 = re.compile(r"\A[0-9a-f]{64}\Z")
PHASES = frozenset({
    "claimed", "preflight", "backup", "deploy", "smoke", "rollback",
    "reconciled",
})
NEXT_PHASES = {
    "claimed": frozenset({"preflight"}),
    "preflight": frozenset({"backup"}),
    "backup": frozenset({"deploy"}),
    "deploy": frozenset({"smoke", "rollback"}),
    "smoke": frozenset({"rollback"}),
    "rollback": frozenset(),
    "reconciled": frozenset(),
}
ACTIVE = "active"
TERMINAL = frozenset({
    "completed", "rolled-back", "reconciled-completed",
    "reconciled-rolled-back",
})
STATE_FIELDS = frozenset({
    "schema", "target_ref", "release_ref", "run_ref", "generation",
    "status", "phase", "previous_fingerprint", "candidate_fingerprint",
    "observed_fingerprint", "token_sha256", "reconciler_ref",
    "started_at", "updated_at",
})


class LeaseError(RuntimeError):
    """Sanitized durable-lease failure."""


class LeaseBusy(LeaseError):
    """Another process currently holds the target lease."""


class LeaseReconciliationRequired(LeaseError):
    """The previous operation must be reconciled before new work can start."""


class LeaseStateInvalid(LeaseError):
    """The persistent lease journal is unsafe or corrupt."""


def _opaque(value: str) -> bool:
    return isinstance(value, str) and bool(OPAQUE_REF.fullmatch(value))


def _fingerprint(value: str) -> bool:
    return isinstance(value, str) and bool(SHA256.fullmatch(value))


def _timestamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace(
        "+00:00", "Z"
    )


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate-key")
        result[key] = value
    return result


def _validate_state(state, target_ref):
    if not isinstance(state, dict) or set(state) != STATE_FIELDS:
        raise LeaseStateInvalid("lease-state-invalid")
    if (
        state.get("schema") != SCHEMA
        or state.get("target_ref") != target_ref
        or not _opaque(state.get("target_ref"))
        or not _opaque(state.get("release_ref"))
        or not _opaque(state.get("run_ref"))
        or type(state.get("generation")) is not int
        or state["generation"] < 1
        or state.get("status") not in ({ACTIVE} | TERMINAL)
        or state.get("phase") not in PHASES
        or (
            state.get("status") == ACTIVE
            and state.get("phase") == "reconciled"
        )
        or not _fingerprint(state.get("previous_fingerprint"))
        or not _fingerprint(state.get("candidate_fingerprint"))
        or state["previous_fingerprint"] == state["candidate_fingerprint"]
    ):
        raise LeaseStateInvalid("lease-state-invalid")
    for key in ("started_at", "updated_at"):
        value = state.get(key)
        if not isinstance(value, str):
            raise LeaseStateInvalid("lease-state-invalid")
        try:
            datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            raise LeaseStateInvalid("lease-state-invalid") from None

    observed = state.get("observed_fingerprint")
    if state["status"] == ACTIVE:
        if (
            observed is not None
            or not _fingerprint(state.get("token_sha256"))
            or state.get("reconciler_ref") is not None
        ):
            raise LeaseStateInvalid("lease-state-invalid")
    else:
        expected_observed = (
            state["candidate_fingerprint"]
            if state["status"] in {"completed", "reconciled-completed"}
            else state["previous_fingerprint"]
        )
        expected_phase = {
            "completed": "smoke",
            "rolled-back": "rollback",
            "reconciled-completed": "reconciled",
            "reconciled-rolled-back": "reconciled",
        }[state["status"]]
        if (
            observed != expected_observed
            or state["phase"] != expected_phase
            or state.get("token_sha256") is not None
        ):
            raise LeaseStateInvalid("lease-state-invalid")
        reconciled = state["status"].startswith("reconciled-")
        if reconciled != _opaque(state.get("reconciler_ref")):
            raise LeaseStateInvalid("lease-state-invalid")
    return state


def _public_state(state):
    return {key: value for key, value in state.items() if key != "token_sha256"}


class DurableLeaseStore:
    """A single-target lease backed by a root-only persistent host directory.

    No lease expires automatically. After process or host interruption, the
    active journal blocks a new claim until ``reconcile`` confirms that the
    observed target matches either the previous or candidate fingerprint.
    """

    def __init__(
        self, state_root: Path, target_ref: str, *, required_uid: int = 0
    ):
        if fcntl is None or os.name != "posix":
            raise LeaseError("lease-platform-unsupported")
        if not _opaque(target_ref) or type(required_uid) is not int:
            raise LeaseError("lease-configuration-invalid")
        self.root = Path(state_root)
        self.target_ref = target_ref
        self.required_uid = required_uid
        self._validate_root()

    @property
    def _lock_path(self) -> Path:
        return self.root / "lease.lock"

    @property
    def _state_path(self) -> Path:
        return self.root / "lease.json"

    def _validate_root(self):
        try:
            absolute = Path(os.path.abspath(os.fspath(self.root)))
            info = os.lstat(absolute)
            if (
                stat.S_ISLNK(info.st_mode)
                or not stat.S_ISDIR(info.st_mode)
                or info.st_uid != self.required_uid
                or stat.S_IMODE(info.st_mode) != 0o700
                or absolute.resolve(strict=True) != absolute
            ):
                raise LeaseError("lease-root-permissions-invalid")
            for ancestor in absolute.parents:
                if ancestor == Path(ancestor.anchor):
                    break
                ancestor_info = ancestor.stat()
                if not stat.S_ISDIR(ancestor_info.st_mode):
                    raise LeaseError("lease-root-parent-invalid")
                mode = ancestor_info.st_mode
                if (
                    ancestor_info.st_uid not in {0, self.required_uid}
                    and mode & stat.S_IWUSR
                ):
                    raise LeaseError("lease-root-parent-owner-invalid")
                if mode & 0o022 and not mode & stat.S_ISVTX:
                    raise LeaseError("lease-root-parent-permissions-invalid")
            self.root = absolute
        except LeaseError:
            raise
        except (OSError, ValueError):
            raise LeaseError("lease-root-invalid") from None

    def _open_lock(self):
        self._validate_root()
        flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
        flags |= getattr(os, "O_CLOEXEC", 0)
        try:
            fd = os.open(self._lock_path, flags, 0o600)
            info = os.fstat(fd)
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != self.required_uid
                or stat.S_IMODE(info.st_mode) != 0o600
                or info.st_nlink != 1
            ):
                os.close(fd)
                raise LeaseError("lease-lock-permissions-invalid")
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                os.close(fd)
                raise LeaseBusy("lease-busy") from None
            return os.fdopen(fd, "r+b", buffering=0)
        except LeaseError:
            raise
        except OSError:
            raise LeaseError("lease-lock-open-failed") from None

    def _read_state(self):
        self._validate_root()
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        flags |= getattr(os, "O_CLOEXEC", 0)
        try:
            fd = os.open(self._state_path, flags)
        except FileNotFoundError:
            return None
        except OSError:
            raise LeaseStateInvalid("lease-state-open-failed") from None
        try:
            info = os.fstat(fd)
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != self.required_uid
                or stat.S_IMODE(info.st_mode) != 0o600
                or info.st_nlink != 1
                or info.st_size > MAX_STATE_BYTES
            ):
                raise LeaseStateInvalid("lease-state-permissions-invalid")
            with os.fdopen(fd, "rb") as stream:
                fd = -1
                raw = stream.read(MAX_STATE_BYTES + 1)
            if len(raw) > MAX_STATE_BYTES:
                raise LeaseStateInvalid("lease-state-too-large")
            state = json.loads(
                raw.decode("utf-8"), object_pairs_hook=_unique_pairs
            )
            return _validate_state(state, self.target_ref)
        except LeaseStateInvalid:
            raise
        except (OSError, UnicodeError, ValueError, TypeError):
            raise LeaseStateInvalid("lease-state-invalid") from None
        finally:
            if fd >= 0:
                os.close(fd)

    def inspect(self):
        """Return sanitized journal state; does not claim or clear a lease."""
        state = self._read_state()
        return _public_state(state) if state is not None else None

    def _write_state(self, state):
        _validate_state(state, self.target_ref)
        encoded = (
            json.dumps(state, sort_keys=True, separators=(",", ":")) + "\n"
        ).encode("utf-8")
        if len(encoded) > MAX_STATE_BYTES:
            raise LeaseStateInvalid("lease-state-too-large")
        try:
            if self._state_path.exists() or self._state_path.is_symlink():
                info = os.lstat(self._state_path)
                if (
                    stat.S_ISLNK(info.st_mode)
                    or not stat.S_ISREG(info.st_mode)
                    or info.st_uid != self.required_uid
                    or stat.S_IMODE(info.st_mode) != 0o600
                    or info.st_nlink != 1
                ):
                    raise LeaseStateInvalid("lease-state-permissions-invalid")
            fd, temporary_name = tempfile.mkstemp(
                prefix=".lease-state-", dir=self.root
            )
            temporary = Path(temporary_name)
            try:
                os.fchmod(fd, 0o600)
                with os.fdopen(fd, "wb") as stream:
                    fd = -1
                    stream.write(encoded)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temporary, self._state_path)
                directory_fd = os.open(
                    self.root, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
                )
                try:
                    os.fsync(directory_fd)
                finally:
                    os.close(directory_fd)
            finally:
                if fd >= 0:
                    os.close(fd)
                if temporary.exists():
                    temporary.unlink()
        except LeaseError:
            raise
        except OSError:
            raise LeaseError("lease-state-write-failed") from None

    def acquire(
        self,
        *,
        release_ref: str,
        run_ref: str,
        previous_fingerprint: str,
        candidate_fingerprint: str,
    ):
        if (
            not _opaque(release_ref)
            or not _opaque(run_ref)
            or not _fingerprint(previous_fingerprint)
            or not _fingerprint(candidate_fingerprint)
            or previous_fingerprint == candidate_fingerprint
        ):
            raise LeaseError("lease-claim-invalid")
        lock_file = self._open_lock()
        try:
            previous = self._read_state()
            if previous is not None and previous["status"] == ACTIVE:
                raise LeaseReconciliationRequired(
                    "lease-reconciliation-required"
                )
            if previous is not None and previous["run_ref"] == run_ref:
                raise LeaseError("lease-run-already-seen")
            generation = previous["generation"] + 1 if previous else 1
            token = secrets.token_hex(32)
            now = _timestamp()
            state = {
                "schema": SCHEMA,
                "target_ref": self.target_ref,
                "release_ref": release_ref,
                "run_ref": run_ref,
                "generation": generation,
                "status": ACTIVE,
                "phase": "claimed",
                "previous_fingerprint": previous_fingerprint,
                "candidate_fingerprint": candidate_fingerprint,
                "observed_fingerprint": None,
                "token_sha256": hashlib.sha256(token.encode("ascii")).hexdigest(),
                "reconciler_ref": None,
                "started_at": now,
                "updated_at": now,
            }
            self._write_state(state)
            return LeaseHandle(self, lock_file, token, state)
        except Exception:
            lock_file.close()
            raise

    def reconcile(self, *, observed_fingerprint: str, operator_ref: str):
        """Resolve an abandoned lease only against a known prior/candidate digest."""
        if not _fingerprint(observed_fingerprint) or not _opaque(operator_ref):
            raise LeaseError("lease-reconciliation-input-invalid")
        lock_file = self._open_lock()
        try:
            state = self._read_state()
            if state is None or state["status"] != ACTIVE:
                raise LeaseError("active-lease-not-found")
            if observed_fingerprint == state["candidate_fingerprint"]:
                status = "reconciled-completed"
            elif observed_fingerprint == state["previous_fingerprint"]:
                status = "reconciled-rolled-back"
            else:
                raise LeaseReconciliationRequired(
                    "lease-target-state-ambiguous"
                )
            updated = dict(state)
            updated.update({
                "status": status,
                "phase": "reconciled",
                "observed_fingerprint": observed_fingerprint,
                "token_sha256": None,
                "reconciler_ref": operator_ref,
                "updated_at": _timestamp(),
            })
            self._write_state(updated)
            return _public_state(updated)
        finally:
            lock_file.close()


class LeaseHandle:
    """Live process handle; closing without finish leaves durable active state."""

    def __init__(self, store, lock_file, token, state):
        self.store = store
        self._lock_file = lock_file
        self._token_sha256 = hashlib.sha256(token.encode("ascii")).hexdigest()
        self._state = state
        self._closed = False

    @property
    def generation(self):
        return self._state["generation"]

    def _current(self):
        if self._closed:
            raise LeaseError("lease-handle-closed")
        state = self.store._read_state()
        if (
            state is None
            or state["status"] != ACTIVE
            or state["generation"] != self._state["generation"]
            or state["token_sha256"] != self._token_sha256
        ):
            raise LeaseError("lease-owner-mismatch")
        return state

    def checkpoint(self, phase: str):
        if phase not in PHASES - {"claimed", "reconciled"}:
            raise LeaseError("lease-phase-invalid")
        current = self._current()
        if phase not in NEXT_PHASES[current["phase"]]:
            raise LeaseError("lease-phase-transition-invalid")
        state = dict(current)
        state.update({"phase": phase, "updated_at": _timestamp()})
        self.store._write_state(state)
        self._state = state
        return _public_state(state)

    def finish(self, *, observed_fingerprint: str):
        state = dict(self._current())
        if observed_fingerprint == state["candidate_fingerprint"]:
            if state["phase"] != "smoke":
                raise LeaseError("candidate-requires-verified-smoke")
            status = "completed"
        elif observed_fingerprint == state["previous_fingerprint"]:
            if state["phase"] != "rollback":
                raise LeaseError("previous-requires-verified-rollback")
            status = "rolled-back"
        else:
            raise LeaseReconciliationRequired(
                "lease-target-state-ambiguous"
            )
        state.update({
            "status": status,
            "phase": "smoke" if status == "completed" else "rollback",
            "observed_fingerprint": observed_fingerprint,
            "token_sha256": None,
            "updated_at": _timestamp(),
        })
        self.store._write_state(state)
        self._state = state
        self.close()
        return _public_state(state)

    def close(self):
        if not self._closed:
            self._closed = True
            self._lock_file.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        # No implicit release: an exception without a verified target leaves
        # the persistent journal active for explicit operator reconciliation.
        self.close()
