import hashlib
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts"))
import bab_system_powershell as system
import bab_system_policy as policy
import bab_system_signature as signature

class SystemPolicyTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.windows=Path(temp.name)/"Windows"
        self.exe=self.windows/"System32"/"WindowsPowerShell"/"v1.0"/"powershell.exe"
        self.alias=self.windows/"WinSxS"/"amd64_microsoft-windows-powershell-exe_31bf3856ad364e35_10.0.22621.3085_none_492e8ee57da24e0e"/"powershell.exe"
        self.exe.parent.mkdir(parents=True)
        self.alias.parent.mkdir(parents=True)
        self.exe.write_bytes(b"synthetic")
        os.link(self.exe,self.alias)
        self.digest=hashlib.sha256(b"synthetic").hexdigest()
        self.signer="a"*64
        self.signed=dict(status="authenticode-trust-verified",publisher_verified=True,
                         signer_sha256=self.signer,execution_authorized=False)

    def aliases(self, paths=None):
        return system.inspect_aliases(self.exe,paths if paths is not None else
                                      [self.exe,self.alias],windows=self.windows)

    def check(self, digest=None, signer=None):
        return policy.inspect(self.exe,approved_sha256=self.digest if digest is None else digest,
                              approved_signer_sha256=self.signer if signer is None else signer)

    def test_alias_layout(self):
        self.assertEqual(self.aliases()["status"],"system-alias-layout-verified")

    def test_missing_alias(self):
        with self.assertRaises(ValueError): self.aliases([self.exe])

    def test_duplicate_alias(self):
        with self.assertRaises(ValueError): self.aliases([self.exe,self.exe])

    def test_extra_hardlink(self):
        os.link(self.exe,self.windows/"extra.exe")
        with self.assertRaises(ValueError): self.aliases()

    def test_unexpected_alias(self):
        other=self.windows/"extra.exe"
        self.alias.rename(other)
        with self.assertRaises(ValueError): self.aliases([self.exe,other])

    def test_distinct_file_identity(self):
        self.alias.unlink()
        self.alias.write_bytes(b"synthetic")
        os.link(self.exe,self.windows/"extra.exe")
        os.link(self.alias,self.windows/"extra2.exe")
        with self.assertRaises(ValueError): self.aliases()

    def test_wrong_system_path(self):
        with self.assertRaises(ValueError):
            system.inspect_aliases(self.alias,[self.exe,self.alias],windows=self.windows)

    def test_policy_success(self):
        with patch.object(system,"inspect",return_value=self.aliases()), patch.object(signature,"inspect",return_value=self.signed):
            result=self.check()
        self.assertEqual(result["sha256"],self.digest)
        self.assertIs(result["execution_authorized"],False)

    def test_wrong_binary_digest(self):
        with patch.object(system,"inspect",return_value=self.aliases()), patch.object(signature,"inspect") as signed:
            with self.assertRaises(ValueError): self.check(digest="0"*64)
            signed.assert_not_called()

    def test_invalid_digest(self):
        with patch.object(system,"inspect") as aliases:
            with self.assertRaises(ValueError): self.check(signer="invalid")
            aliases.assert_not_called()

    def test_signer_mismatch(self):
        with patch.object(system,"inspect",return_value=self.aliases()), patch.object(signature,"inspect",return_value=dict(self.signed,signer_sha256="b"*64)):
            with self.assertRaises(ValueError): self.check()

    def test_unverified_publisher(self):
        with patch.object(system,"inspect",return_value=self.aliases()), patch.object(signature,"inspect",return_value=dict(self.signed,publisher_verified=False)):
            with self.assertRaises(ValueError): self.check()

    def test_execution_authority_rejected(self):
        with patch.object(system,"inspect",return_value=self.aliases()), patch.object(signature,"inspect",return_value=dict(self.signed,execution_authorized=True)):
            with self.assertRaises(ValueError): self.check()

    def test_mutation_during_signature(self):
        def changed(*args,**kwargs):
            self.exe.write_bytes(b"changed")
            return self.signed
        with patch.object(system,"inspect",return_value=self.aliases()), patch.object(signature,"inspect",side_effect=changed):
            with self.assertRaises(ValueError): self.check()

    def test_alias_evidence_changed(self):
        before=self.aliases()
        with patch.object(system,"inspect",side_effect=[before,dict(before,aliases=[])]), patch.object(signature,"inspect",return_value=self.signed):
            with self.assertRaises(ValueError): self.check()

    @unittest.skipIf(os.name=="nt","non-Windows rejection")
    def test_native_apis_reject_non_windows(self):
        with self.assertRaises(ValueError): system.inspect(self.exe)
        with self.assertRaises(ValueError): signature.inspect(self.exe)


    def catalog_check(self):
        return policy.inspect_catalog(self.exe,approved_sha256=self.digest,
                                      approved_signer_sha256=self.signer)

    def catalog_evidence(self):
        return dict(signature_verified=True,execution_authorized=False,
                    signer_sha256=self.signer)

    def test_catalog_policy_success(self):
        with patch.object(system,"inspect",return_value=self.aliases()), patch.object(policy.catalog,"inspect",return_value=self.catalog_evidence()) as verify:
            result=self.catalog_check()
            verify.assert_called_once_with(self.exe,verify_signature=True)
        self.assertEqual(result["signer_sha256"],self.signer)
        self.assertIs(result["execution_authorized"],False)

    def test_catalog_policy_rejects_invalid_evidence(self):
        for key,value in (("signature_verified",False),("signer_sha256","b"*64),
                          ("execution_authorized",True)):
            with self.subTest(key=key):
                evidence=self.catalog_evidence()
                evidence[key]=value
                with patch.object(system,"inspect",return_value=self.aliases()), patch.object(policy.catalog,"inspect",return_value=evidence):
                    with self.assertRaises(ValueError): self.catalog_check()

    def test_catalog_policy_rejects_native_failure(self):
        with patch.object(system,"inspect",return_value=self.aliases()), patch.object(policy.catalog,"inspect",side_effect=ValueError("catalog trust rejected")):
            with self.assertRaises(ValueError): self.catalog_check()

    def test_catalog_policy_rejects_binary_drift(self):
        def changed(*args,**kwargs):
            self.exe.write_bytes(b"changed")
            return self.catalog_evidence()
        with patch.object(system,"inspect",return_value=self.aliases()), patch.object(policy.catalog,"inspect",side_effect=changed):
            with self.assertRaises(ValueError): self.catalog_check()
