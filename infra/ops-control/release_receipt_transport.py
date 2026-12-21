"""BCO-04: bounded, version-pinned receipt transport; no live wiring.

The caller owns the dedicated authenticated S3 session and independently
obtained request context. A matching payload is not host attestation.
This module never assumes a role, grants permissions or updates the ledger.
"""
import base64
import hashlib
import json
import re

import release_ledger as ledger

ACCOUNT = "765761474007"
REGION = "us-east-1"
BUCKET = "bakata-control-storage-packagebucket-e2v3ayi3y7c3"
PREFIX = "observability/releases/production/receipts/"
MAX_BYTES = 8192
# Host Agent receipt slot. Must match infra/host-agent/host_agent_slot.py
# (PREFIX/receipt_key); a test enforces it. Object state is reported as a
# closed outcome, never as an exception the caller could mistake for success.
HOST_PREFIX = "observability/host-agent/"
HOST_ID = re.compile(r"[a-z0-9][a-z0-9-]{2,63}")
OPERATION_ID = re.compile(r"[a-f0-9]{64}")
ABSENT_CODES = ("NoSuchKey", "NoSuchVersion", "404")


def receipt_key(correlation_id):
    if not ledger._hex(correlation_id, ledger.CID):
        raise ValueError("invalid-receipt-correlation")
    return PREFIX + correlation_id + ".json"


def _version(value):
    # S3 version IDs are opaque. Never interpret them as paths or URLs.
    if (not isinstance(value, str) or not 0 < len(value) <= 1024
            or value == "null" or any(not 33 <= ord(c) <= 126 for c in value)):
        raise ValueError("invalid-receipt-version")
    return value


def _canonical(value):
    raw = json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    if len(raw) > MAX_BYTES:
        raise ValueError("receipt-too-large")
    return raw


def _checksum(raw):
    return base64.b64encode(hashlib.sha256(raw).digest()).decode("ascii")


def _unique(pairs):
    data = {}
    for key, value in pairs:
        if key in data:
            raise ValueError("duplicate-receipt-key")
        data[key] = value
    return data


def publish(client, receipt, expected, *, started_at, now):
    """Single conditional write. Any uncertain outcome requires reconciliation."""
    matched = ledger.match_production_receipt(
        receipt, expected, started_at=started_at, now=now)
    raw = _canonical(receipt)
    key = receipt_key(matched["correlation_id"])
    checksum = _checksum(raw)
    try:
        result = client.put_object(
            Bucket=BUCKET, Key=key, Body=raw, ExpectedBucketOwner=ACCOUNT,
            ContentType="application/json", ServerSideEncryption="AES256",
            ChecksumAlgorithm="SHA256", ChecksumSHA256=checksum, IfNoneMatch="*")
    except Exception:
        # 409, 412 and lost responses are all ambiguous here; do not retry
        # automatically, overwrite an object, or infer that a deployment ran.
        raise ValueError("receipt-publication-reconciliation-required") from None
    if (type(result) is not dict or result.get("ChecksumSHA256") != checksum
            or result.get("ServerSideEncryption") != "AES256"):
        raise ValueError("receipt-publication-reconciliation-required")
    try:
        version = _version(result.get("VersionId"))
    except ValueError:
        raise ValueError("receipt-publication-reconciliation-required") from None
    return {"version_id": version, "receipt_sha256": matched["receipt_sha256"],
            "correlation_id": matched["correlation_id"], "state": "verifying",
            "deployment_verified": False}


