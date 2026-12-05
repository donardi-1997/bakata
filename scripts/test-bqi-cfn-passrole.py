#!/usr/bin/env python3
"""Offline structural and scenario checks for CloudFormation PassRole."""

import importlib.util
import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "simulate_bqi_cfn_passrole", ROOT / "scripts/simulate-bqi-cfn-passrole.py"
)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)
REVIEW = json.loads(
    (ROOT / "infra/bqi/cfn-execution-role-review.json").read_text(encoding="utf-8")
)


def main():
    policy = MODULE.candidate_policy(REVIEW)
    assert len(policy["Statement"]) == 2
    assert len(MODULE.scenarios(REVIEW)) == 6
    for statement in policy["Statement"]:
        assert statement["Action"] == "iam:PassRole"
        assert statement["Resource"] != "*"
        assert statement["Condition"]["StringEquals"]["iam:PassedToService"] in {
            "ec2.amazonaws.com",
            "lambda.amazonaws.com",
        }
    assert {item["Resource"] for item in policy["Statement"]} == {
        target["role_arn"] for target in REVIEW["pass_role_constraints"]
    }
    expected = {
        ("QA instance role to EC2", "allowed"),
        ("QA watchdog role to Lambda", "allowed"),
        ("instance role to wrong service", "implicitDeny"),
        ("watchdog role to wrong service", "implicitDeny"),
        ("production role to EC2", "implicitDeny"),
        ("QA instance role to CloudFormation", "implicitDeny"),
    }
    assert {(case["name"], case["expected"]) for case in MODULE.scenarios(REVIEW)} == expected
    print(
        "BQI CFN PassRole offline contract passed: two exact QA role ARNs, "
        "service-specific conditions, and six allow/deny scenarios."
    )
    print("No AWS API was called and no IAM document was applied.")


if __name__ == "__main__":
    main()
