#!/usr/bin/env python3
"""Deterministically render BQI GitHub OIDC trust and inline-policy proposals.

This tool only reads the BQI CloudFormation template and writes a review
artifact. It never calls AWS, GitHub, or creates/configures IAM roles.
"""

import argparse
import json
from pathlib import Path
import re
import sys


REPOSITORY_SUBJECT_PREFIX = (
    "repo:donardi-1997@306037785/bakata@1472601840:environment:"
)
OIDC_PROVIDER = "arn:aws:iam::{account}:oidc-provider/token.actions.githubusercontent.com"
STACK_NAME = "bakata-bqi-qa"
EXECUTION_ROLE_NAME = "bqi-qa-cloudformation-execution"
ROLE_NAMES = (
    "bqi-qa-provision",
    "bqi-qa-start",
    "bqi-qa-deploy",
    "bqi-qa-backup",
    "bqi-qa-stop",
    "bqi-qa-destroy",
)
SSM_DOCUMENTS = {
    "bqi-qa-start": "BQI-QA-Bootstrap",
    "bqi-qa-deploy": "BQI-QA-Deploy",
    "bqi-qa-backup": "BQI-QA-Backup",
    "bqi-qa-stop": "BQI-QA-SafeStop",
}


def statement(sid, actions, resources, condition=None):
    result = {
        "Sid": sid,
        "Effect": "Allow",
        "Action": sorted(actions if isinstance(actions, list) else [actions]),
        "Resource": sorted(resources if isinstance(resources, list) else [resources]),
    }
    if condition:
        result["Condition"] = condition
    return result


def policy_for(role, account, region):
    account_root = f"arn:aws:cloudformation:{region}:{account}:stack/{STACK_NAME}/*"
    instance_arn = f"arn:aws:ec2:{region}:{account}:instance/*"
    region_guard = {"StringEquals": {"aws:RequestedRegion": region}}
    statements = [
        statement("IdentifyWorkflowSession", "sts:GetCallerIdentity", "*"),
    ]

    if role == "bqi-qa-provision":
        statements.extend(
            [
                statement(
                    "ReadOnlyProvisionPreflight",
                    [
                        "ec2:DescribeImages",
                        "cloudformation:ValidateTemplate",
                        "cloudformation:DescribeStacks",
                        "cloudformation:GetTemplateSummary",
                    ],
                    "*",
                    region_guard,
                ),
                statement(
                    "CreateOnlyBqiStackChangeSet",
                    "cloudformation:CreateChangeSet",
                    account_root,
                    {
                        "StringEquals": {
                            "aws:RequestedRegion": region,
                            "cloudformation:RoleArn": (
                                f"arn:aws:iam::{account}:role/{EXECUTION_ROLE_NAME}"
                            ),
                            "aws:RequestTag/BakataEnvironment": "qa",
                            "aws:RequestTag/BakataManaged": "bqi",
                        },
                        "StringLike": {
                            "cloudformation:ChangeSetName":
                                "awscli-cloudformation-package-deploy-*"
                        },
                        "ForAllValues:StringEquals": {
                            "aws:TagKeys": ["BakataEnvironment", "BakataManaged"]
                        },
                    },
                ),
                statement(
                    "TagOnlyBqiStackForApprovedChangeSetCreation",
                    "cloudformation:TagResource",
                    account_root,
                    {
                        "StringEquals": {
                            "aws:RequestedRegion": region,
                            "cloudformation:CreateAction": "CreateChangeSet",
                        },
                        "ForAllValues:StringEquals": {
                            "aws:TagKeys": ["BakataEnvironment", "BakataManaged"]
                        },
                    },
                ),
                statement(
                    "ExecuteOnlyBqiStackChangeSet",
                    "cloudformation:ExecuteChangeSet",
                    account_root,
                    {
                        "StringEquals": {"aws:RequestedRegion": region},
                        "StringLike": {
                            "cloudformation:ChangeSetName":
                                "awscli-cloudformation-package-deploy-*"
                        },
                    },
                ),
                statement(
                    "DescribeOnlyBqiChangeSets",
                    "cloudformation:DescribeChangeSet",
                    account_root,
                    {
                        "StringEquals": {"aws:RequestedRegion": region},
                        "StringLike": {
                            "cloudformation:ChangeSetName":
                                "awscli-cloudformation-package-deploy-*"
                        },
                    },
                ),
                statement(
                    "PassOnlyBqiCloudFormationExecutionRole",
                    "iam:PassRole",
                    f"arn:aws:iam::{account}:role/{EXECUTION_ROLE_NAME}",
                    {
                        "StringEquals": {
                            "iam:PassedToService": "cloudformation.amazonaws.com"
                        }
                    },
                ),
            ]
        )
    elif role == "bqi-qa-start":
        statements.extend(
            [
                statement(
                    "ReadStackAndInstanceState",
                    [
                        "cloudformation:DescribeStacks",
                        "ec2:DescribeInstances",
                        "ssm:GetCommandInvocation",
                    ],
                    "*",
                    region_guard,
                ),
                statement(
                    "StartOnlyTaggedBqiQaInstances",
                    "ec2:StartInstances",
                    instance_arn,
                    {
                        "StringEquals": {
                            "aws:RequestedRegion": region,
                            "aws:ResourceTag/BakataManaged": "bqi",
                            "aws:ResourceTag/BakataEnvironment": "qa",
                        }
                    },
                ),
                statement(
                    "WriteOnlySessionTtlTags",
                    "ec2:CreateTags",
                    instance_arn,
                    {
                        "StringEquals": {
                            "aws:RequestedRegion": region,
                            "aws:ResourceTag/BakataManaged": "bqi",
                            "aws:ResourceTag/BakataEnvironment": "qa",
                        },
                        "ForAllValues:StringEquals": {
                            "aws:TagKeys": ["BakataStartedAt", "BakataExpiresAt"]
                        },
                        "Null": {
                            "aws:RequestTag/BakataStartedAt": "false",
                            "aws:RequestTag/BakataExpiresAt": "false",
                        },
                    },
                ),
            ]
        )
    elif role in SSM_DOCUMENTS:
        read_actions = ["cloudformation:DescribeStacks"]
        if role in {"bqi-qa-backup", "bqi-qa-stop"}:
            read_actions.append("ssm:GetCommandInvocation")
        if role == "bqi-qa-stop":
            read_actions.append("ec2:DescribeInstances")
        statements.append(
            statement("ReadOnlyWorkflowState", read_actions, "*", region_guard)
        )
    elif role == "bqi-qa-destroy":
        statements.extend(
            [
                statement(
                    "ReadOnlyDestroyPreconditions",
                    [
                        "cloudformation:DescribeStacks",
                        "ec2:DescribeInstances",
                    ],
                    "*",
                    region_guard,
                ),
                statement(
                    "DeleteOnlyBqiQaStack",
                    "cloudformation:DeleteStack",
                    account_root,
                    region_guard,
                ),
            ]
        )
    else:
        raise ValueError(f"Unknown BQI role: {role}")

    if role in SSM_DOCUMENTS:
        doc = SSM_DOCUMENTS[role]
        statements.extend(
            [
                statement(
                    "SendOnlyTheRoleSpecificBqiDocument",
                    "ssm:SendCommand",
                    f"arn:aws:ssm:{region}:{account}:document/{doc}",
                    region_guard,
                ),
                statement(
                    "SendCommandsOnlyToTaggedBqiQaInstances",
                    "ssm:SendCommand",
                    instance_arn,
                    {
                        "StringEquals": {
                            "aws:RequestedRegion": region,
                            "ssm:resourceTag/BakataManaged": "bqi",
                            "ssm:resourceTag/BakataEnvironment": "qa",
                        }
                    },
                ),
            ]
        )
    return {"Version": "2012-10-17", "Statement": statements}


