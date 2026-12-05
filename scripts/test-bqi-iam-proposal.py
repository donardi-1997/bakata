#!/usr/bin/env python3
"""Offline structural and fail-closed tests for generated BQI IAM proposals."""

import importlib.util
import json
from pathlib import Path
import tempfile


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "render_bqi_iam_proposal", ROOT / "scripts/render-bqi-iam-proposal.py"
)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)
SIM_SPEC = importlib.util.spec_from_file_location(
    "simulate_bqi_iam_proposal", ROOT / "scripts/simulate-bqi-iam-proposal.py"
)
SIM_MODULE = importlib.util.module_from_spec(SIM_SPEC)
SIM_SPEC.loader.exec_module(SIM_MODULE)
ACCOUNT = "765761474007"
REGION = "us-east-1"


def statements_for(policy, action):
    return [
        statement
        for statement in policy["Statement"]
        if action in statement["Action"]
    ]


def all_actions(policy):
    return {
        action
        for statement in policy["Statement"]
        for action in statement["Action"]
    }


def main():
    proposal = MODULE.render(ACCOUNT, REGION)
    artifact = json.loads(
        (ROOT / "infra/bqi/oidc-role-proposal.json").read_text(encoding="utf-8")
    )
    assert artifact == proposal, "checked-in proposal is stale; rerun render-bqi-iam-proposal.py"
    assert proposal["status"] == "proposal-only-not-deployable"
    assert proposal["permissions_boundary_arn"] is None
    assert set(proposal["roles"]) == set(MODULE.ROLE_NAMES)
    assert len(SIM_MODULE.scenarios()) == 33

    for role_name, role in proposal["roles"].items():
        trust = role["trust_policy"]["Statement"]
        assert len(trust) == 1
        assert trust[0]["Principal"]["Federated"] == (
            f"arn:aws:iam::{ACCOUNT}:oidc-provider/token.actions.githubusercontent.com"
        )
        conditions = trust[0]["Condition"]["StringEquals"]
        assert conditions["token.actions.githubusercontent.com:aud"] == "sts.amazonaws.com"
        assert conditions["token.actions.githubusercontent.com:sub"] == (
            MODULE.REPOSITORY_SUBJECT_PREFIX + role_name
        )
        assert "*" not in conditions["token.actions.githubusercontent.com:sub"]
        assert all(
            not any(word in action.lower() for word in ("lightsail", "organizations", "iam:*"))
            for action in all_actions(role["inline_policy"])
        )

        for statement in role["inline_policy"]["Statement"]:
            for resource in statement["Resource"]:
                if resource != "*":
                    assert f":{ACCOUNT}:" in resource
                    if ":ec2:" in resource or ":ssm:" in resource or ":cloudformation:" in resource:
                        assert f":{REGION}:" in resource

    provision = proposal["roles"]["bqi-qa-provision"]
    provision_actions = all_actions(provision["inline_policy"])
    assert "iam:PassRole" in provision_actions
    assert "ec2:StartInstances" not in provision_actions
    assert "ssm:SendCommand" not in provision_actions
    tag_stack = statements_for(
        provision["inline_policy"], "cloudformation:TagResource"
    )[0]
    assert tag_stack["Condition"]["StringEquals"]["cloudformation:CreateAction"] == (
        "CreateChangeSet"
    )
    assert tag_stack["Condition"]["ForAllValues:StringEquals"]["aws:TagKeys"] == [
        "BakataEnvironment",
        "BakataManaged",
    ]
    pass_role = statements_for(provision["inline_policy"], "iam:PassRole")[0]
    assert pass_role["Resource"] == [
        f"arn:aws:iam::{ACCOUNT}:role/bqi-qa-cloudformation-execution"
    ]
    assert pass_role["Condition"]["StringEquals"]["iam:PassedToService"] == (
        "cloudformation.amazonaws.com"
    )

    for role_name, document in MODULE.SSM_DOCUMENTS.items():
        policy = proposal["roles"][role_name]["inline_policy"]
        doc_statements = statements_for(policy, "ssm:SendCommand")
        assert len(doc_statements) == 2
        assert any(
            statement["Resource"]
            == [f"arn:aws:ssm:{REGION}:{ACCOUNT}:document/{document}"]
            for statement in doc_statements
        )
        assert any(
            statement["Resource"]
            == [f"arn:aws:ec2:{REGION}:{ACCOUNT}:instance/*"]
            and statement["Condition"]["StringEquals"][
                "ssm:resourceTag/BakataEnvironment"
            ] == "qa"
            for statement in doc_statements
        )

    start = proposal["roles"]["bqi-qa-start"]["inline_policy"]
    start_actions = all_actions(start)
    assert {"ec2:StartInstances", "ec2:CreateTags", "ec2:DescribeInstances"} <= start_actions
    create_tags = statements_for(start, "ec2:CreateTags")[0]
    assert create_tags["Condition"]["ForAllValues:StringEquals"]["aws:TagKeys"] == [
        "BakataStartedAt",
        "BakataExpiresAt",
    ]

    stop_actions = all_actions(proposal["roles"]["bqi-qa-stop"]["inline_policy"])
    assert "ec2:StopInstances" not in stop_actions
    assert "ec2:DescribeInstances" in stop_actions
    assert "ec2:DescribeInstanceStatus" not in stop_actions
    destroy_actions = all_actions(proposal["roles"]["bqi-qa-destroy"]["inline_policy"])
    assert "cloudformation:DeleteStack" in destroy_actions
    assert not any(action.startswith("s3:") for action in destroy_actions)

    # The renderer is deterministic and repeated writes are byte-identical.
    first = json.dumps(proposal, indent=2, sort_keys=True) + "\n"
    second = json.dumps(MODULE.render(ACCOUNT, REGION), indent=2, sort_keys=True) + "\n"
    assert first == second
    with tempfile.TemporaryDirectory() as temp:
        output = Path(temp) / "proposal.json"
        output.write_text(first, encoding="utf-8")
        before = output.read_bytes()
        output.write_text(second, encoding="utf-8")
        assert output.read_bytes() == before

    print("BQI IAM proposal passed: six exact OIDC trusts, scoped role actions, and deterministic rendering.")
    print("Proposal is not deployed; CloudFormation execution-role policy remains separate and absent.")


if __name__ == "__main__":
    main()
