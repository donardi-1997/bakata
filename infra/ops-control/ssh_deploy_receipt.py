#!/usr/bin/env python3
"""A verifiable deploy receipt for the SSH transport.

Independent of Control Bakatá admission: it never mints an SSM command id and
never writes the SSM receipt key or the Control ledger. It records the deploy
identity that the host can actually attest (the fixed executor receipt in the
local ledger), the release it selected, the result, and the GitHub provenance
when the caller supplies it.

One create-only object per correlation id:
``observability/releases/production/ssh-receipts/<correlation>.json``.
Reading back requires the exact version and digest, so a later overwrite cannot
be mistaken for the receipt.
"""
import datetime as dt
import hashlib
import json
import re

SCHEMA = "bakata-ssh-deploy-receipt-v1"
PREFIX = "observability/releases/production/ssh-receipts/"
FIELDS = frozenset(("schema", "sha", "correlation_id", "release", "release_digest",
                   "result", "executor_receipt_sha256", "github", "host", "observed_at"))
GITHUB_FIELDS = frozenset(("repository", "workflow_ref", "run_id", "run_attempt",
                          "artifact_id", "github_digest"))
RESULT_FIELDS = frozenset(("state", "verification_scope"))
HOST_FIELDS = frozenset(("hostname", "ssh_connection"))
SHA = re.compile(r"[a-f0-9]{40}")
CID = re.compile(r"[a-f0-9]{64}")
DIGEST = re.compile(r"[a-f0-9]{64}")
RELEASE = re.compile(r"([a-f0-9]{40})-([a-f0-9]{64})")
STATES = frozenset(("succeeded", "blocked", "reconciliation-required"))
MAX_BYTES = 16384


class Refused(ValueError):
    """The receipt cannot be built or trusted; never filled with a guess."""


def _match(value, pattern, reason):
    if not isinstance(value, str) or pattern.fullmatch(value) is None:
        raise Refused(reason)
    return value


def _positive(value, reason):
    if type(value) is not int or value <= 0:
        raise Refused(reason)
    return value


def canonical(row):
    return json.dumps(row, sort_keys=True, separators=(",", ":"),
                      allow_nan=False).encode("ascii")


def key(correlation_id):
    _match(correlation_id, CID, "invalid-correlation-id")
    return PREFIX + correlation_id + ".json"


def build(*, sha, correlation_id, release, result, executor_receipt_sha256,
          host, observed_at, github=None):
    """The closed receipt; every field is checked, none is defaulted."""
    _match(sha, SHA, "invalid-sha")
    _match(correlation_id, CID, "invalid-correlation-id")
    matched = RELEASE.fullmatch(release or "") if isinstance(release, str) else None
    if matched is None or matched.group(1) != sha:
        raise Refused("invalid-release")
    if (type(result) is not dict or set(result) != RESULT_FIELDS
            or result["state"] not in STATES
            or not isinstance(result["verification_scope"], str)):
        raise Refused("invalid-result")
    _match(executor_receipt_sha256, DIGEST, "invalid-receipt-digest")
    if (type(host) is not dict or set(host) != HOST_FIELDS
            or not isinstance(host["hostname"], str) or not host["hostname"]
            or not isinstance(host["ssh_connection"], str)):
        raise Refused("invalid-host")
    if not isinstance(observed_at, str):
        raise Refused("invalid-observed-at")
    dt.datetime.fromisoformat(observed_at)
    if github is not None:
        if (type(github) is not dict or set(github) != GITHUB_FIELDS
                or not isinstance(github["github_digest"], str)
                or github["github_digest"][:7] != "sha256:"
                or DIGEST.fullmatch(github["github_digest"][7:]) is None
                or not isinstance(github["repository"], str) or "/" not in github["repository"]
                or not isinstance(github["workflow_ref"], str) or not github["workflow_ref"]):
            raise Refused("invalid-github")
        for name in ("run_id", "run_attempt", "artifact_id"):
            _positive(github[name], "invalid-github-" + name)
    return {"schema": SCHEMA, "sha": sha, "correlation_id": correlation_id,
            "release": release, "release_digest": matched.group(2),
            "result": dict(result), "executor_receipt_sha256": executor_receipt_sha256,
            "github": None if github is None else dict(github),
            "host": dict(host), "observed_at": observed_at}


def validate(row):
    if type(row) is not dict or set(row) != FIELDS or row.get("schema") != SCHEMA:
        raise Refused("invalid-receipt")
    rebuilt = build(**{name: row[name] for name in (
        "sha", "correlation_id", "release", "result", "executor_receipt_sha256",
        "host", "observed_at", "github")})
    if canonical(rebuilt) != canonical(row):
        raise Refused("invalid-receipt")
    return rebuilt


def publish(client, receipt, *, bucket, owner):
    """One create-only write; an ambiguous outcome is never retried here."""
    row = validate(receipt)
    raw = canonical(row)
    checksum = hashlib.sha256(raw).hexdigest()
    import base64
    try:
        result = client.put_object(
            Bucket=bucket, Key=key(row["correlation_id"]), Body=raw,
            ExpectedBucketOwner=owner, ContentType="application/json",
            ServerSideEncryption="AES256", ChecksumAlgorithm="SHA256",
            ChecksumSHA256=base64.b64encode(bytes.fromhex(checksum)).decode("ascii"),
            IfNoneMatch="*")
    except Exception:
        raise Refused("receipt-publication-reconciliation-required") from None
    version = result.get("VersionId") if type(result) is dict else None
    if not isinstance(version, str) or not version:
        raise Refused("receipt-publication-reconciliation-required")
    return {"version_id": version, "receipt_sha256": checksum,
            "correlation_id": row["correlation_id"], "state": "published"}


def read(client, *, correlation_id, version_id, receipt_sha256, bucket, owner):
    """Only the pinned version, and only if its bytes are the expected receipt."""
    target = key(correlation_id)
    _match(receipt_sha256, DIGEST, "invalid-receipt-digest")
    if not isinstance(version_id, str) or not version_id:
        raise Refused("invalid-version")
    try:
        result = client.get_object(Bucket=bucket, Key=target, VersionId=version_id,
                                   ExpectedBucketOwner=owner)
        raw = result["Body"].read(MAX_BYTES + 1)
    except Exception:
        raise Refused("receipt-read-failed") from None
    if (not isinstance(raw, bytes) or len(raw) > MAX_BYTES
            or hashlib.sha256(raw).hexdigest() != receipt_sha256):
        raise Refused("receipt-digest-mismatch")
    row = validate(json.loads(raw))
    if row["correlation_id"] != correlation_id:
        raise Refused("receipt-correlation-mismatch")
    return row
