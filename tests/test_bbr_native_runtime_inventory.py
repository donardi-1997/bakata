import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts"))
import bab_native_runtime_inventory as runtime

class RuntimeInventoryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.root = self.base/"runtime"
        self.root.mkdir()
        self.exe = self.root/"python.exe"
        self.exe.write_bytes(b"synthetic python")
        self.shell = self.base/"powershell.exe"
        self.shell.write_bytes(b"synthetic shell")
        self.lib = self.root/"Lib"
        self.lib.mkdir()
        self.module = self.lib/"example.py"
        self.module.write_bytes(b"synthetic module")
        self.dll = self.root/"python310.dll"
        self.dll.write_bytes(b"synthetic dll")

    def inventory(self):
        return runtime.inventory(self.exe,self.shell)

    def test_complete_stable_read_only(self):
        before = {p:p.read_bytes() for p in self.base.rglob("*") if p.is_file()}
        result = self.inventory()
        self.assertEqual(result,self.inventory())
        self.assertEqual(result["files"],{
            p.relative_to(self.root).as_posix():hashlib.sha256(data).hexdigest()
            for p,data in before.items() if p!=self.shell})
        self.assertEqual(result["powershell_sha256"],hashlib.sha256(before[self.shell]).hexdigest())
        self.assertFalse(result["execution_authorized"])
        self.assertEqual(before,{p:p.read_bytes() for p in self.base.rglob("*") if p.is_file()})

    def test_added_file_changes_inventory(self):
        before = self.inventory()
        (self.lib/"extra.py").write_bytes(b"extra")
        self.assertNotEqual(before,self.inventory())

    def test_removed_file_changes_inventory(self):
        before = self.inventory()
        self.module.unlink()
        self.assertNotEqual(before,self.inventory())

    def test_modified_file_changes_inventory(self):
        before = self.inventory()
        self.dll.write_bytes(b"changed")
        self.assertNotEqual(before,self.inventory())

    def test_shell_change(self):
        before = self.inventory()
        self.shell.write_bytes(b"changed")
        self.assertNotEqual(before,self.inventory())

    def test_missing_interpreter(self):
        self.exe.unlink()
        with self.assertRaises((ValueError,OSError)):
            self.inventory()

    def test_hardlink_rejected(self):
        os.link(self.dll,self.root/"alias.dll")
        with self.assertRaises((ValueError,OSError)):
            self.inventory()

    @unittest.skipIf(os.name=="nt","POSIX symlink fixture")
    def test_linked_directory_rejected(self):
        external = self.base/"external"
        external.mkdir()
        (external/"sentinel").write_bytes(b"outside")
        (self.root/"redirect").symlink_to(external,target_is_directory=True)
        with self.assertRaises((ValueError,OSError)):
            self.inventory()
        self.assertEqual((external/"sentinel").read_bytes(),b"outside")

    def test_inventory_limit(self):
        with patch.object(runtime,"MAX_FILES",2):
            with self.assertRaises(ValueError):
                self.inventory()

    def test_relative_executable_rejected(self):
        with self.assertRaises(ValueError):
            runtime.inventory("python.exe",self.shell)


    def approve(self, report=None, raw=None):
        path = self.base/"approved.json"
        if raw is None:
            raw = json.dumps(self.inventory() if report is None else report,
                             sort_keys=True).encode("utf-8")
        path.write_bytes(raw)
        return path, hashlib.sha256(raw).hexdigest()

    def verify(self, path, digest):
        return runtime.verify(path,digest,interpreter=self.exe,powershell=self.shell)

    def test_verify_identical(self):
        path,digest = self.approve()
        before = {p:p.read_bytes() for p in self.base.rglob("*") if p.is_file()}
        result = self.verify(path,digest)
        self.assertEqual(result,dict(status="runtime-inventory-verified",
                                    inventory_sha256=digest,checked_files=4,
                                    execution_authorized=False))
        self.assertEqual(before,{p:p.read_bytes() for p in self.base.rglob("*") if p.is_file()})

    def test_verify_wrong_digest(self):
        path,digest = self.approve()
        with self.assertRaises(ValueError):
            self.verify(path,"0"*64)

    def test_verify_tampered_manifest(self):
        path,digest = self.approve()
        path.write_bytes(path.read_bytes()+b" ")
        with self.assertRaises(ValueError):
            self.verify(path,digest)

    def test_verify_added_file(self):
        path,digest = self.approve()
        (self.lib/"extra.py").write_bytes(b"extra")
        with self.assertRaises(ValueError):
            self.verify(path,digest)

    def test_verify_removed_file(self):
        path,digest = self.approve()
        self.module.unlink()
        with self.assertRaises(ValueError):
            self.verify(path,digest)

    def test_verify_modified_file(self):
        path,digest = self.approve()
        self.dll.write_bytes(b"changed")
        with self.assertRaises(ValueError):
            self.verify(path,digest)

    def test_verify_shell_substitution(self):
        path,digest = self.approve()
        self.shell.write_bytes(b"changed")
        with self.assertRaises(ValueError):
            self.verify(path,digest)

    def test_verify_manifest_changed_during_scan(self):
        path,digest = self.approve()
        original = runtime.inventory
        def changed(*args,**kwargs):
            result = original(*args,**kwargs)
            path.write_bytes(path.read_bytes()+b" ")
            return result
        with patch.object(runtime,"inventory",side_effect=changed):
            with self.assertRaises(ValueError):
                self.verify(path,digest)

    def test_verify_execution_flag_rejected(self):
        report = self.inventory()
        report["execution_authorized"] = True
        path,digest = self.approve(report)
        with self.assertRaises(ValueError):
            self.verify(path,digest)

    def test_verify_duplicate_key(self):
        path,digest = self.approve(raw=b'{"schema":"x","schema":"y"}')
        with self.assertRaises(ValueError):
            self.verify(path,digest)

    def test_verify_oversized(self):
        path,digest = self.approve()
        with patch.object(runtime,"MAX_MANIFEST_BYTES",8):
            with self.assertRaises(ValueError):
                self.verify(path,digest)
