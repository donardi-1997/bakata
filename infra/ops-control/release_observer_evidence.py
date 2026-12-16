"""Signed observer observation contract (``bakata-control-observer-observation-v1``).

Offline only. An observer captures one AWS/host fact set, stores the raw
payload digest, and signs the canonical envelope with an Ed25519 key pinned
*outside* the dossier (``pinned_keys["observer"]`` in the same shape as
``release_dual_approval``). Verification is injectable: the default uses
``cryptography`` when present and fails closed otherwise; a trusted adapter
may inject its own ``(public_key, message, signature) -> bool`` callable.
This module never generates keys, never signs, and never calls AWS.
"""
import base64
import binascii
import datetime as dt
import hashlib
import re

import release_dual_approval as dual
import release_request_api as requests

SCHEMA = "bakata-control-observer-observation-v1"
PURPOSE = "observer-observation"
FIELDS = frozenset((
    "schema", "session_arn", "request_id", "captured_at", "raw_sha256",
    "payload", "subject", "key_id", "fingerprint", "signature_b64",
    "execution_authorized"))
SESSION_ARN = re.compile(
    r"arn:aws:(?:iam|sts)::765761474007:"
    r"(?:role/[A-Za-z0-9+=,.@_-]{1,64}"
    r"|assumed-role/[A-Za-z0-9+=,.@_-]{1,64}/[A-Za-z0-9+=,.@_-]{1,64})")
REQUEST_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{7,127}")


class ObservationBlocked(ValueError):
    """Fail closed; callers translate this to their own blocked reason."""


def _time(value):
    if isinstance(value, dt.datetime):
        if value.tzinfo is None:
            raise ObservationBlocked("observation-invalid-time")
        return value.astimezone(dt.timezone.utc).isoformat()
    if not isinstance(value, str) or len(value) > 40:
        raise ObservationBlocked("observation-invalid-time")
    try:
        stamp = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (TypeError, ValueError, OverflowError):
        raise ObservationBlocked("observation-invalid-time") from None
    if stamp.tzinfo is None:
        raise ObservationBlocked("observation-invalid-time")
    return stamp.astimezone(dt.timezone.utc).isoformat()


def raw_sha256(payload):
    return hashlib.sha256(requests._canonical(payload)).hexdigest()


def payload_sha256(row):
    """Digest a signer signs: the envelope with its signature blanked."""
    if type(row) is not dict:
        raise ObservationBlocked("observation-invalid")
    unsigned = dict(row, signature_b64="")
    return hashlib.sha256(requests._canonical(unsigned)).hexdigest()


def validate_observation(row):
    if (type(row) is not dict or set(row) != FIELDS
            or row.get("schema") != SCHEMA
            or row.get("execution_authorized") is not False
            or not requests._matches(row.get("session_arn"), SESSION_ARN)
            or not requests._matches(row.get("request_id"), REQUEST_ID)
            or not requests._matches(row.get("subject"), requests.SUB)
            or not requests._matches(row.get("key_id"), dual.KEY_ID)
            or not requests._matches(row.get("fingerprint"), requests.CID)
            or not requests._matches(row.get("raw_sha256"), requests.CID)
            or type(row.get("payload")) is not dict
            or not isinstance(row.get("signature_b64"), str)):
        raise ObservationBlocked("observation-invalid")
    if _time(row.get("captured_at")) != row.get("captured_at"):
        raise ObservationBlocked("observation-invalid")
    try:
        if raw_sha256(row["payload"]) != row["raw_sha256"]:
            raise ObservationBlocked("observation-raw-mismatch")
        signature = base64.b64decode(row["signature_b64"], validate=True)
    except ObservationBlocked:
        raise
    except (binascii.Error, ValueError, TypeError):
        raise ObservationBlocked("observation-invalid") from None
    # Empty is shape-only pre-signing assembly; verify_observation always
    # runs the signature check, which rejects it.
    if row["signature_b64"] != "" and (
            len(signature) != 64
            or base64.b64encode(signature).decode() != row["signature_b64"]):
        raise ObservationBlocked("observation-invalid")
    return row


def build_observation(*, session_arn, request_id, captured_at, payload,
                      subject, key_id, fingerprint, signature_b64):
    """Assemble an already-signed envelope (signing happens outside)."""
    return validate_observation({
        "schema": SCHEMA, "session_arn": session_arn,
        "request_id": request_id, "captured_at": _time(captured_at),
        "raw_sha256": raw_sha256(payload), "payload": payload,
        "subject": subject, "key_id": key_id, "fingerprint": fingerprint,
        "signature_b64": signature_b64, "execution_authorized": False})


def verify_observation(row, *, pinned_keys, verifier=None, now=None):
    """Verify shape, raw digest and Ed25519 signature against pinned keys."""
    row = validate_observation(row)
    synthetic = {
        "schema": dual.SCHEMA, "purpose": PURPOSE, "role": "observer",
        "signer_id": row["subject"], "key_id": row["key_id"],
        "fingerprint": row["fingerprint"],
        "payload_sha256": payload_sha256(row),
        "signature_b64": row["signature_b64"],
        "signed_at": row["captured_at"], "execution_authorized": False}
    try:
        dual.verify_one(synthetic, role="observer", purpose=PURPOSE,
                        expected_payload_sha256=synthetic["payload_sha256"],
                        pinned_keys=pinned_keys, verifier=verifier, now=now)
    except dual.ApprovalBlocked:
        raise ObservationBlocked("observation-signature-invalid") from None
    return row
