"""Fixed-key slot reader and bounded poll cadence for the Host Agent.

The poller reads exactly one key derived from the provisioned host id. It never
lists a prefix, never assumes the execution role and never treats an error as
an empty slot: ``403``, ``404``, a missing checksum, clock loss or a
credential failure are unavailability. Only a complete, checksummed,
canonical object reaches the envelope parser
(``sol-host-agent-design.md`` §4.3).

Clients are injected; this module performs no credential acquisition and no
role assumption.
"""
import random
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from weakref import WeakKeyDictionary

import host_agent_envelope as envelope
import host_agent_owner_approval as owner_approval
import host_agent_target as host_target

# The production values must match scripts/bakata_ops_targets.py; a test
# enforces it. They come from host_agent_target, which yields exactly the
# production target unless an isolated sandbox is explicitly selected.
ACCOUNT = host_target.TARGET.account
REGION = host_target.TARGET.region
BUCKET = host_target.TARGET.bucket
PREFIX = "observability/host-agent/"

POLL_SECONDS = 120
POLL_JITTER = 15
BASE_BACKOFF = 15
MAX_BACKOFF = 900
CREDENTIAL_RETRY_CAP = 120
ETAG = re.compile(r'"[0-9a-f]{32}"')


class SlotUnavailable(RuntimeError):
    """No trustworthy read; retry with backoff, never execute from cache."""


class SlotInvalid(ValueError):
    """Object exists but violates its contract; quarantine by version/hash."""

    def __init__(self, reason, *, version_id=None, sha256=None, evidence=None):
        super().__init__(reason)
        self.reason = reason
        self.version_id = version_id
        self.sha256 = sha256
        self.evidence = evidence


class ApprovalInvalid(ValueError):
    """Pinned approval is mismatched or unverifiable; fail closed."""


class ApprovalUnavailable(RuntimeError):
    """Approval GET failed in transport; recoverable, never definitive.

    Kept distinct from :class:`ApprovalInvalid` so the runtime can
    leave the operation pending (no quarantine, no consumption)
    instead of sealing a definitive outcome over a timeout.
    """


@dataclass(frozen=True)
class Delivery:
    operation: dict
    version_id: str
    etag: str
    sha256: str
    evidence: object = field(default=None, repr=False, compare=False)


@dataclass(frozen=True)
class CompleteRead:
    state: str
    version_id: str
    sha256: str
    etag: str | None
    raw: bytes
    size: int


class _ReadSeal:
    pass


_READS = WeakKeyDictionary()


class _ReadOutcome(dict):
    def __init__(self, row, evidence):
        super().__init__(row)
        self.evidence = evidence


def _seal_read(state, version, etag, raw, size):
    seal = _ReadSeal()
    _READS[seal] = CompleteRead(state, version, envelope.digest(raw), etag, raw, size)
    return seal


def accredited_read(outcome):
    """The reader's proof of bytes/EOF plus all projections used by the gate."""
    if type(outcome) is not _ReadOutcome or type(outcome.evidence) is not _ReadSeal:
        return None
    read = _READS.get(outcome.evidence)
    if read is None or read.state != outcome.get("state"):
        return None
    if read.state == "ready":
        delivery = outcome.get("delivery")
        if not isinstance(delivery, Delivery) or delivery.evidence is not outcome.evidence:
            return None
        try:
            if envelope.canonical(delivery.operation) != read.raw:
                return None
        except (ValueError, TypeError):
            return None
        projection = delivery.version_id, delivery.sha256, delivery.etag
    else:
        projection = outcome.get("version_id"), outcome.get("sha256"), outcome.get("etag")
        if read.state in ("idle", "suspended"):
            state = envelope.parse_slot_state(read.raw)
            if any(outcome.get(name) != state[name] for name in ("host_epoch", "sequence")):
                return None
            if outcome.get("operation_id") is not None:
                return None
    if projection != (read.version_id, read.sha256, read.etag):
        return None
    return read


def accredited_delivery(delivery):
    return accredited_read(_ReadOutcome({"state": "ready", "delivery": delivery},
                                       delivery.evidence))


def slot_key(host_id):
    if not envelope._matches(host_id, envelope.HOST_ID):
        raise ValueError("invalid-host-id")
    return PREFIX + host_id + "/slot.json"


def approval_key(host_id, operation_id):
    if not envelope._matches(host_id, envelope.HOST_ID):
        raise ValueError("invalid-host-id")
    if not envelope._matches(operation_id, envelope.HEX64):
        raise ValueError("invalid-operation-id")
    return PREFIX + host_id + "/approvals/" + operation_id + ".json"


