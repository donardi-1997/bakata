#!/usr/bin/env python3
"""Candidate-only aggregate host evidence; no checkout or credential files."""
import base64
import datetime as dt
import hashlib
import json
from pathlib import Path
import re
import subprocess

import boto3
from botocore.config import Config

ACCOUNT = "765761474007"
REGION = "us-east-1"
BUCKET = "bakata-control-storage-packagebucket-e2v3ayi3y7c3"
KEY = "observability/host/candidate.json"
ROLE = "arn:aws:iam::765761474007:role/bakata-candidate-control-host-evidence"
SOURCE = "arn:aws:sts::765761474007:assumed-role/BakataProdSSMRole/mi-071156ed6317fad48"
HOSTNAME = "ip-172-26-0-229"
WP = "bakata-recovery-wp-v3-20261208"
DB = "bakata-recovery-db-v3-20261208"
NETWORK = "bakata-recovery-internal-v3-20261208"
RELEASE = Path("/srv/bakata/releases/7653783d8762b12e569b474540048b351bb8f920-80a3c10a5b5dcb4a9a83b55a69d8d766e05e41496e70a923a7ee9e1d92ab73bc")
CONFIG = Config(connect_timeout=3, read_timeout=5, retries={"total_max_attempts": 1})


def host_metrics():
    if Path("/proc/sys/kernel/hostname").read_text().strip() != HOSTNAME:
        raise ValueError("wrong-candidate")
    rows = json.loads(subprocess.run(["docker", "inspect", WP, DB],
                                     capture_output=True, check=True, timeout=8).stdout)
    result = {"candidate": "bakata-prod-2gb", "containers": {}}
    for row in rows:
        name = row["Name"].lstrip("/")
        if name not in (WP, DB):
            raise ValueError("unexpected-container")
        isolated = (row["HostConfig"]["NetworkMode"] == NETWORK
                    and row["HostConfig"]["PortBindings"] == {}
                    and row["Config"]["Labels"].get("bakata.purpose") == "isolated-wp-recovery")
        result["containers"][name] = {
            "running": row["State"]["Running"] is True,
            "isolated": isolated,
            "read_only_release_mounts": sum(
                1 for mount in row["Mounts"]
                if mount["Type"] == "bind" and mount["Source"].startswith(str(RELEASE) + "/")
                and mount["RW"] is False),
        }
    if len(result["containers"]) != 2:
        raise ValueError("missing-candidate-containers")
    network = json.loads(subprocess.run(["docker", "network", "inspect", NETWORK],
                                        capture_output=True, check=True, timeout=5).stdout)
    result["internal_network"] = len(network) == 1 and network[0]["Internal"] is True
    fs = __import__("os").statvfs("/")
    result["root_disk_pct"] = ((fs.f_blocks - fs.f_bfree) * 100
                               // (fs.f_blocks - fs.f_bfree + fs.f_bavail))
    return result


def main():
    try:
        data = {"schema": "bakata-candidate-control-host-v1",
                "captured": dt.datetime.now(dt.timezone.utc).isoformat(),
                "production_candidate": host_metrics()}
        session = boto3.Session()
        sts = session.client("sts", region_name=REGION, config=CONFIG)
        if sts.get_caller_identity()["Arn"] != SOURCE:
            raise ValueError("unexpected-candidate-source-identity")
        credentials = sts.assume_role(RoleArn=ROLE, RoleSessionName="candidate-control-host-evidence",
                                     DurationSeconds=900)["Credentials"]
        s3 = boto3.client("s3", region_name=REGION, config=CONFIG,
                          aws_access_key_id=credentials["AccessKeyId"],
                          aws_secret_access_key=credentials["SecretAccessKey"],
                          aws_session_token=credentials["SessionToken"])
        raw = json.dumps(data, sort_keys=True, separators=(",", ":")).encode()
        if len(raw) > 2048:
            raise ValueError("oversized-candidate-evidence")
        digest = base64.b64encode(hashlib.sha256(raw).digest()).decode()
        response = s3.put_object(Bucket=BUCKET, Key=KEY, Body=raw,
                                 ExpectedBucketOwner=ACCOUNT, ServerSideEncryption="AES256",
                                 ContentType="application/json", ChecksumSHA256=digest,
                                 ChecksumAlgorithm="SHA256")
        if not response.get("VersionId") or response["VersionId"] == "null" or response.get("ChecksumSHA256") != digest:
            raise ValueError("candidate-publication-unverified")
        print("candidate-host-evidence-published")
        return 0
    except Exception:
        print("candidate-host-evidence-unavailable")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
