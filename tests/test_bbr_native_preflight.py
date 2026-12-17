import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts"))
import bab_native_preflight as preflight

class PreflightTests(unittest.TestCase):
    def setUp(self):
        self.initial = dict(status="manifest-verified",interpreter="python.exe",
                            receiver="writer.py",root="bus",execution_authorized=False)
        self.acl = dict(self.initial,status="native-preflight-pass",acl_checked=12)
        self.runtime = dict(status="runtime-inventory-verified",checked_files=4,
                            inventory_sha256="b"*64,execution_authorized=False)
        for name,target,kwargs in [
            ("manifest",preflight.trust,dict(return_value=self.initial)),
            ("native",preflight.trust,dict(return_value=self.acl)),
            ("runtime_check",preflight.runtime,dict(return_value=self.runtime))]:
            method = {"manifest":"inspect","native":"inspect_native","runtime_check":"verify"}[name]
            p = patch.object(target,method,**kwargs)
            setattr(self,name,p.start())
            self.addCleanup(p.stop)

    def run_check(self):
        return preflight.inspect("manifest.json","a"*64,approved_inventory="runtime.json",
                                 inventory_sha256="b"*64,powershell="powershell.exe",
                                 probe_sha256="c"*64)

    @unittest.skipUnless(os.name=="nt","native Windows required")
    def test_success(self):
        result = self.run_check()
        self.assertEqual(result,dict(status="combined-preflight-pass",manifest_sha256="a"*64,
            inventory_sha256="b"*64,probe_sha256="c"*64,runtime_files_checked=4,
            acl_paths_checked=12,execution_authorized=False))
        self.assertEqual(self.manifest.call_count,2)
        self.assertEqual(self.runtime_check.call_count,2)
        self.native.assert_called_once()

    @unittest.skipUnless(os.name=="nt","native Windows required")
    def test_manifest_failure(self):
        self.manifest.side_effect=ValueError("manifest")
        with self.assertRaises(ValueError): self.run_check()
        self.runtime_check.assert_not_called()
        self.native.assert_not_called()

    @unittest.skipUnless(os.name=="nt","native Windows required")
    def test_runtime_failure_before_acl(self):
        self.runtime_check.side_effect=ValueError("runtime")
        with self.assertRaises(ValueError): self.run_check()
        self.native.assert_not_called()

    @unittest.skipUnless(os.name=="nt","native Windows required")
    def test_acl_failure(self):
        self.native.side_effect=ValueError("acl")
        with self.assertRaises(ValueError): self.run_check()
        self.assertEqual(self.runtime_check.call_count,1)

    @unittest.skipUnless(os.name=="nt","native Windows required")
    def test_acl_route_mismatch(self):
        for key in ("interpreter","receiver","root"):
            with self.subTest(key=key):
                self.native.return_value=dict(self.acl,**{key:"other"})
                with self.assertRaises(ValueError): self.run_check()

    @unittest.skipUnless(os.name=="nt","native Windows required")
    def test_runtime_changed(self):
        self.runtime_check.side_effect=[self.runtime,dict(self.runtime,checked_files=5)]
        with self.assertRaises(ValueError): self.run_check()

    @unittest.skipUnless(os.name=="nt","native Windows required")
    def test_runtime_second_scan_failure(self):
        self.runtime_check.side_effect=[self.runtime,ValueError("drift")]
        with self.assertRaises(ValueError): self.run_check()

    @unittest.skipUnless(os.name=="nt","native Windows required")
    def test_manifest_changed(self):
        self.manifest.side_effect=[self.initial,dict(self.initial,root="other")]
        with self.assertRaises(ValueError): self.run_check()

    @unittest.skipUnless(os.name=="nt","native Windows required")
    def test_execution_authority_rejected(self):
        self.runtime_check.return_value=dict(self.runtime,execution_authorized=True)
        with self.assertRaises(ValueError): self.run_check()
        self.native.assert_not_called()
        self.runtime_check.return_value=self.runtime
        self.native.return_value=dict(self.acl,execution_authorized=True)
        with self.assertRaises(ValueError): self.run_check()

    @unittest.skipIf(os.name=="nt","non-Windows rejection")
    def test_non_windows(self):
        with self.assertRaises(ValueError): self.run_check()
        self.manifest.assert_not_called()
        self.runtime_check.assert_not_called()
        self.native.assert_not_called()