def claim_key(host_id, operation_id):
    if not envelope._matches(host_id, envelope.HOST_ID):
        raise ValueError("invalid-host-id")
    if not envelope._matches(operation_id, envelope.HEX64):
        raise ValueError("invalid-operation-id")
    return PREFIX + host_id + "/claims/" + operation_id + ".json"


def receipt_key(host_id, operation_id):
    if not envelope._matches(host_id, envelope.HOST_ID):
        raise ValueError("invalid-host-id")
    if not envelope._matches(operation_id, envelope.HEX64):
        raise ValueError("invalid-operation-id")
    return PREFIX + host_id + "/receipts/" + operation_id + ".json"


def artifact_key(host_id, digest):
    """The one published package object for this host, addressed by content.

    The key template is local; the payload only supplies a pinned 64-hex digest.
    """
    if not envelope._matches(host_id, envelope.HOST_ID):
        raise ValueError("invalid-host-id")
    if not envelope._matches(digest, envelope.HEX64):
        raise ValueError("invalid-artifact-digest")
    return PREFIX + host_id + "/artifacts/" + digest + ".zip"


def _error_code(exc):
    response = getattr(exc, "response", None)
    if type(response) is not dict:
        return None
    error = response.get("Error")
    return error.get("Code") if type(error) is dict else None


class _BodyTransportError(RuntimeError):
    """``Body.read()`` failed in transport (timeout/reset mid-read).

    Kept private: callers map it to their recoverable
    ``*Unavailable`` outcome, never to Invalid. Only content or
    integrity failures that ``_read_body`` can check definitively
    (size bound, type, checksum) stay ``SlotInvalid``.
    """


def _close_body(body):
    try:
        body.close()
    except Exception:
        pass


def _deadline_expired(deadline, monotonic):
    if deadline is None:
        return False
    if monotonic is None:
        monotonic = time.monotonic
    return monotonic() >= deadline


def _read_exact(obj, *, deadline=None, monotonic=None):
    """Read exactly ContentLength and then prove EOF on the same stream.

    When ``deadline`` is provided (absolute monotonic deadline) every
    fragment and the EOF probe are bounded: a body delivered in small
    fragments cannot extend the operation past the deadline. The caller
    closes the body on any failure.
    """
    body = obj.get("Body")
    size = obj.get("ContentLength")
    if (body is None or type(size) is not int or not 0 < size <= envelope.MAX_BYTES
            or obj.get("DeleteMarker", False) is not False):
        raise _BodyTransportError("body-length-or-kind-unaccredited")
    if _deadline_expired(deadline, monotonic):
        raise _BodyTransportError("body-deadline-exceeded")
    chunks = bytearray()
    try:
        while len(chunks) < size:
            remaining = size - len(chunks)
            chunk = body.read(remaining)
            if _deadline_expired(deadline, monotonic):
                raise _BodyTransportError("body-deadline-exceeded")
            if type(chunk) is not bytes or not 0 < len(chunk) <= remaining:
                raise _BodyTransportError("body-length-discordant")
            chunks.extend(chunk)
        if _deadline_expired(deadline, monotonic):
            raise _BodyTransportError("body-deadline-exceeded")
        tail = body.read(1)
        if _deadline_expired(deadline, monotonic):
            raise _BodyTransportError("body-deadline-exceeded")
        if type(tail) is not bytes or tail:
            raise _BodyTransportError("body-eof-unaccredited")
    except _BodyTransportError:
        raise
    except Exception:
        raise _BodyTransportError("body-read-transport") from None
    return bytes(chunks)


def _content_valid(obj, raw):
    return (obj.get("ContentType") == "application/json"
            and obj.get("ServerSideEncryption") == "AES256"
            and obj.get("ChecksumSHA256") == envelope.checksum(raw))


def _read_body(obj, version_id, *, what):
    size = obj.get("ContentLength")
    if (type(size) is not int or not 0 < size <= envelope.MAX_BYTES
            or obj.get("ContentType") != "application/json"
            or obj.get("ServerSideEncryption") != "AES256"
            or obj.get("DeleteMarker", False) is not False):
        raise SlotInvalid("invalid-" + what + "-object", version_id=version_id)
    raw = _read_exact(obj)
    if not _content_valid(obj, raw):
        raise SlotInvalid("invalid-" + what + "-integrity",
                          version_id=version_id, sha256=envelope.digest(raw))
    return raw, envelope.digest(raw)


