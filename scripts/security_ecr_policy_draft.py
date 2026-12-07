#!/usr/bin/env python3
"""Render offline ECR policy drafts; never contact AWS or authorize publication."""
import argparse
import json
import re

REGION = "us-east-1"
ENVIRONMENT = "supply-chain-publish"
TARGETS = tuple(sorted((
    "mariadb", "mariadb-qa", "wordpress-fpm", "wordpress-cli", "nginx",
    "intelligence", "coordinator", "proxy", "proxy-aws", "live-proxy",
    "bqi-wp-cli", "research-worker", "research-live-worker",
)))
SUBJECTS = (
    "repo:donardi-1997/bakata:environment:" + ENVIRONMENT,
    "repo:donardi-1997@306037785/bakata@1472601840:environment:" + ENVIRONMENT,
)
PROVIDER = "token.actions.githubusercontent.com"
PULL = ("ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer", "ecr:BatchCheckLayerAvailability", "ecr:DescribeImages")
PUSH = ("ecr:InitiateLayerUpload", "ecr:UploadLayerPart", "ecr:CompleteLayerUpload", "ecr:PutImage")


def policy(account, subject):
    if not re.fullmatch(r"[0-9]{12}", account):
        raise ValueError("supply the verified 12-digit destination account")
    if subject not in SUBJECTS:
        raise ValueError("supply the exact verified environment subject; branch or wildcard trust forbidden")
    names = ["bakata-release/" + target for target in TARGETS]
    arns = [f"arn:aws:ecr:{REGION}:{account}:repository/{name}" for name in names]
    def permissions(actions):
        return {"Version": "2012-10-17", "Statement": [
            {"Effect": "Allow", "Action": ["ecr:GetAuthorizationToken"], "Resource": "*",
             "Condition": {"StringEquals": {"aws:RequestedRegion": REGION}}},
            {"Effect": "Allow", "Action": sorted(actions), "Resource": arns,
             "Condition": {"StringEquals": {"aws:RequestedRegion": REGION}}},
        ]}
    return {
        "schema": 1, "status": "draft-not-authorized", "publication_authorized": False,
        "deployment_authorized": False, "account": account, "region": REGION,
        "environment": ENVIRONMENT, "subject": subject,
        "repositories": [{"target": target, "name": name, "arn": arn,
                          "imageTagMutability": "IMMUTABLE", "scanOnPush": True,
                          "encryptionType": "AES256"}
                         for target, name, arn in zip(TARGETS, names, arns)],
        "publisher_trust": {"Version": "2012-10-17", "Statement": [{
            "Effect": "Allow", "Principal": {"Federated": f"arn:aws:iam::{account}:oidc-provider/{PROVIDER}"},
            "Action": "sts:AssumeRoleWithWebIdentity", "Condition": {"StringEquals": {
                PROVIDER + ":aud": "sts.amazonaws.com", PROVIDER + ":sub": subject}},
        }]},
        "publisher_permissions": permissions(PULL + PUSH),
        "verifier_permissions": permissions(PULL),
        "required_before_use": [
            "Confirm exact OIDC subject against a trusted token without logging the token.",
            "Restrict environment to a reviewed protected release ref; require independent approval and prevent self-review/bypass.",
            "Verify environment protection availability on the repository plan; stop if unavailable.",
            "Use a separate trusted verification identity; no trust policy is generated for it.",
            "Provision repositories and role separately after approval; never attach additional broad policies.",
            "Review signing identity and scoped permissions separately; no signing permissions granted here.",
            "Confirm all consumers can pull by digest and retain rollback images; no deletion lifecycle is proposed.",
        ],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--account", required=True)
    parser.add_argument("--verified-subject", required=True, choices=SUBJECTS)
    args = parser.parse_args()
    print(json.dumps(policy(args.account, args.verified_subject), indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
