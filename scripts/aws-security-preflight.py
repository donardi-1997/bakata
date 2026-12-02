#!/usr/bin/env python3
"""Read-only AWS account/SSO preflight; never returns secret values."""
import argparse
import json
import os
import re
import subprocess
import sys


EXPECTED_ACCOUNT = "765761474007"
SSO_REGION = "us-east-2"
REGIONS = ("us-east-1", "us-east-2")


def run_aws(profile, *args):
    env = os.environ.copy()
    env["AWS_PROFILE"] = profile
    env["AWS_DEFAULT_PROFILE"] = profile
    env["AWS_PAGER"] = ""
    result = subprocess.run(
        ["aws", *args, "--output", "json"],
        check=False,
        capture_output=True,
        text=True,
        env=env,
    )
    if result.returncode:
        # Keep actionable AWS error codes, but never echo arbitrary CLI output.
        text = result.stderr
        match = re.search(r"\((AccessDenied|Unauthorized|ExpiredToken|SSO[A-Za-z]+|ValidationError)[^)]*\)", text)
        return {"error": match.group(0) if match else "AWS CLI call failed"}
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError:
        return {"error": "AWS CLI returned invalid JSON"}


def inventory(profile):
    report = {
        "profile": profile,
        "expected_account": EXPECTED_ACCOUNT,
        "sso_region": SSO_REGION,
        "regions_checked": list(REGIONS),
        "read_only": True,
        "credentials": {},
        "enabled_regions": run_aws(
            profile,
            "ec2",
            "describe-regions",
            "--all-regions",
            "--query",
            "Regions[?OptInStatus=='opted-in' || OptInStatus=='opt-in-not-required'].RegionName",
        ),
        "identity_raw": run_aws(
            profile, "sts", "get-caller-identity", "--region", "us-east-1"
        ),
        "sso_instances": run_aws(
            profile, "sso-admin", "list-instances", "--region", SSO_REGION
        ),
        "s3_buckets": run_aws(
            profile,
            "s3api",
            "list-buckets",
            "--query",
            "Buckets[].{name:Name,created:CreationDate}",
        ),
        "lightsail": {},
    }

    config = subprocess.run(
        ["aws", "configure", "list", "--profile", profile],
        check=False,
        capture_output=True,
        text=True,
        env={**os.environ, "AWS_PAGER": ""},
    )
    if config.returncode:
        report["credentials"] = {"error": "aws configure list failed"}
    else:
        # Record only provenance and region; do not retain or display key fields.
        lines = config.stdout.splitlines()
        access_source = next(
            (
                line.split(":")[2].strip()
                for line in lines
                if line.startswith("access_key") and len(line.split(":")) > 2
            ),
            None,
        )
        region = next(
            (
                line.split(":")[1].strip()
                for line in lines
                if line.startswith("region ") and len(line.split(":")) > 2
            ),
            None,
        )
        report["credentials"] = {
            "access_key_source": access_source,
            "configured_region": region,
        }

    for region in REGIONS:
        report["lightsail"][region] = run_aws(
            profile,
            "lightsail",
            "get-instances",
            "--region",
            region,
            "--query",
            "instances[].{name:name,state:state.name,tags:tags}",
        )
    raw_identity = report.pop("identity_raw")
    arn = raw_identity.get("Arn", "") if isinstance(raw_identity, dict) else ""
    is_sso_role = ":assumed-role/AWSReservedSSO_" in arn
    role_name = None
    if is_sso_role:
        role_name = arn.split(":assumed-role/", 1)[1].split("/", 1)[0]
    report["identity"] = {
        "account": raw_identity.get("Account") if isinstance(raw_identity, dict) else None,
        "federated_sso_role": is_sso_role,
        "role_name": role_name,
    }
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", default="bakata")
    parser.add_argument("--expected-account", default=EXPECTED_ACCOUNT)
    args = parser.parse_args()
    result = inventory(args.profile)
    result["expected_account"] = args.expected_account
    identity = result.get("identity", {})
    result["checks"] = {
        "account_matches": identity.get("account") == args.expected_account,
        "sso_role_session": identity.get("federated_sso_role") is True,
        "sso_credential_source": result["credentials"].get("access_key_source") == "sso",
    }
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if all(result["checks"].values()) else 1


if __name__ == "__main__":
    sys.exit(main())
