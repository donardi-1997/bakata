"""Control consumer for host-pull terminal records (offline candidate).

Implements the ``bakata-control-pull-dispatch-closeout-v1`` contract of
``infra/host-agent/README.md`` and the minimal rollback release that lets
Control free a pull generation whose install did not end ``succeeded`` and
verified. It never invokes SSM, never fabricates ``command_id``/managed node/
document fields and never authorizes execution (``execution_authorized`` is
always ``false``). Nothing here runs: it is exercised by offline tests and
documented in ``docs/host-pull-closeout-and-recovery.md``.

Two terminal outcomes share the one create-only closeout key of a latch
generation (``dispatch-closeout/<cid>.json``), so they can never coexist and
the existing SSM closeout reader still rejects both by schema:

* ``bakata-control-pull-dispatch-closeout-v1`` (``succeeded-verified``);
* ``bakata-control-pull-dispatch-rollback-release-v1`` (``rollback-released``):
  the generation did not close as a verified success (failed/blocked/absent
  Host receipt, or a ``succeeded`` receipt whose deployment turned out
  degraded). It carries two independent Ed25519 human approvals over the exact
  record and pins the *one* successor request allowed to reserve the next
  generation. It grants a rollback reservation, not an execution.

``PullDispatchLatch`` is the only reader that understands these schemas. It
subclasses ``DispatchLatch`` so the ordinary ``reserve`` path (which already
requires a closeout of the predecessor generation) can succeed for a pull
generation without synthesizing SSM identity.
"""
import datetime as dt
import hashlib
import re

import release_dispatch_latch as latch
import release_dual_approval as dual
import release_host_pull as host_pull
import release_receipt_admission as admission
import release_receipt_transport as transport
import release_request_api as requests

SCHEMA = "bakata-control-pull-dispatch-closeout-v1"
ROLLBACK_SCHEMA = "bakata-control-pull-dispatch-rollback-release-v1"
PULL_SCHEMAS = frozenset((SCHEMA, ROLLBACK_SCHEMA))
TRANSPORT = "host-pull"
OUTCOME = "succeeded-verified"
ROLLBACK_OUTCOME = "rollback-released"
FIELDS = frozenset((
    "schema", "transport", "correlation_id", "generation", "operation_id",
    "latch_version_id", "latch_etag", "latch_sha256", "receipt_version",
    "receipt_sha256", "outcome", "closed_at", "execution_authorized"))
ROLLBACK_FIELDS = frozenset((
    "schema", "transport", "correlation_id", "generation", "operation_id",
    "latch_version_id", "latch_etag", "latch_sha256", "receipt_state",
    "receipt_version", "receipt_sha256", "rollback_reason",
    "host_recovery_sha256", "successor_correlation_id",
    "successor_request_sha256", "outcome", "owner_approval",
    "verifier_approval", "closed_at", "execution_authorized"))
ROLLBACK_APPROVAL_FIELDS = frozenset(("owner_approval", "verifier_approval"))
# receipt_state -> the only coherent rollback_reason.
ROLLBACK_REASONS = {"failed": "install-failed", "blocked": "install-blocked",
                    "succeeded": "post-install-degraded",
                    "absent": "receipt-absent"}
PURPOSE_ROLLBACK_OWNER = "pull-rollback-release-owner"
PURPOSE_ROLLBACK_VERIFIER = "pull-rollback-release-verifier"
# Independent observer of the post-install evidence (role ``observer`` of
# ``release_dual_approval``): a pinned person/key other than the install owner.
PURPOSE_EVIDENCE_OBSERVER = "pull-closeout-evidence-observer"
HOST_RECOVERY_FIELDS = frozenset((
    "schema", "correlation_id", "operation_id", "host_id", "journal_state",
    "installation_marker", "current_release", "observed_at", "observer"))
HOST_RECOVERY_SCHEMA = "bakata-control-pull-host-recovery-evidence-v1"
# Host-side journal states a human may attest after recovering the journal and
# marker (``bakata_prod_release_executor``: ``rolled-back``/``succeeded`` are
# its terminal states, ``clean`` is an absent journal). ``switching``,
# ``verifying`` and ``reconciliation-required`` stay blocking: ``recover()``
# never clears the last one, so reaching a terminal state needs the manual
# procedure of ``docs/host-pull-closeout-and-recovery.md``.
HOST_RECOVERY_JOURNAL = ("clean", "rolled-back", "succeeded")
# Mirror of ``host_agent_claim.FIELDS`` (a test cross-checks the producer).
CLAIM_FIELDS = frozenset((
    "schema", "operation_id", "nonce", "host_id", "host_epoch", "sequence",
    "type", "parameters_sha256", "slot_version_id", "slot_etag", "slot_sha256",
    "approval_version_id", "approval_sha256", "claimed_at", "not_before",
    "claim_before", "execution_deadline", "claimed_by"))