def read(client, expected, *, version_id, receipt_sha256, started_at, now):
    """Read only the independently pinned object version and verify raw bytes."""
    if type(expected) is not dict or set(expected) != ledger.PROD_BINDING:
        raise ValueError("invalid-receipt-context")
    key = receipt_key(expected["correlation_id"])
    version = _version(version_id)
    if not ledger._hex(receipt_sha256, ledger.CID):
        raise ValueError("invalid-receipt-digest")
    body = None
    try:
        obj = client.get_object(Bucket=BUCKET, Key=key, VersionId=version,
                                ExpectedBucketOwner=ACCOUNT, ChecksumMode="ENABLED")
        body = obj["Body"]
        size = obj.get("ContentLength")
        if (obj.get("VersionId") != version or obj.get("DeleteMarker") is True
                or obj.get("ServerSideEncryption") != "AES256"
                or obj.get("ContentType") != "application/json"
                or type(size) is not int or not 0 < size <= MAX_BYTES):
            raise ValueError("invalid-receipt-object")
        raw = body.read(MAX_BYTES + 1)
        if (type(raw) is not bytes or len(raw) != size
                or obj.get("ChecksumSHA256") != _checksum(raw)
                or hashlib.sha256(raw).hexdigest() != receipt_sha256):
            raise ValueError("receipt-object-integrity-mismatch")
        raw_sha256 = hashlib.sha256(raw).hexdigest()
    except Exception:
        raise ValueError("receipt-read-unverified") from None
    finally:
        if body is not None:
            body.close()
    try:
        receipt = json.loads(raw, object_pairs_hook=_unique)
    except (ValueError, UnicodeError, RecursionError):
        raise ValueError("invalid-receipt-object") from None
    matched = ledger.match_production_receipt(
        receipt, expected, started_at=started_at, now=now)
    if _canonical(receipt) != raw or matched["receipt_sha256"] != receipt_sha256:
        raise ValueError("receipt-object-integrity-mismatch")
    return dict(matched, version_id=version, raw_sha256=raw_sha256)


def proposed_session_policies(correlation_id, version_id):
    """Exact-object policy shapes, not a live trust or permission change.

    A dedicated producer's broker must bind the session to a durable request.
    The reader must derive the version from an independently trusted receipt
    reference. Neither policy grants list, unversioned read, delete or SSM.
    """
    arn = "arn:aws:s3:::" + BUCKET + "/" + receipt_key(correlation_id)
    version = _version(version_id)
    return {
        "publisher": {"Version": "2012-10-17", "Statement": [{
            "Effect": "Allow", "Action": "s3:PutObject", "Resource": arn,
            "Condition": {"StringEquals": {"s3:ResourceAccount": ACCOUNT,
                "s3:if-none-match": "*", "s3:x-amz-server-side-encryption": "AES256"}}
        }]},
        "reader": {"Version": "2012-10-17", "Statement": [{
            "Effect": "Allow", "Action": "s3:GetObjectVersion", "Resource": arn,
            "Condition": {"StringEquals": {"s3:ResourceAccount": ACCOUNT,
                                           "s3:VersionId": version}}
        }]},
    }


# -- Host Agent receipt slot -------------------------------------------------
# The admission in release_receipt_admission.py owns every policy decision.
# These functions only prove object state for one exact key: no listing on the
# admission path, no mutable latest-pointer fallback, no writes.

def host_receipt_key(host_id, operation_id):
    if not isinstance(host_id, str) or HOST_ID.fullmatch(host_id) is None:
        raise ValueError("invalid-host-id")
    if not isinstance(operation_id, str) or OPERATION_ID.fullmatch(operation_id) is None:
        raise ValueError("invalid-operation-id")
    return HOST_PREFIX + host_id + "/receipts/" + operation_id + ".json"


def host_slot_key(host_id):
    """The fixed slot key the Control dispatcher writes and the Host claims."""
    if not isinstance(host_id, str) or HOST_ID.fullmatch(host_id) is None:
        raise ValueError("invalid-host-id")
    return HOST_PREFIX + host_id + "/slot.json"


def _error_code(exc):
    response = getattr(exc, "response", None)
    if type(response) is not dict:
        return None
    error = response.get("Error")
    return error.get("Code") if type(error) is dict else None


def read_host_object(client, key, version_id=None):
    """One bounded verified read of one exact key/version.

    Returns {"raw", "version_id", "etag", "sha256"} or None only when S3
    definitively reports that the requested object/version does not exist. Any
    other outcome (timeout, reset, denial, malformed metadata, short body)
    raises: the caller must never read an unproven state as absence.
    """
    request = {"Bucket": BUCKET, "Key": key, "ExpectedBucketOwner": ACCOUNT,
               "ChecksumMode": "ENABLED"}
    if version_id is not None:
        request["VersionId"] = _version(version_id)
    body = None
    try:
        obj = client.get_object(**request)
        body = obj.get("Body")
        size = obj.get("ContentLength")
        version = _version(obj.get("VersionId"))
        if version_id is not None and version != version_id:
            raise ValueError("receipt-version-mismatch")
        if (body is None or type(size) is not int or not 0 < size <= MAX_BYTES
                or obj.get("ContentType") != "application/json"
                or obj.get("ServerSideEncryption") != "AES256"
                or obj.get("DeleteMarker") is True):
            raise ValueError("invalid-receipt-object")
        raw = body.read(MAX_BYTES + 1)
        if (type(raw) is not bytes or len(raw) != size
                or obj.get("ChecksumSHA256") != _checksum(raw)):
            raise ValueError("receipt-object-integrity-mismatch")
        return {"raw": raw, "version_id": version, "etag": obj.get("ETag"),
                "sha256": hashlib.sha256(raw).hexdigest()}
    except Exception as exc:
        if version_id is not None and _error_code(exc) in ABSENT_CODES:
            return None
        raise ValueError("receipt-read-unverified") from None
    finally:
        if body is not None:
            try:
                body.close()
            except Exception:
                pass


