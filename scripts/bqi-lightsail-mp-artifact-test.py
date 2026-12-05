#!/usr/bin/env python3
"""Offline positive and negative tests for the pinned Mercado Pago archive."""
import hashlib
import importlib.util
from pathlib import Path
import tempfile
import unittest
import zipfile

SPEC = importlib.util.spec_from_file_location(
    "mp_artifact", Path(__file__).with_name("bqi-lightsail-mp-artifact.py")
)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


class MercadoPagoArtifactTest(unittest.TestCase):
    def make_archive(self, path, version="8.11.0", extra=None):
        with zipfile.ZipFile(path, "w") as package:
            package.writestr(
                "woocommerce-mercadopago/woocommerce-mercadopago.php",
                f"<?php\n/*\n * Version: {version}\n */\n".encode(),
            )
            if extra:
                package.writestr(extra[0], extra[1])
        return hashlib.sha256(path.read_bytes()).hexdigest()

    def test_valid_pinned_shape_and_negative_cases(self):
        with tempfile.TemporaryDirectory() as directory:
            archive = Path(directory) / "mercadopago.zip"
            digest = self.make_archive(archive)
            self.assertEqual(MODULE.verify(archive, digest), 1)
            self.assertEqual(
                MODULE.EXPECTED_SHA256,
                "07e8eadb8de4cea555b471a7e821fbec4eb49bd48ec90a9695dbe761d00e3989",
            )
            with self.assertRaisesRegex(ValueError, "hash mismatch"):
                MODULE.verify(archive, "0" * 64)

            digest = self.make_archive(archive, version="8.10.0")
            with self.assertRaisesRegex(ValueError, "version mismatch"):
                MODULE.verify(archive, digest)

            digest = self.make_archive(
                archive, extra=("woocommerce-mercadopago/../escape.php", b"x")
            )
            with self.assertRaisesRegex(ValueError, "unsafe archive member"):
                MODULE.verify(archive, digest)

            digest = self.make_archive(
                archive, extra=("unexpected-root/file.php", b"x")
            )
            with self.assertRaisesRegex(ValueError, "unsafe archive member"):
                MODULE.verify(archive, digest)


if __name__ == "__main__":
    unittest.main()
