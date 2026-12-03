#!/usr/bin/env python3
"""Offline contract for the BQI protected-environment proposal."""

import importlib.util
import json
from pathlib import Path
import re


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "render_bqi_github_environment_proposal",
    ROOT / "scripts/render-bqi-github-environment-proposal.py",
)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)
WORKFLOWS = ROOT / ".github/workflows"
ARTIFACT = ROOT / "infra/bqi/github-environment-proposal.json"


def main():
    proposal = MODULE.render()
    artifact = json.loads(ARTIFACT.read_text(encoding="utf-8"))
    assert artifact == proposal, "Environment proposal is stale; rerun its renderer"
    assert proposal["status"] == "proposal-only-not-applied"
    assert len(proposal["environments"]) == 6
    for name, environment in proposal["environments"].items():
        workflow_path = WORKFLOWS / f"qa-{name.removeprefix('bqi-qa-')}.yml"
        workflow = workflow_path.read_text(encoding="utf-8")
        assert re.search(rf"(?m)^\s*environment:\s*{re.escape(name)}\s*$", workflow)
        workflow_variables = set(re.findall(r"\bvars\.([A-Z][A-Z0-9_]*)", workflow))
        proposal_variables = set(environment["variables"])
        assert workflow_variables == proposal_variables, (
            f"{name}: proposal variable set differs from workflow; "
            f"workflow={sorted(workflow_variables)}, proposal={sorted(proposal_variables)}"
        )
        assert not re.search(r"\bsecrets\.[A-Za-z_]", workflow), (
            f"{name}: do not add an undocumented GitHub secret dependency"
        )
        assert environment["required_reviewers"] is None
        assert environment["reviewer_status"] == "human-input-required"
        assert environment["deployment_branch_policy"] == {
            "protected_branches": False,
            "custom_branch_policies": True,
            "allowed_branch_patterns": ["main"],
        }
        assert environment["secrets"] == []
        assert environment["variables"]["BQI_AWS_ACCOUNT_ID"]["value"] == "765761474007"
        for variable, entry in environment["variables"].items():
            assert f"vars.{variable}" in workflow, (
                f"{name}: {variable} is not consumed by its workflow"
            )
            if variable.endswith("_ROLE_ARN") or variable == "BQI_CFN_EXECUTION_ROLE_ARN":
                assert entry["value"] is None
    assert proposal["environments"]["bqi-qa-provision"]["variables"][
        "BQI_CFN_EXECUTION_ROLE_ARN"
    ]["status"] == "blocked-until-execution-role-policy-approved"
    print(
        "BQI GitHub Environment proposal passed offline: six workflow matches, "
        "main-only rule, no guessed reviewers/secrets, and unresolved role ARNs."
    )
    print("Proposal is not applied; reviewer identities remain a human gate.")


if __name__ == "__main__":
    main()
