#!/usr/bin/env python3
"""Offline checks that the CFN execution review inventory tracks the template."""

import importlib.util
import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "render_bqi_cfn_execution_review",
    ROOT / "scripts/render-bqi-cfn-execution-review.py",
)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)
TEMPLATE = json.loads((ROOT / "infra/bqi/qa-stack.json").read_text(encoding="utf-8"))
ARTIFACT_PATH = ROOT / "infra/bqi/cfn-execution-role-review.json"


def main():
    report = MODULE.render("765761474007")
    artifact = json.loads(ARTIFACT_PATH.read_text(encoding="utf-8"))
    assert report == artifact, "CFN execution review inventory is stale; rerender it"
    assert report["status"] == "inventory-only-not-an-iam-policy"
    assert report["trust_policy_candidate"]["principal"] == "cloudformation.amazonaws.com"
    assert report["trust_policy_candidate"]["source_arn_verification_status"] == (
        "unverified-do-not-attach"
    )
    assert "remain unverified" in report["trust_policy_candidate"]["basis"]
    assert any("aws:SourceArn condition is only a candidate" in blocker
               for blocker in report["hard_blockers"])
    assert any("logs:DescribeLogGroups has no resource-level authorization type"
               in blocker for blocker in report["hard_blockers"])
    assert len(report["resources"]) == len(TEMPLATE["Resources"]) == 25
    expected = {
        (logical_id, resource["Type"])
        for logical_id, resource in TEMPLATE["Resources"].items()
    }
    actual = {(item["logical_id"], item["type"]) for item in report["resources"]}
    assert actual == expected
    assert all(item["verification_status"] == "candidate-unverified" for item in report["resources"])

    actions = [
        action
        for item in report["resources"]
        for action in item["candidate_actions"]
    ]
    assert actions
    assert not any(action.endswith("*") or action == "*" for action in actions)
    assert not any("lightsail" in action.lower() for action in actions)
    assert not any("diaglob" in action.lower() or "production" in action.lower() for action in actions)
    assert report["hard_blockers"]

    passes = report["pass_role_constraints"]
    assert {
        (entry["role_arn"], entry["iam_passed_to_service"]) for entry in passes
    } == {
        (
            "arn:aws:iam::765761474007:role/bqi/qa/bakata-bqi-qa-instance",
            "ec2.amazonaws.com",
        ),
        (
            "arn:aws:iam::765761474007:role/bqi/qa/bakata-bqi-qa-watchdog",
            "lambda.amazonaws.com",
        ),
    }
    print(
        "BQI CloudFormation execution-role inventory passed offline: "
        "25/25 resources mapped, no wildcard actions, and exact PassRole targets."
    )
    print("Inventory remains non-deployable; no permissions were applied.")


if __name__ == "__main__":
    main()
