import unittest
from unittest.mock import AsyncMock,Mock,patch
import os
import sys
import types

from intelligence.research_proxy_aws_bootstrap import (
    ProxyPackageBinding,read_and_materialize,secrets_manager_client,
)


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
            {"VersionStages":"not-AWSCURRENT"},{"VersionStages":["AWSCURRENT-evil"]},
            {"VersionStages":None},{"VersionStages":[1,"AWSCURRENT"]},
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

    def test_sdk_client_is_regional_and_has_one_bounded_attempt(self):
        class FakeConfig:
            def __init__(self,**kwargs):
                self.connect_timeout=kwargs["connect_timeout"]
                self.read_timeout=kwargs["read_timeout"]
                self.retries=kwargs["retries"]
        factory=Mock()
        modules={
            "boto3":types.SimpleNamespace(client=factory),
            "botocore":types.ModuleType("botocore"),
            "botocore.config":types.SimpleNamespace(Config=FakeConfig),
        }
        with patch.dict(sys.modules,modules):
            client=secrets_manager_client()
        self.assertIs(client,factory.return_value)
        args,kwargs=factory.call_args
        self.assertEqual(args,("secretsmanager",))
        self.assertEqual(kwargs["region_name"],"us-east-1")
        config=kwargs["config"]
        self.assertEqual(config.connect_timeout,3)
        self.assertEqual(config.read_timeout,5)
        self.assertEqual(config.retries,{"total_max_attempts":1,"mode":"standard"})

    def test_entrypoint_bootstraps_then_starts_fixture_proxy(self):
        env={
            "BAKATA_PROXY_PACKAGE_ACCOUNT":"123456789012",
            "BAKATA_PROXY_PACKAGE_ARN":ARN,
            "BAKATA_PROXY_PACKAGE_VERSION":VERSION,
            "BAKATA_PROXY_PACKAGE_DESCRIPTOR":__import__("json").dumps(PACKAGE),
            "BAKATA_PROXY_PACKAGE_ROOT":"/run/bakata-proxy-pki",
            "BAKATA_RESEARCH_UNTIL":str(NOW+300),
        }
        async def proxy_main():
            return None
        with patch.dict(os.environ,env,clear=True):
            with patch("intelligence.research_proxy_aws_bootstrap.secrets_manager_client",return_value=self.client):
                with patch("intelligence.research_proxy_aws_bootstrap.read_and_materialize",
                           return_value={"state":"ready","provider_queries":0}):
                    with patch("intelligence.research_proxy.main",new=AsyncMock(side_effect=proxy_main)) as start:
                        from intelligence.research_proxy_aws_bootstrap import run_from_environment
                        run_from_environment()
                        self.assertEqual(os.environ["BAKATA_RESEARCH_PROXY_ENABLED"],"1")
                        self.assertEqual(os.environ["BAKATA_PROXY_CLIENT_SHA256"],PACKAGE["peer"])
        start.assert_awaited_once()


if __name__=="__main__":
    unittest.main()
