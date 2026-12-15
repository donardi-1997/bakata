"""BCO-12c: independent verification of the published Control portal version.

Read-only. Correlates three independent facts for the exact deployed package:
the CloudFormation stack package pointer, the exact S3 object version and its
checksum, and the bytes actually served by https://control.bakata.store.

A stack parameter alone is not proof that the browser receives those bytes.
"""
import argparse
import base64
import hashlib
import io
import json
import re
import subprocess
import tempfile
import urllib.request
import zipfile
from pathlib import Path

ACCOUNT = "765761474007"
REGION = "us-east-1"
STACK = "bakata-control-portal"
ORIGIN = "https://control.bakata.store"
KEY = re.compile(r"releases/([a-f0-9]{40})/([a-f0-9]{64})/portal\.zip")
SHA = re.compile(r"[a-f0-9]{40}")
MAX_BYTES = 2 * 1024 * 1024
REQUIRED = ("app.js", "bakata_ops_inventory.py", "index.html", "portal.py")
OPTIONAL = ("release_center.py", "github_app.py", "bci_topology.py", "bab_aggregate.py",
            "release_request_api.py", "bakata_ops_targets.py")
MEMBERS = REQUIRED + OPTIONAL
# The Release Center section must exist in the served application.
MARKERS = ("Versiones y commits de main", "release-environments")


def aws_read(profile, *args):
    result = subprocess.run(["aws", "--profile", profile, "--region", REGION, "--output", "json",
                             "--no-cli-pager", *args], check=True, capture_output=True, text=True, timeout=60)
    return json.loads(result.stdout)


def stack_package(read):
    if read("sts", "get-caller-identity").get("Account") != ACCOUNT:
        raise ValueError("wrong-account")
    stacks = read("cloudformation", "describe-stacks", "--stack-name", STACK)["Stacks"]
    if len(stacks) != 1 or stacks[0].get("StackName") != STACK or stacks[0].get("StackStatus") not in (
            "CREATE_COMPLETE", "UPDATE_COMPLETE"):
        raise ValueError("portal-stack-not-ready")
    values = {row["ParameterKey"]: row["ParameterValue"] for row in stacks[0].get("Parameters", [])}
    bucket, key, version = values.get("PackageBucket"), values.get("PackageKey"), values.get("PackageVersion")
    match = KEY.fullmatch(key or "")
    if (not isinstance(bucket, str) or not re.fullmatch(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]", bucket)
            or not match or not isinstance(version, str) or not version):
        raise ValueError("package-pointer-invalid")
    return {"bucket": bucket, "key": key, "version": version, "source_commit": match.group(1),
            "package_sha256": match.group(2)}


def object_identity(read, pointer):
    args = ("--bucket", pointer["bucket"], "--expected-bucket-owner", ACCOUNT,
            "--key", pointer["key"], "--version-id", pointer["version"])
    head = read("s3api", "head-object", *args, "--checksum-mode", "ENABLED")
    if (head.get("VersionId") != pointer["version"] or head.get("DeleteMarker") is True
            or head.get("ServerSideEncryption") != "AES256"
            or not isinstance(head.get("ContentLength"), int) or not 0 < head["ContentLength"] <= MAX_BYTES
            or not isinstance(head.get("ChecksumSHA256"), str)):
        raise ValueError("object-version-invalid")
    with tempfile.TemporaryDirectory(prefix="bco-verify-") as folder:
        target = Path(folder) / "portal.zip"
        read("s3api", "get-object", *args, str(target))
        raw = target.read_bytes()
    if len(raw) != head["ContentLength"]:
        raise ValueError("object-length-mismatch")
    digest = hashlib.sha256(raw).hexdigest()
    if base64.b64encode(bytes.fromhex(digest)).decode("ascii") != head["ChecksumSHA256"]:
        raise ValueError("object-checksum-mismatch")
    if digest != pointer["package_sha256"]:
        raise ValueError("package-sha-mismatch")
    return {"bytes": len(raw), "sha256": digest}, raw


def package_members(raw):
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        names = archive.namelist()
        if (len(names) != len(set(names)) or not set(REQUIRED) <= set(names)
                or not set(names) <= set(MEMBERS)):
            raise ValueError("unexpected-package-entries")
        if sum(archive.getinfo(name).file_size for name in names) > MAX_BYTES:
            raise ValueError("package-too-large")
        return {name: archive.read(name) for name in names}


def fetch_origin(path, opener=None):
    """Fixed HTTPS origin and two fixed paths; no redirects, bounded read."""
    if path not in ("/", "/app.js", "/config.json"):
        raise ValueError("invalid-origin-path")
    request = urllib.request.Request(ORIGIN + path, headers={"User-Agent": "bakata-control-verify/1"})
    open_url = opener or urllib.request.urlopen
    with open_url(request, timeout=10) as response:
        if getattr(response, "status", 200) != 200:
            raise ValueError("origin-unavailable")
        raw = response.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("origin-response-too-large")
    return raw


def verify(read, fetch, parse_pointer=None):
    """Return a sanitized receipt; raise before concluding anything unproven."""
    pointer = (parse_pointer or stack_package)(read)
    object_receipt, raw = object_identity(read, pointer)
    members = package_members(raw)
    app = fetch("/app.js")
    shell = fetch("/")
    config_raw = fetch("/config.json")
    try:
        config = json.loads(config_raw)
    except ValueError:
        raise ValueError("config-invalid")
    if members["app.js"] != app:
        raise ValueError("served-app-js-mismatch")
    if members["index.html"] != shell:
        raise ValueError("served-shell-mismatch")
    if (config.get("origin") != ORIGIN or not re.fullmatch(r"[a-z0-9]{10,128}", str(config.get("clientId", "")))
            or not set(config) <= {"origin", "authOrigin", "clientId", "loginLanguage", "releaseRequests"}
            or ("releaseRequests" in config and type(config["releaseRequests"]) is not bool)):
        raise ValueError("config-invalid")
    text = app.decode("utf-8")
    if not all(marker in text for marker in MARKERS):
        raise ValueError("release-center-marker-missing")
    return {"schema": "bakata-control-publication-verification-v1", "decision": "VERIFIED",
            "stack": STACK, "source_commit": pointer["source_commit"], "package_version": pointer["version"],
            "package": object_receipt, "served": {"app_js_sha256": hashlib.sha256(app).hexdigest(),
                                                 "shell_sha256": hashlib.sha256(shell).hexdigest(),
                                                 "release_center_present": True},
            "portal_provisioned": True, "deployment_authorized": False}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", default="bakata")
    args = parser.parse_args(argv)
    try:
        receipt = verify(lambda *cmd: aws_read(args.profile, *cmd), fetch_origin)
        print(json.dumps(receipt, indent=2, sort_keys=True))
        return 0
    except (ValueError, KeyError, TypeError, AttributeError, OSError,
            subprocess.SubprocessError, zipfile.BadZipFile):
        print(json.dumps({"schema": "bakata-control-publication-verification-v1",
                          "decision": "NO-GO", "reason": "not-verified-or-reconciliation-required"}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
