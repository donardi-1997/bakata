#!/usr/bin/env python3
"""Read-only source manifest plan for the isolated CI ECR mirror.

No credentials, uploads, Docker daemon or AWS operations. The BuildKit
digest is an observed/reviewed input, not an implicit mutable tag.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
REGISTRY = "765761474007.dkr.ecr.us-east-1.amazonaws.com/bakata/ci-mirror"
INDEX = {"application/vnd.oci.image.index.v1+json",
         "application/vnd.docker.distribution.manifest.list.v2+json"}
MANIFEST = {"application/vnd.oci.image.manifest.v1+json",
            "application/vnd.docker.distribution.manifest.v2+json"}
INPUTS = {
    "mariadb": ("library/mariadb", "sha256:3142de550b6cd60c30636e2b260eb2f923fe10a5675e88dc86a8ea09eacda8c5"),
    "wordpress-apache": ("library/wordpress", "sha256:5514072bf6fadd563e98959724880fbc0afb99455a8644e878d373aabf7706d5"),
    "wordpress-cli": ("library/wordpress", "sha256:fc50189ac8d3256891d0d964f8d80cf62189eb6262f53c7fd8bfc40debd71029"),
    "php": ("library/php", "sha256:a59cecda6bd7ba9b117d3f1047963fdd6e04f8a87012401831ef3caf44324f9a"),
    "python": ("library/python", "sha256:191083cdf6c7bda8c76158983163ead5d5cf7b77cf3033e805bb0f5296f51b4b"),
}


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def digest(raw):
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def verified(raw, expected):
    require(isinstance(raw, bytes) and 0 < len(raw) <= 8 * 1024 * 1024,
            "invalid metadata size")
    require(isinstance(expected, str) and DIGEST.fullmatch(expected)
            and digest(raw) == expected, "metadata digest mismatch")
    result = json.loads(raw)
    require(isinstance(result, dict), "invalid metadata object")
    return result


def descriptor(value):
    require(isinstance(value, dict) and isinstance(value.get("digest"), str)
            and DIGEST.fullmatch(value["digest"]) and type(value.get("size")) is int
            and value["size"] > 0, "invalid descriptor")
    require(not value.get("urls"), "external descriptor URLs not allowed")
    return {k: value[k] for k in ("digest", "size")}


def inspect(source, config=False):
    args = ["skopeo", "--override-os", "linux", "--override-arch", "amd64",
            "inspect", "--tls-verify=true", "--no-creds", "--raw"]
    if config:
        args.append("--config")
    return subprocess.check_output(args + ["docker://" + source], timeout=120)


def resolve(name, repo, top_digest, fetch=inspect):
    require((name, (repo, top_digest)) in INPUTS.items()
            or (name == "buildkit" and repo == "moby/buildkit"
                and isinstance(top_digest, str) and DIGEST.fullmatch(top_digest)),
            "unreviewed source")
    return resolve_metadata(name, repo, top_digest, fetch)


def resolve_metadata(name, repo, top_digest, fetch=inspect):
    """Read-only metadata resolution; callers enforce their own reviewed source scope."""
    require((name, repo) in {(n, v[0]) for n, v in INPUTS.items()} | {("buildkit", "moby/buildkit")}
            and isinstance(top_digest, str) and DIGEST.fullmatch(top_digest), "invalid metadata source")
    source = "docker.io/" + repo
    top = verified(fetch(source + "@" + top_digest), top_digest)
    require(top.get("schemaVersion") == 2, "unsupported schema")
    selected = top_digest
    manifest = top
    if top.get("mediaType") in INDEX:
        matches = [m for m in top.get("manifests", [])
                   if m.get("platform", {}).get("os") == "linux"
                   and m.get("platform", {}).get("architecture") == "amd64"
                   and not m.get("platform", {}).get("variant")]
        require(len(matches) == 1, "ambiguous/missing linux/amd64 manifest")
        desc = descriptor(matches[0])
        selected = desc["digest"]
        raw = fetch(source + "@" + selected)
        require(len(raw) == desc["size"], "child manifest size mismatch")
        manifest = verified(raw, selected)
    require(manifest.get("schemaVersion") == 2 and manifest.get("mediaType") in MANIFEST,
            "unsupported leaf manifest")
    config = descriptor(manifest.get("config"))
    raw_config = fetch(source + "@" + selected, config=True)
    require(len(raw_config) == config["size"], "config size mismatch")
    metadata = verified(raw_config, config["digest"])
    require(metadata.get("os") == "linux" and metadata.get("architecture") == "amd64",
            "config platform mismatch")
    layers = [descriptor(d) for d in manifest.get("layers", [])]
    require(bool(layers), "empty layers")
    target = name.split("-")[0]
    destination = REGISTRY + "/" + target
    return dict(name=name, source=source + "@" + top_digest,
                source_manifest=top_digest, platform="linux/amd64",
                platform_manifest=selected, config=config, layers=layers,
                destination=destination + "@" + selected,
                immutable_tag=destination + ":sha256-" + selected.split(":")[1])


def check_checkout():
    require(sys.platform == "linux" and not os.environ.get("GITHUB_ACTIONS")
            and not os.environ.get("CI"), "trusted local Linux/WSL only")
    def git(*args):
        return subprocess.check_output(["git", "-C", str(ROOT), *args], text=True).strip()
    require(not git("status", "--porcelain", "--untracked-files=all"), "dirty checkout")
    return git("rev-parse", "HEAD")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--buildkit-digest", required=True)
    p.add_argument("--out", type=Path, required=True)
    args = p.parse_args()
    try:
        commit = check_checkout()
        require(DIGEST.fullmatch(args.buildkit_digest), "exact BuildKit digest required")
        require(not args.out.resolve().is_relative_to(ROOT.resolve()), "receipt outside checkout required")
        sources = {**INPUTS, "buildkit": ("moby/buildkit", args.buildkit_digest)}
        rows = [resolve(name, *value) for name, value in sorted(sources.items())]
        receipt = dict(schema="bakata-ci-mirror-plan-v1", source_commit=commit,
                       images=rows, status="source-metadata-verified-not-authorized",
                       publication_authorized=False, deployment_authorized=False)
        with args.out.open("x", encoding="utf-8") as stream:
            json.dump(receipt, stream, indent=2, sort_keys=True)
            stream.write("\n")
        print("CI_MIRROR_PLAN_READY images=" + str(len(rows)))
    except (ValueError, OSError, subprocess.SubprocessError, TypeError, KeyError) as exc:
        print("CI mirror plan refused: " + type(exc).__name__, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