CLAIM_SCHEMA = "bakata-host-agent-claim-v1"
CLAIM_KEY = "/claims/"
# Reserve lanes that exist only for SSM generations; a pull terminal record
# never combines with them.
LANES = ("recovery_pin", "recovery_dossier", "extraordinary_reservation",
         "extraordinary_dossier", "extraordinary_approval_verifier",
         "extraordinary_pinned_keys")
RECEIPT_STATES = ("succeeded", "failed", "blocked")
OBSERVER = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
JOURNAL_STATE = re.compile(r"[a-z0-9-]{1,64}")


class Blocked(RuntimeError):
    """Fail closed; the generation stays in reconciliation. Never retried."""


def _hex(value):
    return requests._matches(value, requests.CID)


def _stamp(now):
    if not isinstance(now, dt.datetime) or now.tzinfo is None:
        raise Blocked("closeout-invalid-clock")
    return now.astimezone(dt.timezone.utc).isoformat()


def _canonical_time(value):
    try:
        stamp = dt.datetime.fromisoformat(value)
        if stamp.tzinfo is None or stamp.astimezone(
                dt.timezone.utc).isoformat() != value:
            raise ValueError("noncanonical")
        return stamp
    except (TypeError, ValueError, OverflowError):
        raise Blocked("closeout-invalid") from None


def _pin_version(value):
    try:
        return latch._version(value)
    except latch.Blocked:
        raise Blocked("closeout-invalid") from None


def _sha(value):
    return hashlib.sha256(requests._canonical(value)).hexdigest()


# -- closed schemas -----------------------------------------------------------

def _common(row):
    if (row.get("transport") != TRANSPORT
            or row.get("execution_authorized") is not False
            or not _hex(row.get("correlation_id"))
            or not _hex(row.get("operation_id"))
            or not _hex(row.get("latch_sha256"))
            or not requests._positive(row.get("generation"))
            or not requests._matches(row.get("latch_etag"), latch.ETAG)):
        raise Blocked("closeout-invalid")
    _pin_version(row.get("latch_version_id"))
    _canonical_time(row.get("closed_at"))


def validate_closeout(row):
    """Closed success schema: no SSM field, no command_id, ever."""
    if (type(row) is not dict or set(row) != FIELDS
            or row.get("schema") != SCHEMA
            or row.get("outcome") != OUTCOME
            or not _hex(row.get("receipt_sha256"))):
        raise Blocked("closeout-invalid")
    _common(row)
    _pin_version(row.get("receipt_version"))
    return row


def rollback_payload(row):
    """Canonical payload both approvers sign: the record minus approvals."""
    if type(row) is not dict:
        raise Blocked("closeout-invalid")
    return {key: value for key, value in row.items()
            if key not in ROLLBACK_APPROVAL_FIELDS}


def validate_rollback_release(row):
    """Closed rollback-release schema (shape only; crypto in ``verify``)."""
    if (type(row) is not dict or set(row) != ROLLBACK_FIELDS
            or row.get("schema") != ROLLBACK_SCHEMA
            or row.get("outcome") != ROLLBACK_OUTCOME
            or row.get("receipt_state") not in ROLLBACK_REASONS
            or row.get("rollback_reason") != ROLLBACK_REASONS.get(
                row.get("receipt_state"))
            or not _hex(row.get("host_recovery_sha256"))
            or not _hex(row.get("successor_correlation_id"))
            or not _hex(row.get("successor_request_sha256"))
            or row.get("successor_correlation_id") == row.get("correlation_id")):
        raise Blocked("closeout-invalid")
    _common(row)
    if row["receipt_state"] == "absent":
        if row["receipt_version"] is not None or row["receipt_sha256"] is not None:
            raise Blocked("closeout-invalid")
    else:
        _pin_version(row.get("receipt_version"))
        if not _hex(row.get("receipt_sha256")):
            raise Blocked("closeout-invalid")
    for name in ROLLBACK_APPROVAL_FIELDS:
        if type(row.get(name)) is not dict or set(row[name]) != dual.APPROVAL_FIELDS:
            raise Blocked("closeout-invalid")
    return row


def validate_host_recovery(value, *, correlation_id, operation_id, host_id):
    """Closed human-attested evidence that the Host is clean again.

    The marker must be absent and the journal terminal and non-blocking; this
    is attested by two people (the digest is part of the signed record), never
    inferred by Control from the Host.
    """
    if (type(value) is not dict or set(value) != HOST_RECOVERY_FIELDS
            or value.get("schema") != HOST_RECOVERY_SCHEMA
            or value.get("correlation_id") != correlation_id
            or value.get("operation_id") != operation_id
            or value.get("host_id") != host_id
            or value.get("journal_state") not in HOST_RECOVERY_JOURNAL
            or value.get("installation_marker") != "absent"
            or not requests._matches(value.get("current_release"),
                                     admission.RELEASE_NAME)
            or not requests._matches(value.get("observer"), OBSERVER)):
        raise Blocked("host-recovery-invalid")
    _canonical_time(value.get("observed_at"))
    return value


