import os
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import research_boot_production_preflight as p


class PairTests(unittest.TestCase):
    def setUp(self):
        self.plan=SimpleNamespace(run="pilot-fixture",until=10,worker_image="w",database_image="d",
                                  proxy_image="p",root=Path("/tmp/fixture/run"),
                                  client_pki=Path("/tmp/fixture/run/pki/client"))
        self.binding=SimpleNamespace(**vars(self.plan),network_review_sha256="a"*64,
                                     database="db",proxy="px",private_network="pr",egress_network="eg")
        for name,value in (("_directory",None),("absent",True),("secure_file",None),("command","")):
            mock=patch.object(p,name,return_value=value)
            setattr(self,name,mock.start());self.addCleanup(mock.stop)

    def test_expired_exact_pair_is_read_only(self):
        p.check_pair(self.plan,"a"*64,self.binding,11)
        self.assertEqual(self.command.call_count,4)
        for call in self.command.call_args_list:
            self.assertIn("ls",call.args)
            self.assertIn("--filter",call.args)
        self.secure_file.assert_called_once_with(self.binding.root/"ledger.sqlite",0,33,0o640)

    def test_reject_drift(self):
        with self.assertRaisesRegex(ValueError,"Durable binding mismatch"):
            p.check_pair(self.plan,"b"*64,self.binding,11)
        self.command.assert_not_called()

    def test_reject_active(self):
        with self.assertRaisesRegex(ValueError,"Run not expired"):
            p.check_pair(self.plan,"a"*64,self.binding,10)
        self.command.assert_not_called()

    def test_reject_private_files(self):
        self.absent.return_value=False
        with self.assertRaisesRegex(ValueError,"Private runtime material remains"):
            p.check_pair(self.plan,"a"*64,self.binding,11)
        self.command.assert_not_called()

    def test_reject_exact_id_even_without_label(self):
        self.command.return_value="unexpected-container"
        with self.assertRaisesRegex(ValueError,"Published container still present"):
            p.check_pair(self.plan,"a"*64,self.binding,11)

    def test_reject_missing_binding(self):
        with self.assertRaisesRegex(ValueError,"Missing published binding"):
            p.check_pair(self.plan,"a"*64,None,11)
        self.command.assert_not_called()


if __name__=="__main__":unittest.main()
