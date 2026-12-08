#!/usr/bin/env python3
"""Publish verified archives as unsigned, non-deployable ECR candidates only."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess

from ecr_release_preflight import DIGEST, HASH, REPOSITORY, REF, SHA, TARGETS, GROUPS, read, require, sha256

ACCOUNT = "765761474007"
REGION = "us-east-1"
REGISTRY = f"{ACCOUNT}.dkr.ecr.{REGION}.amazonaws.com"
MEDIA = {"application/vnd.docker.distribution.manifest.v2+json", "application/vnd.oci.image.manifest.v1+json"}


def command(*args, capture=False, input_text=None):
    return subprocess.run(args, check=True, text=True, input=input_text,
                          stdout=subprocess.PIPE if capture else None).stdout


def aws(*args):
    return json.loads(command("aws", "--region", REGION, "--output", "json", *args, capture=True))


def candidate_tag(receipt):
    commit = receipt["source_commit"]
    run, attempt = receipt["run_id"], receipt["run_attempt"]
    require(SHA.fullmatch(commit) and re.fullmatch(r"[1-9][0-9]*", run)
            and re.fullmatch(r"[1-9][0-9]*", attempt), "invalid candidate identity")
    return f"candidate-{commit}-{run}-{attempt}"


def manifest_digest(response, repository, selector, image_id):
    images, failures = response.get("images", []), response.get("failures", [])
    if not images:
        require(set(selector) == {"imageTag"} and len(failures) == 1
                and failures[0].get("failureCode") == "ImageNotFound"
                and failures[0].get("imageId") == selector, "ECR lookup failed")
        return None
    require(len(images) == 1 and not failures, "unexpected ECR response")
    image = images[0]
    identity = image["imageId"]
    digest = identity["imageDigest"]
    require(image.get("registryId") == ACCOUNT and image.get("repositoryName") == repository
            and all(identity.get(k) == v for k, v in selector.items())
            and DIGEST.fullmatch(digest), "registry image identity mismatch")
    raw = image["imageManifest"]
    manifest = json.loads(raw)
    require("sha256:" + hashlib.sha256(raw.encode()).hexdigest() == digest
            and manifest.get("schemaVersion") == 2 and manifest.get("mediaType") in MEDIA
            and image.get("imageManifestMediaType") == manifest["mediaType"]
            and manifest.get("config", {}).get("digest") == image_id
            and isinstance(manifest.get("layers"), list) and manifest["layers"], "registry manifest/config mismatch")
    return digest


def lookup(repository, selector, image_id):
    key, value = next(iter(selector.items()))
    response = aws("ecr", "batch-get-image", "--repository-name", repository,
                   "--image-ids", f"{key}={value}", "--accepted-media-types", *sorted(MEDIA))
    return manifest_digest(response, repository, selector, image_id)


def validate_receipt(receipt, bundles, verify_bundle):
    require(receipt.get("schema") == 1 and receipt.get("repository") == REPOSITORY
            and receipt.get("platform") == "linux/amd64"
            and receipt.get("status") == "preflight-verified-not-authorized"
            and receipt.get("publication_authorized") is False
            and receipt.get("deployment_authorized") is False
            and HASH.fullmatch(receipt.get("release_index_sha256", "")), "invalid preflight receipt")
    tag = candidate_tag(receipt)
    commit, run, attempt = (receipt[k] for k in ("source_commit", "run_id", "run_attempt"))
    require(set(receipt["images"]) == TARGETS, "incomplete receipt")
    expected = {target: f"{prefix}-{target}-{run}-{attempt}" for prefix, targets in GROUPS.items() for target in targets}
    require({p.name for p in bundles.iterdir()} == set(expected.values()), "bundle directory mismatch")
    verified = {}
    for target, artifact in sorted(expected.items()):
        entry = receipt["images"][target]
        root = bundles / artifact
        require(root.is_dir() and not root.is_symlink() and entry.get("artifact") == artifact
                and entry.get("repository") == "bakata/runtime/" + target
                and entry.get("registry_manifest_digest") is None
                and sha256(root / "manifest.json") == entry.get("manifest_sha256"), "unsafe receipt entry")
        m = verify_bundle(root, commit, REPOSITORY, run, attempt)
        require(m.get("target") == target and m.get("image_id") == entry.get("image_id")
                and m.get("sha256", {}).get("image.tar.gz") == entry.get("archive_sha256"), "receipt/archive mismatch")
        verified[target] = (root, m)
    return tag, verified


def local_identity(image, expected):
    actual = command("docker", "image", "inspect", image, "--format", "{{.Id}} {{.Os}}/{{.Architecture}}", capture=True).strip()
    require(actual == expected + " linux/amd64", "Docker identity/platform mismatch")


def scan(image, source, directory, expected, validate_reports):
    directory.mkdir(parents=True, exist_ok=False)
    report, sbom = directory / "vulnerabilities.json", directory / "sbom.cdx.json"
    base = ["trivy", "image", "--image-src", source, "--platform", "linux/amd64"]
    command(*base, "--scanners", "vuln", "--severity", "HIGH,CRITICAL",
            "--exit-code", "1", "--format", "json", "--output", str(report), image)
    command(*base, "--format", "cyclonedx", "--output", str(sbom), image)
    validate_reports(read(report), read(sbom), expected)
    return {"vulnerabilities_sha256": sha256(report), "sbom_sha256": sha256(sbom)}


def write_new(path, data):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(data, stream, sort_keys=True, indent=2)
        stream.write("\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("receipt", "bundles", "out"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--execute-candidate-publication", action="store_true", required=True)
    args = parser.parse_args()
    require(os.environ.get("GITHUB_REPOSITORY") == REPOSITORY
            and os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
            and os.environ.get("GITHUB_REF") == "refs/heads/" + REF
            and os.environ.get("GITHUB_REF_PROTECTED") == "true", "not a protected release dispatch")
    receipt = read(args.receipt)
    require(receipt["source_commit"] == os.environ.get("GITHUB_SHA"), "source SHA mismatch")
    from security_candidate_bundle import verify, validate_reports
    tag, verified = validate_receipt(receipt, args.bundles, verify)
    identity = aws("sts", "get-caller-identity")
    require(identity.get("Account") == ACCOUNT and identity.get("Arn", "").startswith(f"arn:aws:sts::{ACCOUNT}:assumed-role/"), "wrong AWS identity")
    args.out.mkdir(parents=True, exist_ok=False)
    # Password is never emitted to logs or written to an artifact.
    password = command("aws", "--region", REGION, "ecr", "get-login-password", capture=True)
    command("docker", "login", "--username", "AWS", "--password-stdin", REGISTRY, input_text=password)
    del password
    entries = {}
    try:
        for target, (root, m) in verified.items():
            repository = "bakata/runtime/" + target
            remote_tag = f"{REGISTRY}/{repository}:{tag}"
            expected = m["image_id"]
            # Re-scan exact sealed bytes before any push for this target.
            command("docker", "load", "-i", str(root / "image.tar.gz"))
            local_identity(m["tag"], expected)
            scan(m["tag"], "docker", args.out / target / "local", expected, validate_reports)
            digest = lookup(repository, {"imageTag": tag}, expected)
            if digest is None:
                command("docker", "tag", m["tag"], remote_tag)
                command("docker", "push", remote_tag)
                digest = lookup(repository, {"imageTag": tag}, expected)
            require(digest is not None and lookup(repository, {"imageDigest": digest}, expected) == digest,
                    "published digest cannot be independently verified")
            remote = f"{REGISTRY}/{repository}@{digest}"
            command("docker", "pull", "--platform", "linux/amd64", remote)
            local_identity(remote, expected)
            evidence = scan(remote, "remote", args.out / target / "registry", expected, validate_reports)
            entry = {"image": remote, "registry_manifest_digest": digest, "image_id": expected,
                     "archive_sha256": m["sha256"]["image.tar.gz"], **evidence,
                     "signature_verified": False, "deployment_authorized": False}
            write_new(args.out / target / "receipt.json", entry)
            entries[target] = entry
        require(set(entries) == TARGETS, "incomplete publication")
        write_new(args.out / "publication.json",
                  {"schema": 1, "source_commit": receipt["source_commit"], "source_run_id": receipt["run_id"],
                   "source_run_attempt": receipt["run_attempt"], "status": "published-unsigned-candidates-not-deployable",
                   "preflight_sha256": sha256(args.receipt), "tag": tag, "images": entries,
                   "signature_verified": False, "deployment_authorized": False})
    finally:
        command("docker", "logout", REGISTRY)


if __name__ == "__main__":
    main()
