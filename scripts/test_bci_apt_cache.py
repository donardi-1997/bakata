import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from bci_apt_cache import candidates, copy_verified, records, transfer

NAME = "font-demo_1%3a2.0-1_all.deb"
DATA = b"synthetic download only"
DIGEST = hashlib.sha256(DATA).hexdigest()
RECORD = ("Package: font-demo\nVersion: 1:2.0-1\nArchitecture: all\n"
          f"Size: {len(DATA)}\nSHA256: {DIGEST}\nFilename: pool/main/f/font-demo.deb\n")


class AptDownloadTests(unittest.TestCase):
    def test_exact_metadata_and_ambiguity(self):
        self.assertEqual(records(RECORD), {NAME: (len(DATA), DIGEST)})
        self.assertEqual(records(RECORD + "\n" + RECORD.replace(DIGEST, "a"*64)), {})
        self.assertEqual(records(RECORD.replace("SHA256:", "SHA1:")), {})
        self.assertEqual(records(RECORD + "Size: 999\n"), {})
        self.assertEqual(records(RECORD.replace("Architecture: all", "Architecture: arm64")), {})

    def test_untrusted_bytes_do_not_enter_archive(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, target = root/"source", root/"target"
            source.mkdir(); target.mkdir()
            file = source/NAME
            file.write_bytes(DATA)
            with patch("bci_apt_cache.metadata", return_value=records(RECORD)):
                self.assertEqual(transfer(source, target), 1)
                self.assertEqual((target/NAME).read_bytes(), DATA)
                self.assertEqual(transfer(source, target), 0)
                (target/NAME).unlink()
                file.write_bytes(b"x"*len(DATA))
                self.assertEqual(transfer(source, target), 0)
                self.assertFalse((target/NAME).exists())

    def test_links_and_unknown_names_are_not_candidates(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root/"cache"
            source.mkdir()
            outside = root/"outside"
            outside.write_bytes(DATA)
            (source/NAME).symlink_to(outside)
            (source/"apt.conf").write_bytes(DATA)
            self.assertEqual(candidates(source), {})
            with self.assertRaises(OSError):
                copy_verified(source/NAME, root/"new", (len(DATA), DIGEST))
            (source/NAME).unlink()
            (source/NAME).hardlink_to(outside)
            self.assertEqual(candidates(source), {})


if __name__ == "__main__":
    unittest.main()
