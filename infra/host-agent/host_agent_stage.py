"""Offline ``release.stage`` executor for the pull-based Host Agent.

One pinned artifact object is read by ``VersionId`` from the host prefix,
bounded and validated as a ZIP, expanded under quota into a private incoming
directory, and its composite manifest is re-derived from the extracted bytes.
The custodied migration policy and executor package are checked against their
pins, the predecessor runtime is verified, and at most one immutable release is
promoted under ``/srv/bakata/releases/<sha>-<manifest-digest>``.

This module never switches the runtime, starts WordPress, consumes the
installation CID, touches the dispatch latch or asks SSM for anything
(``sol-host-agent-design.md`` §3 ``release.stage`` and §4 protocol).

Reused primitives (no parallel reimplementation):

- composite manifest grammar and full-tree verification:
  ``services/intelligence/intelligence/composite_runtime.py`` via
  ``scripts/bakata_candidate_runtime_layer.py`` (``_valid``/``canonical``,
  ``AUX``, ``verify_runtime_release``);
- the shared production operations lock, journal block, activation marker
  and fresh-backup verification: ``scripts/bakata_prod_release_executor.py``
  (``operations_lock``, ``journal_block``, ``activation_state``,
  ``verify_backup``);
- strict JSON (duplicate-key rejection) and timestamp validation:
  ``host_agent_envelope``.

Promotion happens under the production operations lock: inside the lock the
predecessor is re-verified, a blocking journal refuses staging, activation
state and a freshly verified backup are checked and pinned, stale
``.incoming-host-*`` staging leftovers from an interrupted run are removed,
and the rename is serialized against the installer. The rename also re-checks
that the destination does not exist immediately beforehand; retention of old
releases stays an operator/installer decision, staging never deletes a
promoted release to manufacture uniqueness.
"""
import base64
import contextlib
import datetime as dt
from dataclasses import dataclass
import hashlib
import io
import os
from pathlib import Path
import posixpath
import re
import shutil
import stat
import sys
import tempfile
import time
import zipfile
import zlib

import host_agent_envelope as envelope
import host_agent_slot as slot

ACCREDITATION_SCHEMA = "bakata-host-agent-staging-accreditation-v1"
MIGRATION_POLICY_SCHEMA = "bakata-migration-policy-v1"
EXECUTOR_PACKAGE_SCHEMA = "bakata-control-runtime-package-v1"
POLICIES = ("no-data-change", "backward-compatible")

MAX_COMPRESSED = 64 * 1024 * 1024
MAX_EXPANDED = 256 * 1024 * 1024
MAX_FILES = 4096
MAX_SECONDS = 600
MIN_FREE = 2 * 1024 * 1024 * 1024
MAX_POLICY_BYTES = 65536
MAX_PACKAGE_BYTES = 4 * 1024 * 1024
# intelligence.composite_runtime.MAX_BYTES: the manifest grammar's own bound.
MAX_MANIFEST = 16 * 1024 * 1024
CHUNK = 1024 * 1024

MANIFEST = "runtime-manifest.json"
CURRENT = Path("/srv/bakata/current")
RELEASES = Path("/srv/bakata/releases")
# Root-owned custody (runbook §2.3): root:root 0700 under the root-owned
# /etc/bakata/host-agent, never under the agent-writable state directory.
DEFAULT_POLICY_ROOT = Path("/etc/bakata/host-agent/policy")
EXECUTOR_PACKAGE = Path("/usr/local/lib/bakata/control-runtime-package-v1.json")
EXECUTOR_WRAPPER = "/usr/local/sbin/bakata-prod-release"  # host_agent_install.EXECUTABLE
EXECUTOR_WRAPPER_SOURCE = "infra/ops-control/bakata-prod-release.sh"
# Shared production operations custody; these paths must match
# scripts/bakata_prod_release_executor.py (LOCK, JOURNAL, ACTIVATION,
# BACKUP_ROOT), guarded by a test.
OPS_LOCK = Path("/run/lock/bakata-candidate-ops.lock")
JOURNAL = Path("/var/lib/bakata/production/release-journal.json")
ACTIVATION = Path("/etc/bakata/runtime-consumes-current")
BACKUPS_ROOT = Path("/var/backups/bakata-prod-candidate")

RELEASE_NAME = re.compile(r"[0-9a-f]{40}-[0-9a-f]{64}")
BACKUP_ID = re.compile(r"backup-[0-9]{8}T[0-9]{6}Z")
JOURNAL_STATE = re.compile(r"[a-z0-9-]{1,64}")
BLOCKING_JOURNAL_STATES = ("switching", "verifying", "reconciliation-required")
MEMBER = re.compile(r"[A-Za-z0-9_+@-][A-Za-z0-9._+@-]{0,239}")
SAFE_SOURCE = re.compile(
    r"(?!/)(?!.*(?:^|/)\.\.?(?:/|$))[A-Za-z0-9_.+-]+(?:/[A-Za-z0-9_.+-]+)*")

# Enumerated, sanitized reasons; the receipt never carries raw output.
BLOCKED_REASONS = frozenset((
    "archive-duplicate", "archive-invalid", "archive-name-invalid",
    "archive-quota-exceeded", "archive-unsafe-member",
    "artifact-integrity-mismatch", "artifact-metadata-invalid",
    "artifact-size-mismatch", "artifact-unavailable",
    "artifact-version-mismatch", "auxiliary-manifest-mismatch",
    "bpr-pin-mismatch", "disk-space-insufficient",
    "executor-package-custody", "executor-package-digest-mismatch",
    "executor-package-invalid", "manifest-derived-mismatch",
    "manifest-digest-mismatch", "manifest-invalid",
    "activation-unverified", "backup-unverified", "journal-blocked",
    "migration-policy-custody", "migration-policy-digest-mismatch",
    "migration-policy-unverified", "operation-id-mismatch",
    "operation-mismatch", "operations-lock-busy",
    "operations-lock-unavailable", "parameters-invalid",
    "predecessor-unverified",
    "release-pin-conflict", "release-selection-ambiguous",
    "release-tree-mismatch", "release-verify-failed",
    "releases-root-unverified", "source-commit-mismatch", "stage-blocked",
    "stage-timeout"))