def read_host_receipt(client, *, host_id, operation_id, version_id,
                      receipt_sha256):
    """Read only the independently pinned Host Agent receipt version.

    Returns {"state": "verified", "raw", "version_id", "sha256"},
    {"state": "absent"} or {"state": "invalid", "reason"} / {"state":
    "unavailable"}. A pin mismatch is invalid, never a silent re-read.
    """
    key = host_receipt_key(host_id, operation_id)
    version = _version(version_id)
    if (not isinstance(receipt_sha256, str)
            or ledger.CID.fullmatch(receipt_sha256) is None):
        return {"state": "invalid", "reason": "invalid-receipt-digest"}
    try:
        row = read_host_object(client, key, version)
    except ValueError:
        return {"state": "unavailable"}
    if row is None:
        return {"state": "absent"}
    if row["sha256"] != receipt_sha256:
        return {"state": "invalid", "reason": "receipt-object-integrity-mismatch"}
    return {"state": "verified", "raw": row["raw"],
            "version_id": row["version_id"], "sha256": row["sha256"]}


def _host_versions(client, key):
    """Complete scoped version listing for one exact key (reconciliation only)."""
    result = client.list_object_versions(
        Bucket=BUCKET, Prefix=key, MaxKeys=2, ExpectedBucketOwner=ACCOUNT)
    if (type(result) is not dict or result.get("IsTruncated") is not False
            or result.get("Prefix") != key):
        raise ValueError("receipt-versions-unverified")
    versions = result.get("Versions", [])
    markers = result.get("DeleteMarkers", [])
    if type(versions) is not list or type(markers) is not list:
        raise ValueError("receipt-versions-unverified")
    ids = []
    for row in versions:
        if type(row) is not dict or row.get("Key") != key:
            raise ValueError("receipt-versions-unverified")
        ids.append(_version(row.get("VersionId")))
    for row in markers:
        if type(row) is not dict or row.get("Key") != key:
            raise ValueError("receipt-versions-unverified")
    return ids, markers


def reconcile_host_receipt(client, *, host_id, operation_id, version_id,
                           receipt_sha256):
    """Resolve an ambiguous publication without ever guessing success.

    The pinned version must still be the only live version of the exact key,
    with no delete marker and a matching raw digest. Two versions (an
    overwrite or a retried conditional write), a deleted pin, a truncated
    listing or any transport error is "ambiguous"; an empty complete listing
    is "absent". Returns {"state": "verified"|"absent"|"ambiguous",
    "reason", "version_id", "sha256", "raw"} and never writes.
    """
    key = host_receipt_key(host_id, operation_id)
    try:
        version = _version(version_id)
    except ValueError:
        return {"state": "ambiguous", "reason": "invalid-receipt-version"}
    if (not isinstance(receipt_sha256, str)
            or ledger.CID.fullmatch(receipt_sha256) is None):
        return {"state": "ambiguous", "reason": "invalid-receipt-digest"}
    try:
        pinned = read_host_object(client, key, version)
    except ValueError:
        return {"state": "ambiguous", "reason": "receipt-read-unverified"}
    try:
        versions, markers = _host_versions(client, key)
    except Exception:
        return {"state": "ambiguous", "reason": "receipt-versions-unverified"}
    if markers or len(versions) > 1:
        return {"state": "ambiguous", "reason": "receipt-version-ambiguous"}
    if not versions:
        return {"state": "absent", "reason": "receipt-absent"}
    if pinned is None or versions[0] != pinned["version_id"]:
        return {"state": "ambiguous", "reason": "receipt-version-mismatch"}
    if pinned["sha256"] != receipt_sha256:
        return {"state": "ambiguous", "reason": "receipt-object-integrity-mismatch"}
    return {"state": "verified", "reason": None,
            "version_id": pinned["version_id"], "sha256": pinned["sha256"],
            "raw": pinned["raw"]}
