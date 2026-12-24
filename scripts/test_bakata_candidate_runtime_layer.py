import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import bakata_candidate_runtime_layer as layer


def canonical(document):
    return json.dumps(document, sort_keys=True, separators=(",", ":")).encode()


@unittest.skipUnless(os.name == "posix", "POSIX only (atomic directory modes)")
class RuntimeLayerBuildTests(unittest.TestCase):
    COMMIT = "1" * 40
    BPR = "2" * 64
    AUX = "3" * 64

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.releases = self.base / "releases"
        self.releases.mkdir()
        self.files = {"wp-content/themes/bakata/style.css": b"body{}\n",
                      "stage-receipt.json": b""}
        receipt = {"schema": "bakata-immutable-release-stage-v1",
                   "release_id": self.COMMIT + "-" + self.BPR,
                   "source_commit": self.COMMIT, "artifact_sha256": self.BPR,
                   "manifest_sha256": "4" * 64, "file_count": 1,
                   "scope": "infra-host-agent-tree-only",
                   "deployment_authorized": False, "deployment_performed": False}
        self.files["stage-receipt.json"] = canonical(receipt)
        self.base_release = self.releases / (self.COMMIT + "-" + self.BPR)
        for name, data in self.files.items():
            path = self.base_release / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            os.chmod(path, 0o444)
        for folder in sorted((p for p in self.base_release.rglob("*") if p.is_dir()),
                             key=lambda p: len(p.parts), reverse=True):
            os.chmod(folder, 0o555)
        os.chmod(self.base_release, 0o555)
        self.auxiliary = self.base / "auxiliary"
        self.auxiliary.mkdir()
        (self.auxiliary / "auxiliary-manifest.json").write_bytes(b"{}\n")
        self.aux = hashlib.sha256(b"{}\n").hexdigest()
        self.artifact = self.base / "bpr.zip"
        self.artifact.write_bytes(b"zip")

    def verifier(self):
        def read_verified(artifact, sha, commit):
            self.assertEqual((artifact, sha, commit),
                             (self.artifact, self.BPR, self.COMMIT))
            return {"manifest_sha256": "4" * 64, "files": 1,
                    "scope": "infra-host-agent-tree-only"}, dict(self.files)
        return canonical, read_verified

    def build(self, **changes):
        arguments = dict(source_commit=self.COMMIT, bpr_artifact=self.artifact,
                         bpr_sha256=self.BPR, auxiliary_dir=self.auxiliary,
                         auxiliary_sha256=self.aux, release_root=self.releases,
                         staging_tools=self.base, expected_hostname="ignored",
                         verifier=self.verifier(), require_root=False)
        arguments.update(changes)
        with mock.patch.object(layer, "FONTS", {}):
            return layer.build(**arguments)

    def test_builds_and_verifies_an_immutable_release(self):
        result = self.build()
        self.assertEqual(result["status"], "prepared", result)
        target = Path(result["release_dir"])
        self.assertEqual(target.parent, self.releases)
        manifest = json.loads((target / "runtime-manifest.json").read_bytes())
        self.assertEqual(manifest["source_commit"], self.COMMIT)
        self.assertEqual(manifest["bpr_artifact_sha256"], self.BPR)
        self.assertEqual(manifest["auxiliary_manifest_sha256"], self.aux)
        self.assertEqual(target.name, self.COMMIT + "-" + result["runtime_sha256"])
        self.assertTrue(result["verified_after_publish"])
        # A second assembly of the same inputs verifies the existing target.
        again = self.build()
        self.assertEqual(again["status"], "prepared")
        self.assertEqual(again["release_dir"], result["release_dir"])

    def test_auxiliary_manifest_drift_blocks(self):
        result = self.build(auxiliary_sha256="5" * 64)
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["error_class"], "ValueError")
        self.assertEqual([p.name for p in self.releases.iterdir()],
                         [self.base_release.name])

    def test_a_base_release_that_does_not_match_the_artifact_blocks(self):
        drifted = self.base_release / "wp-content/themes/bakata/style.css"
        os.chmod(drifted, 0o644)
        drifted.write_bytes(b"changed\n")
        result = self.build()
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["error_class"], "ValueError")

    def test_the_cli_requires_every_input(self):
        with self.assertRaises(SystemExit) as exc:
            layer.main([])
        self.assertEqual(exc.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