FAILED_REASONS = frozenset(("promotion-failed", "stage-failed"))


# Explicit promotion outcome, carried on ``Staged`` (success) and on
# stage errors raised by ``promote`` so the runtime derives its
# executed diagnostic from *what promotion did*, never from the
# exception type: a failed rename mutated nothing, a rename whose
# fsync/verify could not be confirmed mutated without confirmation
# (diagnostic stays unknown), and a pre-existing verified
# destination is not a new effect.
PROMOTION_NO_MUTATION = "no-mutation"
PROMOTION_MUTATION_CONFIRMED = "mutation-confirmed"
PROMOTION_MUTATION_UNCONFIRMED = "mutation-unconfirmed"


class StageError(RuntimeError):
    """Sanitized fail-closed staging error; never carries payload text."""

    def __init__(self, reason, *, promotion=None):
        super().__init__(reason)
        self.reason = reason
        self.promotion = promotion


class StageBlocked(StageError):
    """A contract check refused the operation; nothing was promoted."""


class StageFailed(StageError):
    """The fixed operation ran but could not complete safely."""


class StageUnavailable(StageBlocked):
    """Transport/timeout/short-EOF: the artifact was never shown invalid.

    Recoverable before any claim: the runtime keeps the operation
    pending and consumes nothing.
    """


class StageInvalid(StageBlocked):
    """Complete artifact content is definitively invalid (pinned pins).

    The runtime quarantines the delivery before any claim; retrying
    the same pinned bytes can never succeed.
    """


# Prepare-phase classification (before claim/entry): unavailable =
# pending without consumption; invalid = quarantine. Anything not
# listed defaults to pending in the runtime (never consumes).
PREPARE_UNAVAILABLE_REASONS = frozenset((
    "artifact-unavailable", "stage-timeout", "disk-space-insufficient",
    "migration-policy-custody", "executor-package-custody",
    "predecessor-unverified", "releases-root-unverified"))
PREPARE_INVALID_REASONS = frozenset((
    "parameters-invalid", "operation-id-mismatch", "operation-mismatch",
    "artifact-metadata-invalid", "artifact-size-mismatch",
    "artifact-version-mismatch", "artifact-integrity-mismatch",
    "archive-duplicate", "archive-invalid", "archive-name-invalid",
    "archive-quota-exceeded", "archive-unsafe-member",
    "auxiliary-manifest-mismatch", "bpr-pin-mismatch",
    "executor-package-digest-mismatch", "executor-package-invalid",
    "manifest-derived-mismatch", "manifest-digest-mismatch",
    "manifest-invalid", "migration-policy-digest-mismatch",
    "migration-policy-unverified", "source-commit-mismatch",
    "release-pin-conflict", "release-selection-ambiguous"))


@dataclass
class PreparedStage:
    """Verified artifact ready to promote (bytes already checked)."""

    operation: dict
    params: dict
    policy: str
    incoming: object
    manifest_raw: bytes
    manifest: dict
    started: float


class CustodyError(ValueError):
    """Local custody of a pinned document is not trustworthy."""


@dataclass(frozen=True)
class Limits:
    compressed: int = MAX_COMPRESSED
    expanded: int = MAX_EXPANDED
    files: int = MAX_FILES
    seconds: int = MAX_SECONDS
    free: int = MIN_FREE


@dataclass(frozen=True)
class Staged:
    release_name: str
    release_digest: str
    accreditation: dict
    # Explicit promotion outcome (see PROMOTION_* above); the
    # default only preserves construction compatibility for doubles
    # that predate the field -- ``promote`` always sets it.
    promotion: str = PROMOTION_MUTATION_CONFIRMED


def _hex(value):
    return envelope._matches(value, envelope.HEX64)


def _sha40(value):
    return envelope._matches(value, envelope.SHA40)


def _composite():
    """Existing composite manifest grammar (scripts/.../composite_runtime.py)."""
    try:
        from intelligence.composite_runtime import _valid, canonical
    except ModuleNotFoundError:
        import bakata_candidate_runtime_layer as layer
        sys.path.insert(0, str(Path(layer.__file__).resolve().parents[1]
                               / "services/intelligence"))
        from intelligence.composite_runtime import _valid, canonical
    return _valid, canonical


# The reviewed pin of the historical-fonts auxiliary manifest. The release
# builder takes it as an input; the Host verifies the release against it.
AUXILIARY_MANIFEST_SHA256 = "5e626be625991b35e6092e53788282e06eebc9420e23dacdabba13ebbd03c48b"


def _auxiliary_pin():
    return AUXILIARY_MANIFEST_SHA256


def _verify_runtime_release(path):
    """Reuse the existing full-tree composite verifier."""
    from bakata_candidate_runtime_layer import verify_runtime_release
    return verify_runtime_release(path)


def _fsync_directory(path):
    if os.name != "posix":
        # Durability contract is POSIX; production runs on Linux.
        return
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _disk_free(path):
    return shutil.disk_usage(path).free


def _utcnow():
    return dt.datetime.now(dt.timezone.utc)


def _read_current(path=CURRENT):
    path = Path(path)
    if not path.is_symlink():
        raise CustodyError("current-not-a-symlink")
    target = Path(os.readlink(path))
    if not target.is_absolute():
        raise CustodyError("current-not-absolute")
    return target