class SlotReader:
    """GET the one fixed slot key with owner, version and checksum checks."""

    def __init__(self, client, host_id, *, bucket=BUCKET, owner=ACCOUNT,
                 deadline=None, monotonic=None):
        self.client = client
        self.host_id = host_id
        self.key = slot_key(host_id)
        self.bucket = bucket
        self.owner = owner
        self.deadline = deadline
        self.monotonic = monotonic

    def read(self):
        if _deadline_expired(self.deadline, self.monotonic):
            raise SlotUnavailable("slot-unavailable")
        try:
            obj = self.client.get_object(
                Bucket=self.bucket, Key=self.key, ExpectedBucketOwner=self.owner,
                ChecksumMode="ENABLED")
        except Exception:
            raise SlotUnavailable("slot-unavailable") from None
        if _deadline_expired(self.deadline, self.monotonic):
            body = obj.get("Body") if type(obj) is dict else None
            if body is not None:
                _close_body(body)
            raise SlotUnavailable("slot-unavailable")
        if type(obj) is not dict:
            raise SlotUnavailable("slot-unavailable")
        body = obj.get("Body")
        version = obj.get("VersionId")
        try:
            envelope.opaque_version(version)
            raw = _read_exact(obj, deadline=self.deadline,
                              monotonic=self.monotonic)
        except _BodyTransportError:
            raise SlotUnavailable("slot-unavailable") from None
        except envelope.Invalid:
            raise SlotInvalid("invalid-slot-version") from None
        finally:
            if body is not None:
                _close_body(body)
        sha256 = envelope.digest(raw)
        raw_etag = obj.get("ETag")
        etag = raw_etag if envelope._matches(raw_etag, ETAG) else None

        def proof(state):
            return _seal_read(state, version, etag, raw, obj["ContentLength"])

        def invalid(reason):
            return SlotInvalid(reason, version_id=version, sha256=sha256,
                               evidence=proof("invalid"))

        if not _content_valid(obj, raw):
            raise invalid("invalid-slot-integrity")
        if etag is None:
            raise invalid("invalid-slot-etag")
        try:
            row = envelope.json_object(raw)
            if row.get("schema") == envelope.SLOT_SCHEMA:
                state = envelope.parse_slot_state(raw)
                if state["host_id"] != self.host_id:
                    raise invalid("foreign-host")
                return _ReadOutcome(
                    {"state": state["state"], "operation": None,
                     "version_id": version, "etag": etag, "sha256": sha256,
                     "host_epoch": state["host_epoch"], "sequence": state["sequence"]},
                    proof(state["state"]))
            operation = envelope.parse_operation(raw)
        except envelope.Invalid as exc:
            raise invalid(str(exc)) from None
        return Delivery(operation=operation, version_id=version,
                         etag=etag, sha256=sha256, evidence=proof("ready"))


class ApprovalReader:
    """Verify the approval pinned by the slot and signed by its owner."""

    def __init__(self, client, host_id, *, bucket=BUCKET, owner=ACCOUNT,
                 load_owner_keys=None, now=None):
        self.client = client
        self.host_id = host_id
        self.bucket = bucket
        self.owner = owner
        self.load_owner_keys = load_owner_keys
        self.now = now if now is not None else lambda: datetime.now(timezone.utc)

    def read(self, operation):
        pin = operation["approval"]
        key = approval_key(self.host_id, operation["operation_id"])
        try:
            obj = self.client.get_object(
                Bucket=self.bucket, Key=key, VersionId=pin["version_id"],
                ExpectedBucketOwner=self.owner, ChecksumMode="ENABLED")
        except Exception:
            raise ApprovalUnavailable("approval-unavailable") from None
        body = obj.get("Body")
        try:
            if (obj.get("VersionId") != pin["version_id"]
                    or obj.get("DeleteMarker") is True):
                raise ApprovalInvalid("approval-version-mismatch")
            raw, sha256 = _read_body(obj, pin["version_id"], what="approval")
            if sha256 != pin["sha256"]:
                raise ApprovalInvalid("approval-digest-mismatch")
            return owner_approval.verify(
                raw, operation, destination="s3://" + self.bucket + "/" + key,
                load_keys=self.load_owner_keys or owner_approval.load_registry,
                now=self.now)
        except (_BodyTransportError, owner_approval.RegistryUnavailable):
            raise ApprovalUnavailable("approval-unavailable") from None
        except ApprovalInvalid:
            raise
        except Exception:
            raise ApprovalInvalid("approval-invalid") from None
        finally:
            if body is not None:
                _close_body(body)


def poll_interval(rand=random.uniform):
    """120 s +/- 15 s, including startup jitter."""
    return rand(POLL_SECONDS - POLL_JITTER, POLL_SECONDS + POLL_JITTER)


