import hashlib
import io
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "infra/ops-control"))

import ssh_deploy_receipt as receipt  # noqa: E402

SHA = "1" * 40
OTHER = "2" * 40
CID = "3" * 64
DIGEST = "4" * 64
RELEASE = SHA + "-" + DIGEST


class FakeS3:
    def __init__(self):
        self.objects = {}
        self.puts = []

    def put_object(self, **kwargs):
        self.puts.append(kwargs)
        if kwargs["Key"] in self.objects:
            raise RuntimeError("precondition failed")
        version = "v%d" % (len(self.objects) + 1)
        self.objects[kwargs["Key"]] = {"Body": kwargs["Body"], "VersionId": version}
        return {"VersionId": version}

    def get_object(self, **kwargs):
        row = self.objects[kwargs["Key"]]
        if kwargs.get("VersionId") not in (None, row["VersionId"]):
            raise RuntimeError("no such version")
        return {"Body": io.BytesIO(row["Body"]), "VersionId": row["VersionId"]}


class SshDeployReceiptTests(unittest.TestCase):
    def fields(self, **changes):
        values = dict(
            sha=SHA, correlation_id=CID, release=RELEASE,
            result={"state": "succeeded", "verification_scope": "runtime-callback"},
            executor_receipt_sha256=DIGEST,
            host={"hostname": "ip-172-26-7-217", "ssh_connection": "10.0.0.1 50000 10.0.0.2 22"},
            observed_at="2026-12-21T21:00:00+00:00",
            github={"repository": "donardi-1997/bakata",
                    "workflow_ref": "donardi-1997/bakata/.github/workflows/deploy-release-ssh.yml@refs/heads/main",
                    "run_id": 1, "run_attempt": 1, "artifact_id": 2,
                    "github_digest": "sha256:" + DIGEST})
        values.update(changes)
        return values

    def test_build_and_validate_round_trip(self):
        row = receipt.build(**self.fields())
        self.assertEqual(receipt.validate(json.loads(receipt.canonical(row))), row)
        self.assertEqual(row["release_digest"], DIGEST)
        self.assertEqual(receipt.key(CID),
                         "observability/releases/production/ssh-receipts/" + CID + ".json")

    def test_github_provenance_is_optional_but_never_partial(self):
        self.assertIsNone(receipt.build(**self.fields(github=None))["github"])
        for change in ({"github": {"repository": "a/b"}},
                       {"github": dict(self.fields()["github"], run_id=0)},
                       {"github": dict(self.fields()["github"], github_digest="sha256:short")}):
            with self.subTest(change=change):
                with self.assertRaises(receipt.Refused):
                    receipt.build(**self.fields(**change))

    def test_a_release_of_another_commit_is_refused(self):
        with self.assertRaisesRegex(receipt.Refused, "invalid-release"):
            receipt.build(**self.fields(release=OTHER + "-" + DIGEST))

    def test_an_unexpected_result_state_is_refused(self):
        with self.assertRaisesRegex(receipt.Refused, "invalid-result"):
            receipt.build(**self.fields(result={"state": "ok", "verification_scope": "x"}))

    def test_publish_is_create_only(self):
        client, row = FakeS3(), receipt.build(**self.fields())
        first = receipt.publish(client, row, bucket="b", owner="765761474007")
        self.assertEqual(first["state"], "published")
        self.assertEqual(client.puts[0]["IfNoneMatch"], "*")
        self.assertEqual(client.puts[0]["Body"], receipt.canonical(row))
        with self.assertRaisesRegex(receipt.Refused, "reconciliation-required"):
            receipt.publish(client, row, bucket="b", owner="765761474007")

    def test_read_requires_the_exact_version_and_digest(self):
        client, row = FakeS3(), receipt.build(**self.fields())
        published = receipt.publish(client, row, bucket="b", owner="765761474007")
        read = receipt.read(client, correlation_id=CID, version_id=published["version_id"],
                            receipt_sha256=published["receipt_sha256"],
                            bucket="b", owner="765761474007")
        self.assertEqual(read, row)
        with self.assertRaisesRegex(receipt.Refused, "receipt-digest-mismatch"):
            receipt.read(client, correlation_id=CID, version_id=published["version_id"],
                         receipt_sha256="5" * 64, bucket="b", owner="765761474007")
        with self.assertRaisesRegex(receipt.Refused, "receipt-read-failed"):
            receipt.read(client, correlation_id=CID, version_id="v9",
                         receipt_sha256=published["receipt_sha256"],
                         bucket="b", owner="765761474007")

    def test_a_structurally_tampered_receipt_is_refused(self):
        # Content integrity comes from the pinned version and digest at read
        # time; validate() rejects anything that is not a well-formed receipt.
        row = receipt.build(**self.fields())
        row["result"]["state"] = "ok"
        with self.assertRaises(receipt.Refused):
            receipt.validate(row)
        row = receipt.build(**self.fields())
        row["extra"] = True
        with self.assertRaises(receipt.Refused):
            receipt.validate(row)


if __name__ == "__main__":
    unittest.main()
