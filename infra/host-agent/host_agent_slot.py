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
from dataclasses import dataclass

import host_agent_envelope as envelope

# Must match scripts/bakata_ops_targets.py; a test enforces it.
ACCOUNT = "765761474007"
REGION = "us-east-1"
BUCKET = "bakata-control-storage-packagebucket-e2v3ayi3y7c3"
PREFIX = "observability/host-agent/"

POLL_SECONDS = 120
POLL_JITTER = 15
BASE_BACKOFF = 15
MAX_BACKOFF = 900
ETAG = re.compile(r'"[0-9a-f]{32}"')


class SlotUnavailable(RuntimeError):
    """No trustworthy read; retry with backoff, never execute from cache."""


class SlotInvalid(ValueError):
    """Object exists but violates its contract; quarantine by version/hash."""

    def __init__(self, reason, *, version_id=None, sha256=None):
        super().__init__(reason)
        self.reason = reason
        self.version_id = version_id
        self.sha256 = sha256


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


def _read_body(obj, version_id, *, what):
    """Common bounded body read; caller owns closing.

    A transport failure raised by ``Body.read()`` itself (timeout,
    reset) becomes :class:`_BodyTransportError` so the caller can
    answer with its recoverable unavailable outcome: the object was
    never shown invalid, so nothing may be quarantined or consumed
    over a mid-read timeout.
    """
    body = obj.get("Body")
    size = obj.get("ContentLength")
    if (body is None or type(size) is not int or not 0 < size <= envelope.MAX_BYTES
            or obj.get("ContentType") != "application/json"
            or obj.get("ServerSideEncryption") != "AES256"
            or obj.get("DeleteMarker") is True):
        raise SlotInvalid("invalid-" + what + "-object", version_id=version_id)
    try:
        raw = body.read(envelope.MAX_BYTES + 1)
    except Exception:
        raise _BodyTransportError("body-read-transport") from None
    if type(raw) is bytes and len(raw) < size:
        # Premature EOF without an exception: the transport ended
        # early (ContentLength still advertises the full object), so
        # the object was never shown invalid -- recoverable, never
        # quarantined or consumed over a short body.
        raise _BodyTransportError("body-read-short")
    if (type(raw) is not bytes or len(raw) != size
            or obj.get("ChecksumSHA256") != envelope.checksum(raw)):
        # Carry the digest ONLY for a complete body whose length was
        # confirmed (``len(raw) == size`` with ``size`` read through a
        # ``MAX_BYTES + 1`` request, so EOF is accredited): only then
        # may a caller cotejar/quarantine by that digest. A discordant
        # length (excess over the advertised ContentLength, the short
        # case handled above as transport) never accredits a digest --
        # the invalid outcome stays pending with ``sha256=None``.
        digest = (envelope.digest(raw)
                  if type(raw) is bytes and len(raw) == size else None)
        raise SlotInvalid("invalid-" + what + "-integrity",
                          version_id=version_id, sha256=digest)
    return raw, envelope.digest(raw)


class SlotReader:
    """GET the one fixed slot key with owner, version and checksum checks."""

    def __init__(self, client, host_id, *, bucket=BUCKET, owner=ACCOUNT):
        self.client = client
        self.host_id = host_id
        self.key = slot_key(host_id)
        self.bucket = bucket
        self.owner = owner

    def read(self):
        try:
            obj = self.client.get_object(
                Bucket=self.bucket, Key=self.key, ExpectedBucketOwner=self.owner,
                ChecksumMode="ENABLED")
        except Exception:
            raise SlotUnavailable("slot-unavailable") from None
        body = obj.get("Body")
        version = obj.get("VersionId")
        try:
            if not isinstance(version, str) or version == "null" or not version:
                raise SlotInvalid("invalid-slot-version")
            raw, sha256 = _read_body(obj, version, what="slot")
            if not envelope._matches(obj.get("ETag"), ETAG):
                raise SlotInvalid("invalid-slot-etag", version_id=version, sha256=sha256)
        except _BodyTransportError:
            raise SlotUnavailable("slot-unavailable") from None
        except SlotInvalid:
            raise
        except Exception:
            raise SlotInvalid("invalid-slot-object", version_id=version) from None
        finally:
            if body is not None:
                _close_body(body)
        try:
            row = envelope.json_object(raw)
            if row.get("schema") == envelope.SLOT_SCHEMA:
                state = envelope.parse_slot_state(raw)
                if state["host_id"] != self.host_id:
                    raise SlotInvalid("foreign-host", version_id=version,
                                      sha256=sha256)
                return {"state": state["state"], "operation": None,
                        "version_id": version, "etag": obj["ETag"],
                        "sha256": sha256, "host_epoch": state["host_epoch"],
                        "sequence": state["sequence"]}
            operation = envelope.parse_operation(raw)
        except envelope.Invalid as exc:
            raise SlotInvalid(str(exc), version_id=version, sha256=sha256) from None
        return Delivery(operation=operation, version_id=version,
                        etag=obj["ETag"], sha256=sha256)


class ApprovalReader:
    """Read only the approval VersionId and SHA-256 pinned by the slot."""

    def __init__(self, client, host_id, *, bucket=BUCKET, owner=ACCOUNT):
        self.client = client
        self.host_id = host_id
        self.bucket = bucket
        self.owner = owner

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
            return envelope.parse_approval(raw, operation)
        except _BodyTransportError:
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


def poll_once(reader):
    """One GET; returns a closed outcome instead of raising transport errors."""
    try:
        delivery = reader.read()
    except SlotUnavailable as exc:
        return {"state": "unavailable", "reason": str(exc)}
    except SlotInvalid as exc:
        return {"state": "invalid", "reason": exc.reason,
                "version_id": exc.version_id, "sha256": exc.sha256}
    if isinstance(delivery, Delivery):
        return {"state": "ready", "delivery": delivery}
    # Idle/suspended outcomes carry the identity of the slot-state
    # document actually read: that recorded version/digest is the
    # evidence that the slot no longer holds a signaled delivery
    # (withdrawal by proven replacement), distinct from any bare
    # state name a legacy double might fabricate.
    return {"state": delivery["state"],
            "version_id": delivery.get("version_id"),
            "etag": delivery.get("etag"),
            "sha256": delivery.get("sha256"),
            "host_epoch": delivery.get("host_epoch"),
            "sequence": delivery.get("sequence"),
            "operation_id": None}


def run_poll(reader, process, *, cycles=1, sleeper=time.sleep, rand=random.uniform,
             stop=lambda: False, invalid=None, before_cycle=None):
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
                delay = backoff_delay(attempt, rand)
                attempt += 1
                if cycles is None or completed < cycles:
                    sleeper(delay)
                continue
        outcome = poll_once(reader)
        if outcome["state"] == "ready":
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
                # Propagate the quarantine result (BAJO-2): the cli
                # poll gate consumes the signal only when this is True.
                outcome["quarantined"] = bool(invalid(outcome))
            delay = backoff_delay(attempt, rand)
            attempt += 1
        if cycles is None or completed < cycles:
            sleeper(delay)
    return results
