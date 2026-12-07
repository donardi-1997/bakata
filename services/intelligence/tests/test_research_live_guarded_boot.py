from dataclasses import replace
from pathlib import Path
import unittest

from intelligence.research_live_egress import EgressBinding
from intelligence.research_live_shape import ShapePlan,fixed_args,proxy_env
from intelligence.research_live_guarded_boot import verify_proxy_routes,PROBE


class GuardedBootTests(unittest.TestCase):
    def setUp(self):
        boundary=EgressBinding("bk-e89abcdef","ens5","10.252.217.0/24",
                               "10.252.217.2","8.8.8.8","pilot-0123456789abcdef")
        root=Path("/private/runs")/boundary.run
        self.plan=ShapePlan(boundary,"10.252.218.0/24","10.252.218.3","10.252.218.2",300,
                            "sha256:"+"1"*64,"sha256:"+"2"*64,"sha256:"+"3"*64,
                            root,root/"pki-test"/"client",guarded_proxy=True)
        self.routes=[{"dst":"default","gateway":"10.252.217.1","dev":"eth1"},
                     {"dst":"10.252.217.0/24","scope":"link","dev":"eth1"},
                     {"dst":"10.252.218.0/24","scope":"link","dev":"eth0"}]

    def test_guarded_arguments(self):
        args=fixed_args(self.plan,"proxy","a"*64)
        for k,v in proxy_env(self.plan).items():self.assertIn(k+"="+v,args)
        self.assertIn("type=bind,src="+str(self.plan.root/"proxy-gate")+",dst=/run/bakata-proxy-gate,readonly",args)
        self.assertNotIn("BAKATA_RESEARCH_LIVE_PROXY=1",fixed_args(self.plan,"database","a"*64))
        self.assertNotIn("BAKATA_RESEARCH_LIVE_PROXY=1",fixed_args(replace(self.plan,guarded_proxy=False),"proxy","a"*64))
        compile(PROBE,"probe","exec")

    def test_exact_routes(self):
        verify_proxy_routes(self.routes,self.plan)
        for rows in (self.routes[1:],
                     [{**self.routes[0],"gateway":"10.252.218.1"},*self.routes[1:]],
                     [{**self.routes[0],"dev":"eth0"},*self.routes[1:]],
                     self.routes+[{"dst":"169.254.169.254"}],
                     [self.routes[0],self.routes[1],self.routes[1]]):
            with self.subTest(rows=rows),self.assertRaises(ValueError):
                verify_proxy_routes(rows,self.plan)


if __name__=="__main__":unittest.main()