# -- object helpers ---------------------------------------------------------------

def _object(client, key, version_id, sha256):
    """One pinned version read; ``None`` only for a definite absence."""
    try:
        row = transport.read_host_object(client, key, version_id)
    except ValueError:
        raise Blocked("pinned-object-unverified") from None
    if row is None:
        raise Blocked("pinned-object-absent")
    if sha256 is not None and row["sha256"] != sha256:
        raise Blocked("pinned-object-digest-mismatch")
    return row


def _json_object(raw):
    try:
        parsed = requests._json(raw.decode("utf-8"))
        if type(parsed) is not dict or requests._canonical(parsed) != raw:
            raise ValueError("noncanonical")
        return parsed
    except (UnicodeError, ValueError, RecursionError):
        raise Blocked("pinned-object-invalid") from None


def _claim(client, receipt, approval, approval_version):
    """The durable create-only claim this receipt repeats, version-pinned."""
    key = (transport.HOST_PREFIX + receipt["host_id"] + CLAIM_KEY
           + receipt["operation_id"] + ".json")
    row = _object(client, key, receipt["claim_version_id"],
                  receipt["claim_sha256"])
    claim = _json_object(row["raw"])
    if (set(claim) != CLAIM_FIELDS or claim.get("schema") != CLAIM_SCHEMA
            or claim["type"] != admission.RELEASE_INSTALL
            or claim["claimed_by"] != claim["host_id"]):
        raise Blocked("claim-invalid")
    for name in ("operation_id", "nonce", "host_id", "host_epoch", "sequence",
                 "slot_version_id", "slot_sha256", "approval_version_id",
                 "approval_sha256"):
        if claim[name] != receipt[name]:
            raise Blocked("claim-binding-mismatch")
    if (claim["approval_version_id"] != approval_version
            or claim["parameters_sha256"] != approval["parameters_sha256"]):
        raise Blocked("claim-binding-mismatch")
    return claim


def _approval_object(client, approval_obj, receipt):
    """Re-read the pinned approval and prove it is the one supplied."""
    key = transport.HOST_PREFIX + receipt["host_id"] + "/approvals/" \
        + receipt["operation_id"] + ".json"
    row = _object(client, key, approval_obj["version_id"], approval_obj["sha256"])
    if _json_object(row["raw"]) != approval_obj["row"]:
        raise Blocked("approval-pin-mismatch")
    return row


def _install_pins(approval_obj):
    try:
        return admission._install_pins(approval_obj["row"])
    except admission.ReceiptRejected:
        raise Blocked("install-pins-invalid") from None


def _reservation(store, plan, pin):
    if (type(pin) is not dict or set(pin) != {"version_id", "request_sha256"}):
        raise Blocked("reservation-pin-invalid")
    row = store.read_reservation(plan["correlation_id"],
                                 version_id=pin["version_id"],
                                 request_sha256=pin["request_sha256"])
    if (row["correlation_id"] != plan["correlation_id"]
            or row["sha"] != plan["sha"]
            or any(row[name] != plan[name] for name in requests.PINS[2:])):
        raise Blocked("reservation-plan-mismatch")
    return row


def _latch_row(claim, *, reservation, request_sha256, pins, phase):
    row = claim["row"]
    if (row["phase"] != phase or row["command_id"] is not None
            or row["correlation_id"] != reservation["correlation_id"]
            or row["request_sha256"] != request_sha256
            or row["generation"] != pins["latch_generation"]
            or row["nonce"] != pins["latch_nonce"]
            or pins["reserve_pins"] != [request_sha256]
            or row["execution_authorized"] is not False):
        raise Blocked("latch-binding-mismatch")
    return row


def _verify_latch(store, *, reservation, request_sha256, pins, before=None,
                  after=None, require_current=True):
    """Predecessor ``send-intent`` and successor ``reconciliation-required``.

    Both versions are read by exact ``VersionId`` (never the mutable current
    pointer), their ETags must equal the pins, they must describe one
    generation of the admitted reservation and, for a fresh closeout, the
    current latch must still be that successor.
    """
    successor = store.inspect_version(after["version_id"])
    if successor["etag"] != after["etag"]:
        raise Blocked("latch-binding-mismatch")
    after_row = _latch_row(successor, reservation=reservation,
                           request_sha256=request_sha256, pins=pins,
                           phase="reconciliation-required")
    if before is not None:
        predecessor = store.inspect_version(before["version_id"])
        if (predecessor["etag"] != before["etag"]
                or predecessor["version_id"] == successor["version_id"]):
            raise Blocked("latch-binding-mismatch")
        before_row = _latch_row(predecessor, reservation=reservation,
                                request_sha256=request_sha256, pins=pins,
                                phase="send-intent")
        if (before_row["nonce"] != after_row["nonce"]
                or before_row["run_id"] != after_row["run_id"]
                or before_row["run_attempt"] != after_row["run_attempt"]
                or _canonical_time(before_row["updated_at"])
                > _canonical_time(after_row["updated_at"])):
            raise Blocked("latch-binding-mismatch")
    if require_current:
        current = store.inspect()
        if current != successor:
            raise Blocked("latch-not-current-successor")
    return successor


