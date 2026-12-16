"""Ed25519 dual approval for the extraordinary Gen15 -> Gen16 succession.

Offline contract only. This module never generates a key, never signs and
contains no key material. A trusted adapter outside the dossier pins the
public keys and injects either this module's ``cryptography``-backed verifier
or its own verifier callable with the same ``(public_key, message,
signature) -> bool`` shape. Missing library, missing pin, revoked/expired
key, wrong role/purpose, a reused signer/key or an opaque 64-hex
"attestation" all fail closed.

Coordination contract with A1 (see
``docs/bakata-gen16-extraordinary-succession.md`` for the full text):

- purposes are distinct per signer role *and* per act (closeout vs reserve);
  both signers sign the same canonical payload digest for that act;
- ``key_id`` names a pinned entry: ``{"owner": {key_id: entry},
  "verifier": {key_id: entry}}`` where an entry is
  ``{public_key_b64, fingerprint, revoked, valid_from, valid_until}`` and
  ``fingerprint`` is the SHA-256 of the raw 32-byte Ed25519 public key;
- rotation adds a new ``key_id`` entry (overlap allowed while both are
  unrevoked and in validity); revocation is fail-closed: a revoked pin is
  rejected even for an approval signed while it was valid, so a CAS after
  revocation needs fresh approvals under a live key;
- the pinned store lives outside the dossier, outside the runner and
  outside the host; nothing here reads it from storage or the environment.
"""
import base64
import binascii
import datetime as dt
import hashlib
import re

import release_request_api as requests

DOMAIN = "bakata-extraordinary-successor-v1"
SCHEMA = "bakata-control-extraordinary-approval-v1"
APPROVAL_FIELDS = frozenset((
    "schema", "purpose", "role", "signer_id", "key_id", "fingerprint",
    "payload_sha256", "signature_b64", "signed_at", "execution_authorized"))
ROLES = frozenset(("owner", "verifier", "observer"))
KEY_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
HEX64 = re.compile(r"[0-9a-f]{64}")

# One purpose per (act, role). The reserve act keeps the Sol payload purpose
# ``extraordinary-gen15-reserve-gen16`` as its base and separates the roles
# by suffix, so an owner signature can never verify as a verifier signature.
PURPOSE_CLOSEOUT_OWNER = "extraordinary-gen15-closeout-owner"
PURPOSE_CLOSEOUT_VERIFIER = "extraordinary-gen15-closeout-verifier"
PURPOSE_RESERVE_OWNER = "extraordinary-gen15-reserve-gen16-owner"
PURPOSE_RESERVE_VERIFIER = "extraordinary-gen15-reserve-gen16-verifier"
RESERVE_PURPOSE = "extraordinary-gen15-reserve-gen16"
CLOSEOUT_PURPOSES = {"owner": PURPOSE_CLOSEOUT_OWNER,
                     "verifier": PURPOSE_CLOSEOUT_VERIFIER}
RESERVE_PURPOSES = {"owner": PURPOSE_RESERVE_OWNER,
                    "verifier": PURPOSE_RESERVE_VERIFIER}


class ApprovalBlocked(ValueError):
    """Fail closed; callers translate this to their own blocked reason."""


def _time(value):
    if isinstance(value, dt.datetime):
        if value.tzinfo is None:
            raise ApprovalBlocked("approval-invalid-time")
        return value.astimezone(dt.timezone.utc).isoformat()
    if not isinstance(value, str) or len(value) > 40:
        raise ApprovalBlocked("approval-invalid-time")
    try:
        stamp = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (TypeError, ValueError, OverflowError):
        raise ApprovalBlocked("approval-invalid-time") from None
    if stamp.tzinfo is None:
        raise ApprovalBlocked("approval-invalid-time")
    return stamp.astimezone(dt.timezone.utc).isoformat()


def signing_message(*, role, purpose, payload_sha256):
    """Canonical bytes a signer signs for one (role, purpose, payload)."""
    if role not in ROLES or not requests._matches(payload_sha256, requests.CID):
        raise ApprovalBlocked("approval-invalid")
    if not isinstance(purpose, str) or not purpose:
        raise ApprovalBlocked("approval-invalid")
    return requests._canonical({
        "domain": DOMAIN, "payload_sha256": payload_sha256,
        "purpose": purpose, "role": role})


def payload_sha256(payload):
    return hashlib.sha256(requests._canonical(payload)).hexdigest()


