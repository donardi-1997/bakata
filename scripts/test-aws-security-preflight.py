#!/usr/bin/env python3
"""Offline tests for the read-only AWS security preflight."""
import importlib.util
import json
import pathlib
import subprocess
import unittest
from unittest.mock import patch


ROOT = pathlib.Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "aws_security_preflight", ROOT / "scripts/aws-security-preflight.py"
)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


class AwsSecurityPreflightTest(unittest.TestCase):
    def test_inventory_uses_profile_and_never_returns_config_key_material(self):
        calls = []

        def fake_run(command, **kwargs):
            calls.append(command)
            if command[:3] == ["aws", "configure", "list"]:
                return subprocess.CompletedProcess(
                    command,
                    0,
                    stdout=(
                        "profile : bakata : env\n"
                        "access_key : MASKED-DO-NOT-LEAK : sso\n"
                        "region : us-east-2 : env\n"
                    ),
                    stderr="",
                )
            if "ec2" in command:
                return subprocess.CompletedProcess(
                    command, 0, stdout='["us-east-1","us-east-2"]', stderr=""
                )
            if "sts" in command:
                payload = {"Account": MODULE.EXPECTED_ACCOUNT,
                           "Arn": "arn:aws:sts::765761474007:assumed-role/AWSReservedSSO_Test/user"}
            elif "sso-admin" in command:
                payload = {"Instances": []}
            elif "s3api" in command:
                payload = {"Buckets": []}
            else:
                payload = {"instances": []}
            return subprocess.CompletedProcess(
                command, 0, stdout=json.dumps(payload), stderr=""
            )

        with patch.object(MODULE.subprocess, "run", side_effect=fake_run):
            result = MODULE.inventory("bakata")

        self.assertEqual(result["credentials"]["access_key_source"], "sso")
        self.assertEqual(result["credentials"]["configured_region"], "us-east-2")
        self.assertTrue(result["identity"]["federated_sso_role"])
        self.assertEqual(result["identity"]["role_name"], "AWSReservedSSO_Test")
        self.assertEqual(result["enabled_regions"], ["us-east-1", "us-east-2"])
        self.assertNotIn("MASKED-DO-NOT-LEAK", json.dumps(result))
        self.assertTrue(all(call[:1] == ["aws"] for call in calls))
        self.assertTrue(
            all(
                any(action in call for action in (
                    "configure", "ec2", "sts", "sso-admin", "s3api", "lightsail"
                ))
                for call in calls
            )
        )

    def test_identity_checks_fail_closed(self):
        with patch.object(
            MODULE,
            "inventory",
            return_value={
                "identity": {
                    "account": "000000000000",
                    "federated_sso_role": False,
                    "role_name": None,
                },
                "credentials": {"access_key_source": "shared-credentials-file"},
            },
        ):
            with patch("builtins.print"):
                with patch("sys.argv", ["preflight", "--profile", "other"]):
                    self.assertEqual(MODULE.main(), 1)


if __name__ == "__main__":
    unittest.main()
