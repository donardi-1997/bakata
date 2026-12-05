#!/usr/bin/env python3
"""Read-only AWS IAM Policy Simulator checks for the generated proposal.

This evaluates the submitted custom policy only. It does not simulate OIDC
trust, deployed permission boundaries, SCPs, resource policies, or workflow
behavior. It never creates or updates IAM resources.
"""

import argparse
import json
from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PROPOSAL = ROOT / "infra/bqi/oidc-role-proposal.json"
ACCOUNT = "765761474007"
REGION = "us-east-1"


def context_entry(name, values, kind="string"):
    return {
        "ContextKeyName": name,
        "ContextKeyValues": values if isinstance(values, list) else [values],
        "ContextKeyType": kind,
    }


def scenario(role, action, resource, expected, context=()):
    return {
        "role": role,
        "action": action,
        "resource": resource,
        "expected": expected,
        "context": list(context),
    }


def scenarios():
    instance = f"arn:aws:ec2:{REGION}:{ACCOUNT}:instance/i-0123456789abcdef0"
    stack = f"arn:aws:cloudformation:{REGION}:{ACCOUNT}:stack/bakata-bqi-qa/fixture-stack-id"
    region = context_entry("aws:RequestedRegion", REGION)
    qa_resource_tags = [
        context_entry("aws:RequestedRegion", REGION),
        context_entry("aws:ResourceTag/BakataManaged", "bqi"),
        context_entry("aws:ResourceTag/BakataEnvironment", "qa"),
    ]
    ssm_qa_tags = [
        context_entry("aws:RequestedRegion", REGION),
        context_entry("ssm:resourceTag/BakataManaged", "bqi"),
        context_entry("ssm:resourceTag/BakataEnvironment", "qa"),
    ]
    base = [
        scenario("bqi-qa-provision", "sts:GetCallerIdentity", "*", "allowed"),
        scenario(
            "bqi-qa-provision",
            "ec2:DescribeImages",
            "*",
            "allowed",
            [region],
        ),
        scenario(
            "bqi-qa-provision",
            "ec2:StartInstances",
            instance,
            "implicitDeny",
            qa_resource_tags,
        ),
        scenario(
            "bqi-qa-start",
            "ec2:StartInstances",
            instance,
            "allowed",
            qa_resource_tags,
        ),
        scenario(
            "bqi-qa-start",
            "ec2:StartInstances",
            instance,
            "implicitDeny",
            [
                context_entry("aws:RequestedRegion", "us-east-2"),
                context_entry("aws:ResourceTag/BakataManaged", "bqi"),
                context_entry("aws:ResourceTag/BakataEnvironment", "qa"),
            ],
        ),
        scenario(
            "bqi-qa-start",
            "ec2:CreateTags",
            instance,
            "allowed",
            qa_resource_tags
            + [
                context_entry(
                    "aws:TagKeys",
                    ["BakataStartedAt", "BakataExpiresAt"],
                    "stringList",
                ),
                context_entry("aws:RequestTag/BakataStartedAt", "2026-12-02T00:00:00Z"),
                context_entry("aws:RequestTag/BakataExpiresAt", "2026-12-02T04:00:00Z"),
            ],
        ),
        scenario(
            "bqi-qa-start",
            "ec2:CreateTags",
            instance,
            "implicitDeny",
            qa_resource_tags
            + [
                context_entry(
                    "aws:TagKeys",
                    ["BakataStartedAt", "BakataExpiresAt", "Owner"],
                    "stringList",
                ),
                context_entry("aws:RequestTag/BakataStartedAt", "2026-12-02T00:00:00Z"),
                context_entry("aws:RequestTag/BakataExpiresAt", "2026-12-02T04:00:00Z"),
            ],
        ),
    ]

    documents = {
        "bqi-qa-start": "BQI-QA-Bootstrap",
        "bqi-qa-deploy": "BQI-QA-Deploy",
        "bqi-qa-backup": "BQI-QA-Backup",
        "bqi-qa-stop": "BQI-QA-SafeStop",
    }
    for role, document in documents.items():
        doc_arn = f"arn:aws:ssm:{REGION}:{ACCOUNT}:document/{document}"
        base.append(
            scenario(
                role,
                "ssm:SendCommand",
                doc_arn,
                "allowed",
                [region],
            )
        )
        base.append(
            scenario(
                role,
                "ssm:SendCommand",
                instance,
                "allowed",
                ssm_qa_tags,
            )
        )
        base.append(
            scenario(
                role,
                "ssm:SendCommand",
                f"arn:aws:ssm:{REGION}:{ACCOUNT}:document/AWS-RunShellScript",
                "implicitDeny",
                [region],
            )
        )
        base.append(
            scenario(
                role,
                "ssm:SendCommand",
                instance,
                "implicitDeny",
                [
                    context_entry("aws:RequestedRegion", REGION),
                    context_entry("ssm:resourceTag/BakataManaged", "production"),
                    context_entry("ssm:resourceTag/BakataEnvironment", "production"),
                ],
            )
        )

    base.extend(
        [
            scenario(
                "bqi-qa-provision",
                "iam:PassRole",
                f"arn:aws:iam::{ACCOUNT}:role/bqi-qa-cloudformation-execution",
                "allowed",
                [context_entry("iam:PassedToService", "cloudformation.amazonaws.com")],
            ),
            scenario(
                "bqi-qa-provision",
                "iam:PassRole",
                f"arn:aws:iam::{ACCOUNT}:role/AdministratorAccess",
                "implicitDeny",
                [context_entry("iam:PassedToService", "cloudformation.amazonaws.com")],
            ),
            scenario(
                "bqi-qa-provision",
                "cloudformation:CreateChangeSet",
                stack,
                "allowed",
                [
                    region,
                    context_entry(
                        "cloudformation:RoleArn",
                        f"arn:aws:iam::{ACCOUNT}:role/bqi-qa-cloudformation-execution",
                    ),
                    context_entry(
                        "cloudformation:ChangeSetName",
                        "awscli-cloudformation-package-deploy-1234567890",
                    ),
                    context_entry(
                        "aws:TagKeys",
                        ["BakataEnvironment", "BakataManaged"],
                        "stringList",
                    ),
                    context_entry("aws:RequestTag/BakataEnvironment", "qa"),
                    context_entry("aws:RequestTag/BakataManaged", "bqi"),
                ],
            ),
            scenario(
                "bqi-qa-provision",
                "cloudformation:DescribeChangeSet",
                stack,
                "allowed",
                [
                    region,
                    context_entry(
                        "cloudformation:ChangeSetName",
                        "awscli-cloudformation-package-deploy-1234567890",
                    ),
                ],
            ),
            scenario(
                "bqi-qa-provision",
                "cloudformation:DescribeChangeSet",
                stack,
                "implicitDeny",
                [
                    region,
                    context_entry("cloudformation:ChangeSetName", "unrelated-change"),
                ],
            ),
            scenario(
                "bqi-qa-provision",
                "cloudformation:TagResource",
                stack,
                "allowed",
                [
                    region,
                    context_entry("cloudformation:CreateAction", "CreateChangeSet"),
                    context_entry(
                        "aws:TagKeys",
                        ["BakataEnvironment", "BakataManaged"],
                        "stringList",
                    ),
                ],
            ),
            scenario(
                "bqi-qa-provision",
                "cloudformation:TagResource",
                stack,
                "implicitDeny",
                [
                    region,
                    context_entry("cloudformation:CreateAction", "CreateChangeSet"),
                    context_entry(
                        "aws:TagKeys",
                        ["BakataEnvironment", "Diaglob"],
                        "stringList",
                    ),
                ],
            ),
            scenario(
                "bqi-qa-provision",
                "cloudformation:CreateChangeSet",
                f"arn:aws:cloudformation:{REGION}:{ACCOUNT}:stack/other-stack/fixture-stack-id",
                "implicitDeny",
                [
                    region,
                    context_entry(
                        "cloudformation:RoleArn",
                        f"arn:aws:iam::{ACCOUNT}:role/bqi-qa-cloudformation-execution",
                    ),
                    context_entry(
                        "cloudformation:ChangeSetName",
                        "awscli-cloudformation-package-deploy-1234567890",
                    ),
                    context_entry(
                        "aws:TagKeys",
                        ["BakataEnvironment", "BakataManaged"],
                        "stringList",
                    ),
                    context_entry("aws:RequestTag/BakataEnvironment", "qa"),
                    context_entry("aws:RequestTag/BakataManaged", "bqi"),
                ],
            ),
            scenario(
                "bqi-qa-destroy",
                "cloudformation:DeleteStack",
                stack,
                "allowed",
                [region],
            ),
            scenario(
                "bqi-qa-destroy",
                "cloudformation:DeleteStack",
                f"arn:aws:cloudformation:{REGION}:{ACCOUNT}:stack/prod/fixture-stack-id",
                "implicitDeny",
                [region],
            ),
        ]
    )
    return base


