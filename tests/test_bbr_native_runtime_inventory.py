import hashlib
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
