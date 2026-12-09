#!/usr/bin/env python3
"""Offline tests for the Dropi broker CA bootstrap and leaf rotation."""

from __future__ import annotations

import os
import datetime as dt
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "research_dropi_credential_pki.py"
SUBJECT = "/CN=bakata-prod-dropi-credential-broker"


@unittest.skipUnless(shutil.which("openssl"), "OpenSSL is required")
class CredentialPkiTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.pki = self.root / "pki"
        self.pki.mkdir(mode=0o700)
        self.key = self.pki / "client.key"
        self.csr = self.pki / "client.csr"
        subprocess.run(
            [
                "openssl", "genpkey", "-algorithm", "EC",
                "-pkeyopt", "ec_paramgen_curve:P-256", "-out", str(self.key),
            ],
            check=True, capture_output=True,
        )
        subprocess.run(
            [
                "openssl", "req", "-new", "-key", str(self.key),
                "-subj", SUBJECT, "-out", str(self.csr),
            ],
            check=True, capture_output=True,
        )
        self.key.chmod(0o600)

    def tearDown(self):
        self.temporary.cleanup()

    def execute(self, command, *options):
        return subprocess.run(
            [
                sys.executable, str(SCRIPT), command, "--root", str(self.root),
                *options,
            ],
            capture_output=True, text=True, check=False,
        )

    def certificate_field(self, certificate, *options):
        return subprocess.run(
            [
                "openssl", "x509", "-in", str(certificate), "-noout",
                *options,
            ],
            check=True, capture_output=True, text=True,
        ).stdout.strip()

    def test_bootstrap_reuses_verified_request_and_separates_ca_key(self):
        key_before = self.key.read_bytes()
        result = self.execute("bootstrap")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("PRIVATE_CA_CREATED", result.stdout)
        for certificate, expected_days in (
            (self.pki / "authority" / "ca.crt", 365),
            (self.pki / "client.crt", 90),
        ):
            raw = self.certificate_field(certificate, "-enddate")
            expires = dt.datetime.strptime(
                raw.removeprefix("notAfter="), "%b %d %H:%M:%S %Y %Z"
            ).replace(tzinfo=dt.timezone.utc)
            remaining = expires - dt.datetime.now(dt.timezone.utc)
            self.assertGreater(remaining, dt.timedelta(days=expected_days - 1))
            self.assertLessEqual(remaining, dt.timedelta(days=expected_days))
        self.assertNotIn(key_before.decode("ascii"), result.stdout + result.stderr)
        authority = self.pki / "authority"
        if os.name != "nt":
            self.assertEqual(stat.S_IMODE(authority.stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE((authority / "ca.key").stat().st_mode), 0o400)
            self.assertEqual(stat.S_IMODE((self.pki / "client.crt").stat().st_mode), 0o440)
        self.assertEqual(self.key.read_bytes(), key_before)
        self.assertEqual(
            self.certificate_field(self.pki / "client.crt", "-subject"),
            "subject=CN = bakata-prod-dropi-credential-broker",
        )
        ca_text = subprocess.run(
            [
                "openssl", "x509", "-in", str(authority / "ca.crt"),
                "-noout", "-text",
            ],
            check=True, capture_output=True, text=True,
        ).stdout
        self.assertEqual(ca_text.count("X509v3 Basic Constraints:"), 1)
        self.assertIn("CA:TRUE, pathlen:0", ca_text)
        self.assertIn("Certificate Sign, CRL Sign", ca_text)
        subprocess.run(
            [
                "openssl", "verify", "-partial_chain", "-purpose", "sslclient",
                "-CAfile", str(authority / "ca.crt"),
                str(self.pki / "client.crt"),
            ],
            check=True, capture_output=True, text=True,
        )

    def test_renewal_is_idempotent_then_rotates_only_the_leaf(self):
        first = self.execute("bootstrap")
        self.assertEqual(first.returncode, 0, first.stderr)
        authority = self.pki / "authority"
        ca_before = (authority / "ca.crt").read_bytes()
        ca_key_before = (authority / "ca.key").read_bytes()
        client_key_before = self.key.read_bytes()
        serial_before = self.certificate_field(self.pki / "client.crt", "-serial")

        current = self.execute("renew")
        self.assertEqual(current.returncode, 0, current.stderr)
        self.assertIn("CLIENT_CERTIFICATE_CURRENT", current.stdout)
        self.assertEqual(
            serial_before,
            self.certificate_field(self.pki / "client.crt", "-serial"),
        )

        renewed = self.execute("renew", "--force")
        self.assertEqual(renewed.returncode, 0, renewed.stderr)
        self.assertIn("CLIENT_CERTIFICATE_RENEWED", renewed.stdout)
        self.assertNotEqual(
            serial_before,
            self.certificate_field(self.pki / "client.crt", "-serial"),
        )
        self.assertEqual((authority / "ca.crt").read_bytes(), ca_before)
        self.assertEqual((authority / "ca.key").read_bytes(), ca_key_before)
        self.assertEqual(self.key.read_bytes(), client_key_before)

    def test_mismatched_csr_fails_before_creating_ca(self):
        other_key = self.pki / "other.key"
        other_csr = self.pki / "other.csr"
        subprocess.run(
            [
                "openssl", "genpkey", "-algorithm", "EC",
                "-pkeyopt", "ec_paramgen_curve:P-256", "-out", str(other_key),
            ],
            check=True, capture_output=True,
        )
        subprocess.run(
            [
                "openssl", "req", "-new", "-key", str(other_key),
                "-subj", SUBJECT, "-out", str(other_csr),
            ],
            check=True, capture_output=True,
        )
        self.csr.unlink()
        other_csr.rename(self.csr)
        result = self.execute("bootstrap")
        self.assertEqual(result.returncode, 2)
        self.assertIn("blocked", result.stderr.lower())
        self.assertFalse((self.pki / "authority").exists())
        self.assertFalse((self.pki / "client.crt").exists())

    def test_bootstrap_refuses_to_replace_existing_authority(self):
        first = self.execute("bootstrap")
        self.assertEqual(first.returncode, 0, first.stderr)
        authority_key = (self.pki / "authority" / "ca.key").read_bytes()
        second = self.execute("bootstrap")
        self.assertEqual(second.returncode, 2)
        self.assertEqual(
            (self.pki / "authority" / "ca.key").read_bytes(), authority_key
        )

    def test_key_symlink_is_rejected_without_following_it(self):
        outside = self.root / "outside.key"
        outside.write_bytes(self.key.read_bytes())
        self.key.unlink()
        try:
            self.key.symlink_to(outside)
        except OSError as error:
            if os.name == "nt" and getattr(error, "winerror", None) == 1314:
                self.skipTest("Windows symlink privilege is unavailable")
            raise
        result = self.execute("bootstrap")
        self.assertEqual(result.returncode, 2)
        self.assertFalse((self.pki / "authority").exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
