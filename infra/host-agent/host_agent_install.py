"""Offline ``release.install`` executor for the pull-based Host Agent.

The operation consumes a release that ``release.stage`` already prepared and
accredited, fences its dispatch generation and invokes the one fixed privileged
installer ``/usr/local/sbin/bakata-prod-release <sha> <correlation_id>``. It
never builds a command, path, executable or URL from the envelope: the two
arguments are pins already validated by the closed envelope, and the
executable is this module's constant.

Reused primitives (no parallel reimplementation):

- the shared production operations lock, journal block, activation marker and
  fresh-backup verification: ``host_agent_stage.StageExecutor`` configured with
  the coordination paths of the read-only binding (itself reusing
  ``scripts/bakata_prod_release_executor.py``);
- staged-release selection, predecessor verification and full-tree
  verification: the same ``StageExecutor`` helpers used by ``release.stage``;
- strict JSON (duplicate-key rejection), versions and timestamps:
  ``host_agent_envelope``;
- single-use correlation custody: ``host_agent_state.LocalState``
  (``record_install_cid``/``read_install_cid``, create-only with file and
  directory fsync);
- the pull delivery, claim, entry mark and receipt: unchanged runtime.

Latch discipline: the host reads the Control dispatch latch at its fixed key,
requires it to name *this* correlation in an admittable phase, and only then
CASes the successor row with ``If-Match`` of the exact predecessor ETag. An
absent/unreadable latch is never treated as free, no unconditional write is
ever issued (there is no ``If-None-Match`` path for an install), and a lost CAS
burns the correlation deliberately (reconciliation required, no retry). The
broker supplies the narrowed install session, and Control owns closeout.

The binding ``infra/ops-control/prod-deploy-adapter-binding.json`` is read
only: it supplies the releases root and the coordination paths, which are
cross-checked for consistency and never written.

Nothing here talks to SSM: no SSM client is constructed, imported or called on
this path; the fixed installer owns the production transaction.
"""
import contextlib
import datetime as dt
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import re
import stat
import subprocess
import time

import host_agent_catalog as catalog
import host_agent_envelope as envelope
import host_agent_slot as slot
import host_agent_stage as stage
import host_agent_state as state_module

# The one fixed entrypoint reviewed for production installation. It is never
# assembled from the operation; the envelope only contributes the two pinned
# arguments (sha, correlation_id) that this constant's CLI validates.
EXECUTABLE = "/usr/local/sbin/bakata-prod-release"
DEFAULT_BINDING = (Path(__file__).resolve().parents[2]
                   / "infra" / "ops-control"
                   / "prod-deploy-adapter-binding.json")
BINDING_SCHEMA = "bakata-prod-deploy-adapter-binding-v1"
COORDINATION_FIELDS = frozenset((
    "shared_lock", "installation_marker", "backup_root", "release_root",
    "current_pointer", "journal", "owner"))
MAX_BINDING_BYTES = 1024 * 1024
MAX_OUTPUT_BYTES = 64 * 1024
MAX_INSTALL_SECONDS = 1800

INSTALLER_SCHEMA = "bakata-prod-release-cli-v1"
JOURNAL_SCHEMA = "bakata-prod-release-receipt-v1"

# Control dispatch latch: fixed key/schema mirroring
# ``infra/ops-control/release_dispatch_latch.py`` (a test cross-checks the
# constants and the transition map against that module so the contracts
# cannot drift). The host only ever reads the current row and CASes it to its
# successor; it never creates a generation and never touches history.
LATCH_KEY = "observability/releases/production/dispatch-latch.json"
LATCH_SCHEMA = "bakata-control-prod-dispatch-latch-v1"
LATCH_FIELDS = frozenset((
    "schema", "target", "correlation_id", "request_sha256", "generation",
    "nonce", "run_id", "run_attempt", "phase", "command_id", "updated_at",
    "execution_authorized"))
LATCH_SUCCESSORS = {
    "reserved": frozenset(("send-intent", "cancelled-before-send")),
    "send-intent": frozenset(("command-recorded", "reconciliation-required")),
    "command-recorded": frozenset(("reconciliation-required",)),
    "reconciliation-required": frozenset(),
    "cancelled-before-send": frozenset(),
}
# Pull consumes only an intent: command-recorded belongs to the SSM lane.
LATCH_ADMISSIBLE = frozenset(("send-intent",))
# The only successor a host writes: it fences this generation for
# reconciliation and never declares success (closeout stays Control-side).
LATCH_SUCCESSOR = "reconciliation-required"
COMMAND = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
LATCH_STATES = frozenset(LATCH_SUCCESSORS)
INSTALLER_STATES = frozenset(("succeeded",))

ACCREDITATION_SCHEMA = "bakata-host-agent-installation-accreditation-v1"

# Enumerated, sanitized reasons; no raw installer output is ever carried.
BLOCKED_REASONS = frozenset((
    "activation-unverified", "backup-unverified", "binding-changed",
    "binding-executable-mismatch", "binding-host-mismatch", "binding-invalid",
    "binding-unavailable", "correlation-already-consumed",
    "executor-package-custody", "executor-package-digest-mismatch",
    "executor-package-invalid",
    "install-blocked", "install-unavailable",
    "installation-marker-present", "journal-blocked",
    "latch-approval-mismatch", "latch-busy", "latch-changed", "latch-invalid",
    "latch-mismatch",
    "latch-reconciliation-required", "latch-unavailable",
    "local-custody-failed", "operation-id-mismatch", "operation-mismatch",
    "migration-policy-custody", "migration-policy-digest-mismatch",
    "migration-policy-unverified",
    "operations-changed", "operations-lock-busy",
    "operations-lock-unavailable", "parameters-invalid",
    "predecessor-changed", "predecessor-unverified",
    "reconciliation-unverified",
    "release-pin-conflict", "release-selection-ambiguous",
    "release-verify-failed", "releases-root-unverified"))
