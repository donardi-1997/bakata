#!/usr/bin/env python3
"""BQI read-only gate over the shared BSS account/SSO preflight report."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys


EXPECTED_ACCOUNT = "765761474007"
BQI_REGION = "us-east-1"
IDENTITY_CENTER_REGION = "us-east-2"
DEFAULT_BSS_PREFLIGHT = Path(__file__).with_name("aws-security-preflight.py")


def validate_report(report: dict, expected_account: str = EXPECTED_ACCOUNT) -> dict:
    """Reduce BSS evidence to explicit BQI gates without exposing raw inventory."""
    identity = report.get("identity", {})
    credentials = report.get("credentials", {})
    sso_instances = report.get("sso_instances", {})
    regions = report.get("regions_checked", [])
    checks = {
        "account_matches": identity.get("account") == expected_account,
        "sso_role_session": identity.get("federated_sso_role") is True,
        "sso_credential_source": credentials.get("access_key_source") == "sso",
        "identity_center_region_checked": report.get("sso_region") == IDENTITY_CENTER_REGION,
        "bqi_region_checked": BQI_REGION in regions,
        "identity_center_inventory_succeeded": (
            isinstance(sso_instances, dict)
            and not sso_instances.get("error")
            and bool(sso_instances.get("Instances"))
        ),
    }
    return {
        "status": "ready" if all(checks.values()) else "blocked",
        "read_only": True,
        "account": identity.get("account"),
        "identity_center_region": IDENTITY_CENTER_REGION,
        "bqi_region": BQI_REGION,
        "bss_configured_profile_region": credentials.get("configured_region"),
        "checks": checks,
        "next_step": None if all(checks.values()) else "Resolve failed BSS account/SSO/region checks; do not run BQI operations.",
    }


def load_report(args: argparse.Namespace) -> dict:
    if args.report:
        return json.loads(args.report.read_text(encoding="utf-8"))

    if not args.bss_preflight.is_file():
        raise FileNotFoundError(
            f"Shared BSS preflight is unavailable at {args.bss_preflight}; "
            "merge PR #149 or pass --bss-preflight. BQI will not duplicate it."
        )

    env = os.environ.copy()
    env["AWS_PROFILE"] = args.profile
    env["AWS_DEFAULT_PROFILE"] = args.profile
    env["AWS_DEFAULT_REGION"] = BQI_REGION
    env["AWS_REGION"] = BQI_REGION
    env["AWS_PAGER"] = ""
    result = subprocess.run(
        [
            sys.executable,
            str(args.bss_preflight),
            "--profile",
            args.profile,
            "--expected-account",
            args.expected_account,
        ],
        check=False,
        capture_output=True,
        text=True,
        env=env,
    )
    try:
        report = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError("Shared BSS preflight did not return valid JSON.") from exc
    if result.returncode:
        # The report contains only the BSS helper's allowlisted metadata. Never
        # forward arbitrary stderr, which could contain environment details.
        raise RuntimeError("Shared BSS preflight failed; inspect its sanitized report.")
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", default="bakata")
    parser.add_argument("--expected-account", default=EXPECTED_ACCOUNT)
    parser.add_argument("--bss-preflight", type=Path, default=DEFAULT_BSS_PREFLIGHT)
    parser.add_argument(
        "--report",
        type=Path,
        help="validate a saved BSS JSON report offline; does not invoke AWS",
    )
    args = parser.parse_args()

    try:
        result = validate_report(load_report(args), args.expected_account)
    except (OSError, RuntimeError, json.JSONDecodeError) as exc:
        print(json.dumps({"status": "blocked", "read_only": True, "error": str(exc)}, indent=2))
        return 2
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if result["status"] == "ready" else 1


if __name__ == "__main__":
    raise SystemExit(main())
