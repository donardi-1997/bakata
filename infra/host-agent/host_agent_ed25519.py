"""Host Agent Ed25519 act verification (offline contract increment).

Implements the verification half of docs/host-agent-ed25519-contract.md:

* four purposes (owner, verifier, host-identity, observer), one key per
  purpose, closed payload schemas;
* domain-separated message ``bakata-ed25519-v1|<purpose>|<sha256hex>``;
* a pinned public-key registry with validity, revocation and derived key_id;
* per-key sequence watermark (anti-replay);
* an append-only external anchor chain signed by the owner key.

This module never reads, generates or stores private keys.  It only uses
registered Ed25519 public keys.  No AWS, network or host access.
"""
from dataclasses import dataclass
import base64
import datetime as dt
import hashlib
import re

import host_agent_envelope as envelope

ACT_SCHEMA = "bakata-host-agent-act-v1"
REGISTRY_SCHEMA = "bakata-host-agent-ed25519-registry-v1"
ANCHOR_SCHEMA = "bakata-host-agent-ed25519-anchor-v1"
DOMAIN = b"bakata-ed25519-v1"
ANCHOR_DOMAIN = b"bakata-host-agent-ed25519-anchor-v1"
PURPOSES = frozenset(("owner-authorization", "verifier-attestation", "host-identity",
                      "observer-attestation"))
MAX_INT = 10**16 - 1
HEX64 = re.compile(r"\A[a-f0-9]{64}\Z")
TOKEN = re.compile(r"\A[A-Za-z0-9._-]{1,64}\Z")
KEY_ID = re.compile(r"\A(owner-authorization|verifier-attestation|host-identity|observer-attestation)-[0-9]{1,6}-[a-f0-9]{12}\Z")
DESTINATION = re.compile(r"\A[A-Za-z0-9._:/-]{1,256}\Z")
STATES = frozenset(("pass", "fail", "manual"))

ACT_FIELDS = frozenset(("schema", "purpose", "key_id", "alg", "signed_at",
                       "sequence", "payload", "signature_ed25519"))
REGISTRY_FIELDS = frozenset(("schema", "updated_at", "keys"))
KEY_FIELDS = frozenset(("key_id", "purpose", "public_key", "not_before",
                       "not_after", "revoked_at"))
ANCHOR_FIELDS = frozenset(("schema", "ledger_seq", "entry_sha256", "keys_sha256",
                          "anchored_at", "prev_anchor_sha256", "key_id", "alg",
                          "signature_ed25519"))
GENESIS = "0" * 64

try:  # fail closed if the verifier host lacks the crypto library
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
except ImportError:  # pragma: no cover - exercised only without dependency
    Ed25519PublicKey = None
    InvalidSignature = Exception


class Invalid(ValueError):
    """Verification failed closed; ``str(exc)`` is a stable reason code."""


def _int(value, name, *, positive=False):
    if type(value) is not int or not 0 <= value <= MAX_INT or (positive and value == 0):
        raise Invalid("invalid-" + name)
    return value


def _token(value, name):
    if type(value) is not str or TOKEN.fullmatch(value) is None:
        raise Invalid("invalid-" + name)
    return value


def _hex64(value, name):
    if type(value) is not str or HEX64.fullmatch(value) is None:
        raise Invalid("invalid-" + name)
    return value


def _no_floats(value):
    if isinstance(value, float):
        raise Invalid("invalid-number")
    if isinstance(value, dict):
        for item in value.values():
            _no_floats(item)
    elif isinstance(value, list):
        for item in value:
            _no_floats(item)


def canonical(value):
    _no_floats(value)
    raw = envelope.canonical(value)
    if len(raw) > envelope.MAX_BYTES:
        raise Invalid("oversized-act")
    return raw


