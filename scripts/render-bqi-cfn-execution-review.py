#!/usr/bin/env python3
"""Render a stack-derived CloudFormation execution-role review inventory.

This intentionally emits an action/resource review inventory, not an IAM
policy. Provider API calls and resource-level authorization must be verified
before any permission document is generated or applied.
"""

import argparse
import json
from pathlib import Path
import sys


ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / "infra/bqi/qa-stack.json"
OUTPUT = ROOT / "infra/bqi/cfn-execution-role-review.json"

MAPPING = {
    "AWS::Budgets::Budget": {
        "actions": [
            "budgets:ModifyBudget",
            "budgets:ViewBudget",
        ],
        "scope": "exact arn:aws:budgets::ACCOUNT:budget/bakata-bqi-qa-monthly",
        "caution": "CreateBudget, DeleteBudget, notifications, and subscriber operations map to budgets:ModifyBudget; verify provider calls and any dependent permissions.",
    },
    "AWS::EC2::Instance": {
        "actions": [
            "ec2:RunInstances",
            "ec2:ModifyInstanceAttribute",
            "ec2:TerminateInstances",
            "ec2:CreateTags",
            "ec2:DeleteTags",
        ],
        "scope": "instance, image, subnet, security-group, volume, and network-interface ARNs",
        "caution": "RunInstances authorizes multiple resource types; reviewed AMI and request-tag/instance-type/VPC constraints are unresolved.",
    },
    "AWS::EC2::InternetGateway": {
        "actions": [
            "ec2:CreateInternetGateway",
            "ec2:DeleteInternetGateway",
            "ec2:CreateTags",
            "ec2:DeleteTags",
        ],
        "scope": "internet-gateway ARN pattern in us-east-1/account",
        "caution": "Verify create-time tag authorization and resource type ARN support.",
    },
    "AWS::EC2::Route": {
        "actions": [
            "ec2:CreateRoute",
            "ec2:ReplaceRoute",
            "ec2:DeleteRoute",
        ],
        "scope": "route-table ARN and referenced gateway ARN where supported",
        "caution": "No route ARN exists; confirm dependent-resource authorization.",
    },
    "AWS::EC2::RouteTable": {
        "actions": [
            "ec2:CreateRouteTable",
            "ec2:DeleteRouteTable",
            "ec2:CreateTags",
            "ec2:DeleteTags",
        ],
        "scope": "route-table ARN pattern in us-east-1/account",
        "caution": "Verify create-time tag authorization.",
    },
    "AWS::EC2::SecurityGroup": {
        "actions": [
            "ec2:CreateSecurityGroup",
            "ec2:AuthorizeSecurityGroupIngress",
            "ec2:AuthorizeSecurityGroupEgress",
            "ec2:RevokeSecurityGroupIngress",
            "ec2:RevokeSecurityGroupEgress",
            "ec2:ModifySecurityGroupRules",
            "ec2:DeleteSecurityGroup",
            "ec2:CreateTags",
            "ec2:DeleteTags",
        ],
        "scope": "security-group and VPC ARN patterns in us-east-1/account",
        "caution": "Verify provider calls and tag conditions; ingress includes public TCP 80/443.",
    },
    "AWS::EC2::Subnet": {
        "actions": [
            "ec2:CreateSubnet",
            "ec2:ModifySubnetAttribute",
            "ec2:DeleteSubnet",
            "ec2:CreateTags",
            "ec2:DeleteTags",
        ],
        "scope": "subnet and VPC ARN patterns in us-east-1/account",
        "caution": "Verify CreateSubnet resource support and create-time tag conditions.",
    },
    "AWS::EC2::SubnetRouteTableAssociation": {
        "actions": [
            "ec2:AssociateRouteTable",
            "ec2:DisassociateRouteTable",
            "ec2:ReplaceRouteTableAssociation",
        ],
        "scope": "subnet and route-table ARN patterns in us-east-1/account",
        "caution": "Association ID is generated; confirm both dependent resources are supported.",
    },
    "AWS::EC2::VPC": {
        "actions": [
            "ec2:CreateVpc",
            "ec2:ModifyVpcAttribute",
            "ec2:DeleteVpc",
            "ec2:CreateTags",
            "ec2:DeleteTags",
        ],
        "scope": "VPC ARN pattern in us-east-1/account",
        "caution": "Verify create-time tag conditions and provider read-before-write calls.",
    },
    "AWS::EC2::VPCGatewayAttachment": {
        "actions": [
            "ec2:AttachInternetGateway",
            "ec2:DetachInternetGateway",
        ],
        "scope": "referenced VPC and internet-gateway ARN patterns",
        "caution": "Confirm authorization against both resource types.",
    },
    "AWS::Events::Rule": {
        "actions": [
            "events:PutRule",
            "events:DescribeRule",
            "events:PutTargets",
            "events:RemoveTargets",
            "events:DeleteRule",
            "events:EnableRule",
            "events:DisableRule",
            "events:TagResource",
            "events:UntagResource",
        ],
        "scope": "exact rule name bakata-bqi-qa-watchdog-every-five-minutes",
        "caution": "Constrain targets to the BQI watchdog Lambda ARN; verify tag actions.",
    },
    "AWS::IAM::InstanceProfile": {
        "actions": [
            "iam:CreateInstanceProfile",
            "iam:GetInstanceProfile",
            "iam:AddRoleToInstanceProfile",
            "iam:RemoveRoleFromInstanceProfile",
            "iam:DeleteInstanceProfile",
        ],
        "scope": "arn:aws:iam::ACCOUNT:instance-profile/bqi/qa/bakata-bqi-qa-instance-profile",
        "caution": "Allow association only with the exact BQI instance role.",
    },
    "AWS::IAM::Role": {
        "actions": [
            "iam:CreateRole",
            "iam:GetRole",
            "iam:UpdateRole",
            "iam:UpdateAssumeRolePolicy",
            "iam:PutRolePolicy",
            "iam:DeleteRolePolicy",
            "iam:ListRolePolicies",
            "iam:TagRole",
            "iam:UntagRole",
            "iam:DeleteRole",
            "iam:PassRole",
        ],
        "scope": "only the two named role ARNs under /bqi/qa/",
        "caution": "Role inline policies and trust documents are privilege-bearing; PassRole must be split by exact role and service.",
    },
    "AWS::Lambda::Function": {
        "actions": [
            "lambda:CreateFunction",
            "lambda:GetFunction",
            "lambda:GetFunctionConfiguration",
            "lambda:UpdateFunctionCode",
            "lambda:UpdateFunctionConfiguration",
            "lambda:PutFunctionConcurrency",
            "lambda:DeleteFunction",
            "lambda:TagResource",
            "lambda:UntagResource",
            "iam:PassRole",
        ],
        "scope": "exact function bakata-bqi-qa-watchdog",
        "caution": "Pass only exact watchdog role with iam:PassedToService=lambda.amazonaws.com.",
    },
    "AWS::Lambda::Permission": {
        "actions": [
            "lambda:AddPermission",
            "lambda:RemovePermission",
            "lambda:GetPolicy",
        ],
        "scope": "exact watchdog function ARN",
        "caution": "Constrain added permission to events.amazonaws.com and exact schedule SourceArn.",
    },
    "AWS::Logs::LogGroup": {
        "actions": [
            "logs:CreateLogGroup",
            "logs:DescribeLogGroups",
            "logs:DescribeLogStreams",
            "logs:PutRetentionPolicy",
            "logs:TagResource",
            "logs:UntagResource",
            "logs:DeleteLogGroup",
        ],
        "scope": "exact /aws/lambda/bakata-bqi-qa-watchdog log group ARN",
        "caution": "logs:DescribeLogGroups has no resource type in the Service Authorization Reference and requires Resource *; separate it from the exact-log-group actions if retained.",
    },
    "AWS::S3::Bucket": {
        "actions": [
            "s3:CreateBucket",
            "s3:PutBucketPublicAccessBlock",
            "s3:PutBucketOwnershipControls",
            "s3:PutEncryptionConfiguration",
            "s3:PutBucketVersioning",
            "s3:PutLifecycleConfiguration",
            "s3:PutBucketTagging",
            "s3:GetBucketLocation",
            "s3:GetBucketPublicAccessBlock",
            "s3:GetBucketOwnershipControls",
            "s3:GetEncryptionConfiguration",
            "s3:GetBucketVersioning",
            "s3:GetLifecycleConfiguration",
            "s3:GetBucketTagging",
            "s3:ListBucket",
            "s3:DeleteBucket",
        ],
        "scope": "exact bakata-qa-backups-ACCOUNT-us-east-1 bucket ARN; CreateBucket auth to verify",
        "caution": "DeletionPolicy/UpdateReplacePolicy Retain; do not grant object delete or broad S3 access. Verify provider read calls.",
    },
    "AWS::S3::BucketPolicy": {
        "actions": [
            "s3:PutBucketPolicy",
            "s3:GetBucketPolicy",
            "s3:DeleteBucketPolicy",
        ],
        "scope": "exact BQI backup bucket ARN",
        "caution": "Policy write authority can replace transport-deny policy; protect through the exact stack and role.",
    },
    "AWS::SNS::Subscription": {
        "actions": [
            "sns:Subscribe",
            "sns:GetSubscriptionAttributes",
            "sns:SetSubscriptionAttributes",
            "sns:Unsubscribe",
        ],
        "scope": "exact watchdog SNS topic; Subscribe resource support to verify",
        "caution": "Email confirmation is a separate human action; do not invent endpoint.",
    },
    "AWS::SNS::Topic": {
        "actions": [
            "sns:CreateTopic",
            "sns:GetTopicAttributes",
            "sns:SetTopicAttributes",
            "sns:TagResource",
            "sns:UntagResource",
            "sns:DeleteTopic",
        ],
        "scope": "exact bakata-bqi-qa-watchdog-alerts topic ARN",
        "caution": "Verify create-time topic and tag authorization.",
    },
    "AWS::SSM::Document": {
        "actions": [
            "ssm:CreateDocument",
            "ssm:UpdateDocument",
            "ssm:UpdateDocumentDefaultVersion",
            "ssm:GetDocument",
            "ssm:DescribeDocument",
            "ssm:DeleteDocument",
            "ssm:AddTagsToResource",
            "ssm:RemoveTagsFromResource",
        ],
        "scope": "the four exact BQI-QA-* document ARNs",
        "caution": "Document write authority controls commands run on the QA instance; tag calls depend on provider behavior.",
    },
}


