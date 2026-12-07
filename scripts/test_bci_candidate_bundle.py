import hashlib
import gzip
import io
import json
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch

from security_candidate_bundle import (inspect_archive, validate_reports, validate_index,
    validate_receipt, TARGETS, NEXT_TARGETS, DERIVED_TARGETS, STORE_TARGETS,
    combine, read, sha256, write)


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

    def test_index_and_receipt_fail_closed(self):
        prov = {"source_commit": "a"*40, "repository": "test/repo", "run_id": "1", "run_attempt": "1"}
        entries = {target: {"image_id": "sha256:" + "b"*64, "manifest_sha256": "c"*64,
                            "archive_sha256": "d"*64, "artifact": f"candidate-bundle-{target}-1-1"}
                   for target in TARGETS}
        data = {"schema": 1, **prov, "platform": "linux/amd64", "candidates": entries,
                "status": "verified-ci-candidates-not-deployment-approved"}
        self.assertEqual(validate_index(data, TARGETS, "candidate-bundle", prov), entries)
        with self.assertRaises(ValueError):
            validate_index(data, TARGETS, "candidate-bundle", {**prov, "run_id": "2"})
        store = {target: {"image_id": "sha256:" + "e"*64} for target in STORE_TARGETS}
        evidence = {"schema": 1, **prov, "tests": "http-cart-checkout-accessibility-negative-passed",
                    "image_ids": {target: val["image_id"] for target, val in store.items()},
                    "nginx_config_sha256": "f"*64, "compose_override_sha256": "a"*64}
        validate_receipt(evidence, store, prov, "f"*64, "a"*64)
        with self.assertRaises(ValueError):
            validate_receipt(evidence, store, prov, "0"*64, "a"*64)
        evidence["image_ids"]["nginx"] = "sha256:" + "0"*64
        with self.assertRaises(ValueError):
            validate_receipt(evidence, store, prov, "f"*64, "a"*64)

    def test_derived_index_target_set_is_distinct(self):
        prov = {"source_commit": "a"*40, "repository": "test/repo", "run_id": "1", "run_attempt": "1"}
        entries = {target: {"image_id": "sha256:" + "b"*64, "manifest_sha256": "c"*64,
                            "archive_sha256": "d"*64,
                            "artifact": f"derived-candidate-bundle-{target}-1-1"}
                   for target in DERIVED_TARGETS}
        data = {"schema": 1, **prov, "platform": "linux/amd64", "candidates": entries,
                "status": "verified-ci-candidates-not-deployment-approved"}
        self.assertEqual(validate_index(data, DERIVED_TARGETS, "derived-candidate-bundle", prov), entries)
        with self.assertRaisesRegex(ValueError, "target set"):
            validate_index(data, NEXT_TARGETS, "next-candidate-bundle", prov)

    def test_combined_evidence_commits_hashes_for_all_three_indexes(self):
        prov = {"source_commit": "a"*40, "repository": "test/repo", "run_id": "1", "run_attempt": "1"}
        groups = (
            (TARGETS, "candidate-bundle"),
            (NEXT_TARGETS, "next-candidate-bundle"),
            (DERIVED_TARGETS, "derived-candidate-bundle"),
        )
        indexes = []
        entries = {}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for targets, prefix in groups:
                group_entries = {}
                for target in targets:
                    row = {
                        "artifact": f"{prefix}-{target}-1-1",
                        "image_id": "sha256:" + (target.encode().hex() * 32)[:64],
                        "manifest_sha256": hashlib.sha256((target + "-manifest").encode()).hexdigest(),
                        "archive_sha256": hashlib.sha256((target + "-archive").encode()).hexdigest(),
                    }
                    group_entries[target] = row
                index_path = root / f"{prefix}.json"
                write(index_path, {
                    "schema": 1, **prov, "platform": "linux/amd64",
                    "status": "verified-ci-candidates-not-deployment-approved",
                    "candidates": group_entries,
                })
                indexes.append(index_path)
                entries.update(group_entries)

            evidence = root / "integration"
            evidence.mkdir()
            tracked_config = Path("infra/security-candidates/nginx-wordpress.conf")
            config = evidence / "default.conf"
            config.write_bytes(tracked_config.read_bytes())
            override = evidence / "compose-override.yaml"
            override.write_text("services: {}\n", encoding="utf-8")
            receipt = {
                "schema": 1, **prov,
                "tests": "http-cart-checkout-accessibility-negative-passed",
                "image_ids": {target: entries[target]["image_id"] for target in STORE_TARGETS},
                "nginx_config_sha256": sha256(config),
                "compose_override_sha256": sha256(override),
            }
            receipt_path = evidence / "integration-receipt.json"
            write(receipt_path, receipt)

            nginx = root / "nginx-bundle"
            nginx.mkdir()
            manifest = nginx / "manifest.json"
            manifest.write_text("{}\n", encoding="utf-8")
            (nginx / "build-evidence.txt").write_text(
                "integration-receipt-sha256=" + sha256(receipt_path) + "\n", encoding="utf-8")
            entries["nginx"]["manifest_sha256"] = sha256(manifest)
            # Re-write the next index after binding the manifest entry.
            write(indexes[1], {
                "schema": 1, **prov, "platform": "linux/amd64",
                "status": "verified-ci-candidates-not-deployment-approved",
                "candidates": {key: value for key, value in entries.items() if key in NEXT_TARGETS},
            })
            out = root / "release-index.json"
            fake_nginx = {
                "target": "nginx",
                "image_id": entries["nginx"]["image_id"],
                "sha256": {"image.tar.gz": entries["nginx"]["archive_sha256"]},
            }
            with patch.dict("os.environ", {
                "GITHUB_SHA": prov["source_commit"], "GITHUB_REPOSITORY": prov["repository"],
                "GITHUB_RUN_ID": prov["run_id"], "GITHUB_RUN_ATTEMPT": prov["run_attempt"],
            }), patch("security_candidate_bundle.verify", return_value=fake_nginx):
                combine(indexes[0], indexes[1], indexes[2], evidence, nginx, out)

            result = read(out)
            self.assertEqual(
                result["input_index_sha256"],
                {"base": sha256(indexes[0]), "next": sha256(indexes[1]),
                 "derived": sha256(indexes[2])},
            )
