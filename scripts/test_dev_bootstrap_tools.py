import hashlib
import os
import tempfile
import unittest
from unittest import mock
from pathlib import Path

import dev_bootstrap_tools as bootstrap


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def read(self):
        return self.payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class CatalogTest(unittest.TestCase):
    def test_every_entry_is_pinned_with_one_supported_checksum(self):
        for name, entry in bootstrap.CATALOG.items():
            with self.subTest(name):
                self.assertIn("version", entry)
                self.assertTrue(entry["url"].startswith("https://"))
                checksums = [key for key in entry if key.startswith("sha")]
                self.assertEqual(checksums, ["sha256"] if "sha256" in entry else ["sha512"])
                length = 64 if checksums[0] == "sha256" else 128
                self.assertEqual(len(entry[checksums[0]]), length)
                int(entry[checksums[0]], 16)

    def test_digest_matching(self):
        payload = b"abc"
        self.assertTrue(bootstrap.digest_matches(
            payload, hashlib.sha256(payload).hexdigest(), "sha256"))
        self.assertFalse(bootstrap.digest_matches(payload, "0" * 64, "sha256"))

    def test_verify_requires_a_checksum(self):
        with self.assertRaises(ValueError):
            bootstrap.verify(b"abc", {})

    def test_verify_rejects_tampered_payload(self):
        with self.assertRaisesRegex(ValueError, "sha256 mismatch"):
            bootstrap.verify(b"tampered", bootstrap.CATALOG["composer"])


class InstallTest(unittest.TestCase):
    def test_shims_invoke_php_with_the_pinned_phar(self):
        entry = bootstrap.CATALOG["composer"]
        windows = bootstrap.shim_content("composer", entry, True)
        posix = bootstrap.shim_content("composer", entry, False)
        self.assertIn('php "%~dp0composer.phar" %*', windows)
        self.assertIn('exec php "$(dirname "$0")/composer.phar" "$@"', posix)

    def test_install_verifies_before_publishing_and_check_detects_missing(self):
        payload = b"phar-bytes"
        digest = hashlib.sha256(payload).hexdigest()
        entry = {"version": "1.0", "url": "https://example.invalid/tool.phar",
                 "filename": "tool.phar", "sha256": digest, "purpose": "test"}
        with tempfile.TemporaryDirectory() as temporary, \
                mock.patch.dict(bootstrap.CATALOG, {"tool": entry}):
            target = Path(temporary)
            self.assertEqual(bootstrap.check("tool", target)["status"], "missing")
            result = bootstrap.install(
                "tool", target, opener=lambda url, timeout=0: FakeResponse(payload),
            )
            self.assertEqual(result["status"], "installed")
            self.assertEqual((target / "tool.phar").read_bytes(), payload)
            self.assertTrue((target / ("tool.cmd" if os.name == "nt" else "tool")).exists())
            self.assertEqual(bootstrap.check("tool", target)["status"], "ok")


if __name__ == "__main__":
    unittest.main()
