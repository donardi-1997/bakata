import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts"))
import bab_system_acl as acl

class SystemAclTests(unittest.TestCase):
    def test_read_execute(self):
        acl.check_ace(0,0,0x1200a9,"S-1-5-32-545")

    def test_mutable_rights(self):
        for mask in (2,4,16,64,256,0x10000,0x40000,0x80000,0x10000000,0x40000000,0x02000000):
            with self.subTest(mask=mask), self.assertRaises(ValueError):
                acl.check_ace(0,0,mask,"S-1-5-11")

    def test_root_exception(self):
        acl.check_ace(0,0,4,"S-1-5-11",volume_root=True)

    def test_root_exception_not_other_sid(self):
        with self.assertRaises(ValueError):
            acl.check_ace(0,0,4,"S-1-5-32-545",volume_root=True)

    def test_root_exception_not_other_rights(self):
        with self.assertRaises(ValueError):
            acl.check_ace(0,0,4|64,"S-1-5-11",volume_root=True)

    def test_trusted_principals(self):
        for sid in acl.TRUSTED:
            acl.check_ace(0,0,0x1f01ff,sid)

    def test_inherit_only(self):
        acl.check_ace(0,8,0x10000000,"S-1-5-11")

    def test_deny(self):
        acl.check_ace(1,0,0x10000000,"S-1-5-11")

    def test_unknown_ace(self):
        for kind in (5,9,11,255):
            with self.subTest(kind=kind), self.assertRaises(ValueError):
                acl.check_ace(kind,8,0,"S-1-5-18")

    @unittest.skipIf(os.name=="nt","non-Windows rejection")
    def test_non_windows(self):
        with self.assertRaises(ValueError):
            acl.inspect("unused")

    @unittest.skipUnless(os.name=="nt","Windows paths required")
    def test_alias_coverage(self):
        report={"aliases":[r"C:\Windows\System32\powershell.exe",r"C:\Windows\WinSxS\powershell.exe"]}
        with patch.object(acl.system,"inspect",return_value=report), patch.object(acl,"inspect_path") as check:
            result=acl.inspect("unused")
        self.assertEqual(result["checked"],6)
        self.assertEqual(check.call_count,6)
        self.assertIs(result["execution_authorized"],False)
        self.assertEqual(sum(call.kwargs["volume_root"] for call in check.call_args_list),1)

    @unittest.skipUnless(os.name=="nt","Windows paths required")
    def test_alias_change(self):
        report={"aliases":[r"C:\Windows\System32\powershell.exe"]}
        with patch.object(acl.system,"inspect",side_effect=[report,{"aliases":[]}]), patch.object(acl,"inspect_path"):
            with self.assertRaises(ValueError):
                acl.inspect("unused")
