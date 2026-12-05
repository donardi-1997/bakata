#!/usr/bin/env python3
"""Offline contracts for the BQI wrapper around BSS preflight."""

import importlib.util
import json
from pathlib import Path
import tempfile


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "bqi_security_preflight", ROOT / "scripts/bqi-security-preflight.py"
)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


def fixture():
    return {
        "expected_account": "765761474007",
        "sso_region": "us-east-2",
        "regions_checked": ["us-east-1", "us-east-2"],
        "identity": {
            "account": "765761474007",
            "federated_sso_role": True,
            "role_name": "AWSReservedSSO_CodexAdmin",
        },
        "credentials": {
            "access_key_source": "sso",
            "configured_region": "us-east-2",
        },
        "sso_instances": {"Instances": [{"InstanceArn": "arn:aws:sso:::instance/example"}]},
    }


def main():
    passed = MODULE.validate_report(fixture())
    assert passed["status"] == "ready", passed
    assert passed["bqi_region"] == "us-east-1"
    assert passed["identity_center_region"] == "us-east-2"
    assert passed["bss_configured_profile_region"] == "us-east-2"

    bad_account = fixture()
    bad_account["identity"]["account"] = "999999999999"
    assert MODULE.validate_report(bad_account)["status"] == "blocked"

    static_credentials = fixture()
    static_credentials["credentials"]["access_key_source"] = "shared-credentials-file"
    assert MODULE.validate_report(static_credentials)["status"] == "blocked"

    missing_region = fixture()
    missing_region["regions_checked"].remove("us-east-1")
    assert MODULE.validate_report(missing_region)["status"] == "blocked"

    failed_sso = fixture()
    failed_sso["sso_instances"] = {"error": "AccessDenied"}
    assert MODULE.validate_report(failed_sso)["status"] == "blocked"

    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "bss-report.json"
        path.write_text(json.dumps(fixture()), encoding="utf-8")
        import subprocess
        import sys

        result = subprocess.run(
            [sys.executable, str(ROOT / "scripts/bqi-security-preflight.py"), "--report", str(path)],
            check=False,
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        assert json.loads(result.stdout)["status"] == "ready"

    print("BQI/BSS offline preflight passed: SSO, account, and explicit regional gates fail closed.")
    print("No AWS API was called.")


if __name__ == "__main__":
    main()
