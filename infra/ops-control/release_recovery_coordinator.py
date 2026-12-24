"""Serialized PROD recovery coordinator over the append-only Gen15 dossier.

Offline candidate, not connected to execution. It owns the durable,
create-only decision chain of one recovery case:

    retained -> recovery-claimed -> recovery-fenced
             -> recovery-evidence-verified -> released-after-verified-no-effect

and the separate delivery of the successor reservation (``generation+1``,
``phase=reserved``) through ``DispatchLatch.reserve``. The coordinator never
writes the latch row itself: the only latch write is the successor CAS.

Fail-closed rules implemented here:

- every transition requires a verified claim pin and the last confirmed
  event of the chain; a restart starts closed (no in-memory grant);
- one create-only ordinal per event, chained to the previous version/digest;
- an exclusion epoch is fixed by the claim; a reassignment needs revocation
  and drain evidence before a greater epoch is committed;
- no TTL, no automatic takeover, no retry of a lost write or send;
- an active command, lost communication, contradictory evidence, a losing
  CAS, a replayed old correlation or a competing closeout all block;
- the released state grants only a successor reservation attempt, never a
  dispatch, send or deployment.

The injected ``store`` is the latch store of the caller's session and
``dossier`` is ``release_recovery.RecoveryDossier`` over the restricted
closeout session. IAM and the real operator authentication provider are
external adapters (another lane); this module only validates their closed
evidence rows.
"""
import datetime as dt
import hashlib
import secrets

import release_dispatch_latch as latch
import release_dual_approval as dual
import release_observer_evidence as observer
import release_recovery as recovery
import release_request_api as requests

GRANT_NONE = "none"
GRANT_SUCCESSOR = "successor-reservation"
GRANT_EXTRAORDINARY = "extraordinary-successor-reservation"
COMMAND_STATES = frozenset(("failed", "timedout", "cancelled"))
FENCE_DOMAINS = frozenset(("control", "host"))
REQUIRED_SOURCES = frozenset((
    "ssm-invocation", "host-observation", "receipt-absence", "closeout-absence"))
MAX_CHAIN = recovery.MAX_EVENTS

CASE_FIELDS = frozenset(("correlation_id", "claim_version_id", "claim_sha256"))

AUTHORIZATION_SCHEMA = "bakata-control-recovery-authorization-v1"
AUTHORIZATION_FIELDS = frozenset((
    "schema", "purpose", "owner_id", "owner_attestation", "epoch", "created_at",
    "execution_authorized"))
AUTHORIZATION_PURPOSES = frozenset(("recovery-claim", "epoch-reassignment"))

# v2 claim authorization (canonical for new claims): the owner signs the
# claim payload (this row minus its signature, plus the exact latch pin)
# with an Ed25519 key pinned outside the dossier *before* anything is
# written. An opaque hex attestation or a bare CLI owner_id never suffices.
# The row also binds an independent AWS-side clock anchor and the COI
# registry (requester/custodians/implementers/reviewers) used to reject a
# verifier who coincides with any of those roles.
AUTHORIZATION_SCHEMA_V2 = "bakata-control-recovery-authorization-v2"
AUTHORIZATION_FIELDS_V2 = frozenset((
    "schema", "purpose", "owner_id", "epoch", "created_at",
    "clock_anchor_source", "clock_anchor_request_id", "clock_anchor_digest",
    "clock_anchor_observed_at", "coi", "owner_signature",
    "execution_authorized"))
CLAIM_PURPOSE = "recovery-claim"
OWNER_SIGNATURE_FIELDS = frozenset((
    "key_id", "fingerprint", "signature_b64", "signed_at"))
COI_FIELDS = frozenset((
    "requester_id", "custodian_ids", "implementer_ids", "reviewer_ids"))
CLOCK_ANCHOR_SOURCES = frozenset((
    "cloudtrail-sendcommand", "s3-lastmodified", "ssm-invocation"))

FENCE_SCHEMA = "bakata-control-recovery-fence-v1"
FENCE_FIELDS = frozenset((
    "schema", "domain", "epoch", "closed", "drained", "evidence_sha256",
    "captured_at", "execution_authorized"))
# v2 fence rows (canonical for new fences): who closed the domain, under
# which session and effective-policy fingerprint, with the evidence digest
# pinned to a signed observer envelope in the dossier. The v1 boolean
# ``closed``/``drained`` row stays readable via validate_fence_v1 only;
# ``fence()`` never accepts it.
FENCE_SCHEMA_V2 = "bakata-control-recovery-fence-v2"
FENCE_FIELDS_V2 = frozenset((
    "schema", "domain", "epoch", "closed_by", "session_arn",
    "policy_fingerprint", "evidence_sha256", "captured_at",
    "execution_authorized"))

# Fresh per-case challenge minted by the fence itself (CSPRNG) and recorded
# as an evidence blob referenced by the recovery-fenced event. The
# extraordinary current-state evidence and its cut manifest must carry
# exactly this challenge; the legacy challenge equal to the correlation id
# is predictable and is rejected on that path.
FENCE_CHALLENGE_SCHEMA = "bakata-control-recovery-fence-challenge-v1"
FENCE_CHALLENGE_FIELDS = frozenset((
    "schema", "correlation_id", "epoch", "challenge", "created_at",
    "execution_authorized"))

# Dispatcher-side nonce mint record. Content is deterministic (no
# timestamp) so the grant can recompute the content-addressed blob digest
# from the reserved nonce alone and prove a dispatcher prepare minted it
# before the approvers signed the reservation payload containing it.
NONCE_MINT_SCHEMA = "bakata-control-extraordinary-successor-nonce-mint-v1"
NONCE_MINT_FIELDS = frozenset((
    "schema", "correlation_id", "exclusion_epoch", "successor_nonce",
    "execution_authorized"))

REASSIGNMENT_SCHEMA = "bakata-control-recovery-reassignment-v1"
REASSIGNMENT_FIELDS = frozenset((
    "schema", "correlation_id", "previous_epoch", "new_epoch", "revoked",
    "drained", "revocation_sha256", "drain_sha256", "owner_id",
    "owner_attestation", "created_at", "execution_authorized"))

VERIFIER_SCHEMA = "bakata-control-recovery-verifier-v2"
VERIFIER_FIELDS = frozenset((
    "schema", "correlation_id", "epoch", "manifest_sha256", "evidence_sha256", "verifier_id",
    "verifier_attestation", "challenge", "created_at", "execution_authorized"))

APPROVAL_SCHEMA = "bakata-control-recovery-approval-v1"
APPROVAL_FIELDS = frozenset((
    "schema", "purpose", "correlation_id", "generation", "latch_etag", "epoch",
    "manifest_sha256", "owner_id", "owner_attestation", "approved_at",
    "execution_authorized"))

REVALIDATION_SCHEMA = "bakata-control-recovery-revalidation-v1"
REVALIDATION_FIELDS = frozenset((
    "schema", "correlation_id", "generation", "latch_etag", "epoch",
    "manifest_sha256", "receipt_absence_proven", "closeout_absence_proven",
    "host_identity_sha256", "host_state_sha256", "captured_at",
    "execution_authorized"))


class RecoveryBlocked(latch.Blocked):
    """Fail closed with a closed reason/detail pair."""

    def __init__(self, reason, detail=None):
        super().__init__(reason if detail is None else reason + ":" + detail)
        self.reason = reason
        self.detail = detail


def _raw(row):
    return requests._canonical(row)


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _hex(value):
    return requests._matches(value, requests.CID)


def _sub(value):
    return requests._matches(value, requests.SUB)


def _attestation(value):
    return requests._matches(value, latch.ATTESTATION)


def _time(value):
    return recovery._time(value)


def _stamp(value):
    return dt.datetime.fromisoformat(_time(value))


def _closed(value, fields, name):
    if type(value) is not dict or set(value) != fields:
        raise ValueError(name)
    return value


def case_pin(*, correlation_id, claim_version_id, claim_sha256):
    return validate_case({"correlation_id": correlation_id,
                          "claim_version_id": claim_version_id,
                          "claim_sha256": claim_sha256})


def validate_case(row):
    if (type(row) is not dict or set(row) != CASE_FIELDS
            or not _hex(row.get("correlation_id"))
            or not _hex(row.get("claim_sha256"))):
        raise ValueError("invalid-case-pin")
    latch._version(row.get("claim_version_id"))
    return row


# --- closed evidence rows ---------------------------------------------------

def validate_coi(row):
    if type(row) is not dict or set(row) != COI_FIELDS:
        raise ValueError("invalid-coi")
    if not _sub(row.get("requester_id")):
        raise ValueError("invalid-coi")
    for key in ("custodian_ids", "implementer_ids", "reviewer_ids"):
        values = row.get(key)
        if (type(values) is not list
                or values != sorted(set(values))
                or not all(_sub(item) for item in values)):
            raise ValueError("invalid-coi")
    return row


def coi_subjects(coi):
    coi = validate_coi(coi)
    subjects = {coi["requester_id"]}
    for key in ("custodian_ids", "implementer_ids", "reviewer_ids"):
        subjects.update(coi[key])
    return subjects


def build_authorization(*, owner_id, epoch, now, clock_anchor_source,
                        clock_anchor_request_id, clock_anchor_digest,
                        clock_anchor_observed_at, coi, key_id, fingerprint,
                        signature_b64, signed_at, purpose="recovery-claim"):
    """Assemble a v2 claim authorization (the signature is made outside)."""
    return validate_authorization({
        "schema": AUTHORIZATION_SCHEMA_V2, "purpose": purpose,
        "owner_id": owner_id, "epoch": epoch, "created_at": _time(now),
        "clock_anchor_source": clock_anchor_source,
        "clock_anchor_request_id": clock_anchor_request_id,
        "clock_anchor_digest": clock_anchor_digest,
        "clock_anchor_observed_at": _time(clock_anchor_observed_at),
        "coi": coi,
        "owner_signature": {
            "key_id": key_id, "fingerprint": fingerprint,
            "signature_b64": signature_b64, "signed_at": _time(signed_at)},
        "execution_authorized": False})


def validate_authorization_v1(row):
    """Legacy opaque-attestation authorization; readability only."""
    if (type(row) is not dict or set(row) != AUTHORIZATION_FIELDS
            or row.get("schema") != AUTHORIZATION_SCHEMA
            or row.get("purpose") not in AUTHORIZATION_PURPOSES
            or not _sub(row.get("owner_id"))
            or not _attestation(row.get("owner_attestation"))
            or type(row.get("epoch")) is not int or not 0 < row["epoch"] < 10**16
            or row.get("execution_authorized") is not False
            or _time(row.get("created_at")) != row.get("created_at")):
        raise ValueError("invalid-authorization")
    return row


def validate_authorization(row):
    """Canonical v2 authorization; v1 rows are rejected here."""
    if (type(row) is not dict or set(row) != AUTHORIZATION_FIELDS_V2
            or row.get("schema") != AUTHORIZATION_SCHEMA_V2
            or row.get("purpose") not in AUTHORIZATION_PURPOSES
            or not _sub(row.get("owner_id"))
            or type(row.get("epoch")) is not int or not 0 < row["epoch"] < 10**16
            or row.get("clock_anchor_source") not in CLOCK_ANCHOR_SOURCES
            or not requests._matches(row.get("clock_anchor_request_id"),
                                    observer.REQUEST_ID)
            or not _hex(row.get("clock_anchor_digest"))
            or row.get("execution_authorized") is not False
            or _time(row.get("created_at")) != row.get("created_at")
            or _time(row.get("clock_anchor_observed_at"))
            != row.get("clock_anchor_observed_at")):
        raise ValueError("invalid-authorization")
    validate_coi(row.get("coi"))
    signature = row.get("owner_signature")
    if (type(signature) is not dict or set(signature) != OWNER_SIGNATURE_FIELDS
            or not requests._matches(signature.get("key_id"), dual.KEY_ID)
            or not _hex(signature.get("fingerprint"))
            or not isinstance(signature.get("signature_b64"), str)
            or _time(signature.get("signed_at")) != signature.get("signed_at")):
        raise ValueError("invalid-authorization")
    import base64 as _base64
    import binascii as _binascii
    try:
        decoded = _base64.b64decode(signature["signature_b64"], validate=True)
    except (_binascii.Error, ValueError, TypeError):
        raise ValueError("invalid-authorization") from None
    # An empty signature is shape-only (pre-signing assembly); the claim
    # path always runs the Ed25519 check, which rejects it.
    if signature["signature_b64"] != "" and (
            len(decoded) != 64
            or _base64.b64encode(decoded).decode() != signature["signature_b64"]):
        raise ValueError("invalid-authorization")
    if dt.datetime.fromisoformat(signature["signed_at"]) > \
            dt.datetime.fromisoformat(row["created_at"]):
        raise ValueError("invalid-authorization")
    return row


