"""BCO-04: bounded, version-pinned receipt transport; no live wiring.

The caller owns the dedicated authenticated S3 session and independently
obtained request context. A matching payload is not host attestation.
This module never assumes a role, grants permissions or updates the ledger.
"""
import base64
import hashlib
import json

import release_ledger as ledger

ACCOUNT = "765761474007"
REGION = "us-east-1"
BUCKET = "bakata-control-storage-packagebucket-e2v3ayi3y7c3"
PREFIX = "observability/releases/production/receipts/"
MAX_BYTES = 8192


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