FAILED_REASONS = frozenset((
    "install-failed", "install-timeout", "installation-current-mismatch",
    "installation-journal-mismatch", "installation-outcome-mismatch",
    "installer-output-invalid"))

# Prepare-phase classification (before the claim/entry mark): unavailable
# stays pending without consumption, invalid quarantines. Anything not listed
# defaults to pending in the runtime, never to a consumed quarantine.
PREPARE_UNAVAILABLE_REASONS = frozenset((
    "activation-unverified", "backup-unverified", "binding-unavailable",
    "install-unavailable", "journal-blocked", "latch-unavailable", "operations-lock-busy",
    "operations-lock-unavailable", "predecessor-unverified",
    "releases-root-unverified"))
PREPARE_INVALID_REASONS = frozenset((
    "correlation-already-consumed", "latch-approval-mismatch",
    "executor-package-digest-mismatch", "executor-package-invalid",
    "migration-policy-digest-mismatch", "migration-policy-unverified",
    "operation-id-mismatch", "operation-mismatch", "parameters-invalid", "release-pin-conflict",
    "release-selection-ambiguous", "release-verify-failed"))


class InstallBlocked(stage.StageBlocked):
    """A contract gate refused the install; the fixed installer never ran."""

    def __init__(self, reason, *, executed=False):
        super().__init__(reason)
        self.executed = executed


class InstallFailed(stage.StageFailed):
    """The fixed installer ran but its outcome could not be sealed as success."""

    def __init__(self, reason, *, executed=True, reconciliation=None):
        super().__init__(reason)
        self.executed = executed
        # Local-only diagnostic of the best-effort journal reconciliation that
        # followed the failure; it never changes the sealed outcome.
        self.reconciliation = reconciliation


class LatchBlocked(RuntimeError):
    """Sanitized latch refusal; the caller maps it to a closed reason."""


class LatchUnavailable(LatchBlocked):
    """The latch could not be read; absence is never inferred."""


class LatchInvalid(LatchBlocked):
    """The latch object is not a valid claim."""


class LatchBusy(LatchBlocked):
    """The latch is in a phase that cannot be consumed by a host."""


class LatchReconciliation(LatchBlocked):
    """CAS lost or ambiguous: reconciliation required, never a retry."""


def _utcnow():
    return dt.datetime.now(dt.timezone.utc)


def _stamp(now):
    if not isinstance(now, dt.datetime) or now.tzinfo is None:
        raise ValueError("invalid-clock")
    return now.astimezone(dt.timezone.utc).isoformat()


def _hex(value):
    return envelope._matches(value, envelope.HEX64)


def _positive(value):
    return type(value) is int and value > 0


def _etag(value):
    return isinstance(value, str) and slot.ETAG.fullmatch(value) is not None


def _version(value):
    try:
        return envelope.opaque_version(value)
    except envelope.Invalid:
        raise LatchInvalid("latch-invalid") from None


# ---------------------------------------------------------------------------
# Binding (read-only)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Binding:
    raw_sha256: str
    row: dict
    coordination: dict


def _safe_absolute(value):
    if (not isinstance(value, str) or not value or "\x00" in value
            or os.path.normpath(value) != value):
        return False
    return Path(value).is_absolute()


def _binding_row(raw, host_id):
    try:
        row = envelope.json_object(raw)
    except envelope.Invalid:
        raise InstallBlocked("binding-invalid") from None
    if type(row) is not dict or row.get("schema") != BINDING_SCHEMA:
        raise InstallBlocked("binding-invalid")
    if row.get("logical_instance") != host_id:
        raise InstallBlocked("binding-host-mismatch")
    if (row.get("account") != slot.ACCOUNT or row.get("region") != slot.REGION
            or row.get("environment") != "production"):
        raise InstallBlocked("binding-invalid")
    document = row.get("document")
    if type(document) is not dict:
        raise InstallBlocked("binding-invalid")
    executable = document.get("executable")
    if executable != EXECUTABLE:
        raise InstallBlocked("binding-executable-mismatch")
    coordination = row.get("coordination")
    if type(coordination) is not dict or set(coordination) != COORDINATION_FIELDS:
        raise InstallBlocked("binding-invalid")
    paths = {}
    for name in ("shared_lock", "installation_marker", "backup_root",
                 "release_root", "current_pointer", "journal"):
        if not _safe_absolute(coordination.get(name)):
            raise InstallBlocked("binding-invalid")
        paths[name] = Path(coordination[name])
    if (paths["release_root"].parent != paths["current_pointer"].parent
            or paths["journal"].parent != paths["installation_marker"].parent
            or len({str(path) for path in paths.values()}) != len(paths)):
        raise InstallBlocked("binding-invalid")
    return row, paths


def _read_binding(path):
    path = Path(path)
    try:
        if path.is_symlink():
            raise OSError("symlink")
        info = path.lstat()
    except OSError:
        raise InstallBlocked("binding-unavailable") from None
    if not os.path.isfile(path):
        raise InstallBlocked("binding-invalid")
    try:
        descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except OSError:
        raise InstallBlocked("binding-unavailable") from None
    try:
        with os.fdopen(descriptor, "rb") as stream:
            current = os.fstat(stream.fileno())
            if (current.st_ino, current.st_dev, current.st_size) != (
                    info.st_ino, info.st_dev, info.st_size):
                raise InstallBlocked("binding-changed")
            raw = stream.read(MAX_BINDING_BYTES + 1)
    except InstallBlocked:
        raise
    except OSError:
        raise InstallBlocked("binding-unavailable") from None
    if len(raw) > MAX_BINDING_BYTES:
        raise InstallBlocked("binding-invalid")
    return raw


