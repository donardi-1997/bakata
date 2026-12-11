"""Synthetic offline checks for mirror manifest planning."""
import json
from pathlib import Path
import unittest
from unittest.mock import Mock

import ecr_ci_mirror_plan as p


def raw(obj):
    return json.dumps(obj, separators=(",", ":")).encode()


def desc(payload):
    return dict(digest=p.digest(payload), size=len(payload))


class MirrorPlanTests(unittest.TestCase):
    def fixture(self, arch="amd64", duplicate=False):
        cfg = raw(dict(os="linux", architecture=arch))
        leaf = raw(dict(schemaVersion=2, mediaType=sorted(p.MANIFEST)[0],
                        config=desc(cfg), layers=[desc(b"layer")]))
        child = {**desc(leaf), "platform": dict(os="linux", architecture="amd64")}
        top = raw(dict(schemaVersion=2, mediaType=sorted(p.INDEX)[0],
                       manifests=[child, child] if duplicate else [child]))
        fetch = Mock(side_effect=[top, leaf, cfg])
        return top, leaf, cfg, fetch

    def test_resolve_verified_child(self):
        top, leaf, cfg, fetch = self.fixture()
        r = p.resolve("buildkit", "moby/buildkit", p.digest(top), fetch)
        self.assertEqual(r["platform_manifest"], p.digest(leaf))
        self.assertEqual(r["config"], desc(cfg))
        self.assertEqual(r["destination"], p.REGISTRY + "/buildkit@" + p.digest(leaf))
        self.assertEqual(fetch.call_count, 3)

    def test_single_manifest(self):
        _, leaf, cfg, _ = self.fixture()
        r = p.resolve("buildkit", "moby/buildkit", p.digest(leaf),
                      Mock(side_effect=[leaf, cfg]))
        self.assertEqual(r["platform_manifest"], p.digest(leaf))

    def test_bad_source_refused_before_io(self):
        fetch = Mock()
        with self.assertRaises(ValueError):
            p.resolve("php", "library/php", "sha256:" + "0" * 64, fetch)
        fetch.assert_not_called()

    def test_changed_manifest_rejected(self):
        top, _, _, fetch = self.fixture()
        with self.assertRaisesRegex(ValueError, "digest mismatch"):
            p.resolve("buildkit", "moby/buildkit", "sha256:" + "0" * 64, fetch)

    def test_ambiguous_platform(self):
        top, _, _, fetch = self.fixture(duplicate=True)
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            p.resolve("buildkit", "moby/buildkit", p.digest(top), fetch)

    def test_wrong_config_platform(self):
        top, _, _, fetch = self.fixture(arch="arm64")
        with self.assertRaisesRegex(ValueError, "platform mismatch"):
            p.resolve("buildkit", "moby/buildkit", p.digest(top), fetch)

    def test_external_blob_rejected(self):
        with self.assertRaisesRegex(ValueError, "external"):
            p.descriptor({**desc(b"x"), "urls": ["https://example.invalid/x"]})

    def test_fixed_pins_and_namespaces(self):
        self.assertEqual(len(p.INPUTS), 5)
        self.assertEqual(p.REGISTRY.split("/")[-1], "ci-mirror")


