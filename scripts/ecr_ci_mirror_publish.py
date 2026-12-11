#!/usr/bin/env python3
"""Stage, scan and publish exact public CI mirror images; no runtime operations.

All six must pass preparation before assuming the dedicated publisher role.
A local receipt hash and explicit execution switch are mandatory. The receipt
is an audit binding, not a signature or an independent authorization system.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import tempfile

import ecr_ci_mirror_plan as plan

ROOT = plan.ROOT
LOCK = ROOT / "infra/ecr/ci-mirror-source-lock.json"
ACCOUNT = "765761474007"
REGION = "us-east-1"
REGISTRY = ACCOUNT + ".dkr.ecr." + REGION + ".amazonaws.com"
ROLE = "arn:aws:iam::" + ACCOUNT + ":role/BakataEcrCiMirrorPublisher"
SHA = re.compile(r"[0-9a-f]{64}")
require = plan.require


def hash_file(path):
    require(path.is_file() and not path.is_symlink(), "unsafe or missing file")
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def read(path):
    require(path.is_file() and not path.is_symlink(), "unsafe receipt")
    require(path.stat().st_size <= 32 * 1024 * 1024, "oversized metadata")
    return json.loads(path.read_text(encoding="utf-8"))


def write(path, data):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(data, stream, indent=2, sort_keys=True)
        stream.write("\n")


def sources():
    lock = read(LOCK)
    require(lock["schema"] == "bakata-ci-mirror-observation-v1"
            and lock["status"] == "observed-not-approved"
            and lock["publication_authorized"] is False
            and lock["deployment_authorized"] is False, "invalid observation")
    require(plan.DIGEST.fullmatch(lock["observed_buildkit_digest"]), "invalid BuildKit pin")
    expected = {**plan.INPUTS, "buildkit": ("moby/buildkit", lock["observed_buildkit_digest"])}
    rows = lock["images"]
    require(len(rows) == 6 and {r["name"] for r in rows} == set(expected), "incomplete source lock")
    for row in rows:
        repo, top = expected[row["name"]]
        digest = row["platform_manifest"]
        require(plan.DIGEST.fullmatch(digest) and row["source"] == "docker.io/" + repo + "@" + top
                and row["source_manifest"] == top and row["platform"] == "linux/amd64",
                "unreviewed source lock")
        dest = plan.REGISTRY + "/" + row["name"].split("-")[0]
        require(row["destination"] == dest + "@" + digest
                and row["immutable_tag"] == dest + ":sha256-" + digest[7:], "destination mismatch")
        plan.descriptor(row["config"])
        require(bool(row["layers"]), "empty layers")
        for layer in row["layers"]:
            plan.descriptor(layer)
    return lock, sorted(rows, key=lambda r: r["name"])


def leaf(row):
    return row["source"].split("@")[0] + "@" + row["platform_manifest"]


def verify_dir(directory, row):
    require(directory.is_dir() and not directory.is_symlink(), "unsafe staged directory")
    manifest_file = directory / "manifest.json"
    require(hash_file(manifest_file) == row["platform_manifest"][7:], "manifest digest mismatch")
    manifest = read(manifest_file)
    require(manifest.get("schemaVersion") == 2 and manifest.get("mediaType") in plan.MANIFEST,
            "unexpected staged manifest")
    require(plan.descriptor(manifest["config"]) == row["config"]
            and [plan.descriptor(x) for x in manifest["layers"]] == row["layers"],
            "staged descriptors mismatch")
    expected = {}
    for descriptor in [row["config"], *row["layers"]]:
        name = descriptor["digest"][7:]
        if name in expected:
            require(expected[name] == descriptor["size"], "conflicting blob sizes")
        expected[name] = descriptor["size"]
    require(set(p.name for p in directory.iterdir()) == set(expected) | {"manifest.json", "version"},
            "unexpected staged files")
    require((directory / "version").is_file() and not (directory / "version").is_symlink(),
            "unsafe transport version")
    for name, size in expected.items():
        path = directory / name
        require(path.is_file() and not path.is_symlink()
                and path.stat().st_size == size and hash_file(path) == name, "blob digest/size mismatch")
    config = read(directory / row["config"]["digest"][7:])
    require(config.get("os") == "linux" and config.get("architecture") == "amd64",
            "staged configuration platform mismatch")
    return len(expected)


def verify_reports(report, sbom, row):
    image_id = row["config"]["digest"]
    require(report.get("ArtifactType") == "container_image"
            and report.get("Metadata", {}).get("ImageID") == image_id, "scan identity mismatch")
    results = report.get("Results")
    require(isinstance(results, list) and bool(results), "scan results missing")
    for result in results:
        require(not any(v.get("Severity") in {"HIGH", "CRITICAL"}
                        for v in result.get("Vulnerabilities") or []), "HIGH/CRITICAL findings")
    properties = sbom.get("metadata", {}).get("component", {}).get("properties", [])
    require(sbom.get("bomFormat") == "CycloneDX" and bool(sbom.get("components"))
            and any(p.get("name") == "aquasecurity:trivy:ImageID" and p.get("value") == image_id
                    for p in properties), "SBOM identity/coverage mismatch")


def clean_env():
    # Never pass ambient AWS credentials or registry authentication to public tooling.
    return {k: v for k, v in os.environ.items()
            if not k.upper().startswith("AWS_")
            and k.upper() not in {"REGISTRY_AUTH_FILE", "DOCKER_CONFIG", "DOCKER_AUTH_CONFIG",
                                  "TRIVY_USERNAME", "TRIVY_PASSWORD", "TRIVY_TOKEN"}}


def run(args, env, *, capture=False, input_text=None, timeout=900):
    return subprocess.run(args, env=env, text=True, input=input_text,
                          stdout=subprocess.PIPE if capture else None,
                          check=True, timeout=timeout).stdout


def private_work(path):
    path = path.resolve()
    require(not path.is_relative_to(ROOT.resolve()), "work must be outside checkout")
    return path


def stage_image(work, row, trivy, env):
    repo, top = row["source"][len("docker.io/"):].split("@")
    require(plan.resolve(row["name"], repo, top) == row, "source lock changed")
    stage = work / row["name"]
    stage.mkdir(mode=0o700)
    blobs = stage / "blobs"
    run(["skopeo", "copy", "--src-no-creds", "--src-tls-verify=true", "--preserve-digests",
         "docker://" + leaf(row), "dir:" + str(blobs)], env)
    verify_dir(blobs, row)
    report = stage / "vulnerabilities.json"
    sbom = stage / "sbom.cdx.json"
    # Remote scan is of the same exact immutable leaf; verify report image ID.
    base = [str(trivy), "image", "--image-src", "remote", "--platform", "linux/amd64",
            "--no-progress"]
    run(base + ["--scanners", "vuln", "--severity", "HIGH,CRITICAL", "--exit-code", "0",
                "--format", "json", "--output", str(report), leaf(row)], env)
    run(base + ["--format", "cyclonedx", "--output", str(sbom), leaf(row)], env)
    verify_reports(read(report), read(sbom), row)
    return {"name": row["name"], "manifest": row["platform_manifest"],
            "report_sha256": hash_file(report), "sbom_sha256": hash_file(sbom)}


def prepare(work, trivy, scanner_sha):
    commit = plan.check_checkout()
    require(SHA.fullmatch(scanner_sha) and hash_file(trivy) == scanner_sha, "unreviewed scanner binary")
    lock, rows = sources()
    work.mkdir(mode=0o700, parents=False, exist_ok=False)
    env = clean_env()
    entries = []
    for row in rows:
        entries.append(stage_image(work, row, trivy, env))
    receipt = {"schema": "bakata-ci-mirror-prepared-v1", "source_commit": commit,
               "lock_sha256": hash_file(LOCK), "scanner_sha256": scanner_sha,
               "images": entries, "status": "verified-not-authorized",
               "publication_authorized": False, "deployment_authorized": False}
    write(work / "prepared.json", receipt)
    print("CI_MIRROR_PREPARED_SHA256=" + hash_file(work / "prepared.json"))


def validate_prepared(work, approved_sha, commit):
    require(SHA.fullmatch(approved_sha) and hash_file(work / "prepared.json") == approved_sha,
            "approval receipt hash mismatch")
    receipt = read(work / "prepared.json")
    lock, rows = sources()
    require(receipt.get("schema") == "bakata-ci-mirror-prepared-v1"
            and receipt.get("source_commit") == commit
            and receipt.get("lock_sha256") == hash_file(LOCK)
            and receipt.get("status") == "verified-not-authorized"
            and receipt.get("publication_authorized") is False
            and receipt.get("deployment_authorized") is False
            and SHA.fullmatch(receipt.get("scanner_sha256", "")), "invalid preparation receipt")
    entries = receipt["images"]
    require(len(entries) == len(rows) and {e["name"] for e in entries} == {r["name"] for r in rows},
            "incomplete prepared receipt")
    by_name = {e["name"]: e for e in entries}
    for row in rows:
        stage = work / row["name"]
        require(stage.is_dir() and not stage.is_symlink(), "unsafe staged image")
        entry = by_name[row["name"]]
        require(entry["manifest"] == row["platform_manifest"], "prepared manifest mismatch")
        verify_dir(stage / "blobs", row)
        report, sbom = stage / "vulnerabilities.json", stage / "sbom.cdx.json"
        require(hash_file(report) == entry["report_sha256"] and hash_file(sbom) == entry["sbom_sha256"],
                "scan evidence changed")
        verify_reports(read(report), read(sbom), row)
    return rows


def aws(args, env, profile=None, *, raw=False):
    cmd = ["aws", "--region", REGION, "--no-cli-pager"]
    if profile is not None:
        require(re.fullmatch(r"[A-Za-z0-9_.@+-]{1,128}", profile), "invalid source profile")
        cmd += ["--profile", profile]
    if not raw:
        cmd += ["--output", "json"]
    value = run(cmd + args, env, capture=True, timeout=120)
    return value if raw else json.loads(value)


def assume(profile):
    env = clean_env()
    env.update(AWS_IGNORE_CONFIGURED_ENDPOINT_URLS="true", AWS_CLI_AUTO_PROMPT="off",
               AWS_PAGER="", AWS_EC2_METADATA_DISABLED="true")
    source = aws(["sts", "get-caller-identity"], env, profile)
    require(source["Account"] == ACCOUNT
            and re.fullmatch(r"arn:aws:sts::" + ACCOUNT +
                             r":assumed-role/AWSReservedSSO_[A-Za-z0-9_]+_[a-f0-9]{16}/[A-Za-z0-9+=,.@_-]+",
                             source["Arn"]), "expected federated human operator")
    session = "bakata-ecr-ci-" + secrets.token_hex(12)
    response = aws(["sts", "assume-role", "--role-arn", ROLE, "--role-session-name", session,
                    "--duration-seconds", "3600"], env, profile)
    arn = "arn:aws:sts::" + ACCOUNT + ":assumed-role/BakataEcrCiMirrorPublisher/" + session
    require(response["AssumedRoleUser"]["Arn"] == arn, "unexpected assumed role")
    credentials = response["Credentials"]
    env.update(AWS_CONFIG_FILE=os.devnull, AWS_SHARED_CREDENTIALS_FILE=os.devnull,
               AWS_ACCESS_KEY_ID=credentials["AccessKeyId"], AWS_SECRET_ACCESS_KEY=credentials["SecretAccessKey"],
               AWS_SESSION_TOKEN=credentials["SessionToken"])
    require(aws(["sts", "get-caller-identity"], env)["Arn"] == arn, "effective role mismatch")
    return env


def repository_name(row):
    return row["destination"].split("/", 1)[1].split("@")[0]


def existing_digest(row, env):
    response = aws(["ecr", "batch-get-image", "--repository-name", repository_name(row),
                    "--image-ids", "imageTag=" + row["immutable_tag"].rsplit(":", 1)[1]], env)
    images, failures = response.get("images", []), response.get("failures", [])
    if not images:
        require(len(failures) == 1 and failures[0]["failureCode"] == "ImageNotFound",
                "unexpected registry lookup failure")
        return None
    require(len(images) == 1 and not failures, "unexpected registry lookup")
    item = images[0]
    require(item["registryId"] == ACCOUNT and item["repositoryName"] == repository_name(row)
            and item["imageId"]["imageTag"] == row["immutable_tag"].rsplit(":", 1)[1]
            and item["imageId"]["imageDigest"] == row["platform_manifest"]
            and plan.digest(item["imageManifest"].encode()) == row["platform_manifest"],
            "immutable registry tag mismatch")
    return row["platform_manifest"]


def publish(work, approved_sha, profile):
    commit = plan.check_checkout()
    rows = validate_prepared(work, approved_sha, commit)
    out = work / ("publication-" + secrets.token_hex(8))
    out.mkdir(mode=0o700, exist_ok=False)
    env = assume(profile)
    # AWS credentials are never passed to Skopeo; only ECR auth in private temp file.
    tool_env = clean_env()
    with tempfile.TemporaryDirectory(prefix="bakata-ci-ecr-auth-") as temp:
        auth = str(Path(temp) / "auth.json")
        password = aws(["ecr", "get-login-password"], env, raw=True)
        run(["skopeo", "login", "--authfile", auth, "--tls-verify=true", "--username", "AWS",
             "--password-stdin", REGISTRY], tool_env, input_text=password, timeout=120)
        del password
        entries = []
        for row in rows:
            stage = work / row["name"] / "blobs"
            verify_dir(stage, row)
            if existing_digest(row, env) is None:
                run(["skopeo", "copy", "--preserve-digests", "--dest-tls-verify=true",
                     "--dest-authfile", auth, "dir:" + str(stage),
                     "docker://" + row["immutable_tag"]], tool_env)
            require(existing_digest(row, env) == row["platform_manifest"], "published tag missing")
            independent = out / (row["name"] + "-pull")
            run(["skopeo", "copy", "--preserve-digests", "--src-tls-verify=true",
                 "--src-authfile", auth, "docker://" + row["destination"],
                 "dir:" + str(independent)], tool_env)
            verify_dir(independent, row)
            entry = {"name": row["name"], "image": row["destination"],
                     "manifest": row["platform_manifest"], "independent_pull_verified": True,
                     "deployment_authorized": False}
            write(out / (row["name"] + ".json"), entry)
            entries.append(entry)
        write(out / "publication.json",
              {"schema": "bakata-ci-mirror-publication-v1", "source_commit": commit,
               "prepared_sha256": approved_sha, "images": entries,
               "status": "ci-mirror-published-not-deployable", "deployment_authorized": False})
    print("CI_MIRROR_PUBLICATION=" + str(out / "publication.json"))


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest="command", required=True)
    prep = subs.add_parser("prepare")
    prep.add_argument("--work", type=Path, required=True)
    prep.add_argument("--trivy", type=Path, required=True)
    prep.add_argument("--trivy-sha256", required=True)
    pub = subs.add_parser("publish")
    pub.add_argument("--work", type=Path, required=True)
    pub.add_argument("--approved-receipt-sha256", required=True)
    pub.add_argument("--profile", required=True)
    pub.add_argument("--execute-ci-mirror-publication", action="store_true", required=True)
    args = parser.parse_args()
    try:
        work = private_work(args.work)
        if args.command == "prepare":
            prepare(work, args.trivy.resolve(), args.trivy_sha256)
        else:
            publish(work, args.approved_receipt_sha256, args.profile)
    except (ValueError, OSError, subprocess.SubprocessError, TypeError, KeyError) as exc:
        # Never render subprocess arguments, environment, registry tokens or credentials.
        print("CI mirror operation refused: " + type(exc).__name__, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