def read_custodied(path, limit, expected_uid=0):
    """Root-pinned, non-symlink, single-link document read.

    Mirrors ``release_executor.release_policy``: the file and its parent are
    checked before and after opening by inode/device/size so a replacement
    between ``lstat`` and ``read`` is rejected.

    Custody is root-only in production (``expected_uid=0`` for the file and
    its parent, file mode ``0400``/``0600``, parent without group/other write
    bits). Staging therefore runs in a separate privileged unit (see
    ``systemd/bakata-host-agent-stage@.service``, not installed); the
    unprivileged poller can never satisfy this custody. Offline tests inject
    the test process uid instead of root; no CLI flag or operation field can
    downgrade the production default.
    """
    path = Path(path)
    if path.is_symlink():
        raise CustodyError("custody-symlink")
    try:
        info = path.lstat()
        parent = path.parent.lstat()
    except OSError:
        raise CustodyError("custody-unavailable") from None
    if (not stat.S_ISREG(info.st_mode) or not stat.S_ISDIR(parent.st_mode)
            or path.parent.is_symlink()):
        raise CustodyError("custody-shape")
    if os.name == "posix":
        if (info.st_uid != expected_uid or parent.st_uid != expected_uid
                or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) not in (0o400, 0o600)
                or parent.st_mode & 0o022):
            raise CustodyError("custody-permissions")
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(descriptor, "rb") as stream:
        current = os.fstat(stream.fileno())
        if (current.st_ino, current.st_dev, current.st_size) != (
                info.st_ino, info.st_dev, info.st_size):
            raise CustodyError("custody-changed")
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise CustodyError("custody-too-large")
    return raw


def _remove_tree(path):
    try:
        for folder, _, files in os.walk(path):
            Path(folder).chmod(0o700)
            for name in files:
                Path(folder, name).chmod(0o600)
        shutil.rmtree(path)
    except OSError:
        pass


def validate_accreditation(row):
    """Closed staging accreditation: pins and hashes only, no raw output."""
    fields = frozenset((
        "schema", "operation_id", "correlation_id", "sha", "release_name",
        "release_digest", "composite", "bpr", "migration_policy",
        "executor_package_sha256", "predecessor", "file_count",
        "content_bytes", "staged_at", "deployment_verified",
        "execution_authorized", "operations"))
    if type(row) is not dict or set(row) != fields or row.get("schema") != ACCREDITATION_SCHEMA:
        raise ValueError("invalid-accreditation")
    if not all(_hex(row.get(key)) for key in (
            "operation_id", "correlation_id", "release_digest",
            "executor_package_sha256")):
        raise ValueError("invalid-accreditation")
    if not _sha40(row.get("sha")):
        raise ValueError("invalid-accreditation")
    if (not isinstance(row.get("release_name"), str)
            or not RELEASE_NAME.fullmatch(row["release_name"])
            or row["release_name"] != row["sha"] + "-" + row["release_digest"]):
        raise ValueError("invalid-accreditation")
    composite = row.get("composite")
    if (type(composite) is not dict
            or set(composite) != {"digest", "version_id", "bytes"}
            or not _hex(composite.get("digest"))
            or type(composite.get("bytes")) is not int
            or not 0 < composite["bytes"] <= MAX_COMPRESSED):
        raise ValueError("invalid-accreditation")
    envelope.opaque_version(composite.get("version_id"))
    bpr = row.get("bpr")
    if (type(bpr) is not dict
            or set(bpr) != {"ci_run_id", "ci_run_attempt", "run_id",
                            "run_attempt", "artifact_id", "artifact_sha256"}
            or not _hex(bpr.get("artifact_sha256"))):
        raise ValueError("invalid-accreditation")
    for key in ("ci_run_id", "ci_run_attempt", "run_id", "run_attempt",
                "artifact_id"):
        envelope.positive(bpr.get(key), key)
    policy = row.get("migration_policy")
    if (type(policy) is not dict
            or set(policy) != {"sha256", "policy"}
            or not _hex(policy.get("sha256"))
            or policy.get("policy") not in POLICIES):
        raise ValueError("invalid-accreditation")
    predecessor = row.get("predecessor")
    if (type(predecessor) is not dict
            or set(predecessor) != {"release_name", "runtime_sha256"}
            or not isinstance(predecessor.get("release_name"), str)
            or not RELEASE_NAME.fullmatch(predecessor["release_name"])
            or not _hex(predecessor.get("runtime_sha256"))
            or not predecessor["release_name"].endswith(
                "-" + predecessor["runtime_sha256"])):
        raise ValueError("invalid-accreditation")
    if (type(row.get("file_count")) is not int
            or not 0 < row["file_count"] <= MAX_FILES
            or type(row.get("content_bytes")) is not int
            or not 0 <= row["content_bytes"] <= MAX_EXPANDED):
        raise ValueError("invalid-accreditation")
    operations = row.get("operations")
    if (type(operations) is not dict
            or set(operations) != {"lock_path", "lock_held", "journal_path",
                                   "journal_state", "activation_path",
                                   "activation_state", "backup",
                                   "releases_root"}
            or operations.get("lock_held") is not True):
        raise ValueError("invalid-accreditation")
    for key in ("lock_path", "journal_path", "activation_path",
                "releases_root"):
        value = operations.get(key)
        if (not isinstance(value, str) or not 0 < len(value) <= 1024
                or "\x00" in value):
            raise ValueError("invalid-accreditation")
    if (not isinstance(operations.get("journal_state"), str)
            or not JOURNAL_STATE.fullmatch(operations["journal_state"])
            or operations["journal_state"] in BLOCKING_JOURNAL_STATES
            or operations.get("activation_state") not in ("active", "pending")):
        raise ValueError("invalid-accreditation")
    backup = operations.get("backup")
    if (type(backup) is not dict
            or set(backup) != {"directory", "captured", "database_sha256",
                               "wordpress_sha256"}
            or not isinstance(backup.get("directory"), str)
            or not BACKUP_ID.fullmatch(backup["directory"])
            or not _hex(backup.get("database_sha256"))
            or not _hex(backup.get("wordpress_sha256"))):
        raise ValueError("invalid-accreditation")
    envelope._stamp(backup.get("captured"), "backup-captured")
    envelope._stamp(row.get("staged_at"), "staged-at")
    if row.get("deployment_verified") is not False \
            or row.get("execution_authorized") is not False:
        raise ValueError("invalid-accreditation")
    return row


