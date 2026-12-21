"""Verify the declared D-1 deviation for an isolated first install only."""
import datetime as dt
import uuid

import release_dual_approval as dual
import release_request_api as requests

SCHEMA = "bakata-control-sandbox-first-install-v1"
DEVIATION = "D-1-one-human-two-pinned-capabilities"
PURPOSES = {role: "sandbox-first-install-" + role for role in ("owner", "verifier")}
REVIEWED_FINGERPRINTS = {
    "owner": "e431a1ee26ae07cba3cd9c29e91ac525a27b880cb48d0d98919ed928b78db4d4",
    "verifier": "9f17e610a7be1fbe3ffb785c880572eec739a07588f8b28e0a5ef48e96e98e49",
}
GRANT_FIELDS = frozenset(("payload", "owner", "verifier"))
OPERATION_FIELDS = ("host_epoch", "operation_id", "nonce", "sequence",
                    "parameters_sha256", "not_before", "claim_before")
MAX_ANCHOR_AGE = 24 * 3600


class Blocked(ValueError):
    """This grant cannot authorize any write."""

def grant_shape(grant):
    return (type(grant) is dict and set(grant) == GRANT_FIELDS
            and type(grant["payload"]) is dict
            and all(type(grant[role]) is dict and set(grant[role]) == dual.APPROVAL_FIELDS
                    for role in PURPOSES))


def key_signer_id(fingerprint):
    """A deterministic capability ID in the approval row's UUID format.

    This is not a person ID. The exact fingerprint (not its UUID projection)
    is also signed and checked against the reviewed role pin.
    """
    if not requests._matches(fingerprint, requests.CID):
        raise Blocked("sandbox-grant-unverified")
    return str(uuid.uuid5(uuid.NAMESPACE_OID, SCHEMA + ":" + fingerprint))


def build_payload(*, target, operation, latch, intake_version_id, resume=False):
    """Project the exact target, Host operation, and first reservation."""
    row = latch["row"]
    if (not target.sandbox or target.bucket == requests.BUCKET
            or operation["host_id"] != target.host_id
            or operation["type"] != "release.install"
            or type(row["generation"]) is not int or row["generation"] != 1
            or row["phase"] != ("send-intent" if resume else "reserved")
            or "command_id" not in row or row["command_id"] is not None):
        raise Blocked("sandbox-grant-binding-mismatch")
    return dict(
        {key: operation[key] for key in OPERATION_FIELDS},
        schema=SCHEMA, account=target.account, bucket=target.bucket, host_id=target.host_id,
        correlation_id=row["correlation_id"], generation=row["generation"],
        latch_nonce=row["nonce"], run_id=row["run_id"], run_attempt=row["run_attempt"],
        request_sha256=row["request_sha256"], intake_version_id=intake_version_id,
        owner_fingerprint=REVIEWED_FINGERPRINTS["owner"],
        verifier_fingerprint=REVIEWED_FINGERPRINTS["verifier"],
        deviation=DEVIATION)


def verify(grant, *, target, operation, latch, intake_version_id, trust, now,
           resume=False, latch_store=None):
    """Verify both capabilities; resume requires a version-pinned current read."""
    from host_agent_ed25519 import control_pins_from_registry, verify_anchor

    if not grant_shape(grant):
        raise Blocked("sandbox-grant-unverified")
    if resume:
        from release_dispatch_latch import Blocked as LatchBlocked, DispatchLatch

        try:
            if (not isinstance(latch_store, DispatchLatch)
                    or (latch_store.bucket, latch_store.owner) != (target.bucket, target.account)
                    or latch_store.current_matches_version(latch["version_id"]) != latch):
                raise ValueError
        except (LatchBlocked, ValueError, TypeError, KeyError):
            raise Blocked("sandbox-grant-binding-mismatch") from None
    expected = build_payload(target=target, operation=operation, latch=latch,
                              intake_version_id=intake_version_id, resume=resume)
    if requests._canonical(grant["payload"]) != requests._canonical(expected):
        raise Blocked("sandbox-grant-binding-mismatch")
    try:
        stamp = dt.datetime.fromisoformat(now)
        if not (dt.datetime.fromisoformat(expected["not_before"]) <= stamp
                <= dt.datetime.fromisoformat(expected["claim_before"])):
            raise ValueError
        registry, anchor, previous_anchor = trust
        if len(set(REVIEWED_FINGERPRINTS.values())) != len(PURPOSES):
            raise ValueError
        projected = control_pins_from_registry(registry)
        pins = {}
        for role, fingerprint in REVIEWED_FINGERPRINTS.items():
            pins[role] = {kid: pin for kid, pin in projected[role].items()
                          if pin["fingerprint"] == fingerprint}
            if len(pins[role]) != 1:
                raise ValueError
            pin = next(iter(pins[role].values()))
            if stamp < dt.datetime.fromisoformat(pin["valid_from"]):
                raise ValueError
        verified_anchor = verify_anchor(anchor, registry, previous_raw=previous_anchor,
                                        max_age=MAX_ANCHOR_AGE, now=int(stamp.timestamp()))
        if verified_anchor["key_id"] not in pins["owner"]:
            raise ValueError
        digest = dual.payload_sha256(expected)
        for role, purpose in PURPOSES.items():
            row = dual.verify_one(
                grant[role], role=role, purpose=purpose,
                expected_payload_sha256=digest, pinned_keys=pins, now=stamp)
            if row["signer_id"] != key_signer_id(REVIEWED_FINGERPRINTS[role]):
                raise ValueError
    except (ValueError, TypeError, KeyError, OverflowError):
        raise Blocked("sandbox-grant-unverified") from None
    return {"deviation": DEVIATION, "independence_asserted": False,
            "payload_sha256": digest}
