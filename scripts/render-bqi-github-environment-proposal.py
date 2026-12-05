#!/usr/bin/env python3
"""Render a non-applying proposal for BQI protected GitHub Environments."""

import argparse
import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "infra/bqi/github-environment-proposal.json"
ACCOUNT = "765761474007"
OPERATIONS = {
    "provision": {
        "role_variable": "BQI_PROVISION_ROLE_ARN",
        "extra_variables": ["BQI_CFN_EXECUTION_ROLE_ARN"],
    },
    "start": {"role_variable": "BQI_START_ROLE_ARN", "extra_variables": []},
    "deploy": {"role_variable": "BQI_DEPLOY_ROLE_ARN", "extra_variables": []},
    "backup": {"role_variable": "BQI_BACKUP_ROLE_ARN", "extra_variables": []},
    "stop": {"role_variable": "BQI_STOP_ROLE_ARN", "extra_variables": []},
    "destroy": {"role_variable": "BQI_DESTROY_ROLE_ARN", "extra_variables": []},
}
ACCOUNT_VARIABLE = "BQI_AWS_ACCOUNT_ID"


def render():
    proposal = {
        "schema": "bqi-github-environment-proposal-v1",
        "status": "proposal-only-not-applied",
        "repository": "donardi-1997/bakata",
        "account_id": ACCOUNT,
        "region": "us-east-1",
        "notes": [
            "No GitHub API call or protected-setting change is made by this renderer.",
            "Reviewer identities are deliberately unresolved; do not create environments until authorized reviewers are supplied.",
            "The custom deployment branch rule is main only; verify that repository and organization policy permit this rule before applying.",
            "Role ARN variable values remain unresolved until matching IAM roles are separately approved and created.",
            "The CloudFormation execution-role ARN remains blocked because its policy is not validated or attached.",
            "No GitHub Environment secrets are required or proposed; use OIDC and repository Environment variables only.",
        ],
        "environments": {},
    }
    for operation, config in OPERATIONS.items():
        name = f"bqi-qa-{operation}"
        variables = {
            ACCOUNT_VARIABLE: {
                "value": ACCOUNT,
                "status": "known-proposal-value",
            },
            config["role_variable"]: {
                "value": None,
                "status": "blocked-until-approved-role-exists",
            },
        }
        for variable in config["extra_variables"]:
            variables[variable] = {
                "value": None,
                "status": "blocked-until-execution-role-policy-approved",
            }
        proposal["environments"][name] = {
            "deployment_branch_policy": {
                "protected_branches": False,
                "custom_branch_policies": True,
                "allowed_branch_patterns": ["main"],
            },
            "required_reviewers": None,
            "reviewer_status": "human-input-required",
            "variables": variables,
            "secrets": [],
        }
    return proposal


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=OUTPUT)
    args = parser.parse_args()
    payload = json.dumps(render(), indent=2, sort_keys=True) + "\n"
    if args.output.exists() and args.output.read_text(encoding="utf-8") == payload:
        print(f"unchanged: {args.output}")
    else:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(payload, encoding="utf-8")
        print(f"rendered GitHub Environment proposal (not applied): {args.output}")


if __name__ == "__main__":
    main()