class StageExecutor:
    """Prepare one immutable release; authority and activation stay outside."""

    def __init__(self, client, host_id, *, releases_root=RELEASES,
                 current=CURRENT, policy_root=DEFAULT_POLICY_ROOT,
                 executor_package=EXECUTOR_PACKAGE, bucket=slot.BUCKET,
                 owner=slot.ACCOUNT, limits=Limits(), verify_runtime=None,
                 disk_free=None, monotonic=time.monotonic, utcnow=_utcnow,
                 fsync_dir=None, read_current=None, custody_uid=0,
                 operations_lock=None, operations_lock_path=OPS_LOCK,
                 journal_path=JOURNAL, activation_path=ACTIVATION,
                 backups_root=BACKUPS_ROOT, journal_block=None,
                 activation_state=None, verify_backup=None):
        """Production defaults are the shared executor custody in
        ``bakata_prod_release_executor``; the callables are injectable only
        for offline tests and are never chosen by the operation payload."""
        if not envelope._matches(host_id, envelope.HOST_ID):
            raise ValueError("invalid-host-id")
        self.client = client
        self.host_id = host_id
        self.releases_root = Path(releases_root)
        self.current = Path(current)
        self.policy_root = Path(policy_root)
        self.executor_package = Path(executor_package)
        self.bucket = bucket
        self.owner = owner
        self.limits = limits
        self.verify_runtime = verify_runtime or _verify_runtime_release
        self.disk_free = disk_free or _disk_free
        self.monotonic = monotonic
        self.utcnow = utcnow
        self.fsync_dir = fsync_dir or _fsync_directory
        self.read_current = read_current or (lambda: _read_current(self.current))
        self.custody_uid = custody_uid
        self._operations_lock_fn = operations_lock
        self.operations_lock_path = Path(operations_lock_path)
        self.journal_path = Path(journal_path)
        self.activation_path = Path(activation_path)
        self.backups_root = Path(backups_root)
        self._journal_block_fn = journal_block
        self._activation_state_fn = activation_state
        self._verify_backup_fn = verify_backup

    # -- entry -------------------------------------------------------------

    def prepare(self, operation):
        """Download and verify the pinned artifact; promote nothing.

        Runs the local policy/package/predecessor pins, reads the
        artifact at its pinned VersionId (full size/digest/checksum,
        timeout and short-EOF classified unavailable) and unpacks +
        re-derives the composite manifest into a private incoming
        tree. The runtime calls this *before* any claim/entry mark:
        unavailable failures stay pending without consumption and
        definitively invalid complete content quarantines, again
        without consumption. The returned ``PreparedStage`` owns the
        incoming tree until ``promote`` or ``discard``.
        """
        if (type(operation) is not dict or operation.get("type") != "release.stage"
                or operation.get("host_id") != self.host_id):
            raise StageBlocked("operation-mismatch")
        try:
            params = envelope.parameters("release.stage", operation.get("parameters"))
        except envelope.Invalid:
            raise StageBlocked("parameters-invalid") from None
        if params["operation_id"] != operation.get("operation_id"):
            raise StageBlocked("operation-id-mismatch")
        if operation.get("parameters_sha256") != hashlib.sha256(
                envelope.canonical(params)).hexdigest():
            raise StageBlocked("parameters-invalid")
        started = self.monotonic()
        incoming = None
        try:
            self._check(started)
            self._root()
            policy = self._policy(params)
            self._executor_package(params)
            self._predecessor()
            self._check(started)
            if self.disk_free(self.releases_root) < self.limits.free:
                raise StageBlocked("disk-space-insufficient")
            raw = self._artifact(params)
            self._check(started)
            incoming, manifest_raw, manifest = self._unpack(raw, params,
                                                            started)
            self._check(started)
            return PreparedStage(operation=operation, params=params,
                                 policy=policy, incoming=incoming,
                                 manifest_raw=manifest_raw,
                                 manifest=manifest, started=started)
        except BaseException:
            if incoming is not None:
                _remove_tree(incoming)
            raise

    def discard(self, prepared):
        """Drop a prepared (unpromoted) incoming tree; idempotent."""
        if prepared is None:
            return
        incoming = getattr(prepared, "incoming", None)
        if incoming is not None:
            _remove_tree(incoming)
            prepared.incoming = None

    def promote(self, prepared):
        """Promote a verified prepared artifact under the operations lock.

        The returned ``Staged.promotion`` (and ``StageError.promotion``
        on failure) states explicitly what promotion did:
        no-mutation (nothing was renamed by this call, including a
        pre-existing verified destination), mutation-confirmed
        (rename + directory fsync + re-verification all succeeded),
        or mutation-unconfirmed (the rename happened but a later
        confirmation step failed). Nothing before the rename can
        mutate, so pre-rename failures attach no-mutation.
        """
        incoming = prepared.incoming
        params = prepared.params
        promotion = PROMOTION_NO_MUTATION
        try:
            with self._operations_guard():
                operations = self._operations_snapshot()
                # Re-read and re-verify the predecessor under the shared
                # lock, immediately before promotion (B3): a pointer switch
                # racing the download must not be accredited as predecessor.
                predecessor = self._predecessor()
                final, promotion = self._promote(
                    incoming, params, prepared.manifest_raw,
                    prepared.manifest, prepared.started)
                if promotion == PROMOTION_MUTATION_CONFIRMED:
                    incoming = None
                    prepared.incoming = None
                try:
                    accreditation = self._accredit(
                        params, prepared.policy, predecessor, final,
                        prepared.manifest, operations)
                except StageError as exc:
                    if getattr(exc, "promotion", None) is None:
                        exc.promotion = promotion
                    raise
            return Staged(release_name=final.name,
                          release_digest=params["manifest_digest"],
                          accreditation=accreditation,
                          promotion=promotion)
        except StageError as exc:
            if getattr(exc, "promotion", None) is None:
                exc.promotion = promotion
            raise
        finally:
            if incoming is not None:
                _remove_tree(incoming)
                prepared.incoming = None

    def run(self, operation):
        """Backward-compatible composition: prepare, then promote."""
        prepared = self.prepare(operation)
        return self.promote(prepared)

    def _check(self, started):
        if self.monotonic() - started > self.limits.seconds:
            raise StageBlocked("stage-timeout")

    # -- shared production operations custody (lock/journal/activation) ----

    @contextlib.contextmanager
    def _operations_guard(self):
        """Hold the shared operations lock for snapshot + promotion.

        Production uses ``bakata_prod_release_executor.operations_lock`` on
        the shared persistent lock path; tests inject a fake factory. The
        installer takes the same lock for its transaction, so journal state
        and the release directory cannot change between snapshot and rename.
        """
        try:
            if self._operations_lock_fn is not None:
                guard = self._operations_lock_fn()
            else:
                from bakata_prod_release_executor import operations_lock
                guard = operations_lock(self.operations_lock_path)
            guard.__enter__()
        except StageBlocked:
            raise
        except ValueError as exc:
            reason = ("operations-lock-busy" if "busy" in str(exc)
                      else "operations-lock-unavailable")
            raise StageBlocked(reason) from None
        except Exception:
            raise StageBlocked("operations-lock-unavailable") from None
        try:
            yield
        finally:
            try:
                guard.__exit__(None, None, None)
            except Exception:
                pass

    def _operations_snapshot(self):
        """Journal/activation/backup gates, checked under the lock."""
        try:
            blocked_fn = self._journal_block_fn
            if blocked_fn is None:
                from bakata_prod_release_executor import journal_block as blocked_fn
            blocked = blocked_fn(self.journal_path)
        except StageBlocked:
            raise
        except Exception:
            raise StageBlocked("journal-blocked") from None
        if blocked:
            raise StageBlocked("journal-blocked")
        journal_state = self._journal_state()
        try:
            state_fn = self._activation_state_fn
            if state_fn is None:
                from bakata_prod_release_executor import activation_state as state_fn
            activation_state = state_fn(self.activation_path)
        except StageBlocked:
            raise
        except Exception:
            raise StageBlocked("activation-unverified") from None
        if activation_state not in ("active", "pending"):
            raise StageBlocked("activation-unverified")
        return {
            "lock_path": str(self.operations_lock_path),
            "lock_held": True,
            "journal_path": str(self.journal_path),
            "journal_state": journal_state,
            "activation_path": str(self.activation_path),
            "activation_state": activation_state,
            "backup": self._backup_snapshot(),
            "releases_root": str(self.releases_root),
        }

    def _journal_state(self):
        try:
            from bakata_prod_release_executor import read_journal
            row = read_journal(self.journal_path)
        except Exception:
            raise StageBlocked("journal-blocked") from None
        if row is None:
            return "absent"
        state = row.get("state") if type(row) is dict else None
        if (not isinstance(state, str) or not JOURNAL_STATE.fullmatch(state)
                or state in BLOCKING_JOURNAL_STATES):
            raise StageBlocked("journal-blocked")
        return state

    def _backup_snapshot(self):
        try:
            candidates = sorted(
                (path for path in self.backups_root.glob("backup-*")
                 if path.is_dir() and not path.is_symlink()),
                reverse=True)
        except OSError:
            raise StageBlocked("backup-unverified") from None
        if not candidates or not BACKUP_ID.fullmatch(candidates[0].name):
            raise StageBlocked("backup-unverified")
        try:
            verify_fn = self._verify_backup_fn
            if verify_fn is None:
                from bakata_prod_release_executor import verify_backup as verify_fn
            now = self.utcnow()
            if isinstance(now, dt.datetime) and now.tzinfo is None:
                raise ValueError("naive-clock")
            result = verify_fn(candidates[0], now)
        except StageBlocked:
            raise
        except Exception:
            raise StageBlocked("backup-unverified") from None
        if (type(result) is not dict
                or set(result) != {"captured", "database_sha256",
                                   "wordpress_sha256"}
                or not _hex(result.get("database_sha256"))
                or not _hex(result.get("wordpress_sha256"))):
            raise StageBlocked("backup-unverified")
        captured = result["captured"]
        if isinstance(captured, dt.datetime):
            if captured.tzinfo is None:
                raise StageBlocked("backup-unverified")
            captured = captured.astimezone(dt.timezone.utc).isoformat()
        try:
            envelope._stamp(captured, "backup-captured")
        except ValueError:
            raise StageBlocked("backup-unverified") from None
        return {"directory": candidates[0].name, "captured": captured,
                "database_sha256": result["database_sha256"],
                "wordpress_sha256": result["wordpress_sha256"]}

    def _root(self):
        root = self.releases_root
        if not root.is_absolute() or root.is_symlink() or not root.is_dir():
            raise StageBlocked("releases-root-unverified")

    # -- pinned local documents -------------------------------------------

    def _policy(self, params):
        path = self.policy_root / (params["manifest_digest"] + ".json")
        try:
            raw = read_custodied(path, MAX_POLICY_BYTES, self.custody_uid)
        except CustodyError:
            raise StageBlocked("migration-policy-custody") from None
        if hashlib.sha256(raw).hexdigest() != params["migration_policy_digest"]:
            raise StageBlocked("migration-policy-digest-mismatch")
        try:
            row = envelope.json_object(raw)
        except (UnicodeError, ValueError, RecursionError):
            raise StageBlocked("migration-policy-unverified") from None
        if (type(row) is not dict or row.get("schema") != MIGRATION_POLICY_SCHEMA
                or row.get("release_digest") != params["manifest_digest"]
                or row.get("policy") not in POLICIES
                or not isinstance(row.get("evidence"), str)
                or not row["evidence"].strip()):
            raise StageBlocked("migration-policy-unverified")
        return row["policy"]

    def _executor_package(self, params):
        try:
            raw = read_custodied(self.executor_package, MAX_PACKAGE_BYTES,
                                 self.custody_uid)
        except CustodyError:
            raise StageBlocked("executor-package-custody") from None
        if hashlib.sha256(raw).hexdigest() != params["executor_package_digest"]:
            raise StageBlocked("executor-package-digest-mismatch")
        try:
            row = envelope.json_object(raw)
        except (UnicodeError, ValueError, RecursionError):
            raise StageBlocked("executor-package-invalid") from None
        if not _valid_package(row):
            raise StageBlocked("executor-package-invalid")

    def _predecessor(self):
        try:
            target = Path(self.read_current())
        except (CustodyError, OSError, ValueError):
            raise StageBlocked("predecessor-unverified") from None
        if not target.is_absolute() or target.is_symlink() or not target.is_dir():
            raise StageBlocked("predecessor-unverified")
        try:
            result = self.verify_runtime(target)
        except Exception:
            raise StageBlocked("predecessor-unverified") from None
        digest = result.get("manifest_sha256") if type(result) is dict else None
        if (not _hex(digest) or not RELEASE_NAME.fullmatch(target.name)
                or not target.name.endswith("-" + digest)):
            raise StageBlocked("predecessor-unverified")
        return {"release_name": target.name, "runtime_sha256": digest}

    # -- artifact ----------------------------------------------------------

    def _artifact(self, params):
        try:
            key = slot.artifact_key(self.host_id, params["composite_digest"])
        except ValueError:
            raise StageBlocked("parameters-invalid") from None
        try:
            obj = self.client.get_object(
                Bucket=self.bucket, Key=key,
                VersionId=params["composite_version"],
                ExpectedBucketOwner=self.owner, ChecksumMode="ENABLED")
        except Exception:
            raise StageUnavailable("artifact-unavailable") from None
        body = obj.get("Body")
        try:
            if body is None:
                raise StageInvalid("artifact-metadata-invalid")
            if (obj.get("VersionId") != params["composite_version"]
                    or obj.get("DeleteMarker") is True):
                raise StageInvalid("artifact-version-mismatch")
            size = obj.get("ContentLength")
            if (type(size) is not int or size != params["composite_bytes"]
                    or not 0 < size <= self.limits.compressed):
                raise StageInvalid("artifact-size-mismatch")
            if (obj.get("ContentType") != "application/zip"
                    or obj.get("ServerSideEncryption") != "AES256"):
                raise StageInvalid("artifact-metadata-invalid")
            try:
                raw = body.read(size + 1)
            except Exception:
                # Body.read() transport failure (timeout/reset): the
                # artifact was never shown invalid -- pending, never
                # an escaping exception or a definitive receipt.
                raise StageUnavailable("artifact-unavailable") from None
            if type(raw) is not bytes:
                raise StageUnavailable("artifact-unavailable")
            if len(raw) < size:
                # Short EOF: transport ended early; ContentLength
                # still advertises the full pinned object. Pending,
                # not an integrity mismatch over unseen bytes.
                raise StageUnavailable("artifact-unavailable")
            if len(raw) > size:
                raise StageInvalid("artifact-size-mismatch")
            digest = hashlib.sha256(raw).hexdigest()
            if (digest != params["composite_digest"]
                    or obj.get("ChecksumSHA256")
                    != base64.b64encode(hashlib.sha256(raw).digest()).decode("ascii")):
                raise StageInvalid("artifact-integrity-mismatch")
            return raw
        finally:
            if body is not None:
                try:
                    body.close()
                except Exception:
                    pass

    # -- archive -----------------------------------------------------------

    def _unpack(self, raw, params, started):
        try:
            archive = zipfile.ZipFile(io.BytesIO(raw))
        except (zipfile.BadZipFile, OSError):
            raise StageBlocked("archive-invalid") from None
        with archive:
            infos = archive.infolist()
            if not infos or len(infos) > self.limits.files:
                raise StageBlocked("archive-quota-exceeded")
            self._check_members(infos)
            incoming = Path(tempfile.mkdtemp(prefix=".incoming-host-",
                                            dir=self.releases_root))
            try:
                os.chmod(incoming, 0o700)
                entries, manifest_raw = self._extract(archive, infos, incoming,
                                                      started)
                self._harden(incoming)
                manifest = self._manifest(entries, manifest_raw, params)
            except BaseException:
                _remove_tree(incoming)
                raise
        return incoming, manifest_raw, manifest

    def _check_members(self, infos):
        names, folded, total = set(), set(), 0
        for info in infos:
            name = info.filename
            if (not isinstance(name, str) or info.orig_filename != name
                    or info.is_dir() or name.endswith("/") or "\\" in name
                    or "\x00" in name or name.startswith("/")
                    or len(name) > 4096
                    or not all(MEMBER.fullmatch(part) for part in name.split("/"))):
                raise StageBlocked("archive-name-invalid")
            if name in names or name.lower() in folded:
                raise StageBlocked("archive-duplicate")
            names.add(name)
            folded.add(name.lower())
            mode = info.external_attr >> 16
            kind = stat.S_IFMT(mode)
            if (kind not in (0, stat.S_IFREG) or info.flag_bits & 0x1
                    or info.compress_type not in (zipfile.ZIP_STORED,
                                                  zipfile.ZIP_DEFLATED)):
                raise StageBlocked("archive-unsafe-member")
            if not 0 <= info.file_size <= self.limits.expanded:
                raise StageBlocked("archive-quota-exceeded")
            total += info.file_size
            if total > self.limits.expanded:
                raise StageBlocked("archive-quota-exceeded")
        for name in names:
            parts = name.split("/")
            if any("/".join(parts[:index]) in names for index in range(1, len(parts))):
                raise StageBlocked("archive-duplicate")
        if MANIFEST not in names:
            raise StageBlocked("manifest-invalid")

    def _extract(self, archive, infos, incoming, started):
        entries = []
        manifest_raw = None
        expanded = 0
        for info in infos:
            self._check(started)
            target = incoming / info.filename
            target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            hasher = hashlib.sha256()
            written = 0
            try:
                source = archive.open(info)
            except (zipfile.BadZipFile, RuntimeError, NotImplementedError):
                raise StageBlocked("archive-invalid") from None
            with source:
                descriptor = os.open(
                    target, os.O_WRONLY | os.O_CREAT | os.O_EXCL
                    | getattr(os, "O_NOFOLLOW", 0), 0o600)
                with os.fdopen(descriptor, "wb") as stream:
                    while True:
                        try:
                            chunk = source.read(CHUNK)
                        except (zipfile.BadZipFile, zlib.error, EOFError,
                                RuntimeError, NotImplementedError):
                            raise StageBlocked("archive-invalid") from None
                        if not chunk:
                            break
                        self._check(started)
                        written += len(chunk)
                        expanded += len(chunk)
                        if (written > info.file_size
                                or expanded > self.limits.expanded):
                            raise StageBlocked("archive-quota-exceeded")
                        hasher.update(chunk)
                        stream.write(chunk)
                    stream.flush()
                    os.fsync(stream.fileno())
            if written != info.file_size:
                raise StageBlocked("archive-invalid")
            os.chmod(target, 0o444)
            if info.filename == MANIFEST:
                if written > MAX_MANIFEST:
                    raise StageBlocked("manifest-invalid")
                manifest_raw = target.read_bytes()
            else:
                entries.append({"path": info.filename, "bytes": written,
                                "sha256": hasher.hexdigest()})
        return entries, manifest_raw

    def _harden(self, incoming):
        directories = [path for path in incoming.rglob("*") if path.is_dir()]
        for path in sorted(directories, key=lambda item: len(item.parts),
                           reverse=True) + [incoming]:
            path.chmod(0o555)
            self.fsync_dir(str(path))

    def _manifest(self, entries, manifest_raw, params):
        if manifest_raw is None or len(manifest_raw) > MAX_MANIFEST:
            raise StageBlocked("manifest-invalid")
        try:
            valid, canonical = _composite()
            manifest = valid(envelope.json_object(manifest_raw))
        except StageBlocked:
            raise
        except Exception:
            raise StageBlocked("manifest-invalid") from None
        if hashlib.sha256(manifest_raw).hexdigest() != params["manifest_digest"]:
            raise StageBlocked("manifest-digest-mismatch")
        if manifest["source_commit"] != params["sha"]:
            raise StageBlocked("source-commit-mismatch")
        if manifest["bpr_artifact_sha256"] != params["bpr_artifact_digest"]:
            raise StageBlocked("bpr-pin-mismatch")
        auxiliary = _auxiliary_pin()
        if manifest["auxiliary_manifest_sha256"] != auxiliary:
            raise StageBlocked("auxiliary-manifest-mismatch")
        derived = {
            "schema": manifest["schema"], "source_commit": params["sha"],
            "bpr_artifact_sha256": params["bpr_artifact_digest"],
            "auxiliary_manifest_sha256": auxiliary,
            "files": sorted(entries, key=lambda row: row["path"]),
        }
        if canonical(derived) != manifest_raw:
            raise StageBlocked("manifest-derived-mismatch")
        return manifest

    # -- release selection and promotion -----------------------------------

    def _candidates(self, sha):
        try:
            entries = list(self.releases_root.iterdir())
        except OSError:
            raise StageFailed("stage-failed") from None
        return sorted(path for path in entries
                      if path.name.startswith(sha + "-")
                      and not path.is_symlink() and path.is_dir())

    def _purge_stale_incoming(self, keep):
        """Remove interrupted ``.incoming-host-*`` leftovers under the lock.

        Only staging directories created by this executor are removed, never
        a promoted release; the current incoming tree is kept. Old releases
        are retained: retention/reconciliation of promoted releases is an
        operator/installer decision, not staging's.
        """
        removed = False
        try:
            entries = list(self.releases_root.iterdir())
        except OSError:
            return
        for path in entries:
            if (path.name.startswith(".incoming-host-") and path != Path(keep)
                    and not path.is_symlink() and path.is_dir()):
                _remove_tree(path)
                removed = removed or not path.exists()
        if removed:
            try:
                self.fsync_dir(str(self.releases_root))
            except Exception:
                pass

    def _promote(self, incoming, params, manifest_raw, manifest, started):
        sha, digest = params["sha"], params["manifest_digest"]
        name = sha + "-" + digest
        final = self.releases_root / name
        self._purge_stale_incoming(incoming)
        candidates = self._candidates(sha)
        if len(candidates) > 1:
            raise StageBlocked("release-selection-ambiguous")
        if candidates:
            if candidates[0].name != name:
                raise StageBlocked("release-pin-conflict")
            self._verify_release(final, digest)
            self._verify_tree(final, manifest, manifest_raw, started)
            # Verified destination already present: this call mutated
            # nothing -- honest idempotence, not a new effect.
            return final, PROMOTION_NO_MUTATION
        self._check(started)
        self._verify_tree(incoming, manifest, manifest_raw, started)
        # The rename is serialized by the shared operations lock (the
        # installer cooperates on the same lock); re-check the destination
        # immediately before renaming so no replacement can slip in.
        if final.exists() or final.is_symlink():
            raise StageBlocked("release-pin-conflict")
        try:
            incoming.rename(final)
        except OSError:
            # The atomic rename did not happen: provably no mutation.
            raise StageFailed("promotion-failed",
                              promotion=PROMOTION_NO_MUTATION) from None
        # From here on the release directory exists under its final
        # name whether or not the remaining confirmations succeed:
        # every failure is mutation-unconfirmed, never no-mutation.
        try:
            self.fsync_dir(str(self.releases_root))
        except Exception:
            raise StageFailed(
                "promotion-failed",
                promotion=PROMOTION_MUTATION_UNCONFIRMED) from None
        try:
            self._verify_release(final, digest)
            remaining = self._candidates(sha)
            if len(remaining) != 1 or remaining[0] != final:
                raise StageBlocked("release-selection-ambiguous")
        except StageError as exc:
            if getattr(exc, "promotion", None) is None:
                exc.promotion = PROMOTION_MUTATION_UNCONFIRMED
            raise
        return final, PROMOTION_MUTATION_CONFIRMED

    def _verify_release(self, path, expected):
        try:
            result = self.verify_runtime(path)
        except Exception:
            raise StageBlocked("release-verify-failed") from None
        if type(result) is not dict or result.get("manifest_sha256") != expected:
            raise StageBlocked("release-verify-failed")

    def _verify_tree(self, root, manifest, manifest_raw, started=None):
        expected = {row["path"]: row for row in manifest["files"]}
        if len(expected) != len(manifest["files"]):
            raise StageBlocked("manifest-invalid")
        seen = set()
        try:
            paths = [root, *root.rglob("*")]
            for path in paths:
                if started is not None:
                    self._check(started)
                info = path.lstat()
                relative = path.relative_to(root)
                if os.name == "posix" and info.st_uid != os.geteuid():
                    raise StageBlocked("release-tree-mismatch")
                if stat.S_ISDIR(info.st_mode):
                    if os.name == "posix" and stat.S_IMODE(info.st_mode) != 0o555:
                        raise StageBlocked("release-tree-mismatch")
                    continue
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise StageBlocked("release-tree-mismatch")
                if os.name == "posix" and stat.S_IMODE(info.st_mode) != 0o444:
                    raise StageBlocked("release-tree-mismatch")
                name = relative.as_posix()
                if name == MANIFEST:
                    if hashlib.sha256(path.read_bytes()).hexdigest() != \
                            hashlib.sha256(manifest_raw).hexdigest():
                        raise StageBlocked("release-tree-mismatch")
                    continue
                row = expected.get(name)
                if row is None or info.st_size != row["bytes"]:
                    raise StageBlocked("release-tree-mismatch")
                hasher = hashlib.sha256()
                with path.open("rb") as stream:
                    while True:
                        chunk = stream.read(CHUNK)
                        if not chunk:
                            break
                        if started is not None:
                            self._check(started)
                        hasher.update(chunk)
                if hasher.hexdigest() != row["sha256"]:
                    raise StageBlocked("release-tree-mismatch")
                seen.add(name)
        except StageBlocked:
            raise
        except OSError:
            raise StageBlocked("release-tree-mismatch") from None
        if seen != set(expected):
            raise StageBlocked("release-tree-mismatch")

    # -- accreditation -----------------------------------------------------

    def _accredit(self, params, policy, predecessor, final, manifest,
                  operations):
        try:
            now = self.utcnow()
            value = now.isoformat() if isinstance(now, dt.datetime) else now
            staged_at = envelope._stamp(value, "staged-at").isoformat()
        except ValueError:
            raise StageFailed("stage-failed") from None
        row = {
            "schema": ACCREDITATION_SCHEMA,
            "operation_id": params["operation_id"],
            "correlation_id": params["correlation_id"],
            "sha": params["sha"],
            "release_name": final.name,
            "release_digest": params["manifest_digest"],
            "composite": {"digest": params["composite_digest"],
                          "version_id": params["composite_version"],
                          "bytes": params["composite_bytes"]},
            "bpr": {"ci_run_id": params["ci_run_id"],
                    "ci_run_attempt": params["ci_run_attempt"],
                    "run_id": params["bpr_run_id"],
                    "run_attempt": params["bpr_run_attempt"],
                    "artifact_id": params["bpr_artifact_id"],
                    "artifact_sha256": params["bpr_artifact_digest"]},
            "migration_policy": {"sha256": params["migration_policy_digest"],
                                 "policy": policy},
            "executor_package_sha256": params["executor_package_digest"],
            "predecessor": predecessor,
            "file_count": len(manifest["files"]),
            "content_bytes": sum(row["bytes"] for row in manifest["files"]),
            "staged_at": staged_at,
            "deployment_verified": False,
            "execution_authorized": False,
            "operations": operations,
        }
        try:
            return validate_accreditation(row)
        except ValueError:
            raise StageFailed("stage-failed") from None


