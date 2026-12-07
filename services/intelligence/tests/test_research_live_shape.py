import unittest
from pathlib import Path
from dataclasses import replace
from intelligence.research_live_egress import EgressBinding
from intelligence.research_live_shape import ShapePlan, network_args, fixed_args


class ShapeTests(unittest.TestCase):
    def setUp(self):
        b=EgressBinding("bk-e89abcdef","ens5","10.252.217.0/24",
                        "10.252.217.2","8.8.8.8","pilot-0123456789abcdef")
        root=Path("/private/runs")/b.run
        self.plan=ShapePlan(b,"10.252.218.0/24","10.252.218.3","10.252.218.2",300,
                            "sha256:"+"1"*64,"sha256:"+"2"*64,"sha256:"+"3"*64,
                            root,root/"pki-test"/"client")

    def test_separate_networks_and_static_hosts(self):
        private=network_args(self.plan,"private")
        external=network_args(self.plan,"egress")
        self.assertIn("--internal",private)
        self.assertNotIn("--internal",external)
        self.assertIn("com.docker.network.bridge.gateway_mode_ipv4=isolated",private)
        self.assertIn("com.docker.network.bridge.name=bk-e89abcdef",external)
        self.assertIn("--ipv6=false",private)
        self.assertIn("--ipv6=false",external)
        for role,ip in (("database","10.252.218.2"),("proxy","10.252.218.3")):
            args=fixed_args(self.plan,role,"a"*64)
            self.assertEqual(args[0],"create")
            self.assertIn("--pull=never",args)
            self.assertEqual(args[args.index("--ip")+1],ip)
            self.assertIn("api.dropi.co:8.8.8.8",args)
            self.assertNotIn("BAKATA_RESEARCH_LIVE_PROXY=1",args)
            self.assertNotIn("--publish",args)
        self.assertIn("proxy.research.invalid:10.252.218.3",fixed_args(self.plan,"database","a"*64))

    def test_reject_invalid_plan(self):
        for change in ({"private_subnet":"10.252.217.0/24"},
                       {"private_subnet":"10.0.0.0/8"},
                       {"database_private":self.plan.proxy_private},
                       {"proxy_private":"10.252.218.1"},
                       {"proxy_image":self.plan.worker_image},
                       {"root":Path("/foreign")}):
            with self.subTest(change=change),self.assertRaises(ValueError):
                replace(self.plan,**change)


if __name__=="__main__":unittest.main()
