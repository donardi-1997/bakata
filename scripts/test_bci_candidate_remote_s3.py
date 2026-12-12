"""Offline transport contract tests, using synthetic data and mock SDK clients."""
import io
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
import unittest

import candidate_remote_s3 as remote

CREDENTIALS = object()


def fixture():
    files = {"database.sql.gz": b"synthetic database", "wordpress.tar.gz": b"synthetic wordpress"}
    files["receipt.json"] = remote.canonical({
        "schema": "bakata-candidate-backup-v1", "candidate": "bakata-prod-2gb",
        "isolated": True, "production_activated": False, "source_commit": "a" * 40,
        "runtime_digest": "b" * 64, "files": {x: remote.sha(files[x]) for x in remote.FILES[:2]},
    })
    files["restore-drill-receipt.json"] = remote.canonical({
        "schema": "bakata-candidate-backup-restore-v1", "candidate": "bakata-prod-2gb",
        "status": "verified-disposable-restore", "network": "none",
        "production_activated": False, "deployment_authorized": False,
        "backup_receipt_sha256": remote.sha(files["receipt.json"]),
        "restored_file_count": 100, "restored_table_count": 72,
    })
    return files


class STS:
    def __init__(self, role):
        self.role = role
        self.meta = SimpleNamespace(config=SimpleNamespace(region_name="us-east-1"),
                                    endpoint_url="https://sts.us-east-1.amazonaws.com")
        self._endpoint = SimpleNamespace(http_session=SimpleNamespace(_verify=True))
        self._request_signer = SimpleNamespace(_credentials=CREDENTIALS)

    def get_caller_identity(self):
        return {"Account": remote.ACCOUNT,
                "Arn": f"arn:aws:sts::{remote.ACCOUNT}:assumed-role/{self.role}/fixture"}


class Model:
    def operation_model(self, name):
        assert name == "PutObject"
        return SimpleNamespace(input_shape=SimpleNamespace(members={"IfNoneMatch": {}, "ChecksumSHA256": {}}))


class S3:
    def __init__(self):
        self.meta = SimpleNamespace(config=SimpleNamespace(region_name="us-east-1",
                                                           retries={"total_max_attempts": 1}),
                                    service_model=Model(), endpoint_url="https://s3.amazonaws.com")
        self._endpoint = SimpleNamespace(http_session=SimpleNamespace(_verify=True))
        self._request_signer = SimpleNamespace(_credentials=CREDENTIALS)
        self.objects = {}
        self.calls = []
        self.fail_name = None
        self.corrupt_checksum = False

    def put_object(self, **args):
        self.calls.append(("put", args["Key"]))
        assert args["Bucket"] == remote.BUCKET and args["ExpectedBucketOwner"] == remote.ACCOUNT
        assert args["IfNoneMatch"] == "*" and args["ServerSideEncryption"] == "AES256"
        assert args["ChecksumSHA256"] == remote.checksum(args["Body"])
        if args["Key"] in self.objects:
            raise RuntimeError("precondition failed")
        version = "fixture-v" + str(len(self.objects) + 1)
        self.objects[args["Key"]] = (version, args["Body"])
        if args["Key"].endswith(self.fail_name or "\0"):
            raise TimeoutError("uncertain")
        return {"VersionId": version, "ChecksumSHA256": ("invalid" if self.corrupt_checksum else remote.checksum(args["Body"])),
                "ServerSideEncryption": "AES256"}

    def get_object(self, **args):
        self.calls.append(("get", args["Key"]))
        assert args["Bucket"] == remote.BUCKET and args["ExpectedBucketOwner"] == remote.ACCOUNT
        assert args["ChecksumMode"] == "ENABLED"
        version, body = self.objects[args["Key"]]
        if version != args["VersionId"]:
            raise ValueError("version mismatch")
        return {"VersionId": version, "ContentLength": len(body), "Body": io.BytesIO(body),
                "ChecksumSHA256": remote.checksum(body), "ServerSideEncryption": "AES256"}


