#!/usr/bin/env python3
"""Publish the sanitized BAB aggregate as Control evidence.

Reads the aggregate produced by the Agent Bus (A4 contract), validates it with
the Control consumer and writes the sanitized view to the fixed S3 key. It
never changes agent state and never publishes message content, secrets or PII.
"""
import argparse
import base64
import hashlib
import json
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "infra/ops-control"))

import bab_aggregate

BUCKET = "bakata-control-storage-packagebucket-e2v3ayi3y7c3"
KEY = "observability/bab/current.json"
ACCOUNT = "765761474007"
MAX_BYTES = 65536


def from_bus(bab="scripts/bab.py", timeout=30):
    """Run the reviewed aggregate command; no caller input reaches it."""
    if not isinstance(bab, str) or Path(bab).is_absolute():
        raise ValueError("invalid-bab-path")
    result = subprocess.run(["python", bab, "aggregate"],
                            capture_output=True, timeout=timeout)
    if result.returncode:
        raise ValueError("bus-aggregate-unavailable")
    raw = result.stdout
    if not 0 < len(raw) <= MAX_BYTES:
        raise ValueError("bus-aggregate-invalid")
    try:
        return json.loads(raw)
    except ValueError:
        raise ValueError("bus-aggregate-invalid")


def render(document, now=None):
    """Validated, canonical, bounded evidence body.

    The canonical bus document is stored, not a derived view, so the portal
    revalidates exactly what the collector saw.
    """
    if bab_aggregate.aggregate(document, now)["state"] == "unknown":
        raise ValueError("aggregate-not-valid")
    raw = json.dumps(document, sort_keys=True, separators=(",", ":")).encode()
    if not 0 < len(raw) <= MAX_BYTES:
        raise ValueError("aggregate-too-large")
    return raw


def publish(read, raw, bucket=BUCKET, key=KEY):
    """Conditional write with exact readback; ``read`` is the AWS CLI adapter."""
    if key != KEY:
        raise ValueError("invalid-evidence-key")
    args = ("--bucket", bucket, "--expected-bucket-owner", ACCOUNT)
    if read("s3api", "get-bucket-versioning", *args).get("Status") != "Enabled":
        raise ValueError("bucket-not-versioned")
    block = read("s3api", "get-public-access-block", *args)["PublicAccessBlockConfiguration"]
    if not all(block.get(k) is True for k in ("BlockPublicAcls", "IgnorePublicAcls",
                                              "BlockPublicPolicy", "RestrictPublicBuckets")):
        raise ValueError("bucket-not-private")
    listing = read("s3api", "list-objects-v2", *args, "--prefix", key)
    if listing.get("IsTruncated"):
        raise ValueError("object-history-incomplete")
    current = [x for x in listing.get("Contents", []) if x["Key"] == key]
    if len(current) > 1:
        raise ValueError("object-ambiguous")
    conditional = ("--if-match", current[0]["ETag"]) if current else ("--if-none-match", "*")
    checksum = base64.b64encode(hashlib.sha256(raw).digest()).decode()
    with tempfile.TemporaryDirectory(prefix="bakata-bab-") as folder:
        path = Path(folder) / "bab.json"
        path.write_bytes(raw)
        put = read("s3api", "put-object", *args, "--key", key, "--body", str(path),
                   "--content-type", "application/json", "--server-side-encryption", "AES256",
                   "--checksum-algorithm", "SHA256", "--checksum-sha256", checksum, *conditional)
    version = put.get("VersionId")
    if not version or version == "null":
        raise ValueError("missing-version")
    head = read("s3api", "head-object", *args, "--key", key, "--version-id", version,
                "--checksum-mode", "ENABLED")
    if head.get("VersionId") != version or head.get("ChecksumSHA256") != checksum:
        raise ValueError("publication-needs-reconciliation")
    return version


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, help="Aggregate JSON file; default: Agent Bus")
    parser.add_argument("--output", type=Path, help="Write the sanitized view here")
    parser.add_argument("--publish", action="store_true")
    parser.add_argument("--profile", default="bakata")
    args = parser.parse_args(argv)
    try:
        if args.input:
            document = json.loads(args.input.read_text(encoding="utf-8"))
        else:
            document = from_bus()
        raw = render(document)
        version = None
        if args.publish:
            def read(*cmd):
                result = subprocess.run(["aws", "--profile", args.profile, "--region", "us-east-1",
                                         "--output", "json", "--no-cli-pager", *cmd],
                                        check=True, capture_output=True, text=True, timeout=60)
                return json.loads(result.stdout)
            version = publish(read, raw)
        text = raw.decode()
        if args.output:
            args.output.write_text(text + "\n", encoding="utf-8")
        print(json.dumps({"state": "validated", "published_version": version,
                          "bytes": len(raw)}, sort_keys=True))
        return 0
    except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError):
        print(json.dumps({"state": "blocked-or-reconciliation-required"}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