def _b64d(value, *, size, name):
    if type(value) is not str or not value or "=" in value:
        raise Invalid("invalid-" + name)
    if re.fullmatch(r"[A-Za-z0-9_-]+", value) is None:
        raise Invalid("invalid-" + name)
    try:
        raw = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
    except Exception:
        raise Invalid("invalid-" + name) from None
    if (len(raw) != size or
            base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii") != value):
        raise Invalid("invalid-" + name)
    return raw


def _public_key(entry):
    if Ed25519PublicKey is None:
        raise Invalid("crypto-unavailable")
    return Ed25519PublicKey.from_public_bytes(
        _b64d(entry.public_key, size=32, name="public-key"))


def key_id_for(purpose, public_key_b64, generation=1):
    if type(purpose) is not str or purpose not in PURPOSES:
        raise Invalid("unknown-purpose")
    if type(generation) is not int or not 1 <= generation <= 999999:
        raise Invalid("invalid-key-generation")
    raw = _b64d(public_key_b64, size=32, name="public-key")
    return "%s-%d-%s" % (purpose, generation, hashlib.sha256(raw).hexdigest()[:12])


@dataclass(frozen=True)
class RegisteredKey:
    key_id: str
    purpose: str
    public_key: str
    not_before: int
    not_after: int
    revoked_at: int | None

    def reason(self, signed_at):
        if signed_at < self.not_before or signed_at >= self.not_after:
            return "key-not-valid-at-signed-at"
        if self.revoked_at is not None and signed_at >= self.revoked_at:
            return "key-revoked-at-signed-at"
        return None


class Registry:
    def __init__(self, updated_at, keys):
        self.updated_at = updated_at
        self.keys = keys

    @classmethod
    def from_document(cls, raw):
        row = envelope.json_object(envelope._bounded(raw))
        if set(row) != REGISTRY_FIELDS or row.get("schema") != REGISTRY_SCHEMA:
            raise Invalid("invalid-registry-fields")
        if envelope.canonical(row) != raw:
            raise Invalid("noncanonical-registry")
        updated_at = _int(row["updated_at"], "registry-updated-at")
        entries = row["keys"]
        if type(entries) is not list or not entries:
            raise Invalid("invalid-registry-keys")
        keys = {}
        public_keys = set()
        for item in entries:
            if type(item) is not dict or set(item) != KEY_FIELDS:
                raise Invalid("invalid-key-fields")
            key_id = item["key_id"]
            if type(key_id) is not str or KEY_ID.fullmatch(key_id) is None:
                raise Invalid("invalid-key-id")
            purpose = item["purpose"]
            if type(purpose) is not str or purpose not in PURPOSES:
                raise Invalid("invalid-key-purpose")
            public_key = item["public_key"]
            generation = int(key_id.rsplit("-", 2)[1])
            if key_id != key_id_for(purpose, public_key, generation):
                raise Invalid("key-id-does-not-match-public-key")
            not_before = _int(item["not_before"], "key-not-before")
            not_after = _int(item["not_after"], "key-not-after")
            if not_after <= not_before:
                raise Invalid("invalid-key-window")
            revoked_at = item["revoked_at"]
            if revoked_at is not None:
                _int(revoked_at, "key-revoked-at")
            if key_id in keys:
                raise Invalid("duplicate-key-id")
            if public_key in public_keys:
                raise Invalid("reused-public-key")
            public_keys.add(public_key)
            keys[key_id] = RegisteredKey(key_id, purpose, public_key,
                                         not_before, not_after, revoked_at)
        return cls(updated_at, keys)

    def resolve(self, key_id, purpose, signed_at):
        entry = self.keys.get(key_id)
        if entry is None:
            raise Invalid("unknown-key-id")
        if entry.purpose != purpose:
            raise Invalid("key-purpose-mismatch")
        reason = entry.reason(signed_at)
        if reason is not None:
            raise Invalid(reason)
        return entry


def check_registry_succession(previous_raw, new_raw):
    """Ceremony-time rule: a new registry may only extend the previous one.

    Offline-verifiable without any key: ``updated_at`` strictly increases, no
    key disappears or changes (public key, purpose, validity), and a
    revocation, once recorded, is never lifted or moved. Rotation therefore
    adds a new ``key_id`` and revokes the old one; it can never re-enable a
    key by restoring an older document.
    """
    previous = Registry.from_document(previous_raw)
    new = Registry.from_document(new_raw)
    if new.updated_at <= previous.updated_at:
        raise Invalid("registry-not-newer")
    for key_id, old in previous.keys.items():
        current = new.keys.get(key_id)
        if current is None:
            raise Invalid("registry-key-removed")
        if (current.purpose, current.public_key, current.not_before,
                current.not_after) != (old.purpose, old.public_key,
                                       old.not_before, old.not_after):
            raise Invalid("registry-key-changed")
        if old.revoked_at is not None and current.revoked_at != old.revoked_at:
            raise Invalid("registry-revocation-lifted")
    return new


def _pin_time(value):
    if type(value) is not str:
        raise Invalid("invalid-control-pin")
    try:
        stamp = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise Invalid("invalid-control-pin") from None
    if stamp.tzinfo is None:
        raise Invalid("invalid-control-pin")
    return int(stamp.timestamp())


CONTROL_ROLES = {"owner-authorization": "owner", "verifier-attestation": "verifier",
                 "observer-attestation": "observer"}


def registry_matches_pins(registry_document, pinned_keys):
    """Bind the Host registry to Control's independently held key pins.

    ``pinned_keys`` is the ``release_dual_approval`` structure
    ``{role: {key_id: {public_key_b64, fingerprint, revoked, valid_from,
    valid_until}}}``. Keys are matched by public-key fingerprint (the two
    systems name keys differently), both directions: every Host owner or
    verifier key must be pinned in the same role with identical validity and
    revocation state, and every unrevoked Control pin must exist in the Host
    registry. ``host-identity`` keys are Host-only and never pinned by
    Control (D-E4). Returns the matched fingerprints per role.
    """
    registry = Registry.from_document(registry_document)
    if type(pinned_keys) is not dict:
        raise Invalid("control-pins-unavailable")
    seen = {role: set() for role in CONTROL_ROLES.values()}
    for entry in registry.keys.values():
        role = CONTROL_ROLES.get(entry.purpose)
        if role is None:
            continue
        raw = _b64d(entry.public_key, size=32, name="public-key")
        fingerprint = hashlib.sha256(raw).hexdigest()
        pins = pinned_keys.get(role)
        if type(pins) is not dict:
            raise Invalid("control-pin-missing")
        matches = [pin for pin in pins.values() if type(pin) is dict
                   and pin.get("fingerprint") == fingerprint]
        if len(matches) != 1:
            raise Invalid("control-pin-missing")
        pin = matches[0]
        try:
            pinned_raw = base64.b64decode(pin.get("public_key_b64"), validate=True)
        except Exception:
            raise Invalid("invalid-control-pin") from None
        if pinned_raw != raw or hashlib.sha256(pinned_raw).hexdigest() != fingerprint:
            raise Invalid("control-pin-key-mismatch")
        if (_pin_time(pin.get("valid_from")) != entry.not_before
                or _pin_time(pin.get("valid_until")) != entry.not_after):
            raise Invalid("control-pin-validity-mismatch")
        if type(pin.get("revoked")) is not bool or pin["revoked"] != (
                entry.revoked_at is not None):
            raise Invalid("control-pin-revocation-mismatch")
        seen[role].add(fingerprint)
    for role, pins in pinned_keys.items():
        if role not in seen:
            continue
        for pin in (pins.values() if type(pins) is dict else ()):
            if (type(pin) is dict and pin.get("revoked") is False
                    and pin.get("fingerprint") not in seen[role]):
                raise Invalid("control-pin-not-in-host-registry")
    return {role: sorted(values) for role, values in seen.items()}


PIN_ROLES = dict(CONTROL_ROLES, **{"host-identity": "host-identity"})


def _pin_stamp(epoch):
    return dt.datetime.fromtimestamp(epoch, dt.timezone.utc).isoformat()


def control_pins_from_registry(registry_document):
    """Project Control's own signed registry onto the Control key pins.

    Returns the ``release_dual_approval`` layout ``{role: {key_id:
    {public_key_b64, fingerprint, revoked, valid_from, valid_until}}}`` for the
    Control signer roles (owner, verifier, observer). ``host-identity`` entries
    are projected only as the independent exclusion list the closeout consumer
    requires (``pinned_keys["host-identity"]``); they are never a trust root
    (D-E4). Validity and revocation are copied exactly from the registry, so
    ``registry_matches_pins`` accepts the projection bidirectionally.
    """
    registry = Registry.from_document(registry_document)
    pins = {role: {} for role in PIN_ROLES.values()}
    for entry in registry.keys.values():
        role = PIN_ROLES.get(entry.purpose)
        if role is None:
            continue
        raw = _b64d(entry.public_key, size=32, name="public-key")
        pins[role][entry.key_id] = {
            "public_key_b64": base64.b64encode(raw).decode("ascii"),
            "fingerprint": hashlib.sha256(raw).hexdigest(),
            "revoked": entry.revoked_at is not None,
            "valid_from": _pin_stamp(entry.not_before),
            "valid_until": _pin_stamp(entry.not_after),
        }
    return pins


PAYLOAD_FIELDS = {
    "owner-authorization": frozenset((
        "operation_id", "type", "parameters_sha256", "host_id", "host_epoch",
        "sequence", "not_before", "claim_before", "destination")),
    "verifier-attestation": frozenset((
        "correlation_id", "evidence_sha256", "interval_start", "interval_end",
        "results", "verifier_identity", "execution_authorized")),
    "host-identity": frozenset((
        "operation_id", "nonce", "host_id", "host_epoch", "sequence",
        "slot_version_id", "slot_sha256", "claim_version_id", "claim_sha256",
        "approval_version_id", "approval_sha256", "state", "reason",
        "observed_at")),
    "observer-attestation": frozenset((
        "correlation_id", "operation_id", "receipt_sha256", "evidence_sha256",
        "observed_at", "observer_identity", "execution_authorized")),
}
OPTIONAL_PAYLOAD_FIELDS = {
    "owner-authorization": frozenset(("install", "approval_sha256", "nonce")),
    "verifier-attestation": frozenset(),
    "host-identity": frozenset(),
    "observer-attestation": frozenset(),
}


def _validate_payload(purpose, payload):
    if type(payload) is not dict:
        raise Invalid("invalid-payload")
    fields = PAYLOAD_FIELDS[purpose]
    if not fields <= set(payload) or set(payload) - fields - OPTIONAL_PAYLOAD_FIELDS[purpose]:
        raise Invalid("invalid-payload-fields")
    if purpose == "owner-authorization":
        _hex64(payload["operation_id"], "operation-id")
        _token(payload["type"], "type")
        _hex64(payload["parameters_sha256"], "parameters-sha256")
        if not envelope._matches(payload["host_id"], envelope.HOST_ID):
            raise Invalid("invalid-host-id")
        _int(payload["host_epoch"], "host-epoch", positive=True)
        _int(payload["sequence"], "sequence", positive=True)
        _int(payload["not_before"], "not-before")
        _int(payload["claim_before"], "claim-before")
        if payload["claim_before"] <= payload["not_before"]:
            raise Invalid("invalid-claim-window")
        if type(payload["destination"]) is not str or DESTINATION.fullmatch(payload["destination"]) is None:
            raise Invalid("invalid-destination")
        if "approval_sha256" in payload or "nonce" in payload:
            _hex64(payload.get("approval_sha256"), "approval-sha256")
            _hex64(payload.get("nonce"), "nonce")
        is_install = payload["type"] in ("install", "release.install")
        if is_install and "install" not in payload:
            raise Invalid("invalid-install")
        if "install" in payload:
            install = payload["install"]
            if not is_install or type(install) is not dict or set(install) != {
                    "latch_generation", "latch_nonce", "reserve_pins"}:
                raise Invalid("invalid-install")
            _int(install["latch_generation"], "latch-generation", positive=True)
            _hex64(install["latch_nonce"], "latch-nonce")
            pins = install["reserve_pins"]
            if type(pins) is not list or not pins:
                raise Invalid("invalid-reserve-pins")
            for pin in pins:
                _hex64(pin, "reserve-pin")
    elif purpose == "verifier-attestation":
        _token(payload["correlation_id"], "correlation-id")
        _hex64(payload["evidence_sha256"], "evidence-sha256")
        _int(payload["interval_start"], "interval-start")
        _int(payload["interval_end"], "interval-end")
        if payload["interval_end"] < payload["interval_start"]:
            raise Invalid("invalid-interval")
        results = payload["results"]
        if type(results) is not dict or not results:
            raise Invalid("invalid-results")
        for name, value in results.items():
            _token(name, "result-name")
            if value not in ("PASS", "FAIL"):
                raise Invalid("invalid-result-value")
        _token(payload["verifier_identity"], "verifier-identity")
        if type(payload["execution_authorized"]) is not bool:
            raise Invalid("invalid-execution-authorized")
        if payload["execution_authorized"]:
            raise Invalid("attestation-cannot-authorize-execution")
    elif purpose == "observer-attestation":
        _token(payload["correlation_id"], "correlation-id")
        _hex64(payload["operation_id"], "operation-id")
        _hex64(payload["receipt_sha256"], "receipt-sha256")
        _hex64(payload["evidence_sha256"], "evidence-sha256")
        _int(payload["observed_at"], "observed-at")
        _token(payload["observer_identity"], "observer-identity")
        if type(payload["execution_authorized"]) is not bool:
            raise Invalid("invalid-execution-authorized")
        if payload["execution_authorized"]:
            raise Invalid("attestation-cannot-authorize-execution")
    else:
        _hex64(payload["operation_id"], "operation-id")
        _hex64(payload["nonce"], "nonce")
        if not envelope._matches(payload["host_id"], envelope.HOST_ID):
            raise Invalid("invalid-host-id")
        _int(payload["host_epoch"], "host-epoch", positive=True)
        _int(payload["sequence"], "sequence", positive=True)
        for name in ("slot_version_id", "claim_version_id", "approval_version_id"):
            _token(payload[name], name)
        for name in ("slot_sha256", "claim_sha256", "approval_sha256"):
            _hex64(payload[name], name.replace("_", "-"))
        _token(payload["state"], "state")
        _token(payload["reason"], "reason")
        _int(payload["observed_at"], "observed-at")


def signing_message(document):
    purpose = document["purpose"]
    if type(purpose) is not str or purpose not in PURPOSES:
        raise Invalid("unknown-purpose")
    # Time and sequence control key eligibility and replay, so they must
    # be authenticated along with the payload.
    body = {name: document[name]
            for name in ("schema", "signed_at", "sequence", "payload")}
    digest = hashlib.sha256(canonical(body)).hexdigest().encode("ascii")
    return DOMAIN + b"|" + purpose.encode("ascii") + b"|" + digest


def verify_act(raw, registry_document, *, watermark=None, now, live=False):
    """Verify one signed act; returns the updated watermark.

    ``watermark`` maps key_id -> highest accepted sequence. ``now`` is
    required (5 s future skew). New execution additionally requires a
    key that is currently eligible; historical verification does not.
    """
    row = envelope.json_object(envelope._bounded(raw))
    if set(row) != ACT_FIELDS or row.get("schema") != ACT_SCHEMA:
        raise Invalid("invalid-act-fields")
    if envelope.canonical(row) != raw:
        raise Invalid("noncanonical-act")
    purpose = row["purpose"]
    if type(purpose) is not str or purpose not in PURPOSES:
        raise Invalid("unknown-purpose")
    if row["alg"] != "ed25519":
        raise Invalid("unsupported-alg")
    key_id = row["key_id"]
    if type(key_id) is not str or KEY_ID.fullmatch(key_id) is None:
        raise Invalid("invalid-key-id")
    signed_at = _int(row["signed_at"], "signed-at")
    _int(now, "now")
    if signed_at > now + 5:
        raise Invalid("signed-at-in-future")
    sequence = _int(row["sequence"], "sequence", positive=True)
    _validate_payload(purpose, row["payload"])
    payload = row["payload"]
    if purpose in ("owner-authorization", "host-identity"):
        if payload["sequence"] != sequence:
            raise Invalid("sequence-mismatch")
    if purpose == "owner-authorization":
        if not payload["not_before"] <= signed_at < payload["claim_before"]:
            raise Invalid("signed-at-outside-claim-window")
    registry = Registry.from_document(registry_document)
    entry = registry.resolve(key_id, purpose, signed_at)
    if live and entry.reason(now) is not None:
        raise Invalid("key-not-active")
    signature = _b64d(row["signature_ed25519"], size=64, name="signature")
    public_key = _public_key(entry)
    try:
        public_key.verify(signature, signing_message(row))
    except InvalidSignature:
        raise Invalid("invalid-signature") from None
    current = 0 if watermark is None else watermark.get(key_id, 0)
    _int(current, "watermark")
    if sequence <= current:
        raise Invalid("sequence-replay")
    updated = dict(watermark or {})
    updated[key_id] = sequence
    return updated


def check_observer_independence(registry_document, observer_key_id, *,
                                observer_identity, owner_identity,
                                verifier_identity):
    """Observer must be a different person AND a different key than the others.

    Key level: the observer ``observer-attestation`` key must resolve in the
    registry and share its public key with no owner, verifier or host-identity
    key (the registry already refuses reused keys; this is the explicit,
    verifier-time statement of the same rule). Identity level: the signed
    ``observer_identity`` must differ from the owner and verifier identities.
    Host-identity has no human identity: its only separator is the key.
    """
    registry = Registry.from_document(registry_document)
    observer = registry.keys.get(observer_key_id)
    if observer is None:
        raise Invalid("unknown-key-id")
    if observer.purpose != "observer-attestation":
        raise Invalid("key-purpose-mismatch")
    for other in registry.keys.values():
        if (other.key_id != observer.key_id and other.purpose != observer.purpose
                and other.public_key == observer.public_key):
            raise Invalid("observer-not-independent")
    mine = _token(observer_identity, "observer-identity")
    if mine in (_token(owner_identity, "owner-identity"),
                _token(verifier_identity, "verifier-identity")):
        raise Invalid("observer-not-independent")
    return observer


def anchor_signing_message(document):
    body = {key: value for key, value in document.items() if key != "signature_ed25519"}
    return ANCHOR_DOMAIN + b"|" + canonical(body)


def verify_anchor(raw, registry_document, *, previous_raw=None,
                  updated_at_floor=None, expected_registry_sha256=None,
                  max_age, now):
    """Verify a head anchor against the supplied current registry."""
    return _verify_anchor(raw, registry_document, previous_raw=previous_raw,
                          updated_at_floor=updated_at_floor,
                          expected_registry_sha256=expected_registry_sha256,
                          require_registry_match=True, max_age=max_age, now=now)


def _verify_anchor(raw, registry_document, *, previous_raw,
                   updated_at_floor, expected_registry_sha256,
                   require_registry_match, max_age, now):
    """Verify an external anchor and, when given, its chain to the previous.

    The anchor lives outside the restorable set; this function only checks
    its own signature, closed schema and monotonic chain.  Comparing the
    anchor head with the host ledger is the caller's obligation.
    """
    row = envelope.json_object(envelope._bounded(raw))
    if set(row) != ANCHOR_FIELDS or row.get("schema") != ANCHOR_SCHEMA:
        raise Invalid("invalid-anchor-fields")
    if envelope.canonical(row) != raw:
        raise Invalid("noncanonical-anchor")
    if row["alg"] != "ed25519":
        raise Invalid("unsupported-alg")
    ledger_seq = _int(row["ledger_seq"], "ledger-seq")
    _hex64(row["entry_sha256"], "entry-sha256")
    _hex64(row["keys_sha256"], "keys-sha256")
    anchored_at = _int(row["anchored_at"], "anchored-at")
    prev = _hex64(row["prev_anchor_sha256"], "prev-anchor-sha256")
    key_id = row["key_id"]
    if type(key_id) is not str or KEY_ID.fullmatch(key_id) is None:
        raise Invalid("invalid-key-id")
    registry = Registry.from_document(registry_document)
    if require_registry_match:
        if row["keys_sha256"] != hashlib.sha256(registry_document).hexdigest():
            raise Invalid("registry-digest-mismatch")
    if expected_registry_sha256 is not None:
        _hex64(expected_registry_sha256, "registry-sha256")
        if hashlib.sha256(registry_document).hexdigest() != expected_registry_sha256:
            raise Invalid("registry-digest-mismatch")
    if updated_at_floor is not None:
        _int(updated_at_floor, "registry-updated-at-floor")
        if registry.updated_at < updated_at_floor:
            raise Invalid("registry-rollback")
    entry = registry.resolve(key_id, "owner-authorization", anchored_at)
    signature = _b64d(row["signature_ed25519"], size=64, name="signature")
    public_key = _public_key(entry)
    try:
        public_key.verify(signature, anchor_signing_message(row))
    except InvalidSignature:
        raise Invalid("invalid-anchor-signature") from None
    _int(now, "now")
    if anchored_at > now + 5:
        raise Invalid("anchor-from-future")
    _int(max_age, "max-age", positive=True)
    if now - anchored_at > max_age:
        raise Invalid("anchor-stale")
    if previous_raw is not None:
        previous = envelope.json_object(previous_raw)
        if hashlib.sha256(previous_raw).hexdigest() != prev:
            raise Invalid("anchor-prev-mismatch")
        if ledger_seq <= _int(previous["ledger_seq"], "ledger-seq"):
            raise Invalid("anchor-ledger-rollback")
        if anchored_at <= _int(previous["anchored_at"], "anchored-at"):
            raise Invalid("anchor-time-rollback")
    elif prev != GENESIS:
        raise Invalid("anchor-chain-missing")
    return row


def verify_anchor_chain(raws, registry_document, *, updated_at_floor=None,
                       expected_registry_sha256=None, max_age, now):
    """Verify an ordered anchor chain from genesis to head.

    Only the head anchor must match the current registry digest; earlier
    anchors are bound by their signed prev hash and the chain.
    """
    if type(raws) is not list or not raws:
        raise Invalid("invalid-anchor-chain")
    previous = None
    head = None
    for index, raw in enumerate(raws):
        head = _verify_anchor(raw, registry_document, previous_raw=previous,
                              updated_at_floor=updated_at_floor,
                              expected_registry_sha256=expected_registry_sha256,
                              require_registry_match=(index == len(raws) - 1),
                              max_age=max_age, now=now)
        previous = raw
    return head