# ---------------------------------------------------------------------------
# Dispatch latch (Control S3 object; fixed key, exact predecessor CAS)
# ---------------------------------------------------------------------------

def _validate_latch(row):
    if (type(row) is not dict or set(row) != LATCH_FIELDS
            or row.get("schema") != LATCH_SCHEMA
            or row.get("target") != "production"
            or row.get("execution_authorized") is not False
            or not all(_hex(row.get(name)) for name in (
                "correlation_id", "request_sha256", "nonce"))
            or not all(_positive(row.get(name)) for name in (
                "generation", "run_id", "run_attempt"))
            or row.get("phase") not in LATCH_STATES):
        raise LatchInvalid("latch-invalid")
    phase, command = row["phase"], row["command_id"]
    if ((phase == "command-recorded"
         and (not isinstance(command, str)
              or COMMAND.fullmatch(command) is None))
            or (phase in ("reserved", "send-intent", "cancelled-before-send")
                and command is not None)
            or (phase == "reconciliation-required" and command is not None
                and (not isinstance(command, str)
                     or COMMAND.fullmatch(command) is None))):
        raise LatchInvalid("latch-invalid")
    try:
        parsed = dt.datetime.fromisoformat(row["updated_at"])
        if parsed.tzinfo is None or parsed.astimezone(
                dt.timezone.utc).isoformat() != row["updated_at"]:
            raise ValueError("noncanonical")
    except (TypeError, ValueError, OverflowError):
        raise LatchInvalid("latch-invalid") from None
    return row


class ReleaseLatch:
    """Minimal exact-CAS adapter for the fixed Control dispatch latch.

    ``read`` returns the current claim (row, ETag, VersionId) after full object
    validation; ``advance_successor`` writes exactly one successor row with
    ``If-Match`` of that ETag. There is deliberately no create path and no
    retry: an absent latch, a lost CAS or an ambiguous acknowledgement is a
    refusal that requires reconciliation.
    """

    def __init__(self, client, *, bucket=slot.BUCKET, owner=slot.ACCOUNT):
        self.client = client
        self.bucket = bucket
        self.owner = owner

    def read(self):
        body = None
        try:
            obj = self.client.get_object(
                Bucket=self.bucket, Key=LATCH_KEY,
                ExpectedBucketOwner=self.owner, ChecksumMode="ENABLED")
            body = obj.get("Body")
            size = obj.get("ContentLength")
            etag = obj.get("ETag")
            version = _version(obj.get("VersionId"))
            if (body is None or type(size) is not int
                    or not 0 < size <= envelope.MAX_BYTES
                    or not _etag(etag)
                    or obj.get("ContentType") != "application/json"
                    or obj.get("ServerSideEncryption") != "AES256"
                    or obj.get("DeleteMarker") is True):
                raise LatchInvalid("latch-invalid")
            raw = body.read(envelope.MAX_BYTES + 1)
            if (type(raw) is not bytes or len(raw) != size
                    or obj.get("ChecksumSHA256") != envelope.checksum(raw)):
                raise LatchInvalid("latch-invalid")
            row = _validate_latch(envelope.json_object(raw))
            if envelope.canonical(row) != raw:
                raise LatchInvalid("latch-invalid")
            return {"row": row, "etag": etag, "version_id": version}
        except LatchBlocked:
            raise
        except Exception:
            # NoSuchKey/AccessDenied/transport: absence is never inferred and
            # the latch is never bootstrapped by the host.
            raise LatchUnavailable("latch-unavailable") from None
        finally:
            if body is not None:
                try:
                    body.close()
                except Exception:
                    pass

    def advance_successor(self, claim, *, now):
        if type(claim) is not dict or set(claim) != {
                "row", "etag", "version_id"}:
            raise LatchInvalid("latch-invalid")
        row = _validate_latch(claim["row"])
        if not _etag(claim.get("etag")):
            raise LatchInvalid("latch-invalid")
        _version(claim.get("version_id"))
        if row["phase"] not in LATCH_ADMISSIBLE:
            raise LatchBusy("latch-busy")
        stamp = _stamp(now)
        if dt.datetime.fromisoformat(stamp) < dt.datetime.fromisoformat(
                row["updated_at"]):
            raise LatchInvalid("latch-clock-regressed")
        successor = dict(row, phase=LATCH_SUCCESSOR, updated_at=stamp)
        _validate_latch(successor)
        raw = envelope.canonical(successor)
        checksum = envelope.checksum(raw)
        try:
            result = self.client.put_object(
                Bucket=self.bucket, Key=LATCH_KEY, Body=raw,
                ExpectedBucketOwner=self.owner, ContentType="application/json",
                ServerSideEncryption="AES256", ChecksumAlgorithm="SHA256",
                ChecksumSHA256=checksum,
                # The exact predecessor ETag: never If-None-Match and never
                # an unconditional write for an existing latch generation.
                IfMatch=claim["etag"])
        except Exception:
            raise LatchReconciliation(
                "latch-reconciliation-required") from None
        if type(result) is not dict:
            raise LatchReconciliation("latch-reconciliation-required")
        etag = result.get("ETag")
        try:
            version = _version(result.get("VersionId"))
        except LatchInvalid:
            raise LatchReconciliation(
                "latch-reconciliation-required") from None
        if (result.get("ChecksumSHA256") != checksum
                or result.get("ServerSideEncryption") != "AES256"
                or not _etag(etag)
                or etag == claim["etag"]
                or version == claim["version_id"]):
            raise LatchReconciliation("latch-reconciliation-required")
        return {"row": successor, "etag": etag, "version_id": version}