def validate_approval(row, *, role, purpose, expected_payload_sha256):
    """Closed shape check for one approval record (no cryptography here)."""
    if (type(row) is not dict or set(row) != APPROVAL_FIELDS
            or row.get("schema") != SCHEMA
            or row.get("role") != role or row.get("purpose") != purpose
            or row.get("execution_authorized") is not False
            or not requests._matches(row.get("signer_id"), requests.SUB)
            or not requests._matches(row.get("key_id"), KEY_ID)
            or not requests._matches(row.get("fingerprint"), requests.CID)
            or not requests._matches(row.get("payload_sha256"), requests.CID)
            or row.get("payload_sha256") != expected_payload_sha256
            or not isinstance(row.get("signature_b64"), str)):
        raise ApprovalBlocked("approval-invalid")
    # An opaque 64-hex attestation is explicitly not a signature.
    if HEX64.fullmatch(row["signature_b64"]):
        raise ApprovalBlocked("approval-opaque-attestation")
    try:
        signature = base64.b64decode(row["signature_b64"], validate=True)
    except (binascii.Error, ValueError):
        raise ApprovalBlocked("approval-invalid") from None
    if len(signature) != 64 or base64.b64encode(signature).decode() != row["signature_b64"]:
        raise ApprovalBlocked("approval-invalid")
    if _time(row.get("signed_at")) != row.get("signed_at"):
        raise ApprovalBlocked("approval-invalid")
    return row


def _pinned_entry(pinned_keys, row):
    if type(pinned_keys) is not dict:
        raise ApprovalBlocked("approval-key-unpinned")
    by_role = pinned_keys.get(row["role"])
    entry = by_role.get(row["key_id"]) if type(by_role) is dict else None
    if type(entry) is not dict or set(entry) != {
            "public_key_b64", "fingerprint", "revoked", "valid_from",
            "valid_until"}:
        raise ApprovalBlocked("approval-key-unpinned")
    if entry.get("revoked") is True:
        raise ApprovalBlocked("approval-key-revoked")
    if entry.get("revoked") is not False:
        raise ApprovalBlocked("approval-key-unpinned")
    if entry.get("fingerprint") != row["fingerprint"]:
        raise ApprovalBlocked("approval-key-mismatch")
    try:
        public = base64.b64decode(entry["public_key_b64"], validate=True)
    except (binascii.Error, ValueError, TypeError):
        raise ApprovalBlocked("approval-key-unpinned") from None
    if (len(public) != 32
            or hashlib.sha256(public).hexdigest() != row["fingerprint"]):
        raise ApprovalBlocked("approval-key-mismatch")
    signed_at = dt.datetime.fromisoformat(row["signed_at"])
    try:
        valid_from = dt.datetime.fromisoformat(_time(entry.get("valid_from")))
        valid_until = dt.datetime.fromisoformat(_time(entry.get("valid_until")))
    except ApprovalBlocked:
        raise ApprovalBlocked("approval-key-unpinned") from None
    if not valid_from <= signed_at <= valid_until:
        raise ApprovalBlocked("approval-key-outside-validity")
    return public


def cryptography_verifier(public_key, message, signature):
    """Default Ed25519 check via ``cryptography``; fail closed if absent."""
    try:
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives.asymmetric.ed25519 import (
            Ed25519PublicKey)
    except Exception:
        raise ApprovalBlocked("approval-verifier-unavailable") from None
    try:
        Ed25519PublicKey.from_public_bytes(bytes(public_key)).verify(
            bytes(signature), bytes(message))
    except InvalidSignature:
        return False
    except Exception:
        raise ApprovalBlocked("approval-verifier-unavailable") from None
    return True


def verify_one(row, *, role, purpose, expected_payload_sha256, pinned_keys,
               verifier=None, now=None):
    """Verify one approval against the externally pinned key for its role."""
    row = validate_approval(row, role=role, purpose=purpose,
                            expected_payload_sha256=expected_payload_sha256)
    public = _pinned_entry(pinned_keys, row)
    if now is not None:
        # An approval verified after its key's validity ended is stale.
        entry = pinned_keys[row["role"]][row["key_id"]]
        valid_until = dt.datetime.fromisoformat(_time(entry["valid_until"]))
        if dt.datetime.fromisoformat(_time(now)) > valid_until:
            raise ApprovalBlocked("approval-key-outside-validity")
    check = verifier if verifier is not None else cryptography_verifier
    message = signing_message(role=role, purpose=purpose,
                              payload_sha256=expected_payload_sha256)
    signature = base64.b64decode(row["signature_b64"], validate=True)
    try:
        matched = check(public, message, signature)
    except ApprovalBlocked:
        raise
    except Exception:
        raise ApprovalBlocked("approval-verifier-unavailable") from None
    if matched is not True:
        raise ApprovalBlocked("approval-signature-invalid")
    return row


def verify_dual(owner_row, verifier_row, *, expected_payload_sha256,
                owner_purpose, verifier_purpose, pinned_keys,
                verifier=None, now=None):
    """Require two valid approvals from two distinct people and keys."""
    owner = verify_one(owner_row, role="owner", purpose=owner_purpose,
                       expected_payload_sha256=expected_payload_sha256,
                       pinned_keys=pinned_keys, verifier=verifier, now=now)
    checked_verifier = verify_one(
        verifier_row, role="verifier", purpose=verifier_purpose,
        expected_payload_sha256=expected_payload_sha256,
        pinned_keys=pinned_keys, verifier=verifier, now=now)
    if (owner["signer_id"] == checked_verifier["signer_id"]
            or owner["fingerprint"] == checked_verifier["fingerprint"]):
        raise ApprovalBlocked("approval-not-independent")
    return owner, checked_verifier
