#!/usr/bin/env python3
"""Offline promotion coverage ledger. Never publish, deploy or rewrite image pins."""
import argparse
import json
from pathlib import Path
import subprocess

from security_candidate_bundle import ALL_TARGETS, DIGEST, HASH, provenance, read, sha256, write
from security_supply_chain import image_refs

DB = "mariadb@sha256:3142de550b6cd60c30636e2b260eb2f923fe10a5675e88dc86a8ea09eacda8c5"
QA_DB = "ghcr.io/dgcosenza/mariadb@sha256:ae27b880423b6a4499b65b37c6864cea7aa5a3dd94ced9ae938f09e5b12839f7"
WP = "wordpress@sha256:5514072bf6fadd563e98959724880fbc0afb99455a8644e878d373aabf7706d5"
RESEARCH_WP = "wordpress@sha256:9b46af6a41fd0dcb2e5cf85033a6350d05010356847ede1cfcac5cf94292eb26"
CLI = "wordpress@sha256:fc50189ac8d3256891d0d964f8d80cf62189eb6262f53c7fd8bfc40debd71029"
PY = "python@sha256:191083cdf6c7bda8c76158983163ead5d5cf7b77cf3033e805bb0f5296f51b4b"


def rule(refs, candidates, mode, blockers):
    return {"original_refs": set(refs), "candidates": set(candidates), "mode": mode, "required_checks": blockers}


RULES = {
    "compose.yaml": rule([DB, WP, CLI], ["mariadb", "wordpress-fpm", "nginx", "wordpress-cli"],
                         "architecture-migration", ["test FPM stack with MariaDB 11.4 specifically",
                         "full database and file backup/restore", "review proxy and UID migration"]),
    "infra/mp-sandbox/compose.yaml": rule([DB, WP, CLI], ["mariadb", "wordpress-fpm", "nginx", "wordpress-cli"],
                         "local-sandbox-architecture-migration", [
                         "local sandbox only; never deploy to QA or PROD",
                         "verify MariaDB version, data restore and WordPress FPM/Nginx startup with synthetic fixtures",
                         "preserve loopback-only HTTP, internal DB/CLI network, read-only mounts and non-root CLI",
                         "preserve provider HTTP allowlist, credential guards and disabled refunds by default",
                         "validate sandbox Checkout Pro and refund contracts offline before any authorized provider test"]),
    "infra/bqi/compose.yaml": rule([QA_DB, WP], ["mariadb-qa", "wordpress-fpm", "nginx", "wordpress-cli"],
                         "architecture-migration", ["validate actual QA Compose and derived CLI",
                         "full database and file restore", "review QA network and credentials"]),
    "infra/bqi-lightsail/compose.yaml": rule([QA_DB, WP], ["mariadb-qa", "wordpress-fpm", "nginx", "wordpress-cli"],
                         "architecture-migration", ["validate actual Lightsail QA network, gateway and derived CLI",
                         "full database and file restore", "review QA resource limits and HTTP routing"]),
    "infra/bqi/Dockerfile.wp-cli": rule([WP, CLI], ["wordpress-fpm", "wordpress-cli", "bqi-wp-cli"],
                          "derived-image", ["build and scan actual QA bootstrap image",
                          "test UID, entrypoint and plugin bootstrap in both QA profiles"]),
    "infra/research-worker/Dockerfile": rule([RESEARCH_WP, CLI], ["wordpress-fpm", "wordpress-cli", "research-worker"],
                          "derived-image", ["verify pinned WooCommerce and hardened Dropify archives",
                          "build and scan final fixture worker", "run isolated fixture contracts"]),
    "infra/research-worker/live.Dockerfile": rule([WP, CLI], ["wordpress-fpm", "wordpress-cli", "research-live-worker"],
                          "derived-image", ["verify pinned plugin artifacts", "build and scan final live worker",
                          "validate synthetic credential, proxy and egress contracts without live credentials"]),
}
for path, target in {
    "services/intelligence/Dockerfile": "intelligence",
    "infra/research-aws/coordinator.Dockerfile": "coordinator",
    "infra/research-aws/proxy-aws.Dockerfile": "proxy-aws",
    "infra/research-aws/proxy.Dockerfile": "proxy",
    "infra/research-aws/live-proxy.Dockerfile": "live-proxy",
}.items():
    RULES[path] = rule([PY], [target], "final-runtime-candidate",
                       ["publish exact archive under reviewed immutable registry digest",
                        "verify registry manifest and runtime config identity",
                        "validate deployment contracts and rollback on target platform"])


def inventory_by_path(root):
    raw = subprocess.check_output(["git", "ls-files", "-z"], cwd=root)
    result = {}
    for name in raw.decode("utf-8").split("\0"):
        filename = Path(name).name
        if filename.startswith("Dockerfile") or filename.endswith(".Dockerfile") or filename in {
                "compose.yaml", "compose.yml", "docker-compose.yaml", "docker-compose.yml"}:
            refs = image_refs(name, (root / name).read_text(encoding="utf-8"))
            if refs:
                result[name] = refs
    return result


def plan(actual, index, prov):
    if (index.get("schema") != 1 or any(index.get(k) != v for k, v in prov.items())
            or index.get("platform") != "linux/amd64"
            or index.get("status") != "verified-ci-candidates-not-deployment-approved"):
        raise ValueError("release evidence provenance mismatch")
    candidates = index["candidates"]
    if set(candidates) != ALL_TARGETS:
        raise ValueError("incomplete thirteen-image evidence")
    for field in ("integration_receipt_sha256", "nginx_config_sha256", "compose_override_sha256"):
        if not HASH.fullmatch(index[field]):
            raise ValueError("invalid integration evidence")
    if set(actual) != set(RULES):
        raise ValueError("unmapped or removed container recipe: " + repr(sorted(set(actual) ^ set(RULES))))
    rows = []
    for path, spec in sorted(RULES.items()):
        if actual[path] != spec["original_refs"]:
            raise ValueError("review required: original references changed in " + path)
        evidence = {}
        for target in sorted(spec["candidates"]):
            entry = candidates[target]
            if not DIGEST.fullmatch(entry["image_id"]) or not HASH.fullmatch(entry["archive_sha256"]):
                raise ValueError("invalid image identity")
            evidence[target] = {"image_id": entry["image_id"], "archive_sha256": entry["archive_sha256"],
                                "registry_manifest_digest": None}
        rows.append({"path": path, "original_refs": sorted(actual[path]), "mode": spec["mode"],
                     "candidate_evidence": evidence, "required_checks": spec["required_checks"],
                     "promotion_authorized": False})
    return {"schema": 1, **prov, "platform": "linux/amd64", "status": "blocked-pending-reviewed-promotion",
            "registry_publication_authorized": False, "deployment_authorized": False,
            "coverage": "literal tracked Dockerfile and Compose external references; not all runtime dependencies",
            "source_note": "CI checkout may be a synthetic PR merge commit; revalidate on reviewed release commit",
            "global_blockers": ["trusted signing and immutable registry manifest digests",
                                "review and approval on protected release commit",
                                "rollback rehearsal and operational manifest migration",
                                "strict rescans of operational final images after replacement"],
            "recipes": rows}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--index", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    args = p.parse_args()
    result = plan(inventory_by_path(Path.cwd()), read(args.index), provenance())
    result["release_index_sha256"] = sha256(args.index)
    write(args.out, result)


if __name__ == "__main__":
    main()
