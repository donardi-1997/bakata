import unittest
import ecr_ci_mirror_remediation as r


class RemediationTests(unittest.TestCase):
    def test_counts_deduplicate_and_retain_fix_versions(self):
        row = {"name": "php", "platform_manifest": "sha256:"+"a"*64,
               "config": {"digest": "sha256:"+"b"*64}}
        finding = {"Severity": "HIGH", "VulnerabilityID": "CVE-synthetic",
                   "PkgName": "demo", "InstalledVersion": "1", "FixedVersion": "2"}
        report = {"ArtifactType": "container_image", "Metadata": {"ImageID": row["config"]["digest"]},
                  "Results": [{"Target": "synthetic-os", "Class": "os-pkgs", "Type": "debian",
                               "Vulnerabilities": [finding, finding,
                                   {**finding, "Severity": "CRITICAL", "FixedVersion": "", "VulnerabilityID": "CVE-other"}]}]}
        result = r.summarize(report, row)
        self.assertEqual((result["high"], result["critical"], result["fix_available"],
                          result["no_fix_reported"]), (1, 1, 1, 1))
        self.assertEqual(len(result["findings"]), 2)
        self.assertEqual(result["blocking_targets"], [{"target": "synthetic-os",
                         "type": "debian", "high": 1, "critical": 1, "packages": ["demo"]}])
        report["Metadata"]["ImageID"] = "sha256:"+"c"*64
        with self.assertRaisesRegex(ValueError, "identity mismatch"):
            r.summarize(report, row)

    def test_exact_six_artifacts(self):
        _, rows = r.publisher.sources()
        self.assertEqual(set(r.ARTIFACTS), {row["name"] for row in rows})
        self.assertEqual(len(set(r.ARTIFACTS.values())), 6)