def _normalized_posix_absolute(value):
    """Absolute POSIX path in normalized form: no ``//``, ``.``/``..``, no
    trailing slash, no backslash/NUL, and never the bare root."""
    if (not isinstance(value, str) or len(value) <= 1
            or not value.startswith("/") or "\\" in value or "\x00" in value
            or posixpath.normpath(value) != value):
        return False
    return all(part not in ("", ".", "..") for part in value[1:].split("/"))


def _pinned_executor_wrapper(entry):
    """The one reviewed destination outside the executor tree.

    ``host_agent_install`` executes exactly this wrapper path, so it is
    allowed only with its fixed source and executable mode; every other
    destination must stay under ``install_root``.
    """
    return (entry["destination"] == EXECUTOR_WRAPPER
            and entry["mode"] == "0755"
            and entry["source"] == EXECUTOR_WRAPPER_SOURCE)


def _valid_package(row):
    """Closed check of the control runtime package manifest pins.

    Every destination must be a normalized absolute POSIX path strictly
    under ``install_root`` and every mode must be one of the two reviewed
    package modes (``0644``/``0755``); anything else is unverified custody.
    """
    if (type(row) is not dict
            or set(row) != {"schema", "source_commit", "install_root", "files",
                            "total_bytes"}
            or row.get("schema") != EXECUTOR_PACKAGE_SCHEMA
            or not _sha40(row.get("source_commit"))
            or not _normalized_posix_absolute(row.get("install_root"))
            or type(row.get("files")) is not list or not row["files"]
            or type(row.get("total_bytes")) is not int or row["total_bytes"] < 0):
        return False
    install_root = row["install_root"]
    total = 0
    destinations = set()
    sources = set()
    for entry in row["files"]:
        if (type(entry) is not dict
                or set(entry) != {"bytes", "destination", "mode", "sha256", "source"}
                or not _normalized_posix_absolute(entry.get("destination"))
                or not (entry["destination"].startswith(install_root + "/")
                        or _pinned_executor_wrapper(entry))
                or entry["destination"] in destinations
                or not isinstance(entry.get("source"), str)
                or not SAFE_SOURCE.fullmatch(entry["source"])
                or entry["source"] in sources
                or not _hex(entry.get("sha256"))
                or entry.get("mode") not in ("0644", "0755")
                or type(entry.get("bytes")) is not int or entry["bytes"] < 0):
            return False
        destinations.add(entry["destination"])
        sources.add(entry["source"])
        total += entry["bytes"]
    return total == row["total_bytes"]
