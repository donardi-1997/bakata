#!/usr/bin/env python3
"""Evaluate public upstream replacement candidates; no publication or pin changes."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

import ecr_ci_mirror_plan as plan
import ecr_ci_mirror_publish as publisher
import ecr_ci_mirror_remediation as remediation

# Discovery tags only. The actual inspection, copy and scan use immutable digests.
# Bookworm variants are compatibility hypotheses, not approved replacements.
CANDIDATES = {
    "buildkit": ("moby/buildkit", "buildx-stable-1"),
    "mariadb": ("library/mariadb", "11.4"),
    "php": ("library/php", "8.3-cli-bookworm"),
    "python": ("library/python", "3.12-slim-bookworm"),
    "wordpress-apache": ("library/wordpress", "php8.3-apache"),
    "wordpress-cli": ("library/wordpress", "cli-php8.3"),
}


ALPINE_CANDIDATES = {
    "php": ("library/php", "8.3-cli-alpine"),
    "python": ("library/python", "3.12-alpine"),
}


# Official alternatives; FPM is a topology experiment, never an Apache drop-in.
REMAINING_CANDIDATES = {
    "buildkit": ("moby/buildkit", "v0.35.2"),
    "mariadb": ("library/mariadb", "11.4.14-ubi9"),
    "wordpress-apache": ("library/wordpress", "php8.3-fpm-alpine"),
}
VARIANTS = {"original": CANDIDATES, "alpine": ALPINE_CANDIDATES,
            "remaining": REMAINING_CANDIDATES}


def discovery(name, variant):
    plan.require(variant in VARIANTS, "unknown candidate variant")
    options = VARIANTS[variant]
    plan.require(name in options, "unknown candidate")
    return options[name]


def resolve_candidate(name, fetch=plan.inspect, *, variant="original"):
    repo, tag = discovery(name, variant)
    raw = fetch("docker.io/" + repo + ":" + tag)
    digest = plan.digest(raw)
    return plan.resolve_metadata(name, repo, digest, fetch)


def version_metadata(config):
    # Only selected version variables, never the whole image environment.
    allowed = {"PHP_VERSION", "PYTHON_VERSION", "MARIADB_VERSION", "WORDPRESS_VERSION",
               "WP_CLI_VERSION", "GOLANG_VERSION", "MARIADB_MAJOR"}
    result = {}
    for item in config.get("config", {}).get("Env", []) or []:
        if isinstance(item, str) and "=" in item:
            key, value = item.split("=", 1)
            if key in allowed:
                plan.require(len(value) <= 128, "oversized version field")
                result[key] = value
    return result


def blocking_targets(report):
    """Preserve the scanner's binary/package target, without guessing from package names."""
    targets = []
    for result in report.get("Results", []):
        findings = [v for v in result.get("Vulnerabilities") or []
                    if v.get("Severity") in {"HIGH", "CRITICAL"}]
        if not findings:
            continue
        target = result.get("Target", "")
        kind = result.get("Type", "")
        plan.require(isinstance(target, str) and 0 < len(target) <= 1024
                     and isinstance(kind, str) and len(kind) <= 128, "invalid scan target")
        targets.append({"target": target, "type": kind,
                        "high": sum(v["Severity"] == "HIGH" for v in findings),
                        "critical": sum(v["Severity"] == "CRITICAL" for v in findings),
                        "packages": sorted({v["PkgName"] for v in findings})})
    return sorted(targets, key=lambda t: (t["target"], t["type"]))


