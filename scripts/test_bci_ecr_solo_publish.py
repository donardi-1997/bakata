import copy
from datetime import datetime, timedelta, timezone
import json
import tempfile
import hashlib
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import ecr_solo_publish as p
import ecr_solo_preflight as pre

AT = datetime(2026, 12, 11, 16, 0, tzinfo=timezone.utc)
OPERATOR = f"arn:aws:iam::{pre.ACCOUNT}:role/aws-reserved/sso.amazonaws.com/us-east-2/AWSReservedSSO_Operator_0123456789abcdef"
IDENTITY = {"Account": pre.ACCOUNT, "Arn": f"arn:aws:sts::{pre.ACCOUNT}:assumed-role/AWSReservedSSO_Operator_0123456789abcdef/session",
            "UserId": "AROAEXAMPLE:session"}
H = "a"*64
NONCE = "b"*32


def receipt():
    return {"status": "solo-preflight-verified-not-authorized", "publication_authorized": False,
            "deployment_authorized": False, "account": pre.ACCOUNT, "region": pre.REGION,
            "publisher_role_arn": pre.ROLE_ARN, "source_ref": pre.REF, "workflow": pre.WORKFLOW,
            "repository": pre.REPOSITORY, "source_commit": "c"*40, "run_id": "123", "run_attempt": "1",
            "release_index_sha256": "d"*64, "images": {t: {} for t in pre.TARGETS}, "artifacts": {"a": {"id": 1}}}


