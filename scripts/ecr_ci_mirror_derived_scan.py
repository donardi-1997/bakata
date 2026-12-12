#!/usr/bin/env python3
"""Strict local scan of a disposable derived image; not publication evidence."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess

import ecr_ci_mirror_publish as p


def main():
    os.umask(0o077)
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--image", required=True)
    cli.add_argument("--out", type=Path, required=True)
    cli.add_argument("--trivy", type=Path, required=True)
    args = cli.parse_args()
    env = os.environ
    p.require(env.get("GITHUB_ACTIONS") == "true" and
              env.get("RUNNER_ENVIRONMENT") == "github-hosted" and
              env.get("GITHUB_REPOSITORY") == "donardi-1997/bakata" and
              env.get("GITHUB_EVENT_NAME") == "pull_request" and
              env.get("RUNNER_OS") == "Linux" and env.get("RUNNER_ARCH") == "X64" and
              not any(env.get(k) for k in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY",
                  "AWS_SESSION_TOKEN", "ACTIONS_ID_TOKEN_REQUEST_TOKEN")),
              "credential-free hosted PR only")
    p.require(re.fullmatch(r"bakata-ci-diagnostic-(python|wordpress-cli|wordpress-fpm|mariadb|buildkit):[0-9]+", args.image),
              "only disposable diagnostic image tags")
    out = args.out.resolve()
    p.require(out.is_relative_to(Path(env["RUNNER_TEMP"]).resolve()), "runner temp required")
    out.mkdir(mode=0o700, exist_ok=False)
    clean = p.clean_env()
    def inspect():
        data = json.loads(p.run(["docker", "image", "inspect", args.image], clean, capture=True))
        p.require(len(data) == 1 and data[0]["Os"] == "linux" and data[0]["Architecture"] == "amd64",
                  "invalid derived image")
        image_id = data[0]["Id"]
        p.require(p.plan.DIGEST.fullmatch(image_id), "invalid image ID")
        return image_id
    image_id = inspect()
    report, sbom = out / "vulnerabilities.json", out / "sbom.cdx.json"
    base = [str(args.trivy.resolve()), "image", "--image-src", "docker", "--no-progress"]
    p.run(base + ["--scanners", "vuln", "--severity", "HIGH,CRITICAL", "--exit-code", "0",
                  "--format", "json", "--output", str(report), args.image], clean)
    p.run(base + ["--format", "cyclonedx", "--output", str(sbom), args.image], clean)
    p.require(inspect() == image_id, "local image changed during scan")
    p.verify_reports(p.read(report), p.read(sbom), {"config": {"digest": image_id}})
    p.write(out / "diagnostic.json", {"image_id": image_id, "image": args.image,
            "source_commit": subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
            "report_sha256": p.hash_file(report), "sbom_sha256": p.hash_file(sbom),
            "status": "derived-scan-pass-not-authorized",
            "publication_authorized": False, "deployment_authorized": False})
    print("CI_MIRROR_DERIVED_SCAN_PASS " + image_id)


if __name__ == "__main__":
    main()