def claim_payload_sha256(authorization, latch_claim):
    """Digest the owner signs for a claim: authorization + exact latch pin."""
    auth = validate_authorization(authorization)
    if (type(latch_claim) is not dict
            or set(latch_claim) != {"row", "etag", "version_id"}):
        raise ValueError("invalid-claim")
    row = latch._validate(latch_claim["row"])
    unsigned = dict(auth, owner_signature=dict(
        auth["owner_signature"], signature_b64=""))
    return _sha(_raw({
        "authorization": unsigned,
        "latch": {
            "correlation_id": row["correlation_id"],
            "generation": row["generation"],
            "command_id": row["command_id"],
            "version_id": latch._version(latch_claim["version_id"]),
            "etag": latch_claim["etag"],
            "sha256": _sha(_raw(row))}}))


def build_fence(*, domain, epoch, closed_by, session_arn,
                policy_fingerprint, evidence_sha256, now):
    return validate_fence({
        "schema": FENCE_SCHEMA_V2, "domain": domain, "epoch": epoch,
        "closed_by": closed_by, "session_arn": session_arn,
        "policy_fingerprint": policy_fingerprint,
        "evidence_sha256": evidence_sha256,
        "captured_at": _time(now), "execution_authorized": False})


def validate_fence_v1(row):
    """Legacy boolean fence row; readability only, never accepted anew."""
    if (type(row) is not dict or set(row) != FENCE_FIELDS
            or row.get("schema") != FENCE_SCHEMA
            or row.get("domain") not in FENCE_DOMAINS
            or type(row.get("epoch")) is not int or not 0 < row["epoch"] < 10**16
            or row.get("closed") is not True or row.get("drained") is not True
            or not _hex(row.get("evidence_sha256"))
            or row.get("execution_authorized") is not False
            or _time(row.get("captured_at")) != row.get("captured_at")):
        raise ValueError("invalid-fence")
    return row


def validate_fence(row):
    """Canonical v2 fence row: closed_by/session/policy/evidence pinned."""
    if (type(row) is not dict or set(row) != FENCE_FIELDS_V2
            or row.get("schema") != FENCE_SCHEMA_V2
            or row.get("domain") not in FENCE_DOMAINS
            or type(row.get("epoch")) is not int or not 0 < row["epoch"] < 10**16
            or not _sub(row.get("closed_by"))
            or not requests._matches(row.get("session_arn"),
                                    observer.SESSION_ARN)
            or not _hex(row.get("policy_fingerprint"))
            or row.get("policy_fingerprint") == "0" * 64
            or not _hex(row.get("evidence_sha256"))
            or row.get("evidence_sha256") == "0" * 64
            or row.get("execution_authorized") is not False
            or _time(row.get("captured_at")) != row.get("captured_at")):
        raise ValueError("invalid-fence")
    return row


def build_fence_challenge(*, correlation_id, epoch, challenge, now):
    return validate_fence_challenge({
        "schema": FENCE_CHALLENGE_SCHEMA, "correlation_id": correlation_id,
        "epoch": epoch, "challenge": challenge,
        "created_at": _time(now), "execution_authorized": False})


def validate_fence_challenge(row):
    if (type(row) is not dict or set(row) != FENCE_CHALLENGE_FIELDS
            or row.get("schema") != FENCE_CHALLENGE_SCHEMA
            or not _hex(row.get("correlation_id"))
            or type(row.get("epoch")) is not int or not 0 < row["epoch"] < 10**16
            or not _hex(row.get("challenge"))
            or row.get("challenge") == row.get("correlation_id")
            or row.get("execution_authorized") is not False
            or _time(row.get("created_at")) != row.get("created_at")):
        raise ValueError("invalid-fence-challenge")
    return row


def build_nonce_mint(*, correlation_id, exclusion_epoch, successor_nonce):
    return validate_nonce_mint({
        "schema": NONCE_MINT_SCHEMA, "correlation_id": correlation_id,
        "exclusion_epoch": exclusion_epoch,
        "successor_nonce": successor_nonce, "execution_authorized": False})


def validate_nonce_mint(row):
    if (type(row) is not dict or set(row) != NONCE_MINT_FIELDS
            or row.get("schema") != NONCE_MINT_SCHEMA
            or not _hex(row.get("correlation_id"))
            or type(row.get("exclusion_epoch")) is not int
            or not 0 < row["exclusion_epoch"] < 10**16
            or not _hex(row.get("successor_nonce"))
            or row.get("execution_authorized") is not False):
        raise ValueError("invalid-nonce-mint")
    return row


def validate_reassignment(row):
    if (type(row) is not dict or set(row) != REASSIGNMENT_FIELDS
            or row.get("schema") != REASSIGNMENT_SCHEMA
            or not _hex(row.get("correlation_id"))
            or type(row.get("previous_epoch")) is not int
            or type(row.get("new_epoch")) is not int
            or row.get("new_epoch") != row.get("previous_epoch") + 1
            or not 0 < row.get("previous_epoch", 0) < 10**16
            or row.get("revoked") is not True or row.get("drained") is not True
            or not _hex(row.get("revocation_sha256"))
            or not _hex(row.get("drain_sha256"))
            or not _sub(row.get("owner_id"))
            or not _attestation(row.get("owner_attestation"))
            or row.get("execution_authorized") is not False
            or _time(row.get("created_at")) != row.get("created_at")):
        raise ValueError("invalid-reassignment")
    return row


def build_verifier(*, correlation_id, epoch, manifest_sha256, evidence_sha256, verifier_id,
                   verifier_attestation, now):
    return validate_verifier({
        "schema": VERIFIER_SCHEMA, "correlation_id": correlation_id,
        "epoch": epoch, "manifest_sha256": manifest_sha256, "evidence_sha256": evidence_sha256,
        "verifier_id": verifier_id, "verifier_attestation": verifier_attestation,
        "challenge": correlation_id, "created_at": _time(now),
        "execution_authorized": False})


def validate_verifier(row):
    if (type(row) is not dict or set(row) != VERIFIER_FIELDS
            or row.get("schema") != VERIFIER_SCHEMA
            or not _hex(row.get("correlation_id"))
            or type(row.get("epoch")) is not int or not 0 < row["epoch"] < 10**16
            or not _hex(row.get("manifest_sha256"))
            or not _hex(row.get("evidence_sha256"))
            or not _sub(row.get("verifier_id"))
            or not _attestation(row.get("verifier_attestation"))
            or row.get("challenge") != row.get("correlation_id")
            or row.get("execution_authorized") is not False
            or _time(row.get("created_at")) != row.get("created_at")):
        raise ValueError("invalid-verifier")
    return row


def validate_approval(row):
    if (type(row) is not dict or set(row) != APPROVAL_FIELDS
            or row.get("schema") != APPROVAL_SCHEMA
            or row.get("purpose") != "release-closeout"
            or not _hex(row.get("correlation_id"))
            or not requests._positive(row.get("generation"))
            or not requests._matches(row.get("latch_etag"), latch.ETAG)
            or type(row.get("epoch")) is not int or not 0 < row["epoch"] < 10**16
            or not _hex(row.get("manifest_sha256"))
            or not _sub(row.get("owner_id"))
            or not _attestation(row.get("owner_attestation"))
            or row.get("execution_authorized") is not False
            or _time(row.get("approved_at")) != row.get("approved_at")):
        raise ValueError("invalid-approval")
    return row


def validate_revalidation(row):
    if (type(row) is not dict or set(row) != REVALIDATION_FIELDS
            or row.get("schema") != REVALIDATION_SCHEMA
            or not _hex(row.get("correlation_id"))
            or not requests._positive(row.get("generation"))
            or not requests._matches(row.get("latch_etag"), latch.ETAG)
            or type(row.get("epoch")) is not int or not 0 < row["epoch"] < 10**16
            or not _hex(row.get("manifest_sha256"))
            or row.get("receipt_absence_proven") is not True
            or row.get("closeout_absence_proven") is not True
            or not _hex(row.get("host_identity_sha256"))
            or not _hex(row.get("host_state_sha256"))
            or row.get("execution_authorized") is not False
            or _time(row.get("captured_at")) != row.get("captured_at")):
        raise ValueError("invalid-revalidation")
    return row


# --- coordinator -----------------------------------------------------------

