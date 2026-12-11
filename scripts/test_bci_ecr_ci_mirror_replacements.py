import unittest
from unittest.mock import Mock, patch
import ecr_ci_mirror_replacements as r


class ReplacementTests(unittest.TestCase):
    def test_discovery_then_exact_digest(self):
        fetch = Mock(return_value=b'{"schemaVersion":2}')
        with patch.object(r.plan, "resolve_metadata", return_value={"candidate": True}) as resolve:
            result = r.resolve_candidate("python", fetch)
        fetch.assert_called_once_with("docker.io/library/python:3.12-slim-bookworm")
        resolve.assert_called_once_with("python", "library/python",
                                        r.plan.digest(fetch.return_value), fetch)
        self.assertTrue(result["candidate"])

    def test_reject_unknown(self):
        fetch = Mock()
        with self.assertRaises(ValueError):
            r.resolve_candidate("unreviewed", fetch)
        fetch.assert_not_called()

    def test_only_version_metadata(self):
        config = {"config": {"Env": ["PHP_VERSION=8.3.1", "OTHER=ignored", "NO_EQUALS"]}}
        self.assertEqual(r.version_metadata(config), {"PHP_VERSION": "8.3.1"})

    def test_existing_publication_pins_are_still_strict(self):
        fetch = Mock()
        with self.assertRaises(ValueError):
            r.plan.resolve("php", "library/php", "sha256:" + "0"*64, fetch)
        fetch.assert_not_called()

    def test_alpine_variants_only_for_php_python(self):
        self.assertEqual(r.discovery("php", "alpine"), ("library/php", "8.3-cli-alpine"))
        self.assertEqual(r.discovery("python", "alpine"), ("library/python", "3.12-alpine"))
        for name in ("wordpress-cli", "buildkit", "mariadb", "wordpress-apache"):
            with self.assertRaises(ValueError):
                r.discovery(name, "alpine")
        with self.assertRaises(ValueError):
            r.discovery("php", "unknown")

    def test_remaining_official_alternatives(self):
        self.assertEqual(r.discovery("buildkit", "remaining"), ("moby/buildkit", "v0.35.2"))
        self.assertEqual(r.discovery("mariadb", "remaining"), ("library/mariadb", "11.4.14-ubi9"))
        self.assertEqual(r.discovery("wordpress-apache", "remaining"),
                         ("library/wordpress", "php8.3-fpm-alpine"))
        for name in ("php", "python", "wordpress-cli"):
            with self.assertRaises(ValueError):
                r.discovery(name, "remaining")

    def test_target_inventory_distinguishes_binaries(self):
        report = {"Results": [
            {"Target": "usr/local/bin/example", "Type": "gobinary",
             "Vulnerabilities": [{"PkgName": "stdlib", "Severity": "HIGH"},
                                 {"PkgName": "stdlib", "Severity": "CRITICAL"}]},
            {"Target": "os", "Type": "ubuntu",
             "Vulnerabilities": [{"PkgName": "libc6", "Severity": "MEDIUM"}]}]}
        self.assertEqual(r.blocking_targets(report),
                         [{"target": "usr/local/bin/example", "type": "gobinary",
                           "high": 1, "critical": 1, "packages": ["stdlib"]}])