def _receipt_row(client, host, reference, plan, approval_obj, operation_id, now):
    """Admit the pinned receipt (never writes) and return its parsed row."""
    try:
        projection = admission.admit(client, plan=plan, approval=approval_obj,
                                     host=host, reference=reference, now=now)
    except admission.AdmissionError as exc:
        raise Blocked("receipt-" + exc.code) from None
    if projection["receipt"]["state"] is None:
        raise Blocked("receipt-absent")
    outcome = transport.read_host_receipt(
        client, host_id=host["host_id"], operation_id=operation_id,
        version_id=reference["version_id"],
        receipt_sha256=reference["receipt_sha256"])
    if outcome["state"] != "verified":
        raise Blocked("receipt-unverified")
    try:
        row = admission.validate_receipt(_json_object(outcome["raw"]))
    except admission.ReceiptRejected as exc:
        raise Blocked("receipt-" + exc.code) from None
    if row["type"] != admission.RELEASE_INSTALL:
        raise Blocked("receipt-not-install")
    return row, projection


# -- the latch reader/releaser --------------------------------------------------

class PullDispatchLatch(latch.DispatchLatch):
    """``DispatchLatch`` that recognizes the pull terminal schemas.

    ``read_closeout`` re-validates the stored record and re-reads the exact
    latch successor version it pins; ``reserve`` then lets the unchanged base
    logic (``closed is not None`` + generation + ``command_id`` match) release
    the generation. A rollback release additionally pins the only successor
    request that may reserve. Everything else defers to the base class.

    The consumer authenticates what it consumes: a rollback release is only
    honored after both Ed25519 approvals verify against ``pinned_keys`` (keys
    pinned outside the dossier and outside whoever published the record). With
    no pins the release is never trusted. ``reserve`` validates the pull pins
    and performs the CAS against one single latch snapshot.
    """

    def __init__(self, client, *, pinned_keys=None, verifier=None, now=None):
        super().__init__(client)
        self.pinned_keys = pinned_keys
        self.verifier = verifier
        self._now = now
        self._snapshot = None

    def _clock(self):
        return self._now if self._now is not None else dt.datetime.now(
            dt.timezone.utc)

    def inspect(self):
        # While ``reserve`` runs, the base logic and the CAS must act on the
        # exact snapshot whose pins were validated; a latch that moved meanwhile
        # fails the If-Match instead of being validated against another row.
        if self._snapshot is not None:
            return self._snapshot
        return super().inspect()

    def _read_pull_closeout(self, correlation_id):
        body = None
        try:
            obj = self.client.get_object(
                Bucket=requests.BUCKET, Key=self._closeout_key(correlation_id),
                ExpectedBucketOwner=requests.ACCOUNT, ChecksumMode="ENABLED")
            body = obj["Body"]
            size = obj.get("ContentLength")
            if (obj.get("DeleteMarker") is True
                    or obj.get("ContentType") != "application/json"
                    or obj.get("ServerSideEncryption") != "AES256"
                    or type(size) is not int
                    or not 0 < size <= requests.MAX_BYTES):
                return None
            raw = body.read(requests.MAX_BYTES + 1)
            if (type(raw) is not bytes or len(raw) != size
                    or obj.get("ChecksumSHA256") != requests._checksum(raw)):
                return None
            parsed = requests._json(raw)
            if type(parsed) is not dict or parsed.get("schema") not in PULL_SCHEMAS:
                return None
            version = latch._version(obj.get("VersionId"))
            row = (validate_closeout(parsed) if parsed["schema"] == SCHEMA
                   else validate_rollback_release(parsed))
            if requests._canonical(row) != raw or row["correlation_id"] != correlation_id:
                raise Blocked("closeout-invalid")
            return dict(row, version_id=version, command_id=None)
        except Blocked:
            raise
        except Exception:
            return None
        finally:
            if body is not None:
                body.close()

    def _pinned_successor(self, record):
        claim = self.inspect_version(record["latch_version_id"])
        row = claim["row"]
        if (claim["etag"] != record["latch_etag"]
                or _sha(row) != record["latch_sha256"]
                or row["correlation_id"] != record["correlation_id"]
                or row["generation"] != record["generation"]
                or row["phase"] != "reconciliation-required"
                or row["command_id"] is not None):
            raise Blocked("closeout-latch-mismatch")
        return claim

    def read_closeout(self, correlation_id):
        try:
            return super().read_closeout(correlation_id)
        except latch.Blocked as base_error:
            try:
                record = self._read_pull_closeout(correlation_id)
            except Blocked:
                raise latch.Blocked("closeout-unverified") from None
            if record is None:
                raise base_error
            try:
                self._pinned_successor(record)
                if record["schema"] == ROLLBACK_SCHEMA:
                    # Never trust the publisher of the slot: the two human
                    # signatures are verified here, by the consumer.
                    if self.pinned_keys is None:
                        raise Blocked("approval-key-unpinned")
                    verify_rollback_release(
                        {name: record[name] for name in ROLLBACK_FIELDS},
                        pinned_keys=self.pinned_keys, now=self._clock(),
                        verifier=self.verifier)
            except (Blocked, latch.Blocked):
                raise latch.Blocked("closeout-unverified") from None
            return record

    def reserve(self, correlation_id, *, version_id, request_sha256, run_id,
                run_attempt, now, **kwargs):
        previous = latch.DispatchLatch.inspect(self)
        self._snapshot = previous
        previous_now = self._now
        self._now = now if isinstance(now, dt.datetime) else previous_now
        try:
            if (previous is not None
                    and previous["row"]["phase"] == "reconciliation-required"
                    and previous["row"]["command_id"] is None):
                closed = self.read_closeout(previous["row"]["correlation_id"])
                if closed is not None and closed.get("schema") in PULL_SCHEMAS:
                    # Recovery/extraordinary lanes belong to the SSM
                    # generations.
                    if any(kwargs.get(name) is not None for name in LANES):
                        raise latch.Blocked("target-held")
                    if (closed["latch_version_id"] != previous["version_id"]
                            or closed["latch_etag"] != previous["etag"]
                            or closed["latch_sha256"] != _sha(previous["row"])):
                        raise latch.Blocked("target-held")
                    if closed["schema"] == ROLLBACK_SCHEMA and (
                            correlation_id != closed["successor_correlation_id"]
                            or request_sha256 != closed["successor_request_sha256"]):
                        raise latch.Blocked("target-held")
            return super().reserve(correlation_id, version_id=version_id,
                                   request_sha256=request_sha256, run_id=run_id,
                                   run_attempt=run_attempt, now=now, **kwargs)
        finally:
            self._snapshot = None
            self._now = previous_now

    # -- create-only terminal write ---------------------------------------------

    def _create(self, record):
        raw = requests._canonical(record)
        checksum = requests._checksum(raw)
        try:
            written = self.client.put_object(
                Bucket=requests.BUCKET, Key=self._closeout_key(record["correlation_id"]),
                Body=raw, ExpectedBucketOwner=requests.ACCOUNT,
                ContentType="application/json", ServerSideEncryption="AES256",
                ChecksumAlgorithm="SHA256", ChecksumSHA256=checksum,
                IfNoneMatch="*")
            version = latch._version(written.get("VersionId"))
            if (written.get("ChecksumSHA256") != checksum
                    or written.get("ServerSideEncryption") != "AES256"):
                raise ValueError("invalid-closeout")
        except Exception:
            raise Blocked("closeout-reconciliation-required") from None
        return dict(record, version_id=version)

    def _existing(self, record, *, ignore):
        try:
            existing = self.read_closeout(record["correlation_id"])
        except latch.Blocked:
            raise Blocked("closeout-unverified") from None
        if existing is None:
            return None
        if existing.get("schema") != record["schema"]:
            raise Blocked("closeout-conflict")
        if any(existing[key] != record[key] for key in set(record) - ignore):
            raise Blocked("closeout-conflict")
        return existing


