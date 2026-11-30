import unittest
from unittest.mock import Mock,patch

from intelligence.research_proxy_aws_bootstrap import ProxyPackageBinding,read_and_materialize


NOW=1_700_000_000
ARN="arn:aws:secretsmanager:us-east-1:123456789012:secret:bakata/research/fixture/fixture-aws/proxy-Ab1234"
VERSION="a"*32
PACKAGE={
    "schema":"bakata-fixture-mtls-package-v1",
    "run":"fixture-aws",
    "role":"proxy",
    "until":NOW+300,
    "ca_sha256":"b"*64,
    "leaf_sha256":"c"*64,
    "peer":"d"*64,
}


class AwsProxyBootstrapTests(unittest.TestCase):
    def setUp(self):
        self.binding=ProxyPackageBinding(ARN,VERSION,"123456789012",PACKAGE)
        self.client=Mock()
        self.client.get_secret_value.return_value={
            "ARN":ARN,"VersionId":VERSION,"VersionStages":["AWSCURRENT"],
            "SecretString":"{\"fixture\":\"opaque\"}",
        }

    def test_exact_version_and_current_stage_are_sent_once(self):
        expected={"state":"ready","role":"proxy","provider_queries":0}
        with patch("intelligence.research_proxy_aws_bootstrap.materialize",return_value=expected) as materialize:
            self.assertEqual(read_and_materialize(self.client,self.binding,object(),clock=lambda:NOW),expected)
        self.client.get_secret_value.assert_called_once_with(
            SecretId=ARN,VersionId=VERSION,VersionStage="AWSCURRENT")
        args=materialize.call_args.args
        self.assertEqual(args[0],b"{\"fixture\":\"opaque\"}")
        self.assertEqual(args[1],PACKAGE)

    def test_mismatches_and_client_exception_fail_closed_without_retry(self):
        for changed in (
            {"ARN":ARN+"x"},{"VersionId":"b"*32},{"VersionStages":["AWSPREVIOUS"]},
            {"SecretBinary":b"x"},{"SecretString":None},
        ):
            with self.subTest(changed=changed):
                client=Mock()
                client.get_secret_value.return_value=dict(self.client.get_secret_value.return_value,**changed)
                with self.assertRaisesRegex(ValueError,"Pinned proxy package unavailable"):
                    read_and_materialize(client,self.binding,object(),clock=lambda:NOW)
                self.assertEqual(client.get_secret_value.call_count,1)
        client=Mock()
        client.get_secret_value.side_effect=RuntimeError("secret bytes")
        with self.assertRaisesRegex(ValueError,"Pinned proxy package unavailable") as error:
            read_and_materialize(client,self.binding,object(),clock=lambda:NOW)
        self.assertNotIn("secret bytes",str(error.exception))
        self.assertTrue(error.exception.__suppress_context__)


if __name__=="__main__":
    unittest.main()
