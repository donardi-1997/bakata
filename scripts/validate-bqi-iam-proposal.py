#!/usr/bin/env python3
"""Read-only IAM Access Analyzer validation for generated BQI role proposals."""

import argparse
import json
from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PROPOSAL = ROOT / "infra/bqi/oidc-role-proposal.json"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", default="bakata")
    parser.add_argument("--proposal", type=Path, default=DEFAULT_PROPOSAL)
    args = parser.parse_args()
    proposal = json.loads(args.proposal.read_text(encoding="utf-8"))

    identity = subprocess.run(
        [
            "aws",
            "sts",
            "get-caller-identity",
            "--profile",
            args.profile,
            "--region",
            proposal["region"],
            "--output",
            "json",
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    if identity.returncode or json.loads(identity.stdout).get("Account") != proposal["account_id"]:
        print("Blocked: AWS caller account does not match the proposal.", file=sys.stderr)
        return 2

    failures = 0
    warning_count = 0
    for role_name, role in proposal["roles"].items():
        checks = [
            (
                "inline",
                "IDENTITY_POLICY",
                role["inline_policy"],
                None,
            ),
            (
                "trust",
                "RESOURCE_POLICY",
                role["trust_policy"],
                "AWS::IAM::AssumeRolePolicyDocument",
            ),
        ]
        for label, policy_type, policy, resource_type in checks:
            command = [
                "aws",
                "accessanalyzer",
                "validate-policy",
                "--profile",
                args.profile,
                "--region",
                proposal["region"],
                "--policy-document",
                json.dumps(policy, separators=(",", ":")),
                "--policy-type",
                policy_type,
                "--output",
                "json",
            ]
            if resource_type:
                command.extend(
                    ["--validate-policy-resource-type", resource_type]
                )
            result = subprocess.run(
                command, check=False, capture_output=True, text=True
            )
            if result.returncode:
                print(
                    f"FAIL {role_name} {label}: Access Analyzer request failed; "
                    "response details suppressed.",
                    file=sys.stderr,
                )
                failures += 1
                continue
            findings = json.loads(result.stdout).get("findings", [])
            by_type = {}
            for finding in findings:
                kind = finding.get("findingType", "UNKNOWN")
                by_type[kind] = by_type.get(kind, 0) + 1
                print(
                    f"  {role_name} {label}: {kind} "
                    f"{finding.get('issueCode', 'UNKNOWN')}"
                )
                if kind in {"ERROR", "SECURITY_WARNING"}:
                    failures += 1
                elif kind == "WARNING":
                    warning_count += 1
            if not findings:
                print(f"  {role_name} {label}: no findings")
            elif not any(k in by_type for k in ("ERROR", "SECURITY_WARNING")):
                print(f"  {role_name} {label}: reviewed non-blocking findings={by_type}")

    print(
        f"Access Analyzer validation: {len(proposal['roles']) * 2} policies checked; "
        f"errors/security warnings={failures}; warnings={warning_count}."
    )
    print(
        "This validates document structure and analyzer rules only; it does not "
        "simulate trust claims, attached boundaries/SCPs, or workflow execution."
    )
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
