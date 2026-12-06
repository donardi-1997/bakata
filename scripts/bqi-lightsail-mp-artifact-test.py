#!/usr/bin/env python3
import hashlib
import importlib.util
from pathlib import Path
import stat
import tempfile
import unittest
import warnings
import zipfile

spec = importlib.util.spec_from_file_location("artifact",Path(__file__).with_name("bqi-lightsail-mp-artifact.py"))
mp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mp)
HEADER = b"<?php\n/*\n * Version: 8.11.0\n * Author: Mercado Pago\n * WC tested up to: 11.0.1\n */\n"
WEBHOOK_SOURCE = b"<?php\nclass WebhookNotification extends AbstractNotification { public function handleSuccessfulRequestInternal($data, $order): void {} }\n"
ABSTRACT_SOURCE = b"<?php\nabstract class AbstractNotification { public function setResponse(int $status, string $message): void {} }\n"

class ArtifactTests(unittest.TestCase):
    def make(self, path, extra=(), header=HEADER):
        with zipfile.ZipFile(path,"w") as archive:
            archive.writestr(mp.MAIN,header)
            archive.writestr(mp.WEBHOOK_HANDLER,WEBHOOK_SOURCE)
            archive.writestr(mp.ABSTRACT_NOTIFICATION,ABSTRACT_SOURCE)
            for name,content in extra:
                archive.writestr(name,content)
        # zipfile normalizes backslashes on Windows; preserve the hostile ZIP
        # member bytes so the path-validation negative case is platform-neutral.
        archive_bytes = path.read_bytes()
        for name, _ in extra:
            filename = name if isinstance(name, str) else name.filename
            if "\\" in filename:
                normalized = filename.replace("\\", "/")
                archive_bytes = archive_bytes.replace(
                    normalized.encode("utf-8"), filename.encode("utf-8")
                )
        path.write_bytes(archive_bytes)
        return hashlib.sha256(path.read_bytes()).hexdigest()

    def test_valid_fixture_and_exact_pin(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"fixture.zip"
            digest=self.make(path)
            receipt=mp.verify(path,expected=digest)
            self.assertEqual(receipt["result"],"INTEGRITY_ONLY")
            self.assertEqual(receipt["entries"],3)
            self.assertEqual(mp.PIN,"07e8eadb8de4cea555b471a7e821fbec4eb49bd48ec90a9695dbe761d00e3989")
            self.assertFalse(receipt["installation_authorized"])
            with self.assertRaises(ValueError):
                mp.verify(path)

    def test_native_webhook_reconciliation_contract_is_pinned(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"fixture.zip"
            handler=WEBHOOK_SOURCE.replace(
                b"handleSuccessfulRequestInternal", b"handleSuccessfulRequest"
            )
            with zipfile.ZipFile(path,"w") as archive:
                archive.writestr(mp.MAIN,HEADER)
                archive.writestr(mp.WEBHOOK_HANDLER,handler)
                archive.writestr(mp.ABSTRACT_NOTIFICATION,ABSTRACT_SOURCE)
            digest=hashlib.sha256(path.read_bytes()).hexdigest()
            with self.assertRaisesRegex(ValueError,"native WebhookNotification reconciliation API changed"):
                mp.verify(path,expected=digest)

    def test_negative_structure_and_identity(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"fixture.zip"
            symlink=zipfile.ZipInfo(mp.ROOT+"/link")
            symlink.create_system=3
            symlink.external_attr=(stat.S_IFLNK|0o777)<<16
            cases=[
                ([(mp.ROOT+"/../outside.php",b"x")],HEADER),
                ([("/absolute.php",b"x")],HEADER),
                ([("unexpected-root/file.php",b"x")],HEADER),
                ([(mp.ROOT+"/ambiguous. ",b"x")],HEADER),
                ([(mp.ROOT+"/a:b",b"x")],HEADER),
                ([],HEADER+b"x"*(64*1024)),
                ([],HEADER+HEADER),
                ([(mp.ROOT+"/a\\b",b"x")],HEADER),
                ([(mp.MAIN.upper(),b"x")],HEADER),
                ([(mp.ROOT+"/foo",b"x"),(mp.ROOT+"/foo/bar",b"x")],HEADER),
                ([(symlink,b"../outside")],HEADER),
                ([],HEADER.replace(b"8.11.0",b"8.10.0")),
                ([],HEADER.replace(b"Mercado Pago",b"Other")),
                ([],HEADER.replace(b"11.0.1",b"11.3.1")),
            ]
            for extra,header in cases:
                with self.subTest(extra=extra,header=header):
                    digest=self.make(path,extra,header)
                    with self.assertRaises(ValueError):
                        mp.verify(path,expected=digest)
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                digest=self.make(path,[(mp.MAIN,b"x")])
            with self.assertRaises(ValueError):
                mp.verify(path,expected=digest)

if __name__=="__main__":
    unittest.main()
