import hashlib
import gzip
import io
import json
from pathlib import Path
import tarfile
import tempfile
import unittest

from security_candidate_bundle import inspect_archive, validate_reports


class CandidateTests(unittest.TestCase):
    def test_scan_and_sbom_bound_to_image(self):
        image = "sha256:" + "a" * 64
        report = {"ArtifactType": "container_image", "Metadata": {"ImageID": image}, "Results": [{}]}
        sbom = {"bomFormat": "CycloneDX", "components": [{}], "metadata": {"component": {
            "properties": [{"name": "aquasecurity:trivy:ImageID", "value": image}]}}}
        validate_reports(report, sbom, image)
        with self.assertRaises(ValueError):
            validate_reports(report, sbom, "sha256:" + "b" * 64)
        report["Results"] = [{"Vulnerabilities": [{"Severity": "CRITICAL"}]}]
        with self.assertRaises(ValueError):
            validate_reports(report, sbom, image)
        report["Results"] = []
        with self.assertRaises(ValueError):
            validate_reports(report, sbom, image)

    def test_archive_config_identity(self):
        layer = b"layer"
        config = json.dumps({"os": "linux", "architecture": "amd64",
            "rootfs": {"type": "layers", "diff_ids": ["sha256:" + hashlib.sha256(layer).hexdigest()]}}).encode()
        image = "sha256:" + hashlib.sha256(config).hexdigest()
        tag = "bakata-candidate-proxy:" + "a" * 40
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "image.tar.gz"
            with tarfile.open(path, "w:gz") as tar:
                for name, raw in [("manifest.json", json.dumps([{"Config": "config.json",
                    "RepoTags": [tag], "Layers": ["layer.tar"]}]).encode()),
                    ("config.json", config), ("layer.tar", gzip.compress(layer))]:
                    info = tarfile.TarInfo(name)
                    info.size = len(raw)
                    tar.addfile(info, io.BytesIO(raw))
            inspect_archive(path, image, tag)
            with self.assertRaises(ValueError):
                inspect_archive(path, "sha256:" + "b" * 64, tag)

            # A rewritten manifest checksum cannot conceal altered rootfs bytes.
            with tarfile.open(path, "w:gz") as tar:
                for name, raw in [("manifest.json", json.dumps([{"Config": "config.json",
                    "RepoTags": [tag], "Layers": ["layer.tar"]}]).encode()),
                    ("config.json", config), ("layer.tar", b"altered")]:
                    info = tarfile.TarInfo(name)
                    info.size = len(raw)
                    tar.addfile(info, io.BytesIO(raw))
            with self.assertRaisesRegex(ValueError, "layer digest mismatch"):
                inspect_archive(path, image, tag)
