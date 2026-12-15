#!/usr/bin/env python3
"""Narrow static privilege inventory for existing workflow layout, not IAM proof."""
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
PIN = re.compile(r"[0-9a-f]{40}")
PRIVILEGED = re.compile(r"^\s+([A-Za-z0-9_-]+):\s*write\s*(?:#.*)?$")
USE = re.compile(r"^\s*(?:-\s*)?uses:\s*([^\s#]+)")
TOP_JOB = re.compile(r"^  ([A-Za-z0-9_-]+):\s*$")
# Literal legacy routes only; not a proof of absence of indirect references.
RETIRED_DEPLOY = re.compile(r"BakataGitHubDeployDevRole|Bakata-DeployDev|bakata-deploy-dev|\bdeploy_dev\b|\bDEPLOY_DEV_ROLE\b", re.I)
LEGACY_PRIVILEGED_WORKFLOWS = {"ci.yml": [], "research-image-publish.yml": ["publish"]}
CANDIDATE_OIDC_WORKFLOWS = {
    "qa-backup.yml": ["backup"],
    "qa-deploy.yml": ["deploy"],
    "qa-destroy.yml": ["destroy"],
    "qa-provision.yml": ["provision"],
    "qa-start.yml": ["start"],
    "qa-stop.yml": ["stop"],
    "ecr-candidate-publish.yml": ["publish"],
    "ops-deploy.yml": ["dispatch-production"],
}


def inspect_workflow(name, source, allowed):
    """Reject unpinned external actions and new literal write grants."""
    findings = []
    job = None
    jobs = False
    for n, line in enumerate(source.splitlines(), 1):
        if not line.lstrip().startswith("#") and RETIRED_DEPLOY.search(line):
            findings.append(f"{name}:{n}: retired Dev deployment route rejected")
        if line.startswith("jobs:"):
            jobs = True
        elif re.match(r"^[^\s#]", line):
            jobs = False
            job = None
        match = TOP_JOB.fullmatch(line) if jobs else None
        if match:
            job = match.group(1)
        use = USE.match(line)
        if use:
            ref = use.group(1)
            if not ref.startswith("./") and ("@" not in ref or not PIN.fullmatch(ref.rsplit("@", 1)[1])):
                findings.append(f"{name}:{n}: external action not full SHA pinned")
        perm = PRIVILEGED.match(line)
        if perm:
            key = perm.group(1)
            if key != "id-token" or job not in allowed.get(name, []):
                findings.append(f"{name}:{n}: unexpected literal write grant")
        if re.match(r"^\s*permissions:\s*write-all\b", line):
            findings.append(f"{name}:{n}: write-all rejected")
        if re.match(r"^\s*(?:-\s*)?pull_request_target\s*:", line):
            findings.append(f"{name}:{n}: pull_request_target requires separate review")
    return findings


def validate_policy(policy):
    expected = {
        "qa": "repo:donardi-1997@306037785/bakata@1472601840:environment:qa",
        "production": "repo:donardi-1997@306037785/bakata@1472601840:environment:production",
        "research-publish": "repo:donardi-1997@306037785/bakata@1472601840:environment:research-publish",
    }
    if policy.get("environment_subjects") != expected or policy.get("audience") != "sts.amazonaws.com":
        raise ValueError("unexpected OIDC subject or audience")
    if policy.get("repository") != "donardi-1997/bakata" or policy.get("region") != "us-east-1":
        raise ValueError("unexpected scope")
    if policy.get("mode") != "offline-candidate" or policy.get("max_session_seconds") != 900:
        raise ValueError("unexpected activation/session configuration")
    if policy.get("legacy_privileged_workflows") != LEGACY_PRIVILEGED_WORKFLOWS:
        raise ValueError("unexpected privilege exception")
    if policy.get("candidate_oidc_workflows") != CANDIDATE_OIDC_WORKFLOWS:
        raise ValueError("unexpected candidate OIDC workflow grant")
    rules = policy.get("candidate_rules")
    required = {"require_environment_approval", "require_protected_main", "require_exact_reviewed_sha",
                "require_job_scoped_oidc", "require_distinct_roles", "require_no_legacy_auto_deploy"}
    if not isinstance(rules, dict) or set(rules) != required or any(v is not True for v in rules.values()):
        raise ValueError("missing candidate guard")


def main():
    try:
        policy = json.loads((ROOT / "infra/ci/bci-security-policy.json").read_text())
        validate_policy(policy)
        allowed = {
            **policy["legacy_privileged_workflows"],
            **policy["candidate_oidc_workflows"],
        }
        paths = sorted((ROOT / ".github/workflows").glob("*.y*ml"))
        paths += sorted((ROOT / ".github/actions").glob("**/action.y*ml"))
        if not paths:
            raise ValueError("no workflow files")
        failures = [issue for path in paths for issue in inspect_workflow(
            path.name if path.parent.name == "workflows" else str(path.relative_to(ROOT)),
            path.read_text(encoding="utf-8"), allowed)]
        if failures:
            raise ValueError("\n".join(failures))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print("BCI security inventory failed: " + str(exc), file=sys.stderr)
        return 1
    print(f"BCI literal privilege/pin inventory passed for {len(paths)} files; legacy exceptions remain NO-GO for migration")
    return 0


if __name__ == "__main__":
    sys.exit(main())