# ---------------------------------------------------------------------------
# Install executor
# ---------------------------------------------------------------------------

@dataclass
class PreparedInstall:
    operation: dict
    params: dict
    binding_sha256: str
    custody: object
    release: Path
    predecessor: dict
    operations: dict
    latch_claim: dict
    started: float


@dataclass(frozen=True)
class Installed:
    accreditation: dict


def _fixed_runner(argv, timeout):
    """The only process launch: fixed argv list, no shell, bounded output.

    The fixed wrapper's SSM receipt publisher must see no SSM context on the
    pull path. No environment values come from the operation.
    """
    return subprocess.run(
        argv, shell=False, check=False, stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout,
        close_fds=True, env={key: value for key, value in os.environ.items()
                             if not key.startswith("SSM_")})


def _check_executable(path, owner_uid):
    """Require a root-custodied executable before consuming the intent."""
    try:
        info = path.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != owner_uid
                or info.st_mode & 0o022 or not info.st_mode & stat.S_IXUSR):
            raise InstallBlocked("install-unavailable")
        for parent in path.parents:
            info = parent.lstat()
            if (not stat.S_ISDIR(info.st_mode) or info.st_uid != owner_uid
                    or info.st_mode & 0o022):
                raise InstallBlocked("install-unavailable")
        if not os.access(path, os.X_OK):
            raise InstallBlocked("install-unavailable")
    except (OSError, AttributeError):
        raise InstallBlocked("install-unavailable") from None


# Journal states that an interrupted installer leaves mid-transaction and that
# ``bakata_prod_release_executor.recover`` knows how to roll back. A journal
# already in ``reconciliation-required`` is *not* in this set: ``recover()``
# only rewrites it unchanged, so the Host refuses instead of pretending.
RECONCILABLE_JOURNAL_STATES = frozenset(("switching", "verifying"))


def _pointer(path):
    """Observe the current pointer: (absent|link|invalid, target or None)."""
    path = Path(path)
    try:
        if path.is_symlink():
            return "link", str(Path(os.readlink(path)))
        if path.exists():
            return "invalid", None
    except OSError:
        return "invalid", None
    return "absent", None


def _same_path(left, right):
    if not isinstance(left, str) or not isinstance(right, (str, Path)):
        return False
    if os.path.normpath(left) == os.path.normpath(str(right)):
        return True
    try:
        return Path(left).resolve() == Path(right).resolve()
    except (OSError, RuntimeError):
        return False