class RecoveryCoordinator:
    """One serialized recovery case; state comes only from the durable chain."""

    def __init__(self, *, store, dossier, approval_verifier=None,
                 pinned_keys=None):
        self.store = store
        self.dossier = dossier
        # External Ed25519 trust: pinned public keys and the verifier live
        # outside the dossier. The ordinary PNE path never consults them;
        # every extraordinary approval path fails closed without them.
        self.approval_verifier = approval_verifier
        self.pinned_keys = pinned_keys
        self._case = None

    # -- durable state -----------------------------------------------------

    def state(self):
        """Closed summary; a fresh or unreadable coordinator grants nothing."""
        if self._case is None:
            return {"closed": True, "state": None, "grant": GRANT_NONE,
                    "epoch": None, "ordinal": 0, "correlation_id": None}
        return {"closed": self._case["grant"] == GRANT_NONE,
                "state": self._case["state"],
                "grant": self._case["grant"],
                "epoch": self._case["epoch"],
                "ordinal": self._case["ordinal"],
                "correlation_id": self._case["claim"]["correlation_id"]}

    def open_case(self, pin):
        """Rebuild and verify the case from the pinned claim plus the chain.

        A missing pin, a gap, an unreadable slot or any link mismatch blocks.
        Nothing is granted by this read; the only grant is the verified
        released closeout.
        """
        self._case = None
        pin = validate_case(pin)
        cid = pin["correlation_id"]
        claim_slot = self.dossier.read_pinned(
            recovery.claim_key(cid), version_id=pin["claim_version_id"],
            sha256=pin["claim_sha256"])
        claim = recovery.validate_claim(requests._json(claim_slot["raw"]))
        if (claim["correlation_id"] != cid
                or recovery._raw(claim) != claim_slot["raw"]):
            raise latch.Blocked("recovery-claim-mismatch")
        self._case = self._walk(claim, claim_slot)
        return self.state()

    def _walk(self, claim, claim_slot):
        cid = claim["correlation_id"]
        epoch = claim["exclusion_epoch"]
        previous = {"ordinal": 0, "version_id": claim_slot["version_id"],
                    "sha256": claim_slot["sha256"], "state": None}
        events = []
        closeout = None
        for ordinal in range(1, MAX_CHAIN + 1):
            slot = self.dossier.read_slot(recovery.event_key(cid, ordinal))
            if slot is None:
                # A gap would allow a fork: an event beyond the first absent
                # ordinal can only exist after deletion, which is denied.
                if self.dossier.read_slot(recovery.event_key(cid, ordinal + 1)):
                    raise latch.Blocked("recovery-chain-gap")
                break
            try:
                row = recovery.validate_event(requests._json(slot["raw"]))
            except ValueError:
                raise latch.Blocked("recovery-chain-unverified") from None
            if (recovery._raw(row) != slot["raw"]
                    or row["correlation_id"] != cid
                    or row["ordinal"] != ordinal
                    or row["previous_ordinal"] != previous["ordinal"]
                    or row["previous_version_id"] != previous["version_id"]
                    or row["previous_sha256"] != previous["sha256"]):
                raise latch.Blocked("recovery-chain-unverified")
            allowed = (recovery.TRANSITIONS[previous["state"]] if events
                       else ("recovery-claimed", "recovery-blocked"))
            if (row["state"] not in allowed
                    or (closeout is not None and previous["state"] == "recovery-blocked")):
                raise latch.Blocked("recovery-chain-unverified")
            row_epoch = row.get("epoch", epoch)
            if row_epoch == epoch:
                pass
            elif (row_epoch == epoch + 1
                  and row["state"] in ("recovery-fenced", "recovery-blocked")):
                # Resume must re-derive the bump from durable evidence: an
                # epoch+1 event without a validating reassignment blob
                # (this case, previous -> new) never advances the epoch.
                if not self._has_reassignment(cid, row, epoch, row_epoch):
                    raise latch.Blocked("recovery-epoch-invalid")
                epoch = row_epoch
            else:
                raise latch.Blocked("recovery-epoch-invalid")
            if row["state"] == "released-after-verified-no-effect":
                if row.get("manifest_sha256") != events[-1].get("manifest_sha256"):
                    raise latch.Blocked("recovery-chain-unverified")
                closeout = self._verify_closeout(claim, row)
            elif row["state"] == "released-after-insufficient-evidence":
                if row.get("manifest_sha256") != events[-1].get("manifest_sha256"):
                    raise latch.Blocked("recovery-chain-unverified")
                closeout = self._verify_extraordinary_closeout(claim, row)
            elif row["state"] in ("extraordinary-reservation-committed",
                                  "extraordinary-reserve-attempted",
                                  "extraordinary-reserved"):
                if closeout is None or closeout.get("schema") != latch.EXTRA_CLOSEOUT_SCHEMA:
                    raise latch.Blocked("recovery-chain-unverified")
                if row.get("closeout_sha256") != _sha(_raw(
                        {key: value for key, value in closeout.items()
                         if key != "version_id"})):
                    raise latch.Blocked("recovery-chain-unverified")
                if row["state"] != "extraordinary-reservation-committed":
                    committed = next(
                        (item for item in reversed(events)
                         if item["state"] == "extraordinary-reservation-committed"),
                        None)
                    if (committed is None
                            or row.get("reservation_sha256")
                            != committed.get("reservation_sha256")
                            or row.get("manifest_sha256")
                            != committed.get("manifest_sha256")):
                        raise latch.Blocked("recovery-chain-unverified")
            previous = {"ordinal": ordinal, "version_id": slot["version_id"],
                        "sha256": slot["sha256"], "state": row["state"]}
            events.append(row)
        else:
            raise latch.Blocked("recovery-chain-too-long")
        grant = (GRANT_SUCCESSOR if previous["state"] == "released-after-verified-no-effect"
                 else GRANT_EXTRAORDINARY
                 if previous["state"] == "extraordinary-reservation-committed"
                 else GRANT_NONE)
        return {"claim": claim, "claim_slot": claim_slot, "epoch": epoch,
                "state": previous["state"], "ordinal": previous["ordinal"],
                "last": previous, "grant": grant, "events": events, "closeout": closeout}

    def _has_reassignment(self, cid, row, previous_epoch, new_epoch):
        """True iff an evidence blob proves exactly this epoch transition."""
        for digest in row.get("evidence") or []:
            try:
                slot = self.dossier.read_evidence(cid, digest)
                candidate = validate_reassignment(requests._json(_content(slot)))
            except Exception:
                continue
            if (candidate["correlation_id"] == cid
                    and candidate["previous_epoch"] == previous_epoch
                    and candidate["new_epoch"] == new_epoch):
                return True
        return False

    def _require_latch(self, case):
        current = self.store.inspect()
        self._check_latch(case, current)
        return current

    def _check_latch(self, case, current):
        claim = case["claim"]
        if (current is None or type(current.get("row")) is not dict
                or current["row"].get("generation") != claim["old_generation"]
                or current["row"].get("correlation_id") != claim["correlation_id"]
                or current["row"].get("command_id") != claim["old_command_id"]
                or current["row"].get("phase") != claim["old_phase"]
                or current.get("etag") != claim["latch_etag"]
                or current.get("version_id") != claim["latch_version_id"]
                or _sha(_raw(current["row"])) != claim["latch_sha256"]):
            raise RecoveryBlocked("recovery-stale", "latch-etag-changed")
        # F5: cotejar la lectura corriente contra la lectura por VersionId.
        # The current read alone could be served a different version with
        # the same ETag in a confused/ABA scenario; both reads must agree
        # byte for byte on row, ETag and VersionId. A store without the
        # pinned read cannot prove this and blocks here.
        inspect_version = getattr(self.store, "inspect_version", None)
        if inspect_version is None:
            raise RecoveryBlocked("recovery-stale", "latch-etag-changed")
        try:
            pinned = inspect_version(claim["latch_version_id"])
        except Exception:
            raise RecoveryBlocked("recovery-stale", "latch-etag-changed") from None
        if pinned != current:
            raise RecoveryBlocked("recovery-stale", "latch-etag-changed")

    def _require_clock(self, case, now):
        text = _time(now)
        floor = case["events"][-1]["created_at"] if case["events"] else \
            case["claim"]["created_at"]
        # Independent AWS-side anchor (F18): ``now`` may not precede the
        # instant attested by the claim's clock anchor either. Before the
        # first event the anchor was already checked in ``claim`` itself.
        if case["events"]:
            try:
                anchor = self._read_claim_authorization(case)[
                    "clock_anchor_observed_at"]
            except Exception:
                anchor = None
            if anchor is not None and dt.datetime.fromisoformat(anchor) > \
                    dt.datetime.fromisoformat(floor):
                floor = anchor
        if dt.datetime.fromisoformat(text) < dt.datetime.fromisoformat(floor):
            raise RecoveryBlocked("recovery-stale", "clock-regressed")
        return text

    def _require_state(self, case, state):
        if case["state"] != state:
            raise RecoveryBlocked("recovery-invalid", "record-invalid")

    def _append(self, case, *, state, reason, detail, evidence, now, epoch,
                manifest_sha256=None, approval_sha256=None,
                closeout_sha256=None):
        text = self._require_clock(case, now)
        if state == "recovery-blocked" and case["state"] == "recovery-blocked":
            raise RecoveryBlocked("recovery-invalid", "record-invalid")
        event = recovery.build_coordinator_event(
            claim=case["claim"], previous=case["last"], state=state,
            reason=reason, detail=detail, evidence=evidence, now=text,
            epoch=epoch, manifest_sha256=manifest_sha256,
            approval_sha256=approval_sha256, closeout_sha256=closeout_sha256)
        written = self.dossier.append_event(
            case["claim"], event,
            claim_version_id=case["claim_slot"]["version_id"])
        key = recovery.event_key(case["claim"]["correlation_id"], event["ordinal"])
        checked = self.dossier.read_pinned(key, version_id=written["version_id"],
                                           sha256=written["sha256"])
        if checked["raw"] != recovery._raw(event):
            raise latch.Blocked("recovery-event-unverified")
        pin = case_pin(correlation_id=case["claim"]["correlation_id"],
                       claim_version_id=case["claim_slot"]["version_id"],
                       claim_sha256=case["claim_slot"]["sha256"])
        self.open_case(pin)
        result = {"ordinal": event["ordinal"], "version_id": written["version_id"],
                  "sha256": written["sha256"], "state": state, "epoch": epoch,
                  "pin": pin}
        if manifest_sha256 is not None:
            result["manifest_sha256"] = manifest_sha256
        return result

    def _append_extraordinary(self, case, *, state, reason, detail, evidence,
                              now, epoch, manifest_sha256=None,
                              approval_sha256=None, closeout_sha256=None,
                              reservation_sha256=None,
                              admission_version_id=None, admission_sha256=None):
        text = self._require_clock(case, now)
        event = recovery.build_extraordinary_event(
            claim=case["claim"], previous=case["last"], state=state,
            reason=reason, detail=detail, evidence=evidence, now=text,
            epoch=epoch, manifest_sha256=manifest_sha256,
            approval_sha256=approval_sha256, closeout_sha256=closeout_sha256,
            reservation_sha256=reservation_sha256,
            admission_version_id=admission_version_id,
            admission_sha256=admission_sha256)
        written = self.dossier.append_event(
            case["claim"], event,
            claim_version_id=case["claim_slot"]["version_id"])
        key = recovery.event_key(case["claim"]["correlation_id"], event["ordinal"])
        checked = self.dossier.read_pinned(key, version_id=written["version_id"],
                                           sha256=written["sha256"])
        if checked["raw"] != recovery._raw(event):
            raise latch.Blocked("recovery-event-unverified")
        pin = case_pin(correlation_id=case["claim"]["correlation_id"],
                       claim_version_id=case["claim_slot"]["version_id"],
                       claim_sha256=case["claim_slot"]["sha256"])
        self.open_case(pin)
        result = {"ordinal": event["ordinal"], "version_id": written["version_id"],
                  "sha256": written["sha256"], "state": state, "epoch": epoch,
                  "pin": pin}
        if manifest_sha256 is not None:
            result["manifest_sha256"] = manifest_sha256
        if reservation_sha256 is not None:
            result["reservation_sha256"] = reservation_sha256
        return result

    # -- extraordinary helpers ----------------------------------------------

    def _read_extraordinary_manifest(self, case, sha256, kind):
        cid = case["claim"]["correlation_id"]
        slot = self.dossier.read_slot(recovery.extra_manifest_key(cid, sha256))
        if slot is None or slot["sha256"] != sha256:
            raise latch.Blocked("recovery-manifest-unverified")
        manifest, pinned = self.dossier.read_extraordinary_manifest(
            cid, version_id=slot["version_id"], sha256=sha256)
        if (manifest["kind"] != kind
                or manifest["correlation_id"] != cid
                or manifest["epoch"] != case["epoch"]):
            raise latch.Blocked("recovery-manifest-unverified")
        return manifest, pinned

    def _read_cut_artifacts(self, case):
        last = case["events"][-1]
        found = {}
        for digest in last.get("evidence") or []:
            slot = self.dossier.read_evidence(
                case["claim"]["correlation_id"], digest)
            row = requests._json(_content(slot))
            schema = row.get("schema") if type(row) is dict else None
            if schema == recovery.BASELINE_DECISION_SCHEMA_V2:
                found["baseline_decision"] = recovery.validate_baseline_decision_v2(row)
            elif schema == recovery.CURRENT_EVIDENCE_SCHEMA:
                found["current_evidence"] = recovery._validate_current_evidence(row)
            elif schema == recovery.CURRENT_DECISION_SCHEMA:
                found["current_decision"] = recovery.validate_current_decision(row)
            else:
                raise latch.Blocked("recovery-evidence-unverified")
        if set(found) != {"baseline_decision", "current_evidence",
                          "current_decision"}:
            raise latch.Blocked("recovery-evidence-unverified")
        return found

    def _read_approval_pair(self, event):
        found = {}
        for digest in event.get("evidence") or []:
            slot = self.dossier.read_evidence(event["correlation_id"], digest)
            row = requests._json(_content(slot))
            if type(row) is not dict or row.get("schema") != dual.SCHEMA:
                continue
            role = row.get("role")
            if role in found:
                raise latch.Blocked("recovery-approval-unverified")
            found[role] = row
        if set(found) != {"owner", "verifier"}:
            raise latch.Blocked("recovery-approval-unverified")
        return found["owner"], found["verifier"]

    def _fence_rows_by_domain(self, case, fence_event):
        """The two v2 fence rows recorded by this case's fence event."""
        cid = case["claim"]["correlation_id"]
        found = {}
        for digest in fence_event.get("evidence") or []:
            try:
                slot = self.dossier.read_evidence(cid, digest)
                row = requests._json(_content(slot))
            except Exception:
                continue
            if type(row) is not dict or row.get("schema") != FENCE_SCHEMA_V2:
                continue
            try:
                checked = validate_fence(row)
            except ValueError:
                raise RecoveryBlocked("recovery-invalid",
                                      "evidence-invalid") from None
            if checked["domain"] in found:
                raise RecoveryBlocked("recovery-invalid", "evidence-invalid")
            found[checked["domain"]] = checked
        if set(found) != set(FENCE_DOMAINS):
            raise RecoveryBlocked("recovery-invalid", "evidence-invalid")
        return found

    def _read_fence_challenge(self, case, fence_event):
        """The single fresh challenge recorded by this case's fence event."""
        cid = case["claim"]["correlation_id"]
        found = []
        for digest in fence_event.get("evidence") or []:
            try:
                slot = self.dossier.read_evidence(cid, digest)
                row = requests._json(_content(slot))
            except Exception:
                continue
            if type(row) is not dict \
                    or row.get("schema") != FENCE_CHALLENGE_SCHEMA:
                continue
            try:
                found.append(validate_fence_challenge(row))
            except ValueError:
                raise RecoveryBlocked("recovery-invalid",
                                      "evidence-invalid") from None
        if (len(found) != 1
                or found[0]["correlation_id"] != cid
                or found[0]["epoch"] != fence_event.get("epoch")):
            raise RecoveryBlocked("recovery-invalid", "evidence-invalid")
        return found[0]["challenge"]

    def _require_nonce_minted(self, case, reservation):
        """Prove the dispatcher minted this nonce before dual signing."""
        cid = case["claim"]["correlation_id"]
        try:
            mint = build_nonce_mint(
                correlation_id=cid, exclusion_epoch=case["epoch"],
                successor_nonce=reservation["successor_nonce"])
            digest = recovery.build_evidence(_raw(mint))["sha256"]
            slot = self.dossier.read_evidence(cid, digest)
            parsed = validate_nonce_mint(requests._json(_content(slot)))
        except Exception:
            raise RecoveryBlocked("recovery-unauthorized",
                                  "authorization-mismatch") from None
        if parsed != mint:
            raise RecoveryBlocked("recovery-unauthorized",
                                  "authorization-mismatch")

    def _verify_reserve_approvals(self, owner_approval, verifier_approval,
                                  reservation, now, case=None):
        try:
            checked = dual.verify_dual(
                owner_approval, verifier_approval,
                expected_payload_sha256=dual.payload_sha256(reservation),
                owner_purpose=dual.RESERVE_PURPOSES["owner"],
                verifier_purpose=dual.RESERVE_PURPOSES["verifier"],
                pinned_keys=self.pinned_keys,
                verifier=self.approval_verifier, now=now)
        except dual.ApprovalBlocked:
            raise RecoveryBlocked("recovery-unauthorized",
                                  "authorization-mismatch") from None
        # The signing owner must be the owner identity bound into the
        # recovery claim authorization, never an arbitrary pinned owner key.
        if case is not None:
            authorization = self._read_claim_authorization(case)
            if checked[0]["signer_id"] != authorization["owner_id"]:
                raise RecoveryBlocked("recovery-unauthorized",
                                      "authorization-mismatch")
            if checked[1]["signer_id"] in coi_subjects(authorization["coi"]):
                raise RecoveryBlocked("recovery-unauthorized",
                                      "authorization-mismatch")
        start = dt.datetime.fromisoformat(reservation["window_start"])
        end = dt.datetime.fromisoformat(reservation["window_end"])
        for row in checked:
            if not start <= dt.datetime.fromisoformat(row["signed_at"]) <= end:
                raise RecoveryBlocked("recovery-unauthorized",
                                      "authorization-mismatch")
        return checked

    def _require_reservation_binds(self, reservation, case, closed):
        claim = case["claim"]
        current_sha = _sha(_raw({key: value for key, value in closed.items()
                                 if key != "version_id"}))
        if (type(reservation) is not dict
                or reservation.get("predecessor_correlation_id")
                != claim["correlation_id"]
                or reservation.get("predecessor_generation")
                != claim["old_generation"]
                or reservation.get("predecessor_command_id")
                != claim["old_command_id"]
                or reservation.get("predecessor_latch_version_id")
                != claim["latch_version_id"]
                or reservation.get("predecessor_latch_etag")
                != claim["latch_etag"]
                or reservation.get("predecessor_latch_sha256")
                != claim["latch_sha256"]
                or reservation.get("closeout_version_id")
                != closed.get("version_id")
                or reservation.get("closeout_sha256") != current_sha
                or reservation.get("baseline_decision_sha256")
                != closed.get("baseline_decision_sha256")
                or reservation.get("cut_manifest_sha256")
                != closed.get("manifest_sha256")
                or reservation.get("current_evidence_sha256")
                != closed.get("current_evidence_sha256")
                or reservation.get("current_decision_sha256")
                != closed.get("current_decision_sha256")
                or reservation.get("exclusion_epoch") != case["epoch"]):
            raise RecoveryBlocked("recovery-unauthorized", "authorization-mismatch")

    def _require_revalidation(self, case, manifest, reservation):
        if (manifest["kind"] != "revalidation"
                or set(recovery.STAGING_DELTA_SOURCES)
                - {entry["source"] for entry in manifest["entries"]}):
            raise RecoveryBlocked("recovery-invalid", "evidence-invalid")
        for entry in manifest["entries"]:
            if (entry["evaluation"] != "pass"
                    or entry["challenge"] != reservation["challenge"]):
                raise RecoveryBlocked("recovery-invalid", "evidence-invalid")
            pinned = self.dossier.read_pinned(
                entry["key"], version_id=entry["version_id"],
                sha256=entry["sha256"])
            if len(pinned["raw"]) != entry["size"]:
                raise RecoveryBlocked("recovery-invalid", "evidence-invalid")
            recovery.parse_evidence(pinned["raw"])

    def _slot_reservation(self, case, expected_sha256=None):
        cid = case["claim"]["correlation_id"]
        slot = self.dossier.read_slot(
            recovery.extraordinary_reservation_key(cid))
        if slot is None:
            raise latch.Blocked("recovery-reservation-unverified")
        row, pinned = self.dossier.read_extraordinary_reservation(
            cid, version_id=slot["version_id"], sha256=slot["sha256"])
        if expected_sha256 is not None and slot["sha256"] != expected_sha256:
            raise latch.Blocked("recovery-reservation-unverified")
        return row, pinned

    # -- transitions -------------------------------------------------------

    def claim(self, latch_claim, *, exclusion_epoch, reason, authorization, now):
        """Retained -> recovery-claimed with one create-only claim slot."""
        if type(latch_claim) is not dict or set(latch_claim) != {
                "row", "etag", "version_id"}:
            raise latch.Blocked("invalid-claim")
        current = self.store.inspect()
        if current != latch_claim:
            raise RecoveryBlocked("recovery-stale", "latch-etag-changed")
        auth = validate_authorization(authorization)
        if auth["epoch"] != exclusion_epoch:
            raise RecoveryBlocked("recovery-unauthorized", "authorization-mismatch")
        # COI at claim: the signing owner may not be a registered reviewer
        # or implementer of this case.
        if (auth["owner_id"] in auth["coi"]["reviewer_ids"]
                or auth["owner_id"] in auth["coi"]["implementer_ids"]):
            raise RecoveryBlocked("recovery-unauthorized", "authorization-mismatch")
        # Independent clock anchor: the claim instant may not precede the
        # AWS-side instant attested in the authorization.
        now_text = _time(now)
        if dt.datetime.fromisoformat(now_text) < \
                dt.datetime.fromisoformat(auth["clock_anchor_observed_at"]):
            raise RecoveryBlocked("recovery-stale", "clock-regressed")
        # F6: verify the owner's Ed25519 signature over the claim payload
        # (authorization + exact latch pin) against keys pinned outside the
        # dossier, BEFORE any write. A bare owner_id or opaque attestation
        # never reaches storage.
        signature = auth["owner_signature"]
        synthetic = {
            "schema": dual.SCHEMA, "purpose": CLAIM_PURPOSE, "role": "owner",
            "signer_id": auth["owner_id"], "key_id": signature["key_id"],
            "fingerprint": signature["fingerprint"],
            "payload_sha256": claim_payload_sha256(auth, latch_claim),
            "signature_b64": signature["signature_b64"],
            "signed_at": signature["signed_at"],
            "execution_authorized": False}
        try:
            dual.verify_one(
                synthetic, role="owner", purpose=CLAIM_PURPOSE,
                expected_payload_sha256=synthetic["payload_sha256"],
                pinned_keys=self.pinned_keys,
                verifier=self.approval_verifier, now=now_text)
        except (dual.ApprovalBlocked, ValueError, TypeError, KeyError):
            raise RecoveryBlocked("recovery-unauthorized",
                                  "authorization-mismatch") from None
        cid = latch_claim["row"]["correlation_id"]
        if self.store.read_closeout(cid) is not None:
            raise RecoveryBlocked("recovery-conflict", "closeout-present")
        blob = self.dossier.put_evidence(cid, _raw(auth))
        claim = recovery.build_claim(latch_claim, exclusion_epoch=exclusion_epoch,
                                     reason=reason, now=now)
        slot = self.dossier.create_claim(claim)
        # Revalidate the live latch after the claim slot was committed: a
        # changed row or ETag can never be carried into a recovery event.
        if self.store.inspect() != latch_claim:
            raise RecoveryBlocked("recovery-stale", "latch-etag-changed")
        pin = case_pin(correlation_id=cid, claim_version_id=slot["version_id"],
                       claim_sha256=slot["sha256"])
        case = self._case_after(pin)
        if case["ordinal"] == 0:
            self._append(case, state="recovery-claimed", reason=claim["reason"],
                         detail=None, evidence=[blob["sha256"]], now=now,
                         epoch=exclusion_epoch)
        return pin

    def _case_after(self, pin):
        self.open_case(pin)
        return self._case

    def fence(self, pin, *, command, control, host, now, reassignment=None):
        """recovery-claimed -> recovery-fenced with both barriers closed.

        Mints a fresh CSPRNG challenge and records it as an evidence blob
        referenced by the fenced event; the extraordinary current-state
        evidence and cut manifest must carry exactly this challenge.
        """
        case = self._case_after(pin)
        if case["state"] == "recovery-fenced":
            challenge = None
            try:
                challenge = self._read_fence_challenge(case, case["events"][-1])
            except Exception:
                challenge = None
            return {"state": "recovery-fenced", "ordinal": case["ordinal"],
                    "epoch": case["epoch"], "idempotent": True,
                    "challenge": challenge}
        self._require_state(case, "recovery-claimed")
        self._require_latch(case)
        claim = case["claim"]
        if (type(command) is not dict
                or set(command) != {"command_id", "status"}
                or command.get("command_id") != claim["old_command_id"]):
            raise RecoveryBlocked("recovery-conflict", "ssm-identity-mismatch")
        status = command.get("status")
        if status in recovery.SSM_ACTIVE:
            raise RecoveryBlocked("recovery-active", recovery.SSM_ACTIVE[status])
        if status == "success":
            raise RecoveryBlocked("recovery-conflict", "ssm-success")
        if status not in COMMAND_STATES:
            raise RecoveryBlocked("recovery-unavailable", "ssm-read-failed")
        epoch = case["epoch"]
        evidence = []
        reassignment_row = None
        if reassignment is not None:
            reassignment_row = validate_reassignment(reassignment)
            if (reassignment_row["correlation_id"] != claim["correlation_id"]
                    or reassignment_row["previous_epoch"] != epoch):
                raise RecoveryBlocked("recovery-invalid", "record-invalid")
            epoch = reassignment_row["new_epoch"]
        for name, row in (("control", control), ("host", host)):
            checked = validate_fence(row)
            if checked["domain"] != name or checked["epoch"] != epoch:
                raise RecoveryBlocked("recovery-invalid", "record-invalid")
            # F2: the fence evidence digest is validated against the signed
            # observer envelope pinned in the dossier -- never a free digest
            # or boolean. The envelope's session must be the fence session,
            # its subject must be the fence row's closed_by, and its signed
            # payload must carry closed_by/policy_fingerprint equal to the
            # fence row (MEDIO-1). A generic payload lacking them blocks by
            # absence (.get), not by KeyError.
            try:
                slot = self.dossier.read_evidence(
                    claim["correlation_id"], checked["evidence_sha256"])
                observation = observer.verify_observation(
                    requests._json(_content(slot)),
                    pinned_keys=self.pinned_keys,
                    verifier=self.approval_verifier, now=_time(now))
            except Exception:
                raise RecoveryBlocked("recovery-invalid",
                                      "evidence-invalid") from None
            payload = observation["payload"]
            if (observation["session_arn"] != checked["session_arn"]
                    or observation.get("subject") != checked.get("closed_by")
                    or payload.get("domain") != name
                    or payload.get("epoch") != epoch
                    or payload.get("closed_by") != checked.get("closed_by")
                    or payload.get("policy_fingerprint")
                    != checked.get("policy_fingerprint")
                    or dt.datetime.fromisoformat(observation["captured_at"])
                    > dt.datetime.fromisoformat(checked["captured_at"])):
                raise RecoveryBlocked("recovery-invalid", "evidence-invalid")
            blob = self.dossier.put_evidence(claim["correlation_id"], _raw(checked))
            evidence.append(blob["sha256"])
        if reassignment_row is not None:
            blob = self.dossier.put_evidence(claim["correlation_id"],
                                             _raw(reassignment_row))
            evidence.append(blob["sha256"])
        challenge = secrets.token_hex(32)
        while challenge == claim["correlation_id"]:
            challenge = secrets.token_hex(32)
        challenge_row = build_fence_challenge(
            correlation_id=claim["correlation_id"], epoch=epoch,
            challenge=challenge, now=now)
        blob = self.dossier.put_evidence(claim["correlation_id"],
                                         _raw(challenge_row))
        evidence.append(blob["sha256"])
        result = self._append(case, state="recovery-fenced",
                              reason="exclusion-proven", detail=None,
                              evidence=sorted(evidence), now=now, epoch=epoch)
        result["challenge"] = challenge
        return result

    def block(self, pin, *, reason, detail, evidence, now):
        case = self._case_after(pin)
        if not requests._matches(reason, recovery.REASON):
            raise RecoveryBlocked("recovery-invalid", "record-invalid")
        if detail is not None and not requests._matches(detail, recovery.REASON):
            raise RecoveryBlocked("recovery-invalid", "record-invalid")
        return self._append(case, state="recovery-blocked", reason=reason,
                            detail=detail, evidence=sorted(set(evidence)),
                            now=now, epoch=case["epoch"])

    def _read_claim_authorization(self, case):
        first = case["events"][0] if case["events"] else None
        if first is None or first["state"] != "recovery-claimed":
            raise latch.Blocked("recovery-authorization-missing")
        for digest in first["evidence"]:
            slot = self.dossier.read_evidence(
                case["claim"]["correlation_id"], digest)
            try:
                row = requests._json(_content(slot))
            except Exception:
                continue
            if type(row) is dict and row.get("schema") == AUTHORIZATION_SCHEMA_V2:
                return validate_authorization(row)
        raise latch.Blocked("recovery-authorization-missing")

    def _require_verifier_independent(self, case, verifier_id):
        """COI (F17): the verifier may coincide with no registered party."""
        authorization = self._read_claim_authorization(case)
        if (not _sub(verifier_id)
                or verifier_id == authorization["owner_id"]
                or verifier_id in coi_subjects(authorization["coi"])):
            raise RecoveryBlocked("recovery-unauthorized",
                                  "authorization-mismatch")
        return authorization

    def _require_baseline(self, case, current, host):
        """The baseline must be the pre-send admission of this exact release."""
        # The observed candidate set is not free evidence: the sole admitted
        # candidate must be the pinned baseline admission itself.
        if host.get("baseline_candidates") != [host.get("baseline_admission_sha256")]:
            raise RecoveryBlocked("recovery-uncertain", "baseline-missing")
        claim = case["claim"]
        try:
            record = self.store.read_history(
                claim["correlation_id"],
                version_id=host["baseline_admission_version_id"],
                sha256=host["baseline_admission_sha256"])
        except Exception:
            raise RecoveryBlocked("recovery-uncertain", "baseline-missing") from None
        stored = record.get("claim") if type(record) is dict else None
        preflight = record.get("preflight") if type(record) is dict else None
        if (type(record) is not dict or record.get("schema") != latch.HISTORY_SCHEMA_V2
                or type(stored) is not dict or type(preflight) is not dict
                or stored.get("correlation_id") != claim["correlation_id"]
                or stored.get("generation") != claim["old_generation"]
                or any(stored.get(key) != current["row"][key] for key in
                       ("nonce", "run_id", "run_attempt", "request_sha256"))
                or stored.get("phase") != "reserved"
                or stored.get("command_id") is not None):
            raise RecoveryBlocked("recovery-uncertain", "baseline-missing")
        observation = preflight.get("observation")
        if observation is None:
            observation = preflight.get("evidence")
        host_row = observation.get("host") if type(observation) is dict else None
        if (type(observation) is not dict
                or observation.get("schema") != latch.PREFLIGHT_SCHEMA
                or observation.get("state") != "observed"
                or observation.get("sha") != host["baseline_sha"]
                or observation["release"]["source_commit"] != host["baseline_sha"]
                or type(host_row) is not dict
                or host_row.get("managed_node") != host["baseline_node"]
                or observation["current"]["target"] != host["baseline_current_target"]
                or (observation["journal"]["state"] or "absent") != host["baseline_journal_state"]
                or observation["journal"]["target"] != host["baseline_journal_target"]
                or observation["migration_policy"]["sha256"] != host["baseline_policy_sha256"]):
            raise RecoveryBlocked("recovery-uncertain", "baseline-missing")
        return record

    def verify(self, pin, *, evidence, expected_ssm, verifier, entries, now):
        """recovery-fenced -> recovery-evidence-verified, all PASS only."""
        case = self._case_after(pin)
        if case["state"] == "recovery-evidence-verified":
            return {"state": "recovery-evidence-verified",
                    "ordinal": case["ordinal"], "epoch": case["epoch"],
                    "idempotent": True,
                    "manifest_sha256": case["events"][-1].get("manifest_sha256")}
        self._require_state(case, "recovery-fenced")
        current = self._require_latch(case)
        if (type(verifier) is not dict
                or set(verifier) != {"id", "attestation", "epoch"}
                or verifier.get("epoch") != case["epoch"]):
            raise RecoveryBlocked("recovery-unauthorized", "authorization-mismatch")
        owner = self._read_claim_authorization(case)
        if verifier.get("id") == owner["owner_id"]:
            raise RecoveryBlocked("recovery-unauthorized", "authorization-mismatch")
        # COI (F17): a verifier registered as requester, custodian,
        # implementer or reviewer of this case is not independent.
        if verifier.get("id") in coi_subjects(owner["coi"]):
            raise RecoveryBlocked("recovery-unauthorized", "authorization-mismatch")
        ssm = evidence.get("ssm") if type(evidence) is dict else None
        if type(ssm) is not dict or type(expected_ssm) is not dict or set(
                expected_ssm) != {"document", "document_version", "plugin"}:
            raise RecoveryBlocked("recovery-invalid", "evidence-invalid")
        if any(ssm.get(key) != expected_ssm[key] for key in sorted(expected_ssm)):
            raise RecoveryBlocked("recovery-conflict", "ssm-identity-mismatch")
        decision = recovery.evaluate(evidence)
        if decision["decision"] != "release-verified-no-effect":
            raise RecoveryBlocked(decision["reason"], decision["detail"])
        self._require_baseline(case, current, evidence["host"])
        claim = case["claim"]
        latch_row = evidence.get("latch") or {}
        if (latch_row.get("generation") != claim["old_generation"]
                or latch_row.get("correlation_id") != claim["correlation_id"]
                or latch_row.get("command_id") != claim["old_command_id"]):
            raise RecoveryBlocked("recovery-stale", "latch-etag-changed")
        if (type(entries) not in (list, tuple) or not entries
                or len(entries) > recovery.MAX_MANIFEST_ENTRIES):
            raise RecoveryBlocked("recovery-invalid", "evidence-invalid")
        for entry in entries:
            if (type(entry) is not dict
                    or entry.get("evaluation") != "pass"
                    or entry.get("challenge") != claim["correlation_id"]):
                raise RecoveryBlocked("recovery-invalid", "evidence-invalid")
        if not REQUIRED_SOURCES <= {entry.get("source") for entry in entries}:
            raise RecoveryBlocked("recovery-invalid", "evidence-invalid")
        epoch = case["epoch"]
        manifest = recovery.build_manifest(claim["correlation_id"], epoch=epoch,
                                           entries=entries, now=now)
        for entry in manifest["entries"]:
            pinned = self.dossier.read_pinned(entry["key"], version_id=entry["version_id"],
                                              sha256=entry["sha256"])
            if len(pinned["raw"]) != entry["size"]:
                raise RecoveryBlocked("recovery-invalid", "evidence-invalid")
            recovery.parse_evidence(pinned["raw"])
        written = self.dossier.put_manifest(manifest)
        checked = self.dossier.read_pinned(
            recovery.manifest_key(claim["correlation_id"]),
            version_id=written["version_id"], sha256=written["sha256"])
        if checked["raw"] != _raw(manifest):
            raise latch.Blocked("recovery-manifest-unverified")
        verifier_row = build_verifier(
            correlation_id=claim["correlation_id"], epoch=epoch,
            manifest_sha256=written["sha256"], evidence_sha256=decision["evidence_sha256"],
            verifier_id=verifier.get("id"),
            verifier_attestation=verifier.get("attestation"), now=now)
        blob = self.dossier.put_evidence(claim["correlation_id"], _raw(verifier_row))
        return self._append(case, state="recovery-evidence-verified",
                            reason="evidence-verified", detail=None,
                            evidence=[blob["sha256"]], now=now, epoch=epoch,
                            manifest_sha256=written["sha256"])

    def _read_manifest(self, case):
        last = case["events"][-1]
        key = recovery.manifest_key(case["claim"]["correlation_id"])
        slot = self.dossier.read_slot(key)
        if slot is None or slot["sha256"] != last.get("manifest_sha256"):
            raise latch.Blocked("recovery-manifest-unverified")
        try:
            manifest = recovery.validate_manifest(requests._json(slot["raw"]))
        except ValueError:
            raise latch.Blocked("recovery-manifest-unverified") from None
        if (manifest["correlation_id"] != case["claim"]["correlation_id"]
                or manifest["epoch"] != last["epoch"]
                or manifest["epoch"] != case["epoch"]):
            raise latch.Blocked("recovery-manifest-unverified")
        return manifest, slot

    def _read_verifier(self, correlation_id, last):
        if len(last["evidence"]) != 1:
            raise latch.Blocked("recovery-verifier-missing")
        slot = self.dossier.read_evidence(correlation_id, last["evidence"][0])
        row = validate_verifier(requests._json(_content(slot)))
        if (row["correlation_id"] != correlation_id
                or row["manifest_sha256"] != last["manifest_sha256"]
                or row["epoch"] != last["epoch"]):
            raise latch.Blocked("recovery-verifier-missing")
        return row

    def _verify_closeout(self, claim, event):
        closed = self.store.read_closeout(claim["correlation_id"])
        if closed is None:
            raise latch.Blocked("recovery-closeout-missing")
        if closed.get("schema") != latch.FAILURE_CLOSEOUT_SCHEMA:
            raise latch.Blocked("recovery-closeout-conflict")
        row = {key: value for key, value in closed.items() if key != "version_id"}
        if (_sha(_raw(row)) != event.get("closeout_sha256")
                or row.get("correlation_id") != claim["correlation_id"]
                or row.get("generation") != claim["old_generation"]
                or row.get("command_id") != claim["old_command_id"]
                or row.get("latch_version_id") != claim["latch_version_id"]
                or row.get("latch_etag") != claim["latch_etag"]
                or row.get("latch_sha256") != claim["latch_sha256"]
                or row.get("manifest_sha256") != event.get("manifest_sha256")
                or row.get("exclusion_epoch") != event.get("epoch")):
            raise latch.Blocked("recovery-closeout-mismatch")
        return closed

    def _verify_extraordinary_closeout(self, claim, event):
        closed = self.store.read_closeout(claim["correlation_id"])
        if closed is None:
            raise latch.Blocked("recovery-closeout-missing")
        if closed.get("schema") != latch.EXTRA_CLOSEOUT_SCHEMA:
            raise latch.Blocked("recovery-closeout-conflict")
        row = {key: value for key, value in closed.items() if key != "version_id"}
        if (_sha(_raw(row)) != event.get("closeout_sha256")
                or row.get("correlation_id") != claim["correlation_id"]
                or row.get("generation") != claim["old_generation"]
                or row.get("command_id") != claim["old_command_id"]
                or row.get("latch_version_id") != claim["latch_version_id"]
                or row.get("latch_etag") != claim["latch_etag"]
                or row.get("latch_sha256") != claim["latch_sha256"]
                or row.get("manifest_sha256") != event.get("manifest_sha256")
                or row.get("exclusion_epoch") != event.get("epoch")):
            raise latch.Blocked("recovery-closeout-mismatch")
        return closed

    def release(self, pin, *, approval, revalidation, decision, evidence,
                interval_start, interval_end, failure_reason, now):
        """evidence-verified -> released after the create-only closeout CAS.

        The closeout slot is the commitment: a manifest or an approval alone
        never releases. The decision must be the exact evaluation of the
        supplied evidence, and the evidence must still agree with the pinned
        latch and the dossier. An identical rerun after a lost response
        returns the already released state instead of writing again.
        """
        case = self._case_after(pin)
        if case["state"] == "released-after-verified-no-effect":
            approval = validate_approval(approval)
            slot = self.dossier.read_evidence(
                case["claim"]["correlation_id"],
                case["events"][-1]["approval_sha256"])
            if requests._json(_content(slot)) != approval:
                raise RecoveryBlocked("recovery-conflict", "closeout-present")
            return {"state": "released", "ordinal": case["ordinal"],
                    "epoch": case["epoch"], "idempotent": True}
        self._require_state(case, "recovery-evidence-verified")
        self._require_clock(case, now)
        claim = case["claim"]
        manifest, manifest_slot = self._read_manifest(case)
        verifier = self._read_verifier(claim["correlation_id"], case["events"][-1])
        approval = validate_approval(approval)
        if (approval["correlation_id"] != claim["correlation_id"]
                or approval["generation"] != claim["old_generation"]
                or approval["latch_etag"] != claim["latch_etag"]
                or approval["epoch"] != case["epoch"]
                or approval["manifest_sha256"] != case["events"][-1]["manifest_sha256"]
                or approval["owner_id"] == verifier["verifier_id"]):
            raise RecoveryBlocked("recovery-unauthorized", "authorization-mismatch")
        claim_auth = self._read_claim_authorization(case)
        if (verifier["verifier_id"] in coi_subjects(claim_auth["coi"])
                or approval["owner_id"] in claim_auth["coi"]["reviewer_ids"]
                or approval["owner_id"] in claim_auth["coi"]["implementer_ids"]):
            raise RecoveryBlocked("recovery-unauthorized", "authorization-mismatch")
        revalidation = validate_revalidation(revalidation)
        host_digests = {entry["sha256"] for entry in manifest["entries"]
                        if entry["source"] == "host-observation"}
        if (revalidation["correlation_id"] != claim["correlation_id"]
                or revalidation["generation"] != claim["old_generation"]
                or revalidation["latch_etag"] != claim["latch_etag"]
                or revalidation["epoch"] != case["epoch"]
                or revalidation["manifest_sha256"] != approval["manifest_sha256"]
                or revalidation["host_identity_sha256"] not in host_digests
                or revalidation["host_state_sha256"] not in host_digests):
            raise RecoveryBlocked("recovery-invalid", "evidence-invalid")
        try:
            evidence = recovery._validate_evidence(evidence)
            decision = recovery.validate_decision(decision)
        except (ValueError, TypeError, KeyError):
            raise RecoveryBlocked("recovery-invalid", "evidence-invalid") from None
        evaluated = recovery.evaluate(evidence)
        if decision != evaluated:
            raise RecoveryBlocked("recovery-invalid", "record-invalid")
        if evaluated["decision"] != "release-verified-no-effect":
            raise RecoveryBlocked(evaluated["reason"], evaluated["detail"])
        if evaluated["evidence_sha256"] != verifier["evidence_sha256"]:
            raise RecoveryBlocked("recovery-invalid", "evidence-invalid")
        latch_evidence = evidence["latch"]
        if (latch_evidence["generation"] != claim["old_generation"]
                or latch_evidence["correlation_id"] != claim["correlation_id"]
                or latch_evidence["command_id"] != claim["old_command_id"]
                or latch_evidence["etag_pinned"] is not True
                or latch_evidence["generation_current"] is not True
                or latch_evidence["clock_regressed"] is not False
                or evidence["host"]["closeout_present"] is not False
                or evidence["host"]["receipt_present"] is not False
                or evidence["authorization"] != "approved"):
            raise RecoveryBlocked("recovery-uncertain", "receipt-present")
        approval_blob = self.dossier.put_evidence(claim["correlation_id"],
                                                  _raw(approval))
        revalidation_blob = self.dossier.put_evidence(claim["correlation_id"],
                                                      _raw(revalidation))
        current = self._require_latch(case)
        try:
            closed = self.store.closeout_failed_no_effect(
                current,
                manifest_key=recovery.manifest_key(claim["correlation_id"]),
                manifest_version_id=manifest_slot["version_id"],
                manifest_sha256=manifest_slot["sha256"],
                decision=decision, evidence=evidence,
                verifier_id=verifier["verifier_id"],
                verifier_attestation=verifier["verifier_attestation"],
                owner_id=approval["owner_id"],
                owner_attestation=approval["owner_attestation"],
                exclusion_epoch=case["epoch"], interval_start=interval_start,
                interval_end=interval_end, failure_reason=failure_reason, now=now)
        except latch.Blocked as exc:
            if str(exc) == "closeout-conflict":
                raise RecoveryBlocked("recovery-conflict", "closeout-present") from None
            raise latch.Blocked("recovery-closeout-unverified") from None
        row = {key: value for key, value in closed.items() if key != "version_id"}
        return self._append(case, state="released-after-verified-no-effect",
                            reason="owner-approved", detail=None,
                            evidence=[revalidation_blob["sha256"]], now=now,
                            epoch=case["epoch"],
                            manifest_sha256=approval["manifest_sha256"],
                            approval_sha256=approval_blob["sha256"],
                            closeout_sha256=_sha(_raw(row)))

    def verify_current_state(self, pin, *, baseline_decision, current_evidence,
                             entries, verifier_id, now):
        """recovery-fenced -> extraordinary-evidence-verified.

        Requires a decided irreconstructible baseline (never a current
        snapshot presented as history, never a filled v1 admission) and a
        complete current-state PASS at/after the fence. This grants nothing.

        BAJO-3 (chosen branch, documented): at this instant C15 does not
        exist yet, so both pins of ``owner_decision.c15_ref``
        (``version_id``/``sha256``) must be null here. A direct latch call
        carrying non-null pins is handled in
        ``closeout_failed_insufficient_evidence`` (exact closeout key +
        canonical-result SHA-256 before writing, no pre-PUT version check).
        """
        case = self._case_after(pin)
        if case["state"] == "extraordinary-evidence-verified":
            # Idempotent only for the exact inputs already pinned: the
            # supplied baseline, evidence, decision and entries must equal
            # the stored blobs and cut manifest. Any difference blocks
            # instead of silently returning the earlier verification.
            claim = case["claim"]
            try:
                artifacts = self._read_cut_artifacts(case)
                manifest, _slot = self._read_extraordinary_manifest(
                    case, case["events"][-1]["manifest_sha256"], "cut")
                baseline = recovery.validate_baseline_decision_v2(
                    baseline_decision)
                evidence = recovery._validate_current_evidence(
                    current_evidence)
                decision = recovery.evaluate_current_state(evidence)
                rebuilt = recovery.build_extraordinary_manifest(
                    claim["correlation_id"], epoch=case["epoch"], kind="cut",
                    entries=entries, now=manifest["created_at"])
            except RecoveryBlocked:
                raise
            except Exception:
                raise RecoveryBlocked("recovery-invalid",
                                      "evidence-invalid") from None
            if (baseline != artifacts["baseline_decision"]
                    or evidence != artifacts["current_evidence"]
                    or decision != artifacts["current_decision"]
                    or rebuilt != manifest
                    or baseline["owner_decision"]["c15_ref"].get("version_id")
                    is not None
                    or baseline["owner_decision"]["c15_ref"].get("sha256")
                    is not None
                    or verifier_id
                    != artifacts["baseline_decision"]["verifier"]["subject"]):
                raise RecoveryBlocked("recovery-invalid", "evidence-invalid")
            return {"state": "extraordinary-evidence-verified",
                    "ordinal": case["ordinal"], "epoch": case["epoch"],
                    "idempotent": True,
                    "manifest_sha256": case["events"][-1].get("manifest_sha256")}
        self._require_state(case, "recovery-fenced")
        current = self._require_latch(case)
        claim = case["claim"]
        owner = self._read_claim_authorization(case)
        if (not _sub(verifier_id) or verifier_id == owner["owner_id"]):
            raise RecoveryBlocked("recovery-unauthorized", "authorization-mismatch")
        # COI (F17): the current-state verifier may coincide with none of
        # the requester, custodians, implementers or reviewers.
        if verifier_id in coi_subjects(owner["coi"]):
            raise RecoveryBlocked("recovery-unauthorized", "authorization-mismatch")
        try:
            baseline = recovery.validate_baseline_decision_v2(baseline_decision)
            evidence = recovery._validate_current_evidence(current_evidence)
        except (ValueError, TypeError, KeyError):
            raise RecoveryBlocked("recovery-invalid", "evidence-invalid") from None
        # BAJO-3: C15 does not exist at verify time, so both c15_ref pins
        # must be null. Non-null pins block here, before any signature or
        # blob read can be mistaken for proof of a future closeout.
        if (baseline["verifier"]["subject"] != verifier_id
                or baseline["owner_decision"]["subject"] != owner["owner_id"]
                or baseline["owner_decision"]["c15_ref"].get("version_id")
                is not None
                or baseline["owner_decision"]["c15_ref"].get("sha256")
                is not None
                or baseline["correlation_id"] != claim["correlation_id"]
                or baseline["generation"] != claim["old_generation"]
                or baseline["latch_version_id"] != claim["latch_version_id"]
                or baseline["latch_etag"] != claim["latch_etag"]
                or baseline["latch_sha256"] != claim["latch_sha256"]
                or dt.datetime.fromisoformat(baseline["created_at"])
                > dt.datetime.fromisoformat(_time(now))):
            raise RecoveryBlocked("recovery-invalid", "evidence-invalid")
        # F1: verify the verifier's Ed25519 signature over the inventory,
        # then read and parse every pinned per-source evidence blob. A
        # source entry without its blob (or with a non-PASS disguised as
        # PASS, already rejected by the v2 validator) blocks here.
        try:
            recovery.verify_baseline_decision_signature(
                baseline, pinned_keys=self.pinned_keys,
                verifier=self.approval_verifier, now=_time(now))
        except Exception:
            raise RecoveryBlocked("recovery-unauthorized",
                                  "authorization-mismatch") from None
        for entry in baseline["source_entries"]:
            try:
                pinned = self.dossier.read_pinned(
                    entry["evidence_key"], version_id=entry["version_id"],
                    sha256=entry["sha256"])
                recovery.parse_evidence(pinned["raw"])
            except Exception:
                raise RecoveryBlocked("recovery-invalid",
                                      "evidence-invalid") from None
        decision = recovery.evaluate_current_state(evidence)
        if decision["decision"] != "current-state-verified":
            raise RecoveryBlocked(decision["reason"], decision["detail"])
        fence_event = next(
            (item for item in reversed(case["events"])
             if item["state"] == "recovery-fenced"), None)
        if fence_event is None:
            raise RecoveryBlocked("recovery-invalid", "evidence-invalid")
        fence_challenge = self._read_fence_challenge(case, fence_event)
        if (evidence["latch"]["correlation_id"] != claim["correlation_id"]
                or evidence["latch"]["command_id"] != claim["old_command_id"]
                or evidence["challenge"] != fence_challenge
                or evidence["challenge"] == claim["correlation_id"]):
            raise RecoveryBlocked("recovery-invalid", "evidence-invalid")
        # F15/F18: reconcile the three instants as separate facts. The
        # latch ``updated_at`` is a runner-written timestamp, not a verified
        # AWS instant; the SendCommand and S3 LastModified anchors come
        # from AWS-side sources. The cut must follow the fence and cover
        # every anchor, and the runner anchor must equal the live row.
        anchors = evidence["time_anchors"]
        if (anchors["latch_updated_at"] != current["row"]["updated_at"]
                or anchors["send_command_at"] != baseline["send_command_at"]
                or not (dt.datetime.fromisoformat(fence_event["created_at"])
                        <= dt.datetime.fromisoformat(evidence["t_corte"])
                        <= dt.datetime.fromisoformat(_time(now))
                        and all(dt.datetime.fromisoformat(anchors[key])
                                <= dt.datetime.fromisoformat(evidence["t_corte"])
                                for key in anchors))):
            raise RecoveryBlocked("recovery-stale", "clock-regressed")
        # The current-evidence fence summary must equal the durable v2
        # fence rows recorded by the fence event, field for field.
        fence_rows = self._fence_rows_by_domain(case, fence_event)
        expected_fence = {
            domain: {key: fence_rows[domain][key] for key in (
                "closed_by", "session_arn", "policy_fingerprint",
                "evidence_sha256")}
            for domain in ("control", "host")}
        if evidence["fence"] != expected_fence:
            raise RecoveryBlocked("recovery-invalid", "evidence-invalid")
        if (type(entries) not in (list, tuple) or not entries
                or len(entries) > recovery.MAX_MANIFEST_ENTRIES):
            raise RecoveryBlocked("recovery-invalid", "evidence-invalid")
        # The cut manifest carries current-state PASS entries only; the
        # baseline disposition lives in the signed baseline-decision blob
        # stored beside it. A historical source marked PASS here would
        # contradict that decision and blocks.
        passed = {entry.get("source") for entry in entries
                  if type(entry) is dict and entry.get("evaluation") == "pass"}
        if (not recovery.CURRENT_SOURCES <= passed
                or recovery.BASELINE_SOURCES & passed
                or any(type(entry) is not dict
                       or entry.get("challenge") != fence_challenge
                       for entry in entries)):
            raise RecoveryBlocked("recovery-invalid", "evidence-invalid")
        epoch = case["epoch"]
        manifest = recovery.build_extraordinary_manifest(
            claim["correlation_id"], epoch=epoch, kind="cut",
            entries=entries, now=now)
        for entry in manifest["entries"]:
            pinned = self.dossier.read_pinned(
                entry["key"], version_id=entry["version_id"],
                sha256=entry["sha256"])
            if len(pinned["raw"]) != entry["size"]:
                raise RecoveryBlocked("recovery-invalid", "evidence-invalid")
            recovery.parse_evidence(pinned["raw"])
        written = self.dossier.put_extraordinary_manifest(manifest)
        checked = self.dossier.read_pinned(
            written["key"], version_id=written["version_id"],
            sha256=written["sha256"])
        if checked["raw"] != _raw(manifest):
            raise latch.Blocked("recovery-manifest-unverified")
        blobs = []
        for row in (baseline, evidence, decision):
            blob = self.dossier.put_evidence(claim["correlation_id"], _raw(row))
            blobs.append(blob["sha256"])
        return self._append_extraordinary(
            case, state="extraordinary-evidence-verified",
            reason="current-state-verified", detail=None,
            evidence=blobs, now=now, epoch=epoch,
            manifest_sha256=written["sha256"])

    def close_insufficient_evidence(self, pin, *, owner_approval,
                                    verifier_approval, failure_reason, now):
        """extraordinary-evidence-verified -> released-after-insufficient-evidence.

        The create-only C15 closeout is the commitment; this event alone
        grants no successor reservation. Both approvals are Ed25519 records
        verified by the latch against keys pinned outside the dossier.
        """
        case = self._case_after(pin)
        if case["state"] == "released-after-insufficient-evidence":
            stored_owner, stored_verifier = self._read_approval_pair(
                case["events"][-1])
            if stored_owner != owner_approval or stored_verifier != verifier_approval:
                raise RecoveryBlocked("recovery-conflict", "closeout-present")
            return {"state": "released-after-insufficient-evidence",
                    "ordinal": case["ordinal"], "epoch": case["epoch"],
                    "idempotent": True}
        self._require_state(case, "extraordinary-evidence-verified")
        self._require_clock(case, now)
        claim = case["claim"]
        # The signing owner must be the owner bound into the claim
        # authorization, checked before any approval blob or closeout put.
        authorization = self._read_claim_authorization(case)
        if (type(owner_approval) is not dict
                or owner_approval.get("signer_id")
                != authorization["owner_id"]):
            raise RecoveryBlocked("recovery-unauthorized",
                                  "authorization-mismatch")
        if (type(verifier_approval) is not dict
                or verifier_approval.get("signer_id") is None
                or verifier_approval.get("signer_id")
                in coi_subjects(authorization["coi"])):
            raise RecoveryBlocked("recovery-unauthorized",
                                  "authorization-mismatch")
        artifacts = self._read_cut_artifacts(case)
        manifest, manifest_slot = self._read_extraordinary_manifest(
            case, case["events"][-1]["manifest_sha256"], "cut")
        owner_blob = self.dossier.put_evidence(
            claim["correlation_id"], _raw(owner_approval)) \
            if type(owner_approval) is dict else None
        verifier_blob = self.dossier.put_evidence(
            claim["correlation_id"], _raw(verifier_approval)) \
            if type(verifier_approval) is dict else None
        if owner_blob is None or verifier_blob is None:
            raise RecoveryBlocked("recovery-invalid", "evidence-invalid")
        current = self._require_latch(case)
        try:
            closed = self.store.closeout_failed_insufficient_evidence(
                current,
                manifest_key=recovery.extra_manifest_key(
                    claim["correlation_id"], manifest_slot["sha256"]),
                manifest_version_id=manifest_slot["version_id"],
                manifest_sha256=manifest_slot["sha256"],
                baseline_decision=artifacts["baseline_decision"],
                current_evidence=artifacts["current_evidence"],
                current_decision=artifacts["current_decision"],
                verifier_approval=verifier_approval,
                owner_approval=owner_approval,
                approval_verifier=self.approval_verifier,
                pinned_keys=self.pinned_keys,
                expected_owner_id=authorization["owner_id"],
                exclusion_epoch=case["epoch"],
                t_corte=artifacts["current_evidence"]["t_corte"],
                failure_reason=failure_reason, now=now)
        except latch.Blocked as exc:
            if str(exc) == "closeout-conflict":
                raise RecoveryBlocked("recovery-conflict",
                                      "closeout-present") from None
            raise latch.Blocked("recovery-closeout-unverified") from None
        row = {key: value for key, value in closed.items() if key != "version_id"}
        result = self._append_extraordinary(
            case, state="released-after-insufficient-evidence",
            reason="insufficient-evidence-closed", detail=None,
            evidence=[owner_blob["sha256"], verifier_blob["sha256"]],
            now=now, epoch=case["epoch"],
            manifest_sha256=manifest_slot["sha256"],
            approval_sha256=owner_blob["sha256"],
            closeout_sha256=_sha(_raw(row)))
        result["closeout_version_id"] = closed["version_id"]
        result["closeout_sha256"] = _sha(_raw(row))
        return result

    def prepare_extraordinary_reservation(self, pin, *, reservation, now):
        """Mint the successor nonce dispatcher-side before dual signing.

        Returns a validated reservation copy whose ``successor_nonce`` was
        generated here with a CSPRNG (``secrets.token_hex``) and recorded
        as a content-addressed mint blob in the dossier. The approvers
        must sign exactly this returned payload; ``grant`` and
        ``require_extraordinary_successor`` reject any nonce without the
        matching mint blob, so an approver-chosen nonce cannot be granted
        even if both signatures are otherwise valid. Any nonce in the
        supplied template is replaced, never trusted. ``now`` is accepted
        for symmetry with the other transitions; the mint record itself
        is deliberately deterministic (see ``NONCE_MINT_SCHEMA``).
        """
        case = self._case_after(pin)
        self._require_state(case, "released-after-insufficient-evidence")
        current = self._require_latch(case)
        if type(reservation) is not dict:
            raise RecoveryBlocked("recovery-invalid", "evidence-invalid")
        nonce = latch.generate_successor_nonce()
        while nonce == current["row"]["nonce"]:
            nonce = latch.generate_successor_nonce()
        candidate = dict(reservation, successor_nonce=nonce)
        try:
            candidate = recovery.validate_reservation(candidate)
        except (ValueError, TypeError, KeyError):
            raise RecoveryBlocked("recovery-invalid",
                                  "evidence-invalid") from None
        mint = build_nonce_mint(
            correlation_id=case["claim"]["correlation_id"],
            exclusion_epoch=case["epoch"], successor_nonce=nonce)
        self.dossier.put_evidence(case["claim"]["correlation_id"],
                                  _raw(mint))
        return candidate

    def grant_extraordinary_reservation(self, pin, *, reservation,
                                         owner_approval, verifier_approval,
                                         revalidation_manifest, now):
        """released-after-insufficient-evidence -> reservation-committed.

        The one typed create-only reservation for one concrete Gen16 plan,
        dual-approved over its canonical payload. No TTL: an expired window
        only prevents use. This event is the only extraordinary grant.
        """
        case = self._case_after(pin)
        claim = case["claim"]
        if case["state"] == "extraordinary-reservation-committed":
            stored, _slot = self._slot_reservation(case)
            stored_owner, stored_verifier = self._read_approval_pair(
                case["events"][-1])
            if (type(reservation) is not dict or stored != reservation
                    or stored_owner != owner_approval
                    or stored_verifier != verifier_approval):
                raise RecoveryBlocked("recovery-conflict", "closeout-present")
            return {"state": "extraordinary-reservation-committed",
                    "ordinal": case["ordinal"], "epoch": case["epoch"],
                    "idempotent": True,
                    "reservation_sha256": case["events"][-1]["reservation_sha256"]}
        self._require_state(case, "released-after-insufficient-evidence")
        closed = case["closeout"]
        if closed is None:
            raise latch.Blocked("recovery-closeout-missing")
        current_latch = self._require_latch(case)
        try:
            reservation = recovery.validate_reservation(reservation)
            revalidation = recovery.validate_extraordinary_manifest(
                revalidation_manifest)
        except (ValueError, TypeError, KeyError):
            raise RecoveryBlocked("recovery-invalid", "evidence-invalid") from None
        self._require_reservation_binds(reservation, case, closed)
        if (reservation["successor_nonce"] == current_latch["row"]["nonce"]
                or reservation["successor_run_id"]
                == current_latch["row"]["run_id"]
                or reservation["successor_correlation_id"]
                == claim["correlation_id"]):
            raise RecoveryBlocked("recovery-unauthorized", "authorization-mismatch")
        if (revalidation["correlation_id"] != claim["correlation_id"]
                or revalidation["epoch"] != case["epoch"]
                or _sha(_raw(revalidation))
                != reservation["revalidation_manifest_sha256"]):
            raise RecoveryBlocked("recovery-invalid", "evidence-invalid")
        self._require_revalidation(case, revalidation, reservation)
        now_text = _time(now)
        if not (dt.datetime.fromisoformat(reservation["window_start"])
                <= dt.datetime.fromisoformat(now_text)
                <= dt.datetime.fromisoformat(reservation["window_end"])):
            raise RecoveryBlocked("recovery-unauthorized", "authorization-mismatch")
        self._verify_reserve_approvals(owner_approval, verifier_approval,
                                       reservation, now_text, case=case)
        self._require_nonce_minted(case, reservation)
        written_manifest = self.dossier.put_extraordinary_manifest(revalidation)
        if written_manifest["sha256"] != reservation["revalidation_manifest_sha256"]:
            raise latch.Blocked("recovery-manifest-unverified")
        written = self.dossier.put_extraordinary_reservation(reservation)
        owner_blob = self.dossier.put_evidence(claim["correlation_id"],
                                               _raw(owner_approval))
        verifier_blob = self.dossier.put_evidence(claim["correlation_id"],
                                                  _raw(verifier_approval))
        row = {key: value for key, value in closed.items() if key != "version_id"}
        result = self._append_extraordinary(
            case, state="extraordinary-reservation-committed",
            reason="extraordinary-reservation-granted", detail=None,
            evidence=[owner_blob["sha256"], verifier_blob["sha256"]],
            now=now, epoch=case["epoch"],
            manifest_sha256=written_manifest["sha256"],
            approval_sha256=owner_blob["sha256"],
            closeout_sha256=_sha(_raw(row)),
            reservation_sha256=written["sha256"])
        result["reservation_pin"] = {"version_id": written["version_id"],
                                     "sha256": written["sha256"]}
        result["reservation_key"] = written["key"]
        return result

    def require_extraordinary_successor(self, pin, *, predecessor, closeout,
                                        reservation_pin,
                                        successor_correlation_id, run_id,
                                        run_attempt, intake_version_id,
                                        intake_request_sha256, preflight, now):
        """Re-verify the committed reservation under the live exclusion."""
        case = self._case_after(pin)
        if case["grant"] != GRANT_EXTRAORDINARY or case["closeout"] != closeout:
            raise RecoveryBlocked("recovery-unauthorized", "authorization-missing")
        self._check_latch(case, predecessor)
        last = case["events"][-1]
        if (type(reservation_pin) is not dict
                or set(reservation_pin) != {"version_id", "sha256"}
                or reservation_pin.get("sha256") != last.get("reservation_sha256")):
            raise RecoveryBlocked("recovery-unauthorized", "authorization-mismatch")
        reservation, _pinned = self.dossier.read_extraordinary_reservation(
            case["claim"]["correlation_id"],
            version_id=reservation_pin["version_id"],
            sha256=reservation_pin["sha256"])
        self._require_reservation_binds(reservation, case, closeout)
        if (reservation["successor_correlation_id"] != successor_correlation_id
                or reservation["successor_run_id"] != run_id
                or reservation["successor_run_attempt"] != run_attempt
                or reservation["intake_version_id"] != intake_version_id
                or reservation["intake_request_sha256"]
                != intake_request_sha256
                or reservation["successor_nonce"]
                == predecessor["row"]["nonce"]):
            raise RecoveryBlocked("recovery-unauthorized", "authorization-mismatch")
        now_text = _time(now)
        if not (dt.datetime.fromisoformat(reservation["window_start"])
                <= dt.datetime.fromisoformat(now_text)
                <= dt.datetime.fromisoformat(reservation["window_end"])):
            raise RecoveryBlocked("recovery-unauthorized", "authorization-mismatch")
        try:
            checked_preflight = latch._validate_preflight(preflight)
        except Exception:
            raise RecoveryBlocked("recovery-invalid", "evidence-invalid") from None
        if checked_preflight.get("preflight_sha256") \
                != reservation["preflight_sha256"]:
            raise RecoveryBlocked("recovery-invalid", "evidence-invalid")
        manifest, _slot = self._read_extraordinary_manifest(
            case, last["manifest_sha256"], "revalidation")
        if _sha(_raw(manifest)) != reservation["revalidation_manifest_sha256"]:
            raise RecoveryBlocked("recovery-invalid", "evidence-invalid")
        self._require_revalidation(case, manifest, reservation)
        owner_approval, verifier_approval = self._read_approval_pair(last)
        self._verify_reserve_approvals(owner_approval, verifier_approval,
                                       reservation, now_text, case=case)
        self._require_nonce_minted(case, reservation)
        return dict(reservation)

    def consume_extraordinary_reservation(self, pin, *, reservation_pin,
                                          admission_version_id,
                                          admission_sha256,
                                          successor_correlation_id, now):
        """Commit the single attempt event consuming the reservation grant.

        Called by ``DispatchLatch.reserve`` after the create-only v2
        admission of CID16 and before the single latch CAS. Once durable,
        no second reserve can consume this grant.
        """
        case = self._case_after(pin)
        if case["grant"] != GRANT_EXTRAORDINARY:
            raise RecoveryBlocked("recovery-unauthorized", "authorization-missing")
        last = case["events"][-1]
        if (type(reservation_pin) is not dict
                or reservation_pin.get("sha256") != last.get("reservation_sha256")):
            raise RecoveryBlocked("recovery-unauthorized", "authorization-mismatch")
        reservation, _pinned = self.dossier.read_extraordinary_reservation(
            case["claim"]["correlation_id"],
            version_id=reservation_pin["version_id"],
            sha256=reservation_pin["sha256"])
        if reservation["successor_correlation_id"] != successor_correlation_id:
            raise RecoveryBlocked("recovery-unauthorized", "authorization-mismatch")
        return self._append_extraordinary(
            case, state="extraordinary-reserve-attempted",
            reason="extraordinary-reserve-attempted", detail=None,
            evidence=list(last.get("evidence") or []), now=now,
            epoch=case["epoch"], manifest_sha256=last["manifest_sha256"],
            approval_sha256=last["approval_sha256"],
            closeout_sha256=last["closeout_sha256"],
            reservation_sha256=last["reservation_sha256"],
            admission_version_id=latch._version(admission_version_id),
            admission_sha256=admission_sha256)

    def _append_reserved_event(self, case, now):
        last = case["events"][-1]
        return self._append_extraordinary(
            case, state="extraordinary-reserved",
            reason="extraordinary-reserved", detail=None,
            evidence=list(last.get("evidence") or []), now=now,
            epoch=case["epoch"], manifest_sha256=last["manifest_sha256"],
            approval_sha256=last["approval_sha256"],
            closeout_sha256=last["closeout_sha256"],
            reservation_sha256=last["reservation_sha256"],
            admission_version_id=last.get("admission_version_id"),
            admission_sha256=last.get("admission_sha256"))

    def _successor_summary(self, successor, reservation):
        row = successor["row"]
        return {"state": "successor-reserved", "generation": row["generation"],
                "correlation_id": row["correlation_id"], "nonce": row["nonce"],
                "etag": successor["etag"], "version_id": successor["version_id"],
                "deployment_verified": False, "execution_authorized": False,
                "reservation_sha256": _sha(_raw(reservation))}

    def deliver_extraordinary_successor(self, pin, *, dispatcher,
                                        correlation_id, version_id,
                                        request_sha256, run_id, run_attempt,
                                        now, alert, preflight):
        """Deliver reserved(16) through the one extraordinary latch CAS.

        A lost CAS acknowledgement leaves the grant consumed in the
        attempted state; a later call may only confirm that exact reserved
        row (reconciliation), never run the CAS again.
        """
        case = self._case_after(pin)
        if case["state"] in ("extraordinary-reserve-attempted",
                             "extraordinary-reserved"):
            last = case["events"][-1]
            reservation, _pinned = self._slot_reservation(
                case, expected_sha256=last["reservation_sha256"])
            try:
                successor = dispatcher.inspect()
            except Exception:
                raise latch.Blocked("successor-reservation-unverified") from None
            if successor is None:
                raise latch.Blocked("successor-reservation-unverified")
            row = successor["row"]
            if (row["generation"] != 16 or row["phase"] != "reserved"
                    or row["command_id"] is not None
                    or row["correlation_id"] != reservation["successor_correlation_id"]
                    or row["run_id"] != reservation["successor_run_id"]
                    or row["nonce"] != reservation["successor_nonce"]):
                raise latch.Blocked("successor-reservation-unverified")
            dispatcher.read_history(
                row["correlation_id"],
                version_id=last["admission_version_id"],
                sha256=last["admission_sha256"])
            if case["state"] == "extraordinary-reserved":
                return self._successor_summary(successor, reservation)
            self._append_reserved_event(case, now)
            return self._successor_summary(successor, reservation)
        if case["grant"] != GRANT_EXTRAORDINARY:
            raise RecoveryBlocked("recovery-unauthorized", "authorization-missing")
        if alert != "none":
            raise RecoveryBlocked("recovery-conflict", "alert-active")
        current_latch = self._require_latch(case)
        claim = case["claim"]
        if (not _hex(correlation_id) or correlation_id == claim["correlation_id"]
                or run_id == current_latch["row"]["run_id"]):
            raise RecoveryBlocked("recovery-invalid", "record-invalid")
        reservation, reservation_slot = self._slot_reservation(
            case, expected_sha256=case["events"][-1]["reservation_sha256"])
        try:
            successor = dispatcher.reserve(
                correlation_id, version_id=version_id,
                request_sha256=request_sha256, run_id=run_id,
                run_attempt=run_attempt, now=now, preflight=preflight,
                extraordinary_reservation={
                    "case_pin": pin,
                    "reservation_pin": {
                        "version_id": reservation_slot["version_id"],
                        "sha256": reservation_slot["sha256"]}},
                extraordinary_dossier=self.dossier,
                extraordinary_approval_verifier=self.approval_verifier,
                extraordinary_pinned_keys=self.pinned_keys)
        except Exception:
            raise latch.Blocked("successor-reservation-blocked") from None
        try:
            current = dispatcher.inspect()
        except Exception:
            raise latch.Blocked("successor-reservation-unverified") from None
        if current != successor:
            raise latch.Blocked("successor-reservation-unverified")
        row = successor["row"]
        if (row["generation"] != 16 or row["phase"] != "reserved"
                or row["command_id"] is not None
                or row["correlation_id"] != correlation_id
                or row["run_id"] != run_id
                or row["nonce"] != reservation["successor_nonce"]):
            raise latch.Blocked("successor-reservation-unverified")
        case = self._case_after(pin)
        if case["state"] != "extraordinary-reserve-attempted":
            raise latch.Blocked("successor-reservation-unverified")
        self._append_reserved_event(case, now)
        return self._successor_summary(successor, reservation)

    def require_successor(self, pin, *, predecessor, closeout):
        """Require the durable grant for the exact row that reserve will CAS."""
        case = self._case_after(pin)
        if case["grant"] != GRANT_SUCCESSOR or case["closeout"] != closeout:
            raise RecoveryBlocked("recovery-unauthorized", "authorization-missing")
        self._check_latch(case, predecessor)
        cid = closeout["correlation_id"]
        last = case["events"][-1]
        if len(last["evidence"]) != 1 or closeout["manifest_key"] != recovery.manifest_key(cid):
            raise RecoveryBlocked("recovery-invalid", "record-invalid")
        verifier = self._read_verifier(cid, case["events"][-2])
        approval = validate_approval(requests._json(_content(
            self.dossier.read_evidence(cid, last["approval_sha256"]))))
        revalidation = validate_revalidation(requests._json(_content(
            self.dossier.read_evidence(cid, last["evidence"][0]))))
        binding = {"correlation_id": cid, "generation": closeout["generation"],
                   "latch_etag": closeout["latch_etag"], "epoch": case["epoch"],
                   "manifest_sha256": closeout["manifest_sha256"]}
        if (any(proof[key] != value for proof in (approval, revalidation)
                for key, value in binding.items())
                or any(approval[key] != closeout[key] for key in ("owner_id", "owner_attestation"))
                or any(verifier[key] != closeout[key] for key in
                       ("verifier_id", "verifier_attestation", "evidence_sha256"))):
            raise RecoveryBlocked("recovery-unauthorized", "authorization-mismatch")
        self.dossier.read_pinned(closeout["manifest_key"],
                               version_id=closeout["manifest_version_id"],
                               sha256=closeout["manifest_sha256"])

    def deliver_successor(self, pin, *, dispatcher, correlation_id, version_id,
                          request_sha256, run_id, run_attempt, now, alert, preflight):
        """Deliver reserved(g+1) through the one successor latch CAS.

        This is the only latch write in the recovery path. It never sends,
        never retries a lost CAS and never reuses the failed correlation.
        """
        case = self._case_after(pin)
        if case["grant"] != GRANT_SUCCESSOR:
            raise RecoveryBlocked("recovery-unauthorized", "authorization-missing")
        closed = case["closeout"]
        current_latch = self._require_latch(case)
        if alert != "none":
            raise RecoveryBlocked("recovery-conflict", "alert-active")
        claim = case["claim"]
        if (not _hex(correlation_id) or correlation_id == claim["correlation_id"]
                or run_id == current_latch["row"]["run_id"]):
            raise RecoveryBlocked("recovery-invalid", "record-invalid")
        try:
            successor = dispatcher.reserve(
                correlation_id, version_id=version_id,
                request_sha256=request_sha256, run_id=run_id,
                run_attempt=run_attempt, now=now, recovery_pin=pin,
                recovery_dossier=self.dossier, preflight=preflight)
        except Exception:
            raise latch.Blocked("successor-reservation-blocked") from None
        try:
            current = dispatcher.inspect()
        except Exception:
            raise latch.Blocked("successor-reservation-unverified") from None
        if current != successor:
            raise latch.Blocked("successor-reservation-unverified")
        row = successor["row"]
        if (row["generation"] != closed["generation"] + 1
                or row["phase"] != "reserved" or row["command_id"] is not None
                or row["correlation_id"] != correlation_id
                or row["run_id"] != run_id
                or row["nonce"] == current_latch["row"]["nonce"]):
            raise latch.Blocked("successor-reservation-unverified")
        return {"state": "successor-reserved", "generation": row["generation"],
                "correlation_id": row["correlation_id"], "nonce": row["nonce"],
                "etag": successor["etag"], "version_id": successor["version_id"],
                "deployment_verified": False, "execution_authorized": False}


def _content(slot):
    import base64
    return base64.b64decode(slot["row"]["content_b64"], validate=True)