def render(account):
    template = json.loads(TEMPLATE.read_text(encoding="utf-8"))
    resources = []
    for logical_id, resource in sorted(template["Resources"].items()):
        resource_type = resource["Type"]
        if resource_type not in MAPPING:
            raise ValueError(f"No CloudFormation execution review mapping for {resource_type}")
        mapping = MAPPING[resource_type]
        resources.append(
            {
                "logical_id": logical_id,
                "type": resource_type,
                "candidate_actions": mapping["actions"],
                "candidate_resource_scope": mapping["scope"].replace(
                    "ACCOUNT", account
                ),
                "template_tags": sorted(
                    tag["Key"]
                    for tag in resource.get("Properties", {}).get("Tags", [])
                    if isinstance(tag, dict) and "Key" in tag
                ),
                "deletion_policy": resource.get("DeletionPolicy", "Delete by default"),
                "update_replace_policy": resource.get(
                    "UpdateReplacePolicy", "Delete by default"
                ),
                "verification_status": "candidate-unverified",
                "caution": mapping["caution"],
            }
        )
    return {
        "schema": "bqi-cfn-execution-role-review-v1",
        "status": "inventory-only-not-an-iam-policy",
        "account_id": account,
        "region": "us-east-1",
        "role_name": "bqi-qa-cloudformation-execution",
        "trust_policy_candidate": {
            "principal": "cloudformation.amazonaws.com",
            "source_account": account,
            "source_arn_pattern": (
                f"arn:aws:cloudformation:us-east-1:{account}:stack/bakata-bqi-qa/*"
            ),
            "source_arn_verification_status": "unverified-do-not-attach",
            "basis": (
                "AWS documents cloudformation.amazonaws.com for ordinary stack service roles. "
                "The cited aws:SourceArn examples concern StackSets or registry extensions; "
                "support and exact context for this CreateChangeSet/ExecuteChangeSet flow "
                "remain unverified."
            ),
        },
        "pass_role_constraints": [
            {
                "role_arn": f"arn:aws:iam::{account}:role/bqi/qa/bakata-bqi-qa-instance",
                "iam_passed_to_service": "ec2.amazonaws.com",
            },
            {
                "role_arn": f"arn:aws:iam::{account}:role/bqi/qa/bakata-bqi-qa-watchdog",
                "iam_passed_to_service": "lambda.amazonaws.com",
            },
        ],
        "hard_blockers": [
            "Reviewed Ubuntu AMI ID is not selected; ec2:RunInstances cannot yet be narrowed to the approved image.",
            "Resource-provider API calls, replacement, and rollback behavior have not been observed in CloudTrail; no stack exists and preparation is constrained to USD 0.",
            "The CloudFormation service-role aws:SourceArn condition is only a candidate; the normal stack-operation AssumeRole context must be verified before relying on it.",
            "logs:DescribeLogGroups has no resource-level authorization type and would require Resource *; decide whether account-wide log-group metadata access is acceptable or prove the provider does not require it.",
            "No owner-approved permissions-boundary ARN is known.",
            "This generated inventory is not a policy; do not attach it or apply any IAM changes.",
        ],
        "resources": resources,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--account-id", default="765761474007")
    parser.add_argument("--output", type=Path, default=OUTPUT)
    args = parser.parse_args()
    if len(args.account_id) != 12 or not args.account_id.isdigit():
        parser.error("--account-id must be a 12-digit AWS account ID")
    payload = json.dumps(render(args.account_id), indent=2, sort_keys=True) + "\n"
    if args.output.exists() and args.output.read_text(encoding="utf-8") == payload:
        print(f"unchanged: {args.output}")
    else:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(payload, encoding="utf-8")
        print(f"rendered review inventory (not a policy): {args.output}")


if __name__ == "__main__":
    main()