class InstallExecutor:
    """One fixed privileged install after the pull claim is durably owned."""

    def __init__(self, client, host_id, *, state, binding_path=DEFAULT_BINDING,
                 latch=None, runner=None, timeout=MAX_INSTALL_SECONDS,
                 policy_root=stage.DEFAULT_POLICY_ROOT,
                 executor_package=stage.EXECUTOR_PACKAGE,
                 verify_runtime=None, disk_free=None, monotonic=time.monotonic,
                 utcnow=_utcnow, fsync_dir=None, read_current=None,
                 custody_uid=0, operations_lock=None, journal_block=None,
                 activation_state=None, verify_backup=None,
                 activation_path=stage.ACTIVATION, recover=None, pointer=None,
                 runtime_apply=None, smoke=None, auto_reconcile=True):
        if not envelope._matches(host_id, envelope.HOST_ID):
            raise ValueError("invalid-host-id")
        if type(timeout) is not int or not 0 < timeout <= MAX_INSTALL_SECONDS:
            raise ValueError("invalid-timeout")
        self.client = client
        self.host_id = host_id
        self.state = state
        self.binding_path = Path(binding_path)
        self._latch_override = latch
        self.policy_root = Path(policy_root)
        self.executor_package = Path(executor_package)
        self.runner = runner or _fixed_runner
        self.timeout = timeout
        self.monotonic = monotonic
        self.utcnow = utcnow
        self._verify_runtime = verify_runtime
        self._disk_free = disk_free
        self._fsync_dir = fsync_dir
        self._read_current = read_current
        self._custody_uid = custody_uid
        self._operations_lock = operations_lock
        self._journal_block = journal_block
        self._activation_state = activation_state
        self._verify_backup = verify_backup
        self.activation_path = Path(activation_path)
        # Reconciliation seams (never chosen by an operation payload). The
        # Host ships no runtime adapter: without ``runtime_apply``/``smoke`` a
        # runtime-required journal is refused as undeterminable.
        self._recover = recover
        self._pointer = pointer or _pointer
        self._recover_runtime_apply = runtime_apply
        self._recover_smoke = smoke
        self.auto_reconcile = bool(auto_reconcile)

    @property
    def latch(self):
        if self._latch_override is not None:
            return self._latch_override
        return ReleaseLatch(self.client) if self.client is not None else None

    # -- entry -------------------------------------------------------------

    def _operation(self, operation):
        if (type(operation) is not dict
                or operation.get("type") != catalog.RELEASE_INSTALL
                or operation.get("host_id") != self.host_id):
            raise InstallBlocked("operation-mismatch")
        try:
            params = envelope.parameters(
                catalog.RELEASE_INSTALL, operation.get("parameters"))
        except envelope.Invalid:
            raise InstallBlocked("parameters-invalid") from None
        if params["operation_id"] != operation.get("operation_id"):
            raise InstallBlocked("operation-id-mismatch")
        if operation.get("parameters_sha256") != hashlib.sha256(
                envelope.canonical(params)).hexdigest():
            raise InstallBlocked("parameters-invalid")
        return params

    def _binding(self):
        raw = _read_binding(self.binding_path)
        row, coordination = _binding_row(raw, self.host_id)
        return Binding(raw_sha256=hashlib.sha256(raw).hexdigest(),
                       row=row, coordination=coordination)

    def _custody(self, binding):
        coordination = binding.coordination
        return stage.StageExecutor(
            self.client, self.host_id,
            releases_root=coordination["release_root"],
            current=coordination["current_pointer"],
            policy_root=self.policy_root, executor_package=self.executor_package,
            journal_path=coordination["journal"],
            operations_lock_path=coordination["shared_lock"],
            backups_root=coordination["backup_root"],
            activation_path=self.activation_path,
            verify_runtime=self._verify_runtime,
            disk_free=self._disk_free,
            monotonic=self.monotonic, utcnow=self.utcnow,
            fsync_dir=self._fsync_dir, read_current=self._read_current,
            custody_uid=self._custody_uid,
            operations_lock=self._operations_lock,
            journal_block=self._journal_block,
            activation_state=self._activation_state,
            verify_backup=self._verify_backup)

    def _prepare_failure(self, exc):
        reason = str(exc)
        if reason not in BLOCKED_REASONS:
            reason = "install-blocked"
        return InstallBlocked(reason)

    def prepare(self, operation, *, approval):
        """Read-only gates before the claim: binding, release, custody, latch.

        Nothing is consumed here. Every gate is repeated under the lock in
        :meth:`promote`, which must also see the exact same snapshot; a
        transient refusal therefore never burns the claim or the correlation.
        """
        params = self._operation(operation)
        started = self.monotonic()
        try:
            binding = self._binding()
            custody = self._custody(binding)
            try:
                consumed = self.state.read_install_cid(
                    params["correlation_id"])
            except state_module.StateError:
                raise InstallBlocked("local-custody-failed") from None
            if consumed is not None:
                raise InstallBlocked("correlation-already-consumed")
            custody._root()
            release = self._staged(custody, params)
            predecessor = custody._predecessor()
            with custody._operations_guard():
                self._marker(binding)
                operations = custody._operations_snapshot()
                self._verify_local_pins(custody, params)
                latch_claim = self._latch_claim(params)
                latch_row = latch_claim["row"]
                # DispatchLatch.reserve commits the canonical reservation
                # digest in request_sha256; v1 exposes no other reserve pin.
                if approval.get("install") != {
                        "latch_generation": latch_row["generation"],
                        "latch_nonce": latch_row["nonce"],
                        "reserve_pins": [latch_row["request_sha256"]]}:
                    raise InstallBlocked("latch-approval-mismatch")
            return PreparedInstall(
                operation=operation, params=params,
                binding_sha256=binding.raw_sha256, custody=custody,
                release=release, predecessor=predecessor,
                operations=operations, latch_claim=latch_claim,
                started=started)
        except InstallBlocked:
            raise
        except stage.StageError as exc:
            raise self._prepare_failure(exc) from None

    def promote(self, prepared):
        """Consume the CID, CAS the latch successor and run the installer.

        The operations lock is held only for the durable gates and the two
        admissions: the fixed installer takes the same lock itself, so the
        invocation happens after it is released. A crash or a lost CAS after
        the CID record burns the correlation on purpose (reconciliation
        required); a completed invocation is always reported with
        ``executed`` True/None, never False.
        """
        if not isinstance(prepared, PreparedInstall):
            raise InstallBlocked("operation-mismatch")
        params = prepared.params
        successor = None
        operations = None
        try:
            binding = self._binding()
            if binding.raw_sha256 != prepared.binding_sha256:
                raise InstallBlocked("binding-changed")
            custody = prepared.custody
            with custody._operations_guard():
                self._marker(binding)
                operations = custody._operations_snapshot()
                if operations != prepared.operations:
                    raise InstallBlocked("operations-changed")
                self._verify_staged(custody, prepared.release, params)
                predecessor = custody._predecessor()
                if predecessor != prepared.predecessor:
                    raise InstallBlocked("predecessor-changed")
                self._verify_local_pins(custody, params)
                claim = self._latch_claim(params)
                if claim != prepared.latch_claim:
                    raise InstallBlocked("latch-changed")
                correlation_id = params["correlation_id"]
                try:
                    consumed = self.state.read_install_cid(correlation_id)
                except state_module.StateError:
                    raise InstallBlocked("local-custody-failed") from None
                if consumed is not None:
                    raise InstallBlocked("correlation-already-consumed")
                try:
                    self.state.record_install_cid(
                        correlation_id, params["operation_id"],
                        _stamp(self.utcnow()))
                except state_module.AlreadyConsumed:
                    raise InstallBlocked(
                        "correlation-already-consumed") from None
                except state_module.StateError:
                    raise InstallBlocked("local-custody-failed") from None
                try:
                    successor = self.latch.advance_successor(
                        claim, now=self.utcnow())
                except LatchBusy:
                    raise InstallBlocked("latch-busy") from None
                except LatchInvalid:
                    raise InstallBlocked("latch-invalid") from None
                except LatchBlocked:
                    raise InstallBlocked(
                        "latch-reconciliation-required") from None
        except InstallBlocked:
            raise
        except stage.StageError as exc:
            raise self._prepare_failure(exc) from None
        return self._invoke(prepared, successor, operations)

    # -- gates -------------------------------------------------------------

    def _verify_local_pins(self, custody, params):
        custody._policy(params)
        custody._executor_package(params)
        _check_executable(Path(EXECUTABLE), self._custody_uid)

    def _marker(self, binding):
        marker = binding.coordination["installation_marker"]
        if marker.exists() or marker.is_symlink():
            raise InstallBlocked("installation-marker-present")

    def _staged(self, custody, params):
        try:
            candidates = custody._candidates(params["sha"])
        except stage.StageError:
            raise InstallBlocked("releases-root-unverified") from None
        if len(candidates) != 1:
            raise InstallBlocked("release-selection-ambiguous")
        release = candidates[0]
        if release.name != params["sha"] + "-" + params["manifest_digest"]:
            raise InstallBlocked("release-pin-conflict")
        custody._verify_release(release, params["manifest_digest"])
        return release

    def _verify_staged(self, custody, release, params):
        custody._root()
        if not release.is_dir() or release.is_symlink():
            raise InstallBlocked("release-pin-conflict")
        if release.name != params["sha"] + "-" + params["manifest_digest"]:
            raise InstallBlocked("release-pin-conflict")
        custody._verify_release(release, params["manifest_digest"])

    def _latch_claim(self, params):
        latch = self.latch
        if latch is None:
            raise InstallBlocked("latch-unavailable")
        try:
            claim = latch.read()
        except LatchInvalid:
            raise InstallBlocked("latch-invalid") from None
        except LatchBlocked:
            raise InstallBlocked("latch-unavailable") from None
        if type(claim) is not dict or set(claim) != {
                "row", "etag", "version_id"}:
            raise InstallBlocked("latch-invalid")
        try:
            row = _validate_latch(claim["row"])
        except LatchInvalid:
            raise InstallBlocked("latch-invalid") from None
        if not _etag(claim.get("etag")):
            raise InstallBlocked("latch-invalid")
        try:
            envelope.opaque_version(claim.get("version_id"))
        except envelope.Invalid:
            raise InstallBlocked("latch-invalid") from None
        if row["correlation_id"] != params["correlation_id"]:
            raise InstallBlocked("latch-mismatch")
        if row["phase"] not in LATCH_ADMISSIBLE:
            raise InstallBlocked("latch-busy")
        return claim

    # -- fixed invocation --------------------------------------------------

    def _invoke(self, prepared, successor, operations):
        params = prepared.params
        argv = [EXECUTABLE, params["sha"], params["correlation_id"]]
        try:
            result = self.runner(argv, self.timeout)
        except subprocess.TimeoutExpired:
            # The installer may have mutated: never seal a False. The child
            # is already killed, so a mid-transaction journal is abandoned.
            raise InstallFailed(
                "install-timeout", executed=None,
                reconciliation=self._reconcile_after(prepared)) from None
        except OSError:
            # Preflight passed, but the latch is already fenced. The caller
            # must reconcile this generation even if exec failed to start.
            raise InstallBlocked("latch-reconciliation-required") from None
        returncode = getattr(result, "returncode", None)
        if type(returncode) is not int:
            raise InstallFailed(
                "installer-output-invalid", executed=None,
                reconciliation=self._reconcile_after(prepared))
        journal = self._journal_state(prepared.custody)
        if returncode != 0:
            if journal == "succeeded":
                raise InstallFailed("installation-outcome-mismatch",
                                    executed=True)
            raise InstallFailed(
                "install-failed", executed=True,
                reconciliation=self._reconcile_after(prepared))
        if journal != "succeeded":
            raise InstallFailed(
                "installation-journal-mismatch", executed=True,
                reconciliation=self._reconcile_after(prepared))
        installer = self._installer_receipt(
            getattr(result, "stdout", b""), params)
        if self._current_release(prepared) != prepared.release.name:
            raise InstallFailed("installation-current-mismatch", executed=True)
        return Installed(self._accredit(
            prepared, successor, operations, installer))

    def _journal_state(self, custody):
        try:
            from bakata_prod_release_executor import read_journal
            row = read_journal(custody.journal_path)
        except Exception:
            return "invalid"
        if row is None:
            return "absent"
        value = row.get("state") if type(row) is dict else None
        if not isinstance(value, str) or not stage.JOURNAL_STATE.fullmatch(value):
            return "invalid"
        return value

    # -- reconciliation (journal/marker left by an interrupted install) ----

    def reconcile(self, *, expect_release=None):
        """Reconcile an abandoned install transaction; never re-installs.

        Reuses ``bakata_prod_release_executor.recover`` under the shared
        operations lock (the fixed installer holds the same lock for its whole
        transaction, so a marker or mid-transaction journal seen here is
        abandoned). It never invokes the installer, never reads or consumes a
        correlation, and never touches the dispatch latch: the CID stays
        burned and Control owns closeout.

        Fail-closed: the journal must be ``switching``/``verifying`` with a
        pointer that is exactly the journal's target or previous, and the
        post-state must be ``rolled-back`` with the pointer on ``previous``;
        any other state (``reconciliation-required`` included, which
        ``recover()`` cannot clear), a runtime transaction without a reviewed
        adapter, a marker without a journal, or any ambiguity raises
        ``InstallBlocked("reconciliation-unverified")`` and leaves the journal
        and marker blocking. Returns a closed, sanitized dict.
        """
        binding = self._binding()
        custody = self._custody(binding)
        try:
            with custody._operations_guard():
                return self._reconcile_locked(custody, binding, expect_release)
        except InstallBlocked:
            raise
        except stage.StageError as exc:
            raise self._prepare_failure(exc) from None
        except Exception:
            raise InstallBlocked("reconciliation-unverified") from None

    def _reconcile_after(self, prepared):
        """Best-effort reconciliation after this pull's own failed install.

        Only a journal this very release left mid-transaction is acted on; a
        refusal or any error is reported locally and never alters (or
        replaces) the failure that is sealed in the receipt.
        """
        if not self.auto_reconcile:
            return None
        try:
            if self._journal_state(prepared.custody) not in \
                    RECONCILABLE_JOURNAL_STATES:
                return None
            return self.reconcile(expect_release=prepared.release)
        except InstallBlocked as exc:
            return {"state": "blocked", "reason": str(exc)}
        except Exception:
            return {"state": "blocked", "reason": "reconciliation-unverified"}

    @staticmethod
    def _marker_kind(marker):
        try:
            if marker.is_symlink():
                return "invalid"
            if not marker.exists():
                return "absent"
            return "file" if marker.is_file() else "invalid"
        except OSError:
            return "invalid"

    def _remove_marker(self, marker):
        try:
            marker.unlink()
        except FileNotFoundError:
            return
        except OSError:
            raise InstallBlocked("reconciliation-unverified") from None
        try:
            (self._fsync_dir or stage._fsync_directory)(marker.parent)
        except OSError:
            raise InstallBlocked("reconciliation-unverified") from None

    def _pointer_matches(self, current, expected):
        kind, observed = self._pointer(current)
        if expected is None:
            return kind == "absent"
        return (kind == "link" and isinstance(expected, str)
                and observed == str(Path(expected)))

    def _reconcile_locked(self, custody, binding, expect_release):
        refused = InstallBlocked("reconciliation-unverified")
        try:
            import bakata_prod_release_executor as executor
        except Exception:
            raise refused from None
        recover_fn = self._recover or executor.recover
        marker = binding.coordination["installation_marker"]
        current = binding.coordination["current_pointer"]
        journal_path = custody.journal_path
        marker_kind = self._marker_kind(marker)
        if marker_kind == "invalid":
            raise refused
        try:
            row = executor.read_journal(journal_path)
        except Exception:
            raise refused from None
        if row is None:
            # A marker with no journal has no evidence to reconcile against.
            if marker_kind != "absent":
                raise refused
            return {"state": "clean", "journal": "absent", "marker": "absent"}
        if type(row) is not dict:
            raise refused
        name = row.get("state")
        target, previous = row.get("target"), row.get("previous")
        if name in ("succeeded", "rolled-back"):
            if marker_kind == "absent":
                return {"state": "clean", "journal": name, "marker": "absent"}
            # Settled journal with a stale marker: the installer cannot be
            # running (it holds this lock), but only drop the marker when the
            # pointer proves the journal's own outcome.
            if not self._pointer_matches(
                    current, target if name == "succeeded" else previous):
                raise refused
            self._remove_marker(marker)
            return {"state": "reconciled", "journal": name, "marker": "removed"}
        if name not in RECONCILABLE_JOURNAL_STATES or not isinstance(target, str):
            raise refused
        if expect_release is not None and not _same_path(target, expect_release):
            raise refused
        runtime = self._recover_runtime_apply
        if row.get("runtime_required") and runtime is None:
            raise refused
        kind, observed = self._pointer(current)
        determinable = (
            (kind == "link" and isinstance(previous, str)
             and observed in (target, str(Path(previous))))
            or (kind == "absent" and previous is None))
        if not determinable:
            raise refused
        options = {"current": Path(current), "journal": Path(journal_path),
                   "smoke": self._recover_smoke, "runtime_apply": runtime}
        if runtime is not None:
            # This method already holds the one real lock.
            options.update(lock_factory=contextlib.nullcontext, marker=marker)
        try:
            result = recover_fn(**options)
            after = executor.read_journal(journal_path)
        except Exception:
            raise refused from None
        if (type(result) is not dict or result.get("state") != "rolled-back"
                or type(after) is not dict or after.get("state") != "rolled-back"
                or not self._pointer_matches(current, previous)):
            raise refused
        self._remove_marker(marker)
        return {"state": "reconciled", "journal": "rolled-back",
                "scope": result.get("recovery_scope", "unverified"),
                "marker": "removed" if marker_kind != "absent" else "absent",
                "commercial_recovery_verified": False}

    def _installer_receipt(self, raw, params):
        if isinstance(raw, str):
            raw = raw.encode()
        if type(raw) is not bytes or not 0 < len(raw) <= MAX_OUTPUT_BYTES:
            raise InstallFailed("installer-output-invalid", executed=True)
        try:
            row = envelope.json_object(raw)
        except envelope.Invalid:
            raise InstallFailed("installer-output-invalid", executed=True) from None
        if (row.get("schema") != INSTALLER_SCHEMA
                or row.get("state") not in INSTALLER_STATES
                or row.get("verified") is not True
                or row.get("sha") != params["sha"]
                or row.get("correlation_id") != params["correlation_id"]):
            raise InstallFailed("installer-output-invalid", executed=True)
        return {"schema": INSTALLER_SCHEMA, "state": "succeeded",
                "verified": True, "returncode": 0}

    def _current_release(self, prepared):
        try:
            target = Path(prepared.custody.read_current())
        except Exception:
            raise InstallFailed("installation-current-mismatch",
                                executed=True) from None
        if target != prepared.release:
            raise InstallFailed("installation-current-mismatch",
                                executed=True)
        try:
            prepared.custody._verify_release(
                target, prepared.params["manifest_digest"])
        except stage.StageError:
            raise InstallFailed("installation-current-mismatch",
                                executed=True) from None
        return target.name

    # -- accreditation -----------------------------------------------------

    def _accredit(self, prepared, successor, operations, installer):
        params = prepared.params
        try:
            installed_at = _stamp(self.utcnow())
        except ValueError:
            raise InstallFailed("install-failed", executed=True) from None
        row = {
            "schema": ACCREDITATION_SCHEMA,
            "operation_id": params["operation_id"],
            "correlation_id": params["correlation_id"],
            "sha": params["sha"],
            "release_name": prepared.release.name,
            "release_digest": params["manifest_digest"],
            "predecessor": prepared.predecessor,
            "backup": operations["backup"],
            "operations": {
                "lock_path": operations["lock_path"],
                "lock_held": True,
                "journal_path": operations["journal_path"],
                "journal_state": "succeeded",
                "activation_path": operations["activation_path"],
                "activation_state": operations["activation_state"],
                "releases_root": operations["releases_root"],
                "installation_marker": "absent",
            },
            "latch": {
                "generation": successor["row"]["generation"],
                "phase_before": prepared.latch_claim["row"]["phase"],
                "phase_after": successor["row"]["phase"],
                "version_id_before": prepared.latch_claim["version_id"],
                "etag_before": prepared.latch_claim["etag"],
                "version_id_after": successor["version_id"],
                "etag_after": successor["etag"],
            },
            "installer": installer,
            "installed_at": installed_at,
            "deployment_verified": False,
            "execution_authorized": False,
        }
        try:
            return validate_accreditation(row)
        except ValueError:
            raise InstallFailed("install-failed", executed=True) from None