class RemoteS3Tests(unittest.TestCase):
    def setUp(self):
        self.client = S3()
        self.publisher = STS("BakataCandidateBackupPublisher")
        self.reader = STS("BakataCandidateBackupRestore")
        self.events = []

    def journal(self, state, data):
        self.events.append((state, data))

    def test_publish_and_read_exact_versions(self):
        files = fixture()
        pin = remote.publish(self.client, self.publisher, files, self.journal)
        self.assertEqual([key for _, key in self.client.calls],
                         [remote.PREFIX + x for x in (*remote.FILES, remote.FINAL)])
        self.assertEqual(self.events[-1][0], "complete")
        self.assertEqual(remote.fetch_verified(self.client, self.reader, pin), files)
        self.assertFalse(remote.reconcile_version(self.client, self.reader, remote.FINAL, pin)["publication_resumed"])

    def test_identity_sdk_and_bad_local_receipt_denied_before_writes(self):
        with self.assertRaises(PermissionError):
            remote.publish(self.client, self.reader, fixture(), self.journal)
        self.client._request_signer._credentials = object()
        with self.assertRaises(PermissionError):
            remote.publish(self.client, self.publisher, fixture(), self.journal)
        self.client._request_signer._credentials = CREDENTIALS
        self.client.meta.config.retries = {"total_max_attempts": 2}
        with self.assertRaises(ValueError):
            remote.publish(self.client, self.publisher, fixture(), self.journal)
        self.client.meta.config.retries = {"total_max_attempts": 1}
        self.client._endpoint.http_session._verify = False
        with self.assertRaises(ValueError):
            remote.publish(self.client, self.publisher, fixture(), self.journal)
        self.client._endpoint.http_session._verify = True
        self.client.meta.endpoint_url = "https://untrusted.invalid"
        with self.assertRaises(ValueError):
            remote.publish(self.client, self.publisher, fixture(), self.journal)
        self.client.meta.endpoint_url = "https://s3.amazonaws.com"
        files = fixture()
        files["database.sql.gz"] = b"tampered"
        with self.assertRaises(ValueError):
            remote.publish(self.client, self.publisher, files, self.journal)
        self.assertEqual(self.client.calls, [])

    def test_uncertain_put_stops_and_preserves_inflight(self):
        self.client.fail_name = remote.FILES[1]
        with self.assertRaises(remote.UncertainPublication):
            remote.publish(self.client, self.publisher, fixture(), self.journal)
        self.assertEqual(self.events[-1][0], "inflight")
        self.assertEqual(len(self.client.calls), 2)
        self.assertNotIn(remote.PREFIX + remote.FINAL, self.client.objects)

    def test_missing_checksum_stops_without_final_receipt(self):
        self.client.corrupt_checksum = True
        with self.assertRaises(remote.UncertainPublication):
            remote.publish(self.client, self.publisher, fixture(), self.journal)
        self.assertEqual(len(self.client.calls), 1)
        self.assertEqual(self.events[-1][0], "inflight")
        self.assertNotIn(remote.PREFIX + remote.FINAL, self.client.objects)

    def test_bad_pin_wrong_role_and_tampered_content_fail(self):
        pin = remote.publish(self.client, self.publisher, fixture(), self.journal)
        with self.assertRaises(PermissionError):
            remote.fetch_verified(self.client, self.publisher, pin)
        with self.assertRaises(ValueError):
            remote.fetch_verified(self.client, self.reader, dict(pin, sha256="0" * 64))
        key = remote.PREFIX + remote.FILES[0]
        version, data = self.client.objects[key]
        self.client.objects[key] = (version, data + b"tamper")
        with self.assertRaises(ValueError):
            remote.fetch_verified(self.client, self.reader, pin)

    @unittest.skipUnless(importlib.util.find_spec("boto3"), "boto3 not installed")
    def test_official_sdk_conditional_put_stubber(self):
        import boto3
        from botocore.config import Config
        from botocore.stub import Stubber

        session = boto3.session.Session(region_name="us-east-1", aws_access_key_id="fixture-key",
                                        aws_secret_access_key="fixture-secret")
        client = session.client("s3", config=Config(retries={"total_max_attempts": 1}))
        sts = session.client("sts", config=Config(retries={"total_max_attempts": 1}))
        remote.client_pair(client, sts)
        other = boto3.session.Session(region_name="us-east-1", aws_access_key_id="other-key",
                                      aws_secret_access_key="other-secret").client("sts")
        with self.assertRaises(PermissionError):
            remote.client_pair(client, other)
        members = client.meta.service_model.operation_model("PutObject").input_shape.members
        if not {"IfNoneMatch", "ChecksumSHA256"} <= set(members):
            with self.assertRaisesRegex(ValueError, "SDK lacks conditional checksum support"):
                remote.sdk_contract(client)
            return
        remote.sdk_contract(client)
        body = b"synthetic fixture"
        with Stubber(client) as stub:
            stub.add_response("put_object",
                              {"VersionId": "fixture-version", "ChecksumSHA256": remote.checksum(body),
                               "ServerSideEncryption": "AES256"},
                              {"Bucket": remote.BUCKET, "Key": remote.PREFIX + remote.FILES[0],
                               "Body": body, "ExpectedBucketOwner": remote.ACCOUNT,
                               "IfNoneMatch": "*", "ServerSideEncryption": "AES256",
                               "ChecksumSHA256": remote.checksum(body)})
            result = remote.put(client, remote.FILES[0], body)
            self.assertEqual(result["version"], "fixture-version")

    def test_host_gate_stays_origin_only_for_publication(self):
        source = Path(remote.__file__).read_text(encoding="utf-8")
        gate = source.split("def require_candidate_host", 1)[1].split("def ", 1)[0]
        self.assertIn("ORIGIN.hostname", gate)
        self.assertNotIn("BY_HOSTNAME", gate)

    def test_restore_receipt_binds_backup_source_and_origin_name(self):
        files = fixture()
        v2 = {"schema": "bakata-candidate-backup-restore-v2",
              "status": "verified-disposable-restore", "network": "none",
              "production_activated": False, "deployment_authorized": False,
              "backup_receipt_sha256": remote.sha(files["receipt.json"]),
              "restored_file_count": 100, "restored_table_count": 72}
        good = dict(v2, source_candidate="bakata-prod-2gb",
                    restore_candidate="bakata-prod-2gb", restore_hostname="ip-172-26-0-229")
        files["restore-drill-receipt.json"] = remote.canonical(good)
        self.assertEqual(remote.validate_local(files), ("a" * 40, "b" * 64))
        for broken in (dict(good, restore_candidate="bakata-prod-4gb",
                            restore_hostname="ip-172-26-7-217"),
                       dict(good, source_candidate="bakata-prod-4gb")):
            files["restore-drill-receipt.json"] = remote.canonical(broken)
            with self.assertRaises(ValueError):
                remote.validate_local(files)

    @unittest.skipUnless(importlib.util.find_spec("fcntl"), "POSIX restore only")
    def test_restore_rejects_unpinned_fixture_before_host_or_docker(self):
        files = fixture()
        with self.assertRaises(ValueError):
            remote.restore_isolated(files, {"version": "fixture-v1", "sha256": "a" * 64, "bytes": 12})


if __name__ == "__main__":
    unittest.main()