def evidence_sha256(evidence):
    """Digest of the exact independent evidence an observer attests."""
    return _sha(evidence)


def evidence_attestation_payload(*, plan, operation_id, receipt_reference,
                                 evidence):
    """What the independent observer signs: evidence bound to one install."""
    return {"correlation_id": plan["correlation_id"],
            "operation_id": operation_id,
            "receipt_sha256": receipt_reference["receipt_sha256"],
            "evidence_sha256": evidence_sha256(evidence)}


def _fingerprints(pinned_keys, role, *, required):
    """Fingerprints pinned under ``role``; ``host-identity`` is exclusion-only."""
    pins = pinned_keys.get(role) if type(pinned_keys) is dict else None
    found = set()
    for pin in (pins.values() if type(pins) is dict else ()):
        if type(pin) is dict and requests._matches(pin.get("fingerprint"),
                                                   requests.CID):
            found.add(pin["fingerprint"])
    if required and not found:
        raise Blocked("evidence-observer-independence-unavailable")
    return found


def _require_observer_independence(row, pinned_keys):
    """The observer key is none of the owner, verifier or host-identity keys.

    ``pinned_keys["verifier"]`` and ``pinned_keys["host-identity"]`` must both
    be supplied independently of the dossier (the latter is an exclusion list
    of Host identity fingerprints, never a trust root: Control does not trust
    host-identity keys, D-E4). Missing either fails closed. Owner key
    fingerprints are excluded too when the owner role is pinned.
    """
    verifier = _fingerprints(pinned_keys, "verifier", required=True)
    host_identity = _fingerprints(pinned_keys, "host-identity", required=True)
    owner = _fingerprints(pinned_keys, "owner", required=False)
    if row["fingerprint"] in verifier | host_identity | owner:
        raise Blocked("evidence-observer-not-independent")


