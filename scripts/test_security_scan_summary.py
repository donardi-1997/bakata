import unittest
from security_scan_summary import summarize


class SummaryTests(unittest.TestCase):
    def test_count_package_occurrences_and_missing_fixes(self):
        report = {"SchemaVersion": 2, "ArtifactName": "image", "Results": [
            {"Vulnerabilities": [
                {"Severity": "HIGH", "PkgName": "libssl", "FixedVersion": "2"},
                {"Severity": "CRITICAL", "PkgName": "libssl", "VulnerabilityID": "CVE-test"},
                {"Severity": "LOW", "PkgName": "other"}]},
            {"Vulnerabilities": None}]}
        result = summarize(report)
        self.assertEqual((result["high"], result["critical"], result["with_fix"], result["without_fix"]), (1, 1, 1, 1))
        self.assertEqual(result["top_packages"], [("libssl", 2)])

    def test_invalid_and_clean(self):
        with self.assertRaises(ValueError):
            summarize({})
        self.assertEqual(summarize({"SchemaVersion": 2, "ArtifactName": "clean", "Results": []})["high"], 0)
