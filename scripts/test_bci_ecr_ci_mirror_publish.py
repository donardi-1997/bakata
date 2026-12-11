"""Synthetic validation of sealed blobs, scans, scope and pre-publication gates."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import ecr_ci_mirror_publish as p


class PublisherTests(unittest.TestCase):
    def fixture(self, root):
        def blob(raw):
            digest = p.plan.digest(raw)
            (root / digest[7:]).write_bytes(raw)
            return {"digest": digest, "size": len(raw)}
        config = blob(b'{"os":"linux","architecture":"amd64"}')
        layers = [blob(b"synthetic compressed layer")]
        manifest = json.dumps({"schemaVersion": 2, "mediaType": sorted(p.plan.MANIFEST)[0],
                               "config": config, "layers": layers}).encode()
        (root / "manifest.json").write_bytes(manifest)
        (root / "version").write_text("Directory Transport Version: 1.1\n")
        return {"config": config, "layers": layers, "platform_manifest": p.plan.digest(manifest)}

    def test_all_six_frozen_sources(self):
        lock, rows = p.sources()
        self.assertEqual(len(rows), 6)
        self.assertEqual(lock["observation_run_id"], 48873625163)
        self.assertTrue(all(r["destination"].startswith(p.plan.REGISTRY + "/") for r in rows))

    def test_sealed_blobs_and_tamper(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            row = self.fixture(root)
            self.assertEqual(p.verify_dir(root, row), 2)
            (root / row["layers"][0]["digest"][7:]).write_bytes(b"tampered")
            with self.assertRaisesRegex(ValueError, "blob digest"):
                p.verify_dir(root, row)

    def test_extra_blob_refused(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            row = self.fixture(root)
            (root / "extra").write_text("unexpected")
            with self.assertRaisesRegex(ValueError, "unexpected staged files"):
                p.verify_dir(root, row)

    def test_scan_identity_and_high_severity_gate(self):
        image_id = "sha256:" + "a" * 64
        row = {"config": {"digest": image_id}}
        report = {"ArtifactType": "container_image", "Metadata": {"ImageID": image_id},
                  "Results": [{"Vulnerabilities": []}]}
        sbom = {"bomFormat": "CycloneDX", "components": [{"name": "package"}],
                "metadata": {"component": {"properties": [
                    {"name": "aquasecurity:trivy:ImageID", "value": image_id}]}}}
        p.verify_reports(report, sbom, row)
        report["Results"][0]["Vulnerabilities"] = [{"Severity": "HIGH"}]
        with self.assertRaisesRegex(ValueError, "HIGH/CRITICAL"):
            p.verify_reports(report, sbom, row)
        report["Results"][0]["Vulnerabilities"] = []
        report["Metadata"]["ImageID"] = "sha256:" + "b" * 64
        with self.assertRaisesRegex(ValueError, "identity"):
            p.verify_reports(report, sbom, row)

    def test_approval_hash_before_aws(self):
        with tempfile.TemporaryDirectory() as d, patch.object(p.plan, "check_checkout", return_value="a"*40), patch.object(p, "assume") as assume:
            work = Path(d)
            (work / "prepared.json").write_text("{}")
            with self.assertRaisesRegex(ValueError, "approval receipt"):
                p.publish(work, "0" * 64, "bakata")
            assume.assert_not_called()

    def test_no_ambient_aws_credentials(self):
        with patch.dict(p.os.environ, {"AWS_ACCESS_KEY_ID": "synthetic",
                                      "AWS_PROFILE": "synthetic", "DOCKER_CONFIG": "synthetic",
                                      "TRIVY_PASSWORD": "synthetic"}):
            env = p.clean_env()
        self.assertFalse(any(k.startswith("AWS_") for k in env))
        self.assertNotIn("DOCKER_CONFIG", env)
        self.assertNotIn("TRIVY_PASSWORD", env)

    def test_wrong_existing_tag_refused(self):
        _, rows = p.sources()
        row = rows[0]
        response = {"images": [{"registryId": p.ACCOUNT, "repositoryName": p.repository_name(row),
                                "imageId": {"imageTag": row["immutable_tag"].rsplit(":", 1)[1],
                                            "imageDigest": "sha256:" + "0"*64}}]}
        with patch.object(p, "aws", return_value=response):
            with self.assertRaisesRegex(ValueError, "tag mismatch"):
                p.existing_digest(row, {})

    def test_missing_tag_is_only_allowed_absence(self):
        _, rows = p.sources()
        with patch.object(p, "aws", return_value={"failures": [{"failureCode": "ImageNotFound"}]}):
            self.assertIsNone(p.existing_digest(rows[0], {}))
        with patch.object(p, "aws", return_value={"failures": [{"failureCode": "AccessDenied"}]}):
            with self.assertRaises(ValueError):
                p.existing_digest(rows[0], {})