def evaluate(name, work, trivy, commit, variant="original"):
    _, original_rows = publisher.sources()
    old = next(r for r in original_rows if r["name"] == name)
    row = resolve_candidate(name, variant=variant)
    data = {"schema": "ci-mirror-replacement-diagnostic-v1", "source_commit": commit,
            "name": name, "variant": variant, "discovery_tag": ":".join(discovery(name, variant)),
            "original_manifest": old["platform_manifest"], "candidate": row,
            "publication_authorized": False, "deployment_authorized": False,
            "compatibility_verified": False,
            "topology_change_required": name == "wordpress-apache" and variant == "remaining"}
    if row["platform_manifest"] == old["platform_manifest"]:
        data["status"] = "unchanged-known-blocked"
        publisher.write(work / "candidate.json", data)
        print("CI_MIRROR_REPLACEMENT " + json.dumps(data, sort_keys=True))
        return 1
    env = publisher.clean_env()
    blobs = work / "blobs"
    publisher.run(["skopeo", "copy", "--src-no-creds", "--src-tls-verify=true",
                   "--preserve-digests", "docker://" + publisher.leaf(row),
                   "dir:" + str(blobs)], env)
    publisher.verify_dir(blobs, row)
    cfg = publisher.read(blobs / row["config"]["digest"][7:])
    old_config = plan.verified(plan.inspect(publisher.leaf(old), config=True), old["config"]["digest"])
    data["old_versions"] = version_metadata(old_config)
    data["candidate_versions"] = version_metadata(cfg)
    report, sbom = work / "vulnerabilities.json", work / "sbom.cdx.json"
    base = [str(trivy), "image", "--image-src", "remote", "--platform", "linux/amd64",
            "--no-progress"]
    publisher.run(base + ["--scanners", "vuln", "--severity", "HIGH,CRITICAL", "--exit-code", "0",
                          "--format", "json", "--output", str(report), publisher.leaf(row)], env)
    publisher.run(base + ["--format", "cyclonedx", "--output", str(sbom), publisher.leaf(row)], env)
    findings = remediation.summarize(publisher.read(report), row)
    data["counts"] = {k: findings[k] for k in ("high", "critical", "fix_available", "no_fix_reported")}
    data["blocking_targets"] = blocking_targets(publisher.read(report))
    data["report_sha256"] = publisher.hash_file(report)
    data["sbom_sha256"] = publisher.hash_file(sbom)
    try:
        publisher.verify_reports(publisher.read(report), publisher.read(sbom), row)
    except ValueError as exc:
        data["status"] = "blocked"
        data["reason"] = str(exc)
    else:
        data["status"] = ("scan-pass-topology-pending" if data["topology_change_required"]
                          else "scan-pass-compatibility-pending")
    publisher.write(work / "candidate.json", data)
    print("CI_MIRROR_REPLACEMENT " + json.dumps(data, sort_keys=True))
    return 0 if data["status"] in {"scan-pass-compatibility-pending",
                                   "scan-pass-topology-pending"} else 1


def main():
    os.umask(0o077)
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--image", choices=sorted(CANDIDATES), required=True)
    p.add_argument("--variant", choices=sorted(VARIANTS), default="original")
    p.add_argument("--work", type=Path, required=True)
    p.add_argument("--trivy", type=Path, required=True)
    args = p.parse_args()
    env = os.environ
    plan.require(env.get("GITHUB_ACTIONS") == "true"
                 and env.get("RUNNER_ENVIRONMENT") == "github-hosted"
                 and env.get("RUNNER_OS") == "Linux" and env.get("RUNNER_ARCH") == "X64"
                 and env.get("GITHUB_EVENT_NAME") == "pull_request"
                 and env.get("GITHUB_REPOSITORY") == "donardi-1997/bakata"
                 and not any(env.get(k) for k in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY",
                     "AWS_SESSION_TOKEN", "ACTIONS_ID_TOKEN_REQUEST_TOKEN")), "credential-free hosted PR only")
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    plan.require(commit == env.get("MIRROR_HEAD_SHA"), "checkout mismatch")
    work = args.work.resolve()
    plan.require(work.is_relative_to(Path(env["RUNNER_TEMP"]).resolve()), "runner temp required")
    work.mkdir(mode=0o700, exist_ok=False)
    return evaluate(args.image, work, args.trivy.resolve(), commit, args.variant)


if __name__ == "__main__":
    sys.exit(main())