def backoff_delay(attempt, rand=random.uniform):
    """15, 30, 60, 120 ... capped at 900 s, jittered in [half, full]."""
    if type(attempt) is not int or attempt < 0:
        raise ValueError("invalid-attempt")
    step = min(MAX_BACKOFF, BASE_BACKOFF * (2 ** min(attempt, 6)))
    return rand(step / 2, step)


def credential_backoff_delay(attempt, rand=random.uniform):
    """Backoff for a failed credential renewal (H-1): never above 120 s.

    A broker-managed session lives 900 s and the broker only reissues
    inside its 120 s margin or after expiry; a 900 s wait after a failed
    renewal would leave the poller blind for a whole session lifetime.
    The generic ``backoff_delay`` curve is unchanged for every other
    failure; only credential-renewal failures use this bounded curve.
    """
    return min(backoff_delay(attempt, rand), CREDENTIAL_RETRY_CAP)


def poll_once(reader):
    """One GET; returns a closed outcome instead of raising transport errors."""
    try:
        delivery = reader.read()
    except SlotUnavailable as exc:
        return {"state": "unavailable", "reason": str(exc)}
    except SlotInvalid as exc:
        read = _READS.get(exc.evidence) if type(exc.evidence) is _ReadSeal else None
        return _ReadOutcome({"state": "invalid", "reason": exc.reason,
                             "version_id": exc.version_id, "sha256": exc.sha256,
                             "etag": read.etag if read else None}, exc.evidence)
    if isinstance(delivery, Delivery):
        return _ReadOutcome({"state": "ready", "delivery": delivery}, delivery.evidence)
    # Idle/suspended outcomes carry the identity of the slot-state
    # document actually read: that recorded version/digest is the
    # evidence that the slot no longer holds a signaled delivery
    # (withdrawal by proven replacement), distinct from any bare
    # state name a legacy double might fabricate.
    if not isinstance(delivery, dict) or delivery.get("state") not in ("idle", "suspended"):
        return {"state": "unavailable", "reason": "slot-unavailable"}
    return _ReadOutcome({"state": delivery["state"],
            "version_id": delivery.get("version_id"),
            "etag": delivery.get("etag"),
            "sha256": delivery.get("sha256"),
            "host_epoch": delivery.get("host_epoch"),
            "sequence": delivery.get("sequence"),
            "operation_id": None}, getattr(delivery, "evidence", None))


def run_poll(reader, process, *, cycles=1, sleeper=time.sleep, rand=random.uniform,
             stop=lambda: False, invalid=None, before_cycle=None, adjudicate=None):
    """Bounded or endless poll loop; back off on errors, interval on success.

    ``cycles=None`` runs until ``stop()`` (used by the systemd service).
    ``invalid`` receives the closed invalid-slot outcome for quarantine.
    ``before_cycle`` (the CLI's credential renewal for ``run``) runs
    before each read so a long-running unit swaps in rotated
    credentials instead of reusing an expired session; its failure is
    an ``unavailable`` cycle with backoff and no slot read that cycle.
    """
    attempt = 0
    results = []
    completed = 0
    while cycles is None or completed < cycles:
        if stop():
            break
        completed += 1
        if before_cycle is not None:
            try:
                before_cycle()
            except Exception:
                results.append({"state": "unavailable",
                                "reason": "credentials-unavailable"})
                delay = credential_backoff_delay(attempt, rand)
                attempt += 1
                if cycles is None or completed < cycles:
                    sleeper(delay)
                continue
        outcome = poll_once(reader)
        if adjudicate is not None:
            result = adjudicate(outcome)
            results.append(result)
            if result["state"] in ("blocked", "busy", "unavailable", "invalid"):
                delay = backoff_delay(attempt, rand)
                attempt += 1
            else:
                attempt = 0
                delay = poll_interval(rand)
        elif outcome["state"] == "ready":
            attempt = 0
            result = process(outcome["delivery"])
            results.append(result)
            delay = poll_interval(rand)
        elif outcome["state"] in ("idle", "suspended"):
            attempt = 0
            results.append(outcome)
            delay = poll_interval(rand)
        else:
            results.append(outcome)
            if outcome["state"] == "invalid" and invalid is not None:
                # Manual poll diagnostics; signal handling uses adjudicate.
                outcome["quarantined"] = bool(invalid(outcome))
            delay = backoff_delay(attempt, rand)
            attempt += 1
        if cycles is None or completed < cycles:
            sleeper(delay)
    return results