def render(account, region):
    roles = {}
    for role in ROLE_NAMES:
        environment = role
        roles[role] = {
            "environment": environment,
            "role_arn": f"arn:aws:iam::{account}:role/{role}",
            "trust_policy": {
                "Version": "2012-10-17",
                "Statement": [
                    {
                        "Effect": "Allow",
                        "Principal": {
                            "Federated": OIDC_PROVIDER.format(account=account)
                        },
                        "Action": "sts:AssumeRoleWithWebIdentity",
                        "Condition": {
                            "StringEquals": {
                                "token.actions.githubusercontent.com:aud": "sts.amazonaws.com",
                                "token.actions.githubusercontent.com:sub":
                                    REPOSITORY_SUBJECT_PREFIX + environment,
                            }
                        },
                    }
                ],
            },
            "inline_policy": policy_for(role, account, region),
        }
    return {
        "schema": "bqi-oidc-role-proposal-v1",
        "status": "proposal-only-not-deployable",
        "account_id": account,
        "region": region,
        "repository_subject_prefix": REPOSITORY_SUBJECT_PREFIX,
        "oidc_provider_arn": OIDC_PROVIDER.format(account=account),
        "permissions_boundary_arn": None,
        "notes": [
            "No role or policy is applied by this artifact.",
            "The separate CloudFormation execution-role policy is intentionally absent and remains a hard provisioning gate.",
            "IAM service-specific resource and condition-key support requires AWS IAM Policy Simulator and Access Analyzer review.",
            "CloudFormation deploy's CreateChangeSet cannot be restricted by cloudformation:ResourceTypes here because it uses CAPABILITY_NAMED_IAM; AWS CLI CreateChangeSet disallows using Capabilities and ResourceTypes together. The separate execution-role policy must enforce the resource boundary.",
            "The provision role grants CloudFormation TagResource only during CreateChangeSet and only for the two fixed BQI stack tag keys; it does not grant UntagResource.",
            "DeleteStack cannot be IAM-conditioned on the EC2 instance being stopped; the stop check is workflow-only.",
            "SSM SendCommand requires both the exact document and QA instance resources to authorize.",
        ],
        "roles": roles,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--account-id", default="765761474007")
    parser.add_argument("--region", default="us-east-1")
    parser.add_argument("--output", type=Path, help="write deterministic JSON proposal")
    args = parser.parse_args()
    if not re.fullmatch(r"\d{12}", args.account_id):
        parser.error("--account-id must be a 12-digit AWS account ID")
    if args.region != "us-east-1":
        parser.error("BQI infrastructure policies are intentionally fixed to us-east-1")
    rendered = json.dumps(render(args.account_id, args.region), indent=2, sort_keys=True) + "\n"
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        if args.output.exists() and args.output.read_text(encoding="utf-8") == rendered:
            print(f"unchanged: {args.output}")
        else:
            args.output.write_text(rendered, encoding="utf-8")
            print(f"rendered proposal: {args.output}")
    else:
        sys.stdout.write(rendered)


if __name__ == "__main__":
    main()
