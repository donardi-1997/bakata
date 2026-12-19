#!/usr/bin/env python3
"""The broker core maps only known purposes to exact roles and fixed tags."""
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "infra/ops-control"))

import pull_session_broker as broker  # noqa: E402


class BrokerCoreTests(unittest.TestCase):
    def test_every_purpose_maps_to_its_exact_role(self):
        for purpose in broker.DISPATCHER_PURPOSES:
            self.assertEqual(broker.select_role(purpose),
                             broker.DISPATCHER_ROLE)
        for purpose in broker.CLOSEOUT_PURPOSES:
            self.assertEqual(broker.select_role(purpose),
                             broker.CLOSEOUT_ROLE)

    def test_unknown_purpose_is_refused(self):
        for purpose in ("release-pull-admin", "", None,
                        ["release-pull-intent"]):
            with self.subTest(purpose=purpose):
                with self.assertRaises(broker.Refused):
                    broker.select_role(purpose)

    def test_request_is_fixed_except_the_verified_purpose_and_policy(self):
        request = broker.build_assume_request(
            "release-pull-closeout", policy="{}")
        self.assertEqual(request["RoleArn"], broker.CLOSEOUT_ROLE)
        self.assertEqual(request["DurationSeconds"], 900)
        self.assertEqual(request["Tags"], [{"Key": "bakata:purpose",
                                            "Value": "release-pull-closeout"}])
        self.assertNotIn("TransitiveTagKeys", request)
        with self.assertRaises(broker.Refused):
            broker.build_assume_request("release-pull-closeout", policy="")
        with self.assertRaises(broker.Refused):
            broker.build_assume_request("release-pull-closeout", policy="{}",
                                        session_name="bad name!")

    def test_policy_selection_matches_the_reviewed_contract(self):
        import json
        contract = json.loads((ROOT / "infra/iam" /
                               "bakata-control-pull-session-broker.proposed.json")
                              .read_text(encoding="utf-8"))
        reviewed = contract["session_policy_documents"]
        for purpose in broker.PURPOSE_ROLE:
            self.assertEqual(broker.select_policy(purpose), reviewed[purpose])
        self.assertEqual(set(reviewed), set(broker.PURPOSE_ROLE))
        with self.assertRaises(broker.Refused):
            broker.select_policy("release-pull-admin")

    def test_issue_session_uses_the_exact_request_and_refuses_partial(self):
        from unittest import mock
        import datetime as dt
        sts = mock.Mock()
        sts.assume_role.return_value = {"Credentials": {
            "AccessKeyId": "A", "SecretAccessKey": "S",
            "SessionToken": "T",
            "Expiration": dt.datetime.now(dt.timezone.utc)}}
        credentials = broker.issue_session(
            sts, "release-pull-intent", policy="{}")
        sts.assume_role.assert_called_once_with(**broker.build_assume_request(
            "release-pull-intent", policy="{}"))
        self.assertEqual(credentials["AccessKeyId"], "A")
        self.assertIsInstance(credentials["Expiration"], str)
        sts.assume_role.return_value = {"Credentials": {"AccessKeyId": "A"}}
        with self.assertRaises(broker.Refused):
            broker.issue_session(sts, "release-pull-intent", policy="{}")

    def test_render_policy_resolves_reviewed_documents_and_fails_closed(self):
        import json
        closeout = json.loads((ROOT / "infra/iam" /
                               "bakata-prod-closeout.proposed.json")
                              .read_text(encoding="utf-8"))
        rendered = json.loads(broker.render_policy("release-pull-closeout"))
        self.assertEqual(rendered, closeout["inline_policy"])
        with self.assertRaises(broker.Refused):
            broker.render_policy("release-pull-grant-reader")

    def test_handler_accepts_only_the_verified_purpose(self):
        from unittest import mock
        sts = mock.Mock()
        sts.assume_role.return_value = {"Credentials": {
            "AccessKeyId": "A", "SecretAccessKey": "S",
            "SessionToken": "T", "Expiration": "2026-12-19T18:00:00Z"}}
        broker.lambda_handler({"purpose": "release-pull-closeout"}, sts)
        with self.assertRaises(broker.Refused):
            broker.lambda_handler({"purpose": "release-pull-closeout",
                                   "tags": [{"Key": "x", "Value": "y"}]}, sts)

    def test_aws_entry_creates_its_own_sts_client(self):
        from unittest import mock
        sts = mock.Mock()
        sts.assume_role.return_value = {"Credentials": {
            "AccessKeyId": "A", "SecretAccessKey": "S",
            "SessionToken": "T", "Expiration": "2026-12-19T18:00:00Z"}}
        fake = mock.Mock()
        fake.client.return_value = sts
        with mock.patch.dict(sys.modules, {"boto3": fake}):
            broker.aws_lambda_handler({"purpose": "release-pull-intent"}, None)
        fake.client.assert_called_once_with("sts")
        sts.assume_role.assert_called_once()


if __name__ == "__main__":
    unittest.main()
