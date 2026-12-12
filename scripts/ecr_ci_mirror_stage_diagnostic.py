#!/usr/bin/env python3
"""Credential-free hosted CI diagnostic; never creates publication approval."""
import argparse
import os
from pathlib import Path
import subprocess

import ecr_ci_mirror_publish as publisher


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", required=True)
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--trivy", type=Path, required=True)
    args = parser.parse_args()
    env = os.environ
    publisher.require(env.get("GITHUB_ACTIONS") == "true"
                      and env.get("RUNNER_ENVIRONMENT") == "github-hosted"
                      and env.get("RUNNER_OS") == "Linux"
                      and env.get("RUNNER_ARCH") == "X64"
                      and env.get("GITHUB_EVENT_NAME") == "pull_request"
                      and env.get("GITHUB_REPOSITORY") == "donardi-1997/bakata",
                      "hosted PR only")
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    publisher.require(commit == env.get("MIRROR_HEAD_SHA"), "checkout mismatch")
    publisher.require(not any(env.get(k) for k in ("AWS_ACCESS_KEY_ID",
                      "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN",
                      "ACTIONS_ID_TOKEN_REQUEST_TOKEN")), "unexpected AWS/OIDC access")
    work = args.work.resolve()
    publisher.require(work.is_relative_to(Path(env["RUNNER_TEMP"]).resolve()),
                      "runner temp required")
    _, rows = publisher.sources()
    matches = [r for r in rows if r["name"] == args.image]
    publisher.require(len(matches) == 1, "unknown image")
    work.mkdir(mode=0o700, exist_ok=False)
    row = matches[0]
    entry = publisher.stage_image(work, row, args.trivy.resolve(), publisher.clean_env())
    publisher.write(work / row["name"] / "diagnostic.json",
                    {"schema": "ci-mirror-stage-diagnostic-v1",
                     "source_commit": commit, "lock_sha256": publisher.hash_file(publisher.LOCK),
                     "scanner_sha256": publisher.hash_file(args.trivy.resolve()),
                     "image": entry, "publication_authorized": False,
                     "deployment_authorized": False})
    print("CI_MIRROR_STAGE_PASS " + row["name"])


if __name__ == "__main__":
    main()