def verify_evidence_attestation(attestation, *, payload, pinned_keys,
                                owner_sub, observed_at, completed_at, now,
                                verifier=None):
    """Authenticate who observed the deployment and when they vouched for it.

    The observer is an independently pinned Ed25519 key (role ``observer``),
    never the person who authorized the install, never a key pinned for the
    verifier, owner or Host identity, and the signature must come after both
    the install finished and the observation was taken.
    """
    try:
        row = dual.verify_one(
            attestation, role="observer", purpose=PURPOSE_EVIDENCE_OBSERVER,
            expected_payload_sha256=dual.payload_sha256(payload),
            pinned_keys=pinned_keys, verifier=verifier, now=now)
    except dual.ApprovalBlocked as exc:
        raise Blocked("evidence-" + str(exc)) from None
    if row["signer_id"] == owner_sub:
        raise Blocked("evidence-observer-not-independent")
    _require_observer_independence(row, pinned_keys)
    signed = dt.datetime.fromisoformat(row["signed_at"])
    if (signed <= completed_at or signed < observed_at
            or signed > dt.datetime.fromisoformat(_stamp(now))):
        raise Blocked("evidence-attestation-outside-window")
    return row


def close(client, *, plan, approval, host, receipt_reference, reservation_pin,
          evidence, evidence_attestation, pinned_keys, now, verifier=None):
    """Close one pull generation as ``succeeded-verified`` or block.

    ``client`` must be the closeout role's S3 client. Every input pin is
    independently supplied; nothing is taken from the newest object. The
    independent evidence must be observed after the install completed and be
    attested by a pinned observer who did not authorize the install.

    A closeout that already exists is re-verified against every pin but not
    against the *current* latch: once a verified closeout released the next
    generation the latch has legitimately moved on, and an operator who lost the
    ledger write must still be able to project it.
    """
    stamp = _stamp(now)
    store = PullDispatchLatch(client, pinned_keys=pinned_keys,
                              verifier=verifier, now=now)
    try:
        plan = admission.validate_plan(plan)
        approval_row, approval_version, _ = admission.validate_approval(approval)
        reservation = _reservation(store, plan, reservation_pin)
        try:
            prior = store.read_closeout(plan["correlation_id"])
        except latch.Blocked:
            raise Blocked("closeout-unverified") from None
        if prior is not None and prior.get("schema") != SCHEMA:
            raise Blocked("closeout-conflict")
        receipt, _ = _receipt_row(client, host, receipt_reference, plan,
                                  approval, approval_row["operation_id"], now)
        if receipt["state"] != "succeeded":
            raise Blocked("receipt-not-succeeded")
        _approval_object(client, approval, receipt)
        _claim(client, receipt, approval_row, approval_version)
        pins = _install_pins(approval)
        observation = receipt["observation"]
        accredited = observation["latch"]
        if pins["latch_generation"] != accredited["generation"]:
            raise Blocked("latch-binding-mismatch")
        successor = _verify_latch(
            store, reservation=reservation,
            request_sha256=reservation_pin["request_sha256"], pins=pins,
            before={"version_id": accredited["version_id_before"],
                    "etag": accredited["etag_before"]},
            after={"version_id": accredited["version_id_after"],
                   "etag": accredited["etag_after"]},
            require_current=prior is None)
        # The host CAS precedes the receipt it publishes afterwards.
        if (_canonical_time(successor["row"]["updated_at"])
                > _canonical_time(receipt["completed_at"])):
            raise Blocked("latch-binding-mismatch")
        try:
            admission.validate_evidence(evidence, plan=plan, receipt=receipt,
                                        now=admission._clock(now))
        except admission.ReceiptRejected as exc:
            code = exc.code
            raise Blocked(code if code.startswith("evidence-")
                          else "evidence-" + code) from None
        verify_evidence_attestation(
            evidence_attestation,
            payload=evidence_attestation_payload(
                plan=plan, operation_id=receipt["operation_id"],
                receipt_reference=receipt_reference, evidence=evidence),
            pinned_keys=pinned_keys, owner_sub=approval_row["owner_sub"],
            observed_at=_canonical_time(evidence["observed_at"]),
            completed_at=_canonical_time(receipt["completed_at"]),
            now=now, verifier=verifier)
        record = {
            "schema": SCHEMA, "transport": TRANSPORT,
            "correlation_id": plan["correlation_id"],
            "generation": accredited["generation"],
            "operation_id": receipt["operation_id"],
            "latch_version_id": successor["version_id"],
            "latch_etag": successor["etag"],
            "latch_sha256": _sha(successor["row"]),
            "receipt_version": receipt_reference["version_id"],
            "receipt_sha256": receipt_reference["receipt_sha256"],
            "outcome": OUTCOME, "closed_at": stamp,
            "execution_authorized": False}
        validate_closeout(record)
        existing = store._existing(record, ignore={"closed_at", "version_id",
                                                   "command_id"})
        if existing is not None:
            return existing
        return store._create(record)
    except latch.Blocked as exc:
        raise Blocked(str(exc)) from None
    except admission.AdmissionError as exc:
        raise Blocked("receipt-" + exc.code) from None