class MirrorAccessTests(unittest.TestCase):
    def test_exact_role_and_repository_scope(self):
        root = Path(__file__).resolve().parents[1]
        template = json.loads((root / "infra/ecr/ci-mirror-publisher-access.json").read_text())
        self.assertEqual(set(template["Resources"]), {"CiMirrorPublisher"})
        resource = template["Resources"]["CiMirrorPublisher"]
        self.assertEqual(resource["Type"], "AWS::IAM::Role")
        role = resource["Properties"]
        self.assertEqual(role["RoleName"], "BakataEcrCiMirrorPublisher")
        trust = role["AssumeRolePolicyDocument"]["Statement"]
        self.assertEqual(len(trust), 1)
        self.assertEqual(trust[0]["Principal"], {"AWS": {"Ref": "TrustedOperatorRoleArn"}})
        self.assertEqual(trust[0]["Action"], "sts:AssumeRole")
        self.assertEqual(trust[0]["Condition"]["StringEquals"]["aws:userid"],
                         {"Ref": "TrustedOperatorUserId"})
        self.assertTrue(all("Default" not in v for v in template["Parameters"].values()))
        self.assertEqual(len(role["Policies"]), 1)
        stmts = {s["Sid"]: s for s in role["Policies"][0]["PolicyDocument"]["Statement"]}
        expected = {"arn:aws:ecr:us-east-1:765761474007:repository/bakata/ci-mirror/" + x
                    for x in ("wordpress", "mariadb", "php", "python", "buildkit")}
        allow = stmts["CiMirrorRepositories"]
        self.assertEqual(set(allow["Resource"]), expected)
        self.assertEqual(allow["Effect"], "Allow")
        self.assertEqual(set(allow["Action"]), {
            "ecr:BatchCheckLayerAvailability", "ecr:BatchGetImage",
            "ecr:GetDownloadUrlForLayer", "ecr:DescribeImages",
            "ecr:DescribeRepositories", "ecr:InitiateLayerUpload",
            "ecr:UploadLayerPart", "ecr:CompleteLayerUpload", "ecr:PutImage"})
        deny = stmts["DenyOtherRepositories"]
        self.assertEqual(deny["Effect"], "Deny")
        self.assertEqual(set(deny["NotResource"]), expected)
        self.assertEqual(set(deny["Action"]), set(allow["Action"]))
        unrelated = stmts["DenyUnrelatedActions"]
        self.assertEqual(unrelated["Effect"], "Deny")
        self.assertEqual(set(unrelated["NotAction"]),
                         set(allow["Action"]) | {"ecr:GetAuthorizationToken", "sts:GetCallerIdentity"})
        self.assertEqual(stmts["DenyOtherEcrRegions"]["Condition"],
                         {"StringNotEquals": {"aws:RequestedRegion": "us-east-1"}})

    def test_inspection_uses_anonymous_tls_and_exact_reference(self):
        from unittest.mock import patch
        source = "docker.io/library/php@sha256:" + "a" * 64
        with patch.object(p.subprocess, "check_output", return_value=b"raw") as command:
            self.assertEqual(p.inspect(source, config=True), b"raw")
            command.assert_called_once_with(
                ["skopeo", "--override-os", "linux", "--override-arch", "amd64",
                 "inspect", "--tls-verify=true", "--no-creds", "--raw", "--config",
                 "docker://" + source], timeout=120)


class MirrorObservationTests(unittest.TestCase):
    def test_discovery_is_not_approval(self):
        import ecr_ci_mirror_observe as observer
        from unittest.mock import patch
        raw_manifest = raw(dict(schemaVersion=2, mediaType=sorted(p.INDEX)[0]))
        fetch = Mock(return_value=raw_manifest)
        with patch.object(p, "resolve", side_effect=lambda name, *a, **kw: {"name": name}) as resolve:
            result = observer.collect("b" * 40, fetch)
        fetch.assert_called_once_with("docker.io/moby/buildkit:buildx-stable-1")
        self.assertEqual(result["observed_buildkit_digest"], p.digest(raw_manifest))
        self.assertFalse(result["publication_authorized"])
        self.assertFalse(result["deployment_authorized"])
        self.assertEqual(result["status"], "observed-not-approved")
        self.assertEqual(resolve.call_count, 6)
        self.assertIn(("buildkit", "moby/buildkit", p.digest(raw_manifest)),
                      [c.args for c in resolve.call_args_list])

    def test_discovery_rejects_non_manifest(self):
        import ecr_ci_mirror_observe as observer
        with self.assertRaisesRegex(ValueError, "unsupported"):
            observer.discover(Mock(return_value=b'{"schemaVersion": 1}'))
