#!/usr/bin/env python3
"""Simulate only the narrowly scoped PassRole candidate for the CFN role.

Default execution is offline. With --aws-simulate, this calls the read-only
IAM SimulateCustomPolicy API; it creates or changes no IAM resources.
"""

import argparse
import json
from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]
REVIEW = ROOT / "infra/bqi/cfn-execution-role-review.json"
ACCOUNT = "765761474007"
REGION = "us-east-1"


def candidate_policy(review):
    statements = []
    for index, target in enumerate(review["pass_role_constraints"], start=1):
        statements.append(
            {
                "Sid": f"PassOnlyBqiQaRoleToExpectedService{index}",
                "Effect": "Allow",
                "Action": "iam:PassRole",
                "Resource": target["role_arn"],
                "Condition": {
                    "StringEquals": {
                        "iam:PassedToService": target["iam_passed_to_service"]
                    }
                },
            }
        )
    return {"Version": "2012-10-17", "Statement": statements}


def scenarios(review):
    instance, watchdog = review["pass_role_constraints"]
    intruder = f"arn:aws:iam::{ACCOUNT}:role/production-admin"
    return [
        {
            "name": "QA instance role to EC2",
            "resource": instance["role_arn"],
            "service": "ec2.amazonaws.com",
            "expected": "allowed",
        },
        {
            "name": "QA watchdog role to Lambda",
            "resource": watchdog["role_arn"],
            "service": "lambda.amazonaws.com",
            "expected": "allowed",
        },
        {
            "name": "instance role to wrong service",
            "resource": instance["role_arn"],
            "service": "lambda.amazonaws.com",
            "expected": "implicitDeny",
        },
        {
            "name": "watchdog role to wrong service",
            "resource": watchdog["role_arn"],
            "service": "ec2.amazonaws.com",
            "expected": "implicitDeny",
        },
        {
            "name": "production role to EC2",
            "resource": intruder,
            "service": "ec2.amazonaws.com",
            "expected": "implicitDeny",
        },
        {
            "name": "QA instance role to CloudFormation",
            "resource": instance["role_arn"],
            "service": "cloudformation.amazonaws.com",
            "expected": "implicitDeny",
        },
    ]


def context_entry(service):
    return {
        "ContextKeyName": "iam:PassedToService",
        "ContextKeyValues": [service],
        "ContextKeyType": "string",
    }


def simulate(profile, policy, test):
    command = [
        "aws",
        "iam",
        "simulate-custom-policy",
        "--profile",
        profile,
        "--region",
        REGION,
        "--policy-input-list",
        json.dumps([json.dumps(policy, separators=(",", ":"))]),
        "--action-names",
        "iam:PassRole",
        "--resource-arns",
        test["resource"],
        "--context-entries",
        json.dumps([context_entry(test["service"])]),
        "--output",
        "json",
    ]
    result = subprocess.run(command, check=False, capture_output=True, text=True)
    if result.returncode:
        raise RuntimeError("IAM SimulateCustomPolicy failed; response details suppressed.")
    results = json.loads(result.stdout).get("EvaluationResults", [])
    if len(results) != 1:
        raise RuntimeError("Unexpected IAM simulator response.")
    return results[0]["EvalDecision"], results[0].get("MissingContextValues", [])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", default="bakata")
    parser.add_argument("--aws-simulate", action="store_true")
    args = parser.parse_args()
    review = json.loads(REVIEW.read_text(encoding="utf-8"))
    if review.get("status") != "inventory-only-not-an-iam-policy":
        print("Blocked: execution review is not the expected inventory.", file=sys.stderr)
        return 2
    policy = candidate_policy(review)
    tests = scenarios(review)
    if not args.aws_simulate:
        print(
            json.dumps(
                {
                    "mode": "offline-fixtures-only",
                    "candidate_policy": policy,
                    "scenario_count": len(tests),
                    "scenarios": tests,
                },
                indent=2,
                sort_keys=True,
            )
        )
        return 0

    identity = subprocess.run(
        [
            "aws",
            "sts",
            "get-caller-identity",
            "--profile",
            args.profile,
            "--region",
            REGION,
            "--output",
            "json",
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    if identity.returncode or json.loads(identity.stdout).get("Account") != ACCOUNT:
        print("Blocked: simulator identity is unavailable or wrong account.", file=sys.stderr)
        return 2
    failures = []
    for index, test in enumerate(tests, start=1):
        actual, missing = simulate(args.profile, policy, test)
        ok = actual == test["expected"] and (
            test["expected"] != "allowed" or not missing
        )
        print(
            f"{index:02d} {test['name']}: {actual} "
            f"expected={test['expected']} {'PASS' if ok else 'FAIL'}"
        )
        if not ok:
            failures.append(test["name"])
    print(
        f"CFN PassRole custom-policy simulation: "
        f"{len(tests) - len(failures)}/{len(tests)} expected decisions."
    )
    print(
        "This evaluates only the candidate PassRole statements; it does not "
        "validate CloudFormation request context, trust, boundaries, SCPs, "
        "resource policies, or service-provider API calls."
    )
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