def validate_accreditation(row):
    """Closed installation accreditation: pins and hashes only, no raw output."""
    fields = frozenset((
        "schema", "operation_id", "correlation_id", "sha", "release_name",
        "release_digest", "predecessor", "backup", "operations", "latch",
        "installer", "installed_at", "deployment_verified",
        "execution_authorized"))
    if type(row) is not dict or set(row) != fields \
            or row.get("schema") != ACCREDITATION_SCHEMA:
        raise ValueError("invalid-accreditation")
    if not all(_hex(row.get(name)) for name in (
            "operation_id", "correlation_id", "release_digest")):
        raise ValueError("invalid-accreditation")
    if not envelope._matches(row.get("sha"), envelope.SHA40):
        raise ValueError("invalid-accreditation")
    if (not isinstance(row.get("release_name"), str)
            or not stage.RELEASE_NAME.fullmatch(row["release_name"])
            or row["release_name"] != row["sha"] + "-" + row["release_digest"]):
        raise ValueError("invalid-accreditation")
    predecessor = row.get("predecessor")
    if (type(predecessor) is not dict
            or set(predecessor) != {"release_name", "runtime_sha256"}
            or not isinstance(predecessor.get("release_name"), str)
            or not stage.RELEASE_NAME.fullmatch(predecessor["release_name"])
            or not _hex(predecessor.get("runtime_sha256"))):
        raise ValueError("invalid-accreditation")
    backup = row.get("backup")
    if (type(backup) is not dict
            or set(backup) != {"directory", "captured", "database_sha256",
                               "wordpress_sha256"}
            or not isinstance(backup.get("directory"), str)
            or not stage.BACKUP_ID.fullmatch(backup["directory"])
            or not _hex(backup.get("database_sha256"))
            or not _hex(backup.get("wordpress_sha256"))):
        raise ValueError("invalid-accreditation")
    envelope._stamp(backup.get("captured"), "backup-captured")
    operations = row.get("operations")
    if (type(operations) is not dict
            or set(operations) != {
                "lock_path", "lock_held", "journal_path", "journal_state",
                "activation_path", "activation_state", "releases_root",
                "installation_marker"}
            or operations.get("lock_held") is not True
            or operations.get("installation_marker") != "absent"
            or operations.get("journal_state") != "succeeded"
            or operations.get("activation_state") not in ("active", "pending")):
        raise ValueError("invalid-accreditation")
    for name in ("lock_path", "journal_path", "activation_path",
                 "releases_root"):
        value = operations.get(name)
        if (not isinstance(value, str) or not 0 < len(value) <= 1024
                or "\x00" in value):
            raise ValueError("invalid-accreditation")
    latch = row.get("latch")
    if (type(latch) is not dict
            or set(latch) != {
                "generation", "phase_before", "phase_after",
                "version_id_before", "etag_before",
                "version_id_after", "etag_after"}
            or not _positive(latch.get("generation"))
            or latch.get("phase_before") not in LATCH_ADMISSIBLE
            or latch.get("phase_after") != LATCH_SUCCESSOR
            or not _etag(latch.get("etag_before"))
            or not _etag(latch.get("etag_after"))
            or latch.get("etag_before") == latch.get("etag_after")):
        raise ValueError("invalid-accreditation")
    for name in ("version_id_before", "version_id_after"):
        try:
            envelope.opaque_version(latch.get(name))
        except envelope.Invalid:
            raise ValueError("invalid-accreditation") from None
    if latch["version_id_before"] == latch["version_id_after"]:
        raise ValueError("invalid-accreditation")
    installer = row.get("installer")
    if (type(installer) is not dict
            or set(installer) != {"schema", "state", "verified", "returncode"}
            or installer.get("schema") != INSTALLER_SCHEMA
            or installer.get("state") != "succeeded"
            or installer.get("verified") is not True
            or installer.get("returncode") != 0):
        raise ValueError("invalid-accreditation")
    envelope._stamp(row.get("installed_at"), "installed-at")
    if row.get("deployment_verified") is not False \
            or row.get("execution_authorized") is not False:
        raise ValueError("invalid-accreditation")
    return row