class SoloPublishTests(unittest.TestCase):
    def approval(self):
        return p.approval_for(receipt(), H, IDENTITY, OPERATOR, AT, NONCE)

    def test_approval_exact_and_non_deployable(self):
        a = self.approval()
        self.assertFalse(a["deployment_authorized"])
        self.assertTrue(a["unsigned_candidates_only"])
        self.assertEqual(set(a["targets"]), pre.TARGETS)
        p.validate_approval(a, receipt(), H, IDENTITY, OPERATOR, AT)

    def test_changed_evidence_expiry_and_identity_block(self):
        a = self.approval()
        for key in ("source_commit", "run_id", "run_attempt", "release_index_sha256", "artifacts"):
            changed = receipt()
            changed[key] = {"b": {"id": 2}} if key == "artifacts" else "e"*64
            with self.subTest(key=key), self.assertRaises(ValueError):
                p.validate_approval(a, changed, H, IDENTITY, OPERATOR, AT)
        for t in (AT - timedelta(seconds=1), AT + timedelta(hours=1)):
            with self.assertRaises(ValueError):
                p.validate_approval(a, receipt(), H, IDENTITY, OPERATOR, t)
        with self.assertRaises(ValueError):
            p.validate_approval(a, receipt(), "e"*64, IDENTITY, OPERATOR, AT)
        with self.assertRaises(ValueError):
            p.validate_approval(a, receipt(), H, dict(IDENTITY, UserId="AROAOTHER:session"), OPERATOR, AT)

    def test_changed_approval_is_rejected(self):
        for key, value in (("deployment_authorized", True), ("expires_at", p.stamp(AT+timedelta(days=1))),
                           ("targets", []), ("publisher_role_arn", OPERATOR)):
            a = self.approval()
            a[key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                p.validate_approval(a, receipt(), H, IDENTITY, OPERATOR, AT)

    def test_only_exact_federated_role(self):
        self.assertEqual(p.validate_source_identity(IDENTITY, OPERATOR), IDENTITY)
        for arn in (f"arn:aws:iam::{pre.ACCOUNT}:user/Operator",
                    f"arn:aws:iam::{pre.ACCOUNT}:root", pre.ROLE_ARN, OPERATOR+"2"):
            with self.assertRaises(ValueError):
                p.validate_source_identity(IDENTITY, arn)
        with self.assertRaises(ValueError):
            p.validate_source_identity(dict(IDENTITY, Arn=OPERATOR), OPERATOR)

    def test_session_binding_and_expiration(self):
        a = self.approval()
        arn = f"arn:aws:sts::{pre.ACCOUNT}:assumed-role/{pre.ROLE_NAME}/bakata-ecr-{NONCE}"
        data = {"AssumedRoleUser": {"Arn": arn},
                "Credentials": {"Expiration": p.stamp(AT+timedelta(hours=1)),
                                "AccessKeyId": "fake", "SecretAccessKey": "fake", "SessionToken": "fake"}}
        env, actual, expires = p.session_env(data, a, AT)
        self.assertEqual(actual, arn)
        self.assertEqual(expires, AT+timedelta(hours=1))
        self.assertEqual(env["AWS_SESSION_TOKEN"], "fake")
        changed = copy.deepcopy(data)
        changed["AssumedRoleUser"]["Arn"] = IDENTITY["Arn"]
        with self.assertRaises(ValueError):
            p.session_env(changed, a, AT)
        changed = copy.deepcopy(data)
        changed["Credentials"]["Expiration"] = p.stamp(AT+timedelta(hours=2))
        with self.assertRaises(ValueError):
            p.session_env(changed, a, AT)

    def test_repository_must_be_exact_immutable_and_scanned(self):
        target = "mariadb"
        name = "bakata/runtime/" + target
        row = {"registryId": pre.ACCOUNT, "repositoryName": name,
               "repositoryArn": f"arn:aws:ecr:{pre.REGION}:{pre.ACCOUNT}:repository/{name}",
               "repositoryUri": f"{p.REGISTRY}/{name}", "imageTagMutability": "IMMUTABLE",
               "encryptionConfiguration": {"encryptionType": "AES256"},
               "imageScanningConfiguration": {"scanOnPush": True}}
        p.verify_repositories({"repositories": [row]}, target)
        for field, value in (("imageTagMutability", "MUTABLE"), ("registryId", "other"),
                             ("imageScanningConfiguration", {}), ("repositoryName", "other")):
            with self.assertRaises(ValueError):
                p.verify_repositories({"repositories": [dict(row, **{field: value})]}, target)

    def test_any_local_scan_failure_prevents_role_assumption(self):
        r = receipt()
        for target in pre.TARGETS:
            r["images"][target] = {"artifact": target, "archive_sha256": H, "image_id": "sha256:" + H}
        a = p.approval_for(r, H, IDENTITY, OPERATOR, AT, NONCE)
        for index in (0, 6, 12):
            tools = Mock()
            tools.scan.side_effect = [None] * index + [ValueError("strict scan failed")]
            with patch.object(p, "now", return_value=AT), patch.object(p, "read", return_value={"tag": "candidate"}), \
                    patch.object(p, "sha256", return_value=H), patch.object(p, "refresh") as refresh, \
                    patch.object(p, "aws_command") as aws:
                with self.assertRaisesRegex(ValueError, "strict scan failed"):
                    p.scan_then_assume(tools, Path("root"), Path("out"), r, H, a, Path("approval"),
                                       H, "profile", OPERATOR)
                self.assertEqual(tools.scan.call_count, index + 1)
                refresh.assert_not_called()
                aws.assert_not_called()

    def test_mocked_publication_and_partial_remote_scan_failure(self):
        # Exercise the real executor orchestration without AWS, Docker,
        # scanner downloads, external credentials or actual publication.
        for fail_remote in (False, True):
            with self.subTest(fail_remote=fail_remote), tempfile.TemporaryDirectory() as temp:
                work = Path(temp)
                r = receipt()
                image_id = "sha256:" + H
                for target in pre.TARGETS:
                    r["images"][target] = {"image_id": image_id, "archive_sha256": H, "artifact": target}
                a = p.approval_for(r, H, IDENTITY, OPERATOR, AT, NONCE)
                approval_path = work / "approval.json"
                pre.write_new(approval_path, a)
                approval_hash = p.sha256(approval_path)
                arn = f"arn:aws:sts::{pre.ACCOUNT}:assumed-role/{pre.ROLE_NAME}/bakata-ecr-{NONCE}"
                tools = Mock()
                tools.config = work / "config"
                tools.env = {}
                def scan(image, source, directory, expected):
                    self.assertEqual(source, "remote")
                    if fail_remote:
                        raise ValueError("remote scan failed")
                    return {"vulnerabilities_sha256": H, "sbom_sha256": H}
                tools.scan.side_effect = scan
                def scanned(*args):
                    # Local scans are separately covered by scan_then_assume tests.
                    for target in pre.TARGETS:
                        (work / ("publication-" + NONCE) / target / "local").mkdir(parents=True)
                    return {"AWS_SESSION_TOKEN": "mock"}, arn, AT + timedelta(hours=1)
                pushed = set()
                tag = p.candidate_tag(r)
                media = "application/vnd.oci.image.manifest.v1+json"
                manifest = json.dumps({"schemaVersion": 2, "mediaType": media,
                                       "config": {"digest": image_id}, "layers": [{"digest": image_id}]})
                digest = "sha256:" + hashlib.sha256(manifest.encode()).hexdigest()
                def aws(args, env, cwd, profile=None, raw=False):
                    if args[:2] == ("sts", "get-caller-identity"):
                        return IDENTITY if profile else {"Account": pre.ACCOUNT, "Arn": arn}
                    if args[:2] == ("ecr", "describe-repositories"):
                        name = args[-1]
                        return {"repositories": [{"registryId": pre.ACCOUNT, "repositoryName": name,
                            "repositoryArn": f"arn:aws:ecr:{pre.REGION}:{pre.ACCOUNT}:repository/{name}",
                            "repositoryUri": f"{p.REGISTRY}/{name}", "imageTagMutability": "IMMUTABLE",
                            "encryptionConfiguration": {"encryptionType": "AES256"},
                            "imageScanningConfiguration": {"scanOnPush": True}}]}
                    if args[:2] == ("ecr", "get-login-password"):
                        return "mock-password"
                    if args[:2] == ("ecr", "batch-get-image"):
                        name = args[args.index("--repository-name") + 1]
                        key, value = args[args.index("--image-ids") + 1].split("=", 1)
                        if name not in pushed:
                            self.assertEqual(key, "imageTag")
                            return {"images": [], "failures": [{"failureCode": "ImageNotFound",
                                                                 "imageId": {key: value}}]}
                        return {"images": [{"registryId": pre.ACCOUNT, "repositoryName": name,
                                           "imageId": {"imageTag": tag, "imageDigest": digest},
                                           "imageManifest": manifest, "imageManifestMediaType": media}], "failures": []}
                    self.fail("unexpected mock AWS operation")
                def push(args, **kwargs):
                    self.assertEqual(args[-2], "push")
                    name = args[-1].split(p.REGISTRY + "/", 1)[1].rsplit(":", 1)[0]
                    self.assertNotIn(name, pushed)
                    pushed.add(name)
                with patch.object(p, "now", return_value=AT), patch.object(p, "require_local"), \
                        patch.object(p, "require_outside_checkout"), patch.object(p, "reverify", return_value=(r, H)), \
                        patch.object(p, "aws_command", side_effect=aws), patch.object(p, "LocalTools", return_value=tools), \
                        patch.object(p, "scan_then_assume", side_effect=scanned), patch.object(p, "run_command", side_effect=push), \
                        patch.object(p.sys.stdin, "isatty", return_value=True), \
                        patch("builtins.input", return_value="PUBLISH " + approval_hash):
                    if fail_remote:
                        with self.assertRaisesRegex(ValueError, "remote scan failed"):
                            p.execute(work, "profile", OPERATOR, approval_path, approval_hash)
                    else:
                        p.execute(work, "profile", OPERATOR, approval_path, approval_hash)
                out = work / ("publication-" + NONCE)
                self.assertEqual(len(pushed), 1 if fail_remote else len(pre.TARGETS))
                self.assertEqual(len(list(out.glob("*/push-intent.json"))), len(pushed))
                self.assertEqual(len(list(out.glob("*/digest-observed.json"))), len(pushed))
                self.assertEqual((out / "publication.json").exists(), not fail_remote)
                if not fail_remote:
                    row = p.read(out / "publication.json")
                    self.assertFalse(row["deployment_authorized"])
                    self.assertFalse(row["signature_verified"])
                    self.assertEqual(set(row["images"]), pre.TARGETS)
                tools.docker.assert_any_call("logout", p.REGISTRY)

    def test_ambient_credentials_are_not_used(self):
        with patch.dict(p.os.environ, {"AWS_ACCESS_KEY_ID": "ambient", "AWS_SESSION_TOKEN": "ambient",
                                      "AWS_ENDPOINT_URL": "http://localhost", "AWS_PROFILE": "other"}):
            env = p.source_env()
        for key in ("AWS_ACCESS_KEY_ID", "AWS_SESSION_TOKEN", "AWS_ENDPOINT_URL", "AWS_PROFILE"):
            self.assertNotIn(key, env)


if __name__ == "__main__":
    unittest.main()
