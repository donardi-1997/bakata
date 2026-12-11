"""Synthetic offline checks for mirror manifest planning."""
import json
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