def simulate(profile, proposal, test):
    policy = proposal["roles"][test["role"]]["inline_policy"]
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
        test["action"],
        "--resource-arns",
        json.dumps([test["resource"]]),
        "--output",
        "json",
    ]
    if test["context"]:
        command.extend(["--context-entries", json.dumps(test["context"])])
    result = subprocess.run(command, check=False, capture_output=True, text=True)
    if result.returncode:
        raise RuntimeError(
            f"IAM simulator API failed for {test['role']} {test['action']}: "
            "AWS returned a nonzero result; response details were suppressed."
        )
    data = json.loads(result.stdout)
    results = data.get("EvaluationResults", [])
    if len(results) != 1:
        raise RuntimeError(f"Unexpected simulator response for {test['role']} {test['action']}.")
    actual = results[0]["EvalDecision"]
    return actual, results[0].get("MissingContextValues", [])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", default="bakata")
    parser.add_argument("--proposal", type=Path, default=DEFAULT_PROPOSAL)
    parser.add_argument(
        "--offline",
        action="store_true",
        help="print scenario inventory without calling AWS IAM Simulator",
    )
    args = parser.parse_args()
    proposal = json.loads(args.proposal.read_text(encoding="utf-8"))
    tests = scenarios()
    if args.offline:
        print(json.dumps({"scenario_count": len(tests), "scenarios": tests}, indent=2))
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
    if identity.returncode:
        print("Blocked: could not validate simulator caller identity.", file=sys.stderr)
        return 2
    if json.loads(identity.stdout).get("Account") != proposal["account_id"]:
        print("Blocked: simulator caller account does not match proposal account.", file=sys.stderr)
        return 2

    failures = []
    for index, test in enumerate(tests, 1):
        actual, missing = simulate(args.profile, proposal, test)
        # Missing context is expected on negative cases when the statement
        # cannot match. For allowed cases it signals an incomplete test input.
        ok = actual == test["expected"] and (
            test["expected"] != "allowed" or not missing
        )
        print(
            f"{index:02d} {test['role']} {test['action']} "
            f"{actual} expected={test['expected']} "
            f"{'PASS' if ok else 'FAIL'}"
        )
        if not ok:
            failures.append({**test, "actual": actual, "missing_context": missing})
    print(
        f"IAM custom-policy simulation: {len(tests) - len(failures)}/{len(tests)} "
        "expected decisions matched."
    )
    print(
        "Limit: custom policy only; no OIDC trust, permission boundary, SCP, "
        "resource-policy, or live-workflow evaluation."
    )
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
