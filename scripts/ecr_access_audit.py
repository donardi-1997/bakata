#!/usr/bin/env python3
"""Read-only GitHub settings audit; never grants access or deploys resources."""
import argparse
import json
import subprocess
from urllib.parse import quote
import re

REPO = "donardi-1997/bakata"
BRANCH = "release/ecr-bootstrap"
OWNER_ID = 306037785
REPO_ID = 1472601840
ENVIRONMENTS = ("ecr-release", "ecr-verify")
SUBJECTS = ("repo:donardi-1997@306037785/bakata@1472601840",
            "repo:donardi-1997/bakata")


def api(path, paginate=False):
    command = ["gh", "api", "--method", "GET", "-H", "X-GitHub-Api-Version: 2026-03-10"]
    if paginate:
        command += ["--paginate", "--slurp"]
    result = subprocess.run(command + [path], capture_output=True, text=True, check=False, timeout=30)
    if result.returncode:
        # Never emit response bodies, tokens or CLI diagnostic configuration.
        raise ValueError("GitHub GET failed: " + path)
    return json.loads(result.stdout)


def check_branch(data, protection, expected_sha):
    blockers = []
    if data.get("protected") is not True:
        blockers.append("release branch is not protected")
    if data.get("commit", {}).get("sha") != expected_sha:
        blockers.append("release branch does not match reviewed SHA")
    reviews = protection.get("required_pull_request_reviews") or {}
    if reviews.get("required_approving_review_count", 0) < 1 or reviews.get("dismiss_stale_reviews") is not True:
        blockers.append("require independent PR approval and dismiss stale approvals")
    if (reviews.get("bypass_pull_request_allowances") or {}).get("users") or (reviews.get("bypass_pull_request_allowances") or {}).get("teams") or (reviews.get("bypass_pull_request_allowances") or {}).get("apps"):
        blockers.append("PR bypass allowances present")
    for key, expected in (("enforce_admins", True), ("allow_force_pushes", False), ("allow_deletions", False)):
        if (protection.get(key) or {}).get("enabled") is not expected:
            blockers.append("branch protection mismatch: " + key)
    return blockers


def check_environment(name, env, pages):
    blockers = []
    if env.get("name") != name or env.get("can_admins_bypass") is not False:
        blockers.append("environment identity or admin bypass not verified")
    required = [r for r in env.get("protection_rules", []) if r.get("type") == "required_reviewers"]
    if len(required) != 1 or required[0].get("prevent_self_review") is not True or not required[0].get("reviewers"):
        blockers.append("independent reviewer and prevent-self-review required")
    policy = env.get("deployment_branch_policy") or {}
    if policy.get("custom_branch_policies") is not True or policy.get("protected_branches") is not False:
        blockers.append("exact custom deployment branch policy required")
    rules = [r for page in pages for r in page.get("branch_policies", [])]
    if (not pages or len(rules) != pages[0].get("total_count")
            or len(rules) != 1 or rules[0].get("name") != BRANCH or rules[0].get("type") != "branch"):
        blockers.append("only the exact release branch may deploy; no tag/wildcard rules")
    return [name + ": " + b for b in blockers]


def audit(expected_sha, subject_repo, get=api):
    if not re.fullmatch(r"[0-9a-f]{40}", expected_sha) or subject_repo not in SUBJECTS:
        raise ValueError("invalid reviewed SHA or exact OIDC repository segment")
    prefix = "repos/" + REPO
    blockers = []

    def guarded(path, paginate=False):
        try:
            return get(path, paginate)
        except (ValueError, subprocess.TimeoutExpired, OSError):
            blockers.append("cannot inspect " + path)
            return [] if paginate else {}

    repo = guarded(prefix)
    if repo.get("id") != REPO_ID or repo.get("owner", {}).get("id") != OWNER_ID or repo.get("full_name") != REPO:
        blockers.append("repository immutable identity mismatch")
    branch = prefix + "/branches/" + quote(BRANCH, safe="")
    blockers += check_branch(guarded(branch), guarded(branch + "/protection"), expected_sha)
    for name in ENVIRONMENTS:
        path = prefix + "/environments/" + name
        blockers += check_environment(name, guarded(path), guarded(path + "/deployment-branch-policies?per_page=100", True))
    oidc = guarded(prefix + "/actions/oidc/customization/sub")
    if oidc.get("use_default") is not True:
        blockers.append("non-default or unverified OIDC subject customization; do not modify it globally")
    if "use_immutable_subject" in oidc and oidc["use_immutable_subject"] is not (subject_repo == SUBJECTS[0]):
        blockers.append("OIDC immutable-subject setting conflicts with observed subject")
    return {"repository": REPO, "reviewed_sha": expected_sha, "branch": BRANCH,
            "subject_repository": subject_repo, "subjects": {e: subject_repo + ":environment:" + e for e in ENVIRONMENTS},
            "status": "blocked" if blockers else "settings-verified-not-authorization",
            "blockers": blockers, "live_subject_observation_required": True,
            "publication_authorized": False, "deployment_authorized": False}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--reviewed-sha", required=True)
    p.add_argument("--subject-repository", required=True, choices=SUBJECTS,
                   help="Repository segment observed in a separately approved live OIDC probe; never provide the JWT.")
    args = p.parse_args()
    report = audit(args.reviewed_sha, args.subject_repository)
    print(json.dumps(report, indent=2))
    return 1 if report["blockers"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
