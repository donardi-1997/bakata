import unittest
from unittest.mock import AsyncMock, Mock, patch
import json
import os

from intelligence.research_worker_aws_bootstrap import (
    WorkerPackageBinding,
    open_proxy_connection,
    read_and_materialize,
    verify_proxy_pin,
)


NOW = 1_700_000_000
ARN = (
    "arn:aws:secretsmanager:us-east-1:123456789012:secret:"
    "bakata/research/fixture/fixture-aws/worker-Ab1234"
)
VERSION = "a" * 32
PACKAGE = {
    "schema": "bakata-fixture-mtls-package-v1",
    "run": "fixture-aws",
    "role": "worker",
    "until": NOW + 300,
    "ca_sha256": "b" * 64,
    "leaf_sha256": "c" * 64,
    "peer": "proxy.fixture-aws.invalid",
}


class AwsWorkerBootstrapTests(unittest.TestCase):
    def setUp(self):
        self.binding = WorkerPackageBinding(ARN, VERSION, "123456789012", PACKAGE)
        self.client = Mock()
        self.client.get_secret_value.return_value = {
            "ARN": ARN,
            "VersionId": VERSION,
            "VersionStages": ["AWSCURRENT"],
            "SecretString": '{"fixture":"opaque"}',
        }

    def test_only_worker_binding_is_accepted(self):
        with self.assertRaisesRegex(ValueError, "worker package"):
            WorkerPackageBinding(ARN.replace("worker-", "proxy-"), VERSION, "123456789012", PACKAGE)
        with self.assertRaisesRegex(ValueError, "worker package scope"):
            WorkerPackageBinding(ARN, VERSION, "123456789012", dict(PACKAGE, role="proxy"))
        with self.assertRaisesRegex(ValueError, "Explicit worker"):
            read_and_materialize(self.client, object(), object(), clock=lambda: NOW)

    def test_reads_exact_worker_secret_version_and_current_stage_once(self):
        result = {"state": "ready", "role": "worker"}
        with patch(
            "intelligence.research_worker_aws_bootstrap.materialize",
            return_value=result,
        ) as materialize:
            self.assertEqual(
                read_and_materialize(self.client, self.binding, object(), clock=lambda: NOW),
                result,
            )
        self.client.get_secret_value.assert_called_once_with(
            SecretId=ARN, VersionId=VERSION, VersionStage="AWSCURRENT"
        )
        self.assertEqual(materialize.call_args.args[:2], (b'{"fixture":"opaque"}', PACKAGE))

    def test_refuses_wrong_version_stage_binary_or_exception_without_retry(self):
        for changed in (
            {"VersionId": "d" * 32},
            {"VersionStages": ["AWSPREVIOUS"]},
            {"VersionStages": "not-AWSCURRENT"},
            {"VersionStages": ["AWSCURRENT-evil"]},
            {"VersionStages": None},
            {"VersionStages": [1, "AWSCURRENT"]},
            {"SecretBinary": b"fixture"},
            {"SecretString": None},
        ):
            with self.subTest(changed=changed):
                client = Mock()
                client.get_secret_value.return_value = dict(
                    self.client.get_secret_value.return_value, **changed
                )
                with self.assertRaisesRegex(ValueError, "Pinned worker package unavailable"):
                    read_and_materialize(client, self.binding, object(), clock=lambda: NOW)
                client.get_secret_value.assert_called_once()
        client = Mock()
        client.get_secret_value.side_effect = RuntimeError("sensitive fixture")
        with self.assertRaisesRegex(ValueError, "Pinned worker package unavailable") as error:
            read_and_materialize(client, self.binding, object(), clock=lambda: NOW)
        self.assertNotIn("sensitive fixture", str(error.exception))

    def test_proxy_certificate_pin_is_exact(self):
        tls = Mock()
        tls.getpeercert.return_value = b"synthetic proxy DER"
        import hashlib

        pin = hashlib.sha256(b"synthetic proxy DER").hexdigest()
        self.assertTrue(verify_proxy_pin(tls, pin))
        with self.assertRaisesRegex(ValueError, "pin mismatch"):
            verify_proxy_pin(tls, "0" * 64)

    def test_connect_uses_descriptor_hostname_and_closes_on_pin_failure(self):
        tls = Mock()
        tls.getpeercert.return_value = b"wrong synthetic proxy DER"
        writer = Mock()
        writer.get_extra_info.return_value = tls
        writer.close = Mock()
        writer.wait_closed = AsyncMock()
        open_connection = AsyncMock(return_value=(Mock(), writer))
        with patch(
            "asyncio.open_connection", new=open_connection
        ), patch(
            "intelligence.research_worker_aws_bootstrap.client_context",
            return_value=(object(), PACKAGE["peer"]),
        ):
            import asyncio

            with self.assertRaisesRegex(ValueError, "pin mismatch"):
                asyncio.run(
                    open_proxy_connection(
                        PACKAGE["peer"], 8443, "/run/worker", PACKAGE, clock=lambda: NOW
                    )
                )
        open_connection.assert_awaited_once()
        self.assertEqual(open_connection.call_args.kwargs["server_hostname"], PACKAGE["peer"])
        writer.close.assert_called_once()
        writer.wait_closed.assert_awaited_once()

    def test_runtime_entrypoint_bootstraps_exact_package_before_worker(self):
        env={
            "BAKATA_WORKER_PACKAGE_ENABLED":"true",
            "BAKATA_WORKER_PACKAGE_ACCOUNT":"123456789012",
            "BAKATA_WORKER_PACKAGE_ARN":ARN,
            "BAKATA_WORKER_PACKAGE_VERSION":VERSION,
            "BAKATA_WORKER_PACKAGE_DESCRIPTOR":json.dumps(PACKAGE),
            "BAKATA_WORKER_PACKAGE_ROOT":"/run/bakata-worker-pki",
            "BAKATA_RESEARCH_RUN":PACKAGE["run"],
            "BAKATA_RESEARCH_UNTIL":str(PACKAGE["until"]),
        }
        with patch.dict(os.environ,env,clear=True), \
             patch("intelligence.research_worker_aws_bootstrap.secrets_manager_client",
                   return_value=self.client), \
             patch("intelligence.research_worker_aws_bootstrap.read_and_materialize") as materialize, \
             patch("intelligence.research_worker_aws_bootstrap.client_context",
                   return_value=(object(),PACKAGE["peer"])) as context, \
             patch("intelligence.research_worker.main") as worker_main:
            from intelligence.research_worker_aws_bootstrap import run_from_environment
            run_from_environment()
            self.assertEqual(os.environ["BAKATA_WORKER_MTLS_ENABLED"],"1")
            self.assertEqual(os.environ["BAKATA_WORKER_PROXY_HOST"],PACKAGE["peer"])
            self.assertEqual(os.environ["BAKATA_WORKER_PROXY_PIN"],PACKAGE["leaf_sha256"])
        materialize.assert_called_once()
        context.assert_called_once()
        worker_main.assert_called_once()


if __name__ == "__main__":
    unittest.main()
