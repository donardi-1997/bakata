import json
import unittest
from unittest.mock import Mock
from intelligence.agentcore_sso_operator import (
    RemoteWordPress, authorized_client, ACCOUNT, ROLE_ARN, SSO_PREFIX, EXPECTED_ARN,
)
from test_observed_market import packet, NOW


class OperatorTests(unittest.TestCase):
    def test_remote_ready_and_fixed_host(self):
        p = packet()
        runner = Mock(return_value=Mock(stdout=json.dumps(p)))
        wp = RemoteWordPress("a"*40, runner=runner)
        self.assertEqual(wp.ready(p["identity"], p["request_id"], NOW), p)
        args = runner.call_args.args[0]
        self.assertIn("bakata-prod", args)
        self.assertIn("StrictHostKeyChecking=yes", args)
        self.assertIn("ForwardAgent=no", args)
        self.assertIn("sudo -n docker compose", args[-1])
        self.assertIn("ObservedResearchAttempt::current", args[-1])
        self.assertNotIn("::claim(", args[-1])

    def test_invalid_id_or_head_rejected(self):
        runner = Mock()
        with self.assertRaises(ValueError):
            RemoteWordPress("bad; echo unsafe", runner=runner)
        with self.assertRaises(ValueError):
            RemoteWordPress("a"*40, runner=runner).ready("bad", "a"*64, NOW)
        runner.assert_not_called()

    def test_role_assumption_and_effective_identity(self):
        source, limited, sts, sts_limited, search = [Mock() for _ in range(5)]
        source.client.return_value = sts
        sts.get_caller_identity.return_value = {"Account": ACCOUNT, "Arn": SSO_PREFIX+"operator"}
        sts.assume_role.return_value = {"AssumedRoleUser":{"Arn":EXPECTED_ARN},
            "Credentials":{"AccessKeyId":"fixture-key","SecretAccessKey":"fixture-secret","SessionToken":"fixture-token"}}
        sts_limited.get_caller_identity.return_value = {"Account":ACCOUNT,"Arn":EXPECTED_ARN}
        limited.client.side_effect = [sts_limited, search]
        factory = Mock(side_effect=[source, limited])
        self.assertIs(authorized_client("bakata",session_factory=factory,config=None),search)
        self.assertEqual(sts.assume_role.call_args.kwargs["RoleArn"],ROLE_ARN)
        self.assertEqual(sts.assume_role.call_args.kwargs["DurationSeconds"],900)
        search.invoke_web_search.assert_not_called()

    def test_wrong_source_no_assume(self):
        source=Mock();sts=source.client.return_value
        sts.get_caller_identity.return_value={"Account":ACCOUNT,"Arn":"arn:aws:iam::"+ACCOUNT+":user/wrong"}
        with self.assertRaises(ValueError):
            authorized_client("bakata",session_factory=Mock(return_value=source),config=None)
        sts.assume_role.assert_not_called()

    def test_wrong_effective_role_no_search(self):
        source,limited=Mock(),Mock()
        sts=source.client.return_value
        sts.get_caller_identity.return_value={"Account":ACCOUNT,"Arn":SSO_PREFIX+"operator"}
        sts.assume_role.return_value={"AssumedRoleUser":{"Arn":EXPECTED_ARN},"Credentials":{"AccessKeyId":"x","SecretAccessKey":"y","SessionToken":"z"}}
        limited.client.return_value.get_caller_identity.return_value={"Account":ACCOUNT,"Arn":SSO_PREFIX+"wrong"}
        with self.assertRaises(ValueError):
            authorized_client("bakata",session_factory=Mock(side_effect=[source,limited]),config=None)
        limited.client.assert_called_once()