def verify_rollback_release(record, *, pinned_keys, now, verifier=None):
    """Cryptographic check of both human approvals over the exact record."""
    record = validate_rollback_release(record)
    payload = dual.payload_sha256(rollback_payload(record))
    try:
        owner, checker = dual.verify_dual(
            record["owner_approval"], record["verifier_approval"],
            expected_payload_sha256=payload,
            owner_purpose=PURPOSE_ROLLBACK_OWNER,
            verifier_purpose=PURPOSE_ROLLBACK_VERIFIER,
            pinned_keys=pinned_keys, verifier=verifier, now=now)
    except dual.ApprovalBlocked as exc:
        raise Blocked(str(exc)) from None
    # The record (and its ``closed_at``) is composed first, then both people
    # sign it: a signature older than the record cannot cover it.
    closed = _canonical_time(record["closed_at"])
    wall = _canonical_time(_stamp(now))
    for row in (owner, checker):
        signed = dt.datetime.fromisoformat(row["signed_at"])
        if signed < closed or signed > wall:
            raise Blocked("approval-outside-record-window")
    return payload


def build_rollback_release(*, plan, operation_id, latch_claim, receipt_state,
                           receipt_reference, host_recovery, successor,
                           now):
    """Unsigned rollback-release record plus the digest approvers must sign.

    Returns ``(record_without_approvals, payload_sha256)``. Approvers sign
    ``dual.signing_message`` over this digest for their own purpose; the
    complete record is then submitted to :func:`release_rollback`.
    """
    host_recovery = validate_host_recovery(
        host_recovery, correlation_id=plan["correlation_id"],
        operation_id=operation_id, host_id=host_pull.HOST_ID)
    claim = latch_claim
    if receipt_state == "absent":
        version = sha = None
    elif type(receipt_reference) is dict and set(receipt_reference) == {
            "version_id", "receipt_sha256"}:
        version, sha = receipt_reference["version_id"], receipt_reference[
            "receipt_sha256"]
    else:
        raise Blocked("receipt-pin-invalid")
    record = {
        "schema": ROLLBACK_SCHEMA, "transport": TRANSPORT,
        "correlation_id": plan["correlation_id"],
        "generation": claim["row"]["generation"],
        "operation_id": operation_id,
        "latch_version_id": claim["version_id"], "latch_etag": claim["etag"],
        "latch_sha256": _sha(claim["row"]), "receipt_state": receipt_state,
        "receipt_version": version, "receipt_sha256": sha,
        "rollback_reason": ROLLBACK_REASONS.get(receipt_state),
        "host_recovery_sha256": _sha(host_recovery),
        "successor_correlation_id": successor["correlation_id"],
        "successor_request_sha256": successor["request_sha256"],
        "outcome": ROLLBACK_OUTCOME, "closed_at": _stamp(now),
        "execution_authorized": False}
    if (record["rollback_reason"] is None
            or not _hex(record["successor_correlation_id"])
            or not _hex(record["successor_request_sha256"])
            or record["successor_correlation_id"] == record["correlation_id"]):
        raise Blocked("closeout-invalid")
    return record, dual.payload_sha256(record)


