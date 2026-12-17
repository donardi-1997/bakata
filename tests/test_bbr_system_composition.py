import sys
from pathlib import Path
import unittest
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts"))
import bab_system_policy as policy
import bab_system_acl as acl

class CompositionTests(unittest.TestCase):
    def setUp(self):
        self.path="synthetic"
        self.acl=dict(status="system-alias-acl-verified",checked=9,execution_authorized=False)
        self.evidence=dict(status="system-policy-evidence-verified",sha256="a"*64,
                           signer_sha256="b"*64,aliases=["a","b"],execution_authorized=False)
        for target,name,value in ((acl,"inspect",self.acl),
                                  (policy,"inspect_catalog",self.evidence),
                                  (policy.system,"inspect",{"aliases":["a","b"]})):
            p=patch.object(target,name,return_value=value)
            setattr(self,name if target is policy else ("acl_mock" if target is acl else "alias_mock"),p.start())
            self.addCleanup(p.stop)

    def run_policy(self):
        return policy.inspect_system(self.path,approved_sha256="a"*64,approved_signer_sha256="b"*64)

    def test_success(self):
        result=self.run_policy()
        self.assertEqual(result["status"],"system-shell-preflight-verified")
        self.assertEqual(result["acl_paths_checked"],9)
        self.assertIs(result["execution_authorized"],False)
        self.assertEqual(self.acl_mock.call_count,2)
        self.inspect_catalog.assert_called_once_with(self.path,approved_sha256="a"*64,approved_signer_sha256="b"*64)

    def test_initial_acl_rejection(self):
        for change in ({"status":"blocked"},{"checked":True},{"checked":1},{"execution_authorized":True}):
            self.acl_mock.return_value={**self.acl,**change}
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.run_policy()
        self.inspect_catalog.assert_not_called()

    def test_catalog_failure(self):
        self.inspect_catalog.side_effect=ValueError("signature rejected")
        with self.assertRaises(ValueError):
            self.run_policy()

    def test_final_acl_failure(self):
        self.acl_mock.side_effect=[self.acl,ValueError("ACL rejected")]
        with self.assertRaises(ValueError):
            self.run_policy()

    def test_acl_count_change(self):
        self.acl_mock.side_effect=[self.acl,{**self.acl,"checked":10}]
        with self.assertRaises(ValueError):
            self.run_policy()

    def test_alias_change(self):
        self.alias_mock.return_value={"aliases":["a","c"]}
        with self.assertRaises(ValueError):
            self.run_policy()
