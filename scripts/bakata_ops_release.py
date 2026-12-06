#!/usr/bin/env python3
"""Read-only release preparation. Never deploys, grants authority or calls AWS."""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys

from bpr_provenance import (
    COMMIT, REPOSITORY, GitHubApi, ProvenanceError, checkout_head,
    is_main_ancestor, validate_ci_run,
)

SCHEMA = "bakata-control-release-plan-v1"
TARGETS = {"production": "bakata-prod-2gb", "qa": "bakata-qa-2gb"}
REQUIRED = (
    "immutable-artifact-and-provenance",
    "verified-target-identity-and-current-release",
    "verified-backup-and-restore",
    "approved-maintenance-window-and-operator",
    "target-scoped-release-adapter",
    "verified-post-deploy-smoke-and-rollback-plan",
)

def plan(root, source, target, api, *, now=None):
    if target not in TARGETS or not isinstance(source, str) or not COMMIT.fullmatch(source):
        raise ValueError("invalid-release-request")
    result = {
        "schema": SCHEMA, "repository": REPOSITORY, "candidate_sha": source,
        "target": target, "logical_instance": TARGETS[target],
        "created_at": (now or datetime.now(timezone.utc)).isoformat(timespec="seconds"),
        "decision": "NO-GO", "ci": None, "checks": [],
        "deployment_authorized": False, "deployment_performed": False,
    }
    checks = result["checks"]
    if not is_main_ancestor(root, source):
        checks.append({"name":"main-ancestry","state":"blocked","reason":"candidate-not-on-fetched-main"})
    else:
        checks.append({"name":"main-ancestry","state":"verified"})
        try:
            runs = api.pages(f"actions/runs?head_sha={source}", "workflow_runs")
            result["ci"] = validate_ci_run(
                runs,
                lambda run_id, attempt: api.pages(f"actions/runs/{run_id}/attempts/{attempt}/jobs", "jobs"),
                source,
            )
            checks.append({"name":"exact-main-foundation","state":"verified"})
        except ProvenanceError as exc:
            checks.append({"name":"exact-main-foundation","state":"blocked","reason":str(exc)})
    checks.extend({"name":name,"state":"pending"} for name in REQUIRED)
    # Owner policy: production-first before launch; do not activate QA or
    # change existing QA acceptance or promotion policy by generating a plan.
    if target == "qa":
        checks.append({"name":"qa-activation-policy","state":"blocked","reason":"qa-paused-until-owner-alignment"})
    else:
        checks.append({"name":"production-release-policy","state":"pending","reason":"requires-reviewed-release-route"})
    return result

def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True)
    parser.add_argument("--target", choices=sorted(TARGETS), required=True)
    parser.add_argument("--repository-root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if os.environ.get("GITHUB_REPOSITORY") != REPOSITORY or os.environ.get("GITHUB_REF") != "refs/heads/main":
            raise ValueError("unexpected-workflow-context")
        if checkout_head(args.repository_root) != os.environ.get("GITHUB_SHA"):
            raise ValueError("builder-checkout-mismatch")
        api = GitHubApi(REPOSITORY, os.environ.get("GITHUB_TOKEN",""), "https://api.github.com")
        result = plan(args.repository_root,args.source,args.target,api)
        with args.output.open("x", encoding="utf-8") as stream:
            json.dump(result,stream,sort_keys=True,indent=2)
            stream.write("\n")
        print(json.dumps(result,sort_keys=True))
        return 0 if result["ci"] else 2
    except (ValueError, OSError, TypeError):
        print("Release preparation rejected", file=sys.stderr)
        return 2

if __name__ == "__main__":
    raise SystemExit(main())