def release_rollback(client, *, plan, approval, host, reservation_pin,
                     receipt_reference, record, host_recovery, pinned_keys,
                     now, verifier=None):
    """Create the rollback-release terminal record, or block.

    Preconditions proven here, not asserted by the operator:

    * the current latch is this reservation's ``reconciliation-required``
      successor with ``command_id`` null (nothing else frees it);
    * the receipt state named in the record is what the pinned Host receipt
      says, and ``absent`` is only accepted when no receipt version exists;
    * the human host-recovery evidence digest is exactly the signed one;
    * two distinct, independently pinned Ed25519 approvals cover the record.

    A success closeout already in the slot makes this a conflict: a verified
    release is rolled back by an ordinary new generation, not by this path.
    """
    stamp = _stamp(now)
    store = PullDispatchLatch(client, pinned_keys=pinned_keys,
                              verifier=verifier, now=now)
    try:
        record = validate_rollback_release(record)
        plan = admission.validate_plan(plan)
        approval_row, approval_version, _ = admission.validate_approval(approval)
        if (record["correlation_id"] != plan["correlation_id"]
                or record["operation_id"] != approval_row["operation_id"]
                or _canonical_time(record["closed_at"]) > _canonical_time(stamp)):
            raise Blocked("closeout-invalid")
        validate_host_recovery(host_recovery,
                               correlation_id=plan["correlation_id"],
                               operation_id=record["operation_id"],
                               host_id=host["host_id"])
        if _sha(host_recovery) != record["host_recovery_sha256"]:
            raise Blocked("host-recovery-digest-mismatch")
        reservation = _reservation(store, plan, reservation_pin)
        pins = _install_pins(approval)
        current = store.inspect()
        if (current is None or current["version_id"] != record["latch_version_id"]
                or current["etag"] != record["latch_etag"]
                or _sha(current["row"]) != record["latch_sha256"]):
            raise Blocked("latch-not-current-successor")
        _latch_row(current, reservation=reservation,
                   request_sha256=reservation_pin["request_sha256"], pins=pins,
                   phase="reconciliation-required")
        if current["row"]["generation"] != record["generation"]:
            raise Blocked("latch-binding-mismatch")
        _approval_object(client, approval, {
            "host_id": host["host_id"], "operation_id": record["operation_id"]})
        if record["receipt_state"] == "absent":
            # Absence is proven by a complete scoped version listing of the
            # one receipt key, never by a 403/404 on a plain read.
            if receipt_reference is not None:
                raise Blocked("receipt-pin-unexpected")
            if _listed_receipt_versions(client, host["host_id"],
                                        record["operation_id"]):
                raise Blocked("receipt-present")
        else:
            if (type(receipt_reference) is not dict
                    or receipt_reference.get("version_id") != record["receipt_version"]
                    or receipt_reference.get("receipt_sha256")
                    != record["receipt_sha256"]):
                raise Blocked("receipt-pin-mismatch")
            receipt, _ = _receipt_row(client, host, receipt_reference, plan,
                                      approval, record["operation_id"], now)
            if receipt["state"] != record["receipt_state"]:
                raise Blocked("receipt-state-mismatch")
            _claim(client, receipt, approval_row, approval_version)
        verify_rollback_release(record, pinned_keys=pinned_keys, now=now,
                                verifier=verifier)
        existing = store._existing(
            record, ignore={"closed_at", "version_id", "command_id",
                            "owner_approval", "verifier_approval"})
        if existing is not None:
            return existing
        return store._create(record)
    except latch.Blocked as exc:
        raise Blocked(str(exc)) from None
    except admission.AdmissionError as exc:
        raise Blocked("receipt-" + exc.code) from None


def verify_rollback_grant(store, *, predecessor_correlation_id, claim):
    """Prove ``claim`` is the one rollback successor a signed release allows.

    This is the transport/authorization proof an ordinary pull install needs
    after a rollback release (the Gen16 extraordinary grant only exists for
    that one succession). ``store`` must be a ``PullDispatchLatch`` holding the
    independently pinned keys: reading the predecessor closeout verifies both
    Ed25519 approvals again. The claim must be the *reserved* latch of exactly
    the successor request the humans signed, one generation after the released
    one, with no SSM command. Nothing is written and nothing is authorized
    here; the install still needs its own signed approval, claim and receipt.
    """
    if (not isinstance(store, PullDispatchLatch) or store.pinned_keys is None
            or not _hex(predecessor_correlation_id)):
        raise Blocked("rollback-grant-unverifiable")
    try:
        closed = store.read_closeout(predecessor_correlation_id)
    except latch.Blocked:
        raise Blocked("rollback-grant-unverifiable") from None
    if closed is None or closed.get("schema") != ROLLBACK_SCHEMA:
        raise Blocked("rollback-grant-missing")
    if type(claim) is not dict or set(claim) != {"row", "etag", "version_id"}:
        raise Blocked("rollback-grant-claim-invalid")
    row = claim["row"]
    if (row.get("phase") != "reserved" or row.get("command_id") is not None
            or row.get("execution_authorized") is not False
            or row.get("generation") != closed["generation"] + 1
            or row.get("correlation_id") != closed["successor_correlation_id"]
            or row.get("request_sha256") != closed["successor_request_sha256"]
            or row.get("correlation_id") == predecessor_correlation_id):
        raise Blocked("rollback-grant-mismatch")
    return {"transport": closed["transport"],
            "predecessor_correlation_id": predecessor_correlation_id,
            "predecessor_generation": closed["generation"],
            "successor_correlation_id": row["correlation_id"],
            "successor_request_sha256": row["request_sha256"],
            "successor_generation": row["generation"],
            "release_version_id": closed["version_id"],
            "execution_authorized": False}


def _listed_receipt_versions(client, host_id, operation_id):
    """Complete scoped listing of the one receipt key; any doubt blocks."""
    key = transport.host_receipt_key(host_id, operation_id)
    try:
        versions, markers = transport._host_versions(client, key)
    except Exception:
        raise Blocked("receipt-absence-unverified") from None
    return versions or markers
