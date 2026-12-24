"""Offline human attestation for a bounded commercial experiment.

Records an operator's attestation next to the pre-registration digest,
explicit spend/loss caps, a single channel and review checkpoints. Pure
validation and normalization: no I/O, clock, network or randomness. Every
authorization flag stays false because this document attests a human review;
it never authorizes spending, execution or commerce. The digest is a
consistency reference, not a signature or a trusted timestamp.
"""
import hashlib
import json
import re

from .commercial_experiment import MAX_MINOR
from .experiment_learning import day
from .references import ref

SCHEMA = "bakata-experiment-authorization-v1"
DIGEST_FIELD = "authorization_sha256"
MAX_DOCUMENT_BYTES = 65536
MAX_CHECKPOINTS = 10
DOCUMENT_FIELDS = (
    "schema", "pre_registration_sha256", "authorized_on", "operator_ref",
    "authorized_direct_spend_minor", "authorized_loss_minor", "channel_ref",
    "expires_on", "checkpoints", "attestation_ref", "evidence_authenticated",
    "spend_authorized", "execution_authorized", "commercial_authorized",
)
AUTHORIZATION_FIELDS = ("evidence_authenticated", "spend_authorized",
                        "execution_authorized", "commercial_authorized")
DENIED_KEYS = frozenset((
    "campaign", "account", "credential", "secret", "token", "url", "pixel",
    "checkout", "order_id", "customer", "email", "phone", "address",
))
_HASH64 = re.compile(r"[0-9a-f]{64}")


def _integer(value, low, high):
    if type(value) is not int or not low <= value <= high:
        raise ValueError("Invalid bounded integer")
    return value


def _sha256(value):
    if not isinstance(value, str) or _HASH64.fullmatch(value) is None:
        raise ValueError("Expected lowercase SHA-256")
    return value


def _scan(value):
    """Recursively reject denylisted keys and any URL-looking string."""
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                raise ValueError("JSON object keys must be strings")
            if key.casefold() in DENIED_KEYS:
                raise ValueError("Denied commercial or personal field")
            _scan(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _scan(item)
    elif isinstance(value, str):
        lowered = value.casefold()
        if "http://" in lowered or "https://" in lowered:
            raise ValueError("URLs are not allowed in an experiment authorization")


def _checkpoints(raw, authorized, expires):
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_CHECKPOINTS:
        raise ValueError("Expected 1 to 10 checkpoints")
    days = [day(value) for value in raw]
    if any(not authorized <= value <= expires for value in days):
        raise ValueError("Checkpoints must fall inside the authorization window")
    if any(previous >= current for previous, current in zip(days, days[1:])):
        raise ValueError("Checkpoints must be strictly increasing without duplicates")
    return [value.isoformat() for value in days]


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=True, allow_nan=False)


def report(data: dict, *, today: str) -> dict:
    """Validate and normalize one attestation; return it with its digest.

    ``today`` is the caller-supplied UTC date: the attestation may not be
    dated in its future. Whether an attestation is still in force at use
    time (``expires_on`` vs the actual day) is a caller gate, not a property
    of the stored document: an expired attestation remains valid history.
    Nothing is persisted, authenticated or authorized here.
    """
    if not isinstance(data, dict):
        raise ValueError("Unexpected experiment authorization document")
    try:
        _scan(data)
    except RecursionError:
        raise ValueError("Authorization input is too deeply nested") from None
    if set(data) != set(DOCUMENT_FIELDS):
        raise ValueError("Unexpected experiment authorization document")
    if data["schema"] != SCHEMA:
        raise ValueError("Unsupported experiment authorization schema")
    reference = day(today)
    authorized = day(data["authorized_on"])
    if authorized > reference:
        raise ValueError("Authorization cannot be dated in the future")
    expires = day(data["expires_on"])
    if not authorized < expires:
        raise ValueError("Expiry must follow the authorization date")
    if any(data[flag] is not False for flag in AUTHORIZATION_FIELDS):
        raise ValueError("Authorization flags must be exactly false")
    document = {
        "schema": SCHEMA,
        "pre_registration_sha256": _sha256(data["pre_registration_sha256"]),
        "authorized_on": authorized.isoformat(),
        "operator_ref": ref(data["operator_ref"]),
        "authorized_direct_spend_minor": _integer(
            data["authorized_direct_spend_minor"], 0, MAX_MINOR),
        "authorized_loss_minor": _integer(
            data["authorized_loss_minor"], 0, MAX_MINOR),
        "channel_ref": ref(data["channel_ref"]),
        "expires_on": expires.isoformat(),
        "checkpoints": _checkpoints(data["checkpoints"], authorized, expires),
        "attestation_ref": ref(data["attestation_ref"]),
        "evidence_authenticated": False,
        "spend_authorized": False,
        "execution_authorized": False,
        "commercial_authorized": False,
    }
    canonical = _canonical(document)
    if len(canonical.encode("ascii")) > MAX_DOCUMENT_BYTES:
        raise ValueError("Authorization document exceeds the size limit")
    return {**document,
            DIGEST_FIELD: hashlib.sha256(canonical.encode("ascii")).hexdigest()}
