#!/usr/bin/env python3
"""Public manifest observation on hosted PR CI. Never grants publication."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys

import ecr_ci_mirror_plan as plan


def discover(fetch=plan.inspect):
    raw = fetch("docker.io/moby/buildkit:buildx-stable-1")
    observed = plan.digest(raw)
    top = plan.verified(raw, observed)
    plan.require(top.get("schemaVersion") == 2 and top.get("mediaType") in
                 (plan.INDEX | plan.MANIFEST), "unsupported BuildKit manifest")
    return observed


def collect(commit, fetch=plan.inspect):
    plan.require(re.fullmatch(r"[0-9a-f]{40}", commit), "invalid source commit")
    observed = discover(fetch)
    inputs = {**plan.INPUTS, "buildkit": ("moby/buildkit", observed)}
    rows = [plan.resolve(name, *value, fetch=fetch)
            for name, value in sorted(inputs.items())]
    return {"schema": "bakata-ci-mirror-observation-v1",
            "source_commit": commit, "observed_buildkit_digest": observed,
            "images": rows, "status": "observed-not-approved",
            "publication_authorized": False, "deployment_authorized": False}


def main():
    plan.require(len(sys.argv) == 2, "one receipt output required")
    env = os.environ
    plan.require(env.get("GITHUB_ACTIONS") == "true"
                 and env.get("RUNNER_ENVIRONMENT") == "github-hosted"
                 and env.get("RUNNER_OS") == "Linux"
                 and env.get("RUNNER_ARCH") == "X64"
                 and env.get("GITHUB_EVENT_NAME") == "pull_request"
                 and env.get("GITHUB_REPOSITORY") == "donardi-1997/bakata",
                 "hosted pull request observation only")
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    plan.require(commit == env.get("MIRROR_HEAD_SHA"), "checkout mismatch")
    path = Path(sys.argv[1]).resolve()
    plan.require(path.is_relative_to(Path(env["RUNNER_TEMP"]).resolve()),
                 "receipt must be in runner temporary directory")
    result = collect(commit)
    with path.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, sort_keys=True, indent=2)
        stream.write("\n")
    print("CI_MIRROR_OBSERVATION " + json.dumps(result, sort_keys=True), flush=True)


if __name__ == "__main__":
    main()
