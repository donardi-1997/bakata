"""Create-only claim with verified CAS for the Host Agent.

The claim is the single-use record that arbitrates one operation across
polls, restarts and two agents. Only the caller that receives and verifies
*its own* successful conditional write may record local claim custody; a
``409``/``412``, timeout or lost acknowledgement transfers no authority even
if a later GET coincides (``sol-host-agent-design.md`` §4.4).

One PUT attempt, no retry loop. Clients are injected.
"""
import datetime as dt

import host_agent_catalog as catalog
import host_agent_envelope as envelope
import host_agent_slot as slot

SCHEMA = "bakata-host-agent-claim-v1"
MAX_ENTRY_SECONDS = 180
FIELDS = frozenset((
    "schema", "operation_id", "nonce", "host_id", "host_epoch", "sequence",
    "type", "parameters_sha256", "slot_version_id", "slot_etag", "slot_sha256",
    "approval_version_id", "approval_sha256", "claimed_at", "not_before",
    "claim_before", "execution_deadline", "claimed_by"))


class ClaimNotOwned(ValueError):
    """CAS lost, ambiguous or unverifiable: never execute, never retry."""


def _stamp(now):
    if not isinstance(now, dt.datetime) or now.tzinfo is None:
        raise ValueError("invalid-clock")
    return now.astimezone(dt.timezone.utc).isoformat()


def build(operation, delivery, approval, now):
    """Pin the exact slot, approval and window this claim consumes."""
    if type(operation) is not dict or type(approval) is not dict:
        raise ValueError("invalid-claim-input")
    claimed_at = _stamp(now)
    claim_before = envelope._stamp(operation["claim_before"], "claim-before")
    not_before = envelope._stamp(operation["not_before"], "not-before")
    if not not_before <= now.astimezone(dt.timezone.utc) <= claim_before:
        raise ValueError("operation-outside-window")
    deadline = min(claim_before, now.astimezone(dt.timezone.utc)
                   + dt.timedelta(seconds=MAX_ENTRY_SECONDS))
    row = {
        "schema": SCHEMA,
        "operation_id": operation["operation_id"],
        "nonce": operation["nonce"],
        "host_id": operation["host_id"],
        "host_epoch": operation["host_epoch"],
        "sequence": operation["sequence"],
        "type": operation["type"],
        "parameters_sha256": operation["parameters_sha256"],
        "slot_version_id": delivery.version_id,
        "slot_etag": delivery.etag,
        "slot_sha256": delivery.sha256,
        "approval_version_id": operation["approval"]["version_id"],
        "approval_sha256": operation["approval"]["sha256"],
        "claimed_at": claimed_at,
        "not_before": operation["not_before"],
        "claim_before": operation["claim_before"],
        "execution_deadline": deadline.isoformat(),
        "claimed_by": operation["host_id"],
    }
    return validate(row)


def validate(row):
    if type(row) is not dict or set(row) != FIELDS or row.get("schema") != SCHEMA:
        raise ValueError("invalid-claim")
    if (not envelope._matches(row["operation_id"], envelope.HEX64)
            or not envelope._matches(row["nonce"], envelope.HEX64)
            or not envelope._matches(row["host_id"], envelope.HOST_ID)
            or not envelope._matches(row["parameters_sha256"], envelope.HEX64)
            or not envelope._matches(row["slot_sha256"], envelope.HEX64)
            or not envelope._matches(row["approval_sha256"], envelope.HEX64)
            or not envelope._matches(row["slot_etag"], slot.ETAG)
            or row["claimed_by"] != row["host_id"]):
        raise ValueError("invalid-claim")
    for key in ("host_epoch", "sequence"):
        envelope.positive(row[key], key)
    envelope.opaque_version(row["slot_version_id"])
    envelope.opaque_version(row["approval_version_id"])
    if row["type"] not in (catalog.OBSERVE, catalog.RELEASE_STAGE):
        raise ValueError("invalid-claim")
    started = envelope._stamp(row["claimed_at"], "claimed-at")
    before = envelope._stamp(row["claim_before"], "claim-before")
    deadline = envelope._stamp(row["execution_deadline"], "execution-deadline")
    not_before = envelope._stamp(row["not_before"], "not-before")
    if not not_before <= started <= deadline <= before:
        raise ValueError("invalid-claim-window")
    if deadline - started > dt.timedelta(seconds=MAX_ENTRY_SECONDS):
        raise ValueError("invalid-claim-window")
    return row


class ClaimStore:
    def __init__(self, client, host_id, *, bucket=slot.BUCKET, owner=slot.ACCOUNT):
        self.client = client
        self.host_id = host_id
        self.bucket = bucket
        self.owner = owner

    def claim(self, operation, delivery, approval, now):
        row = build(operation, delivery, approval, now)
        raw = envelope.canonical(row)
        checksum = envelope.checksum(raw)
        try:
            result = self.client.put_object(
                Bucket=self.bucket, Key=slot.claim_key(self.host_id, row["operation_id"]),
                Body=raw, ExpectedBucketOwner=self.owner,
                ContentType="application/json", ServerSideEncryption="AES256",
                ChecksumAlgorithm="SHA256", ChecksumSHA256=checksum,
                IfNoneMatch="*")
        except Exception:
            # Conflict, timeout and lost response are indistinguishable here.
            raise ClaimNotOwned("claim-not-owned") from None
        if (type(result) is not dict or result.get("ChecksumSHA256") != checksum
                or result.get("ServerSideEncryption") != "AES256"):
            raise ClaimNotOwned("claim-not-owned")
        try:
            version = envelope.opaque_version(result.get("VersionId"))
        except envelope.Invalid:
            raise ClaimNotOwned("claim-not-owned") from None
        return {"row": row, "version_id": version,
                "sha256": envelope.digest(raw)}

    def read(self, operation_id):
        """Exact own-claim read for reconciliation; never proof of ownership."""
        try:
            obj = self.client.get_object(
                Bucket=self.bucket, Key=slot.claim_key(self.host_id, operation_id),
                ExpectedBucketOwner=self.owner, ChecksumMode="ENABLED")
        except Exception:
            return None
        body = obj.get("Body")
        try:
            size = obj.get("ContentLength")
            version = obj.get("VersionId")
            if (obj.get("ContentType") != "application/json"
                    or obj.get("ServerSideEncryption") != "AES256"
                    or obj.get("DeleteMarker") is True
                    or type(size) is not int or not 0 < size <= envelope.MAX_BYTES):
                raise ValueError("invalid-claim-object")
            raw = body.read(envelope.MAX_BYTES + 1)
            if (type(raw) is not bytes or len(raw) != size
                    or obj.get("ChecksumSHA256") != envelope.checksum(raw)):
                raise ValueError("invalid-claim-object")
            row = envelope.json_object(raw)
            if envelope.canonical(validate(row)) != raw:
                raise ValueError("invalid-claim-object")
            return {"row": row, "version_id": envelope.opaque_version(version),
                    "sha256": envelope.digest(raw)}
        except Exception:
            raise ValueError("claim-read-unverified") from None
        finally:
            if body is not None:
                try:
                    body.close()
                except Exception:
                    pass
