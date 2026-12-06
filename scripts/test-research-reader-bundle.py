"""Offline manifest integrity and fail-closed regression tests."""
import hashlib
import importlib.util
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

spec=importlib.util.spec_from_file_location("bundle_verifier",Path(__file__).with_name("verify-research-reader-bundle.py"))
module=importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class BundleTests(unittest.TestCase):
    def setUp(self):
        self.tmp=TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.manifest={"schema":"bakata-reader-synthetic-bundle-v2","checkout":"a"*40,
            "head":"b"*40,"base":"c"*40,"run_id":"123","attempt":"1",
            "images":{k:"sha256:"+v*64 for k,v in zip(("worker","database","proxy"),"abc")},
            "database_reference":module.DB_REF,"provider_calls":0,"scope":"synthetic-only",
            "files":{}}
        for name in module.LIMITS:
            raw=name.encode()
            (self.root/name).write_bytes(raw)
            self.manifest["files"][name]={"bytes":len(raw),"sha256":hashlib.sha256(raw).hexdigest()}
        self.write()

    def write(self):
        (self.root/"manifest.json").write_text(json.dumps(self.manifest))

    def test_exact_bytes_and_manifest(self):
        self.assertEqual(module.verify(self.root),self.manifest)
        (self.root/"reader-images.tar.gz").unlink()
        self.assertEqual(module.verify(self.root,manifest_only=True),self.manifest)
        with self.assertRaises(FileNotFoundError):module.verify(self.root)

    def test_corruption_and_symlink(self):
        path=self.root/"reader-images.tar.gz"
        path.write_bytes(b"x"*path.stat().st_size)
        with self.assertRaises(ValueError):module.verify(self.root)
        path.unlink()
        path.symlink_to(self.root/"reader-service.tar.gz")
        with self.assertRaises(ValueError):module.verify(self.root)

    def test_live_scope_and_bad_pin_denied(self):
        for field,value in (("scope","live"),("provider_calls",1),("checkout","main"),
                            ("database_reference","mariadb:latest"),("attempt","0")):
            previous=self.manifest[field]
            self.manifest[field]=value
            self.write()
            with self.assertRaises(ValueError):module.verify(self.root,manifest_only=True)
            self.manifest[field]=previous

    def test_duplicate_key_denied(self):
        path=self.root/"manifest.json"
        path.write_text(path.read_text().replace('"scope": "synthetic-only"', '"scope": "synthetic-only", "scope": "synthetic-only"'))
        with self.assertRaises(ValueError):module.verify(self.root,manifest_only=True)


if __name__=="__main__":unittest.main()
