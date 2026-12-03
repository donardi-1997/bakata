#!/usr/bin/env python3
"""Validate the archived AWS Service Authorization Reference audit offline."""

import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
REVIEW = json.loads(
    (ROOT / "infra/bqi/cfn-execution-role-review.json").read_text(encoding="utf-8")
)
SNAPSHOT = json.loads(
    (ROOT / "infra/bqi/evidence/cfn-iam-service-reference-snapshot.json").read_text(
        encoding="utf-8"
    )
)


def main():
    assert SNAPSHOT["schema"] == "bqi-cfn-iam-service-reference-snapshot-v1"
    assert SNAPSHOT["source"].startswith("https://servicereference.us-east-1.")
    problems = []
    total = 0
    unique_actions = set()
    global_actions = []
    permission_management = set()
    for resource in REVIEW["resources"]:
        for qualified in resource["candidate_actions"]:
            service, action = qualified.split(":", 1)
            definition = SNAPSHOT["services"].get(service, {}).get("actions", {}).get(action)
            if definition is None:
                problems.append(f"{resource['logical_id']}: unknown {qualified}")
                continue
            total += 1
            unique_actions.add(qualified)
            properties = definition.get("annotations", {}).get("Properties", {})
            if properties.get("IsPermissionManagement"):
                permission_management.add(qualified)
            resource_types = definition.get("resources")
            if not resource_types:
                global_actions.append((resource["logical_id"], qualified))
    assert not problems, "; ".join(problems)
    budget = next(r for r in REVIEW["resources"] if r["logical_id"] == "QaBudget")
    assert budget["candidate_actions"] == ["budgets:ModifyBudget", "budgets:ViewBudget"]
    assert "CreateBudget" not in " ".join(budget["candidate_actions"])
    assert "DeleteBudget" not in " ".join(budget["candidate_actions"])
    describe = SNAPSHOT["services"]["logs"]["actions"]["DescribeLogGroups"]
    assert describe["resources"] is None
    assert any(
        action == "logs:DescribeLogGroups"
        for _, action in global_actions
    )
    assert permission_management == {
        "iam:DeleteRolePolicy",
        "iam:PutRolePolicy",
        "iam:UpdateAssumeRolePolicy",
        "lambda:AddPermission",
        "lambda:RemovePermission",
        "s3:DeleteBucketPolicy",
        "s3:PutBucketOwnershipControls",
        "s3:PutBucketPolicy",
        "s3:PutBucketPublicAccessBlock",
        "sns:SetTopicAttributes",
    }
    print(
        f"AWS Service Authorization Reference snapshot passed: "
        f"{total}/{total} resource/action references exist, covering "
        f"{len(unique_actions)} unique actions across {len(SNAPSHOT['services'])} services."
    )
    print(
        "Flagged resource-independent candidate actions: "
        + ", ".join(f"{logical_id}={action}" for logical_id, action in global_actions)
    )
    print(
        "AWS marks these candidate actions as permission-management operations: "
        + ", ".join(sorted(permission_management))
    )
    print(
        "Budget create/delete map to ModifyBudget; DescribeLogGroups is "
        "documented without a resource type. Snapshot is reference evidence, "
        "not a complete provider-call policy validation."
    )


if __name__ == "__main__":
    main()
