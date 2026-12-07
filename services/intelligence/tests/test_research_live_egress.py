from dataclasses import replace
import unittest

from intelligence.research_live_egress import EgressBinding


class EgressContractTests(unittest.TestCase):
    def setUp(self):
        self.binding=EgressBinding("bk-e89abcdef","ens5","10.252.217.0/24",
                                   "10.252.217.2","8.8.8.8","pilot-0123456789abcdef")

    def test_deny_is_default_and_ipv6_stays_closed(self):
        closed=self.binding.rules()
        opened=self.binding.rules(allow_provider=True)
        self.assertEqual(closed["ipv6"],opened["ipv6"])
        self.assertEqual(closed["ipv4"]["INPUT"],opened["ipv4"]["INPUT"])
        self.assertTrue(all(rule[-1]=="DROP" for chain in closed.values()
                            for rules in chain.values() for rule in rules))
        self.assertEqual(opened["ipv4"]["DOCKER-USER"][2:],closed["ipv4"]["DOCKER-USER"])

    def test_only_proxy_to_pinned_https_and_established_return(self):
        outgoing,incoming,*denied=self.binding.rules(allow_provider=True)["ipv4"]["DOCKER-USER"]
        self.assertEqual(outgoing[:8],("-s","10.252.217.2/32","-d","8.8.8.8/32","-i",self.binding.bridge,"-o","ens5"))
        self.assertIn("--dport",outgoing)
        self.assertEqual(outgoing[outgoing.index("--dport")+1],"443")
        self.assertEqual(incoming[incoming.index("--sport")+1],"443")
        self.assertEqual(incoming[incoming.index("--ctstate")+1],"ESTABLISHED")
        self.assertEqual([rule[-1] for rule in (outgoing,incoming,*denied)],["ACCEPT","ACCEPT","DROP","DROP"])

    def test_prefix_verification_fails_closed(self):
        expected=self.binding.rules(allow_provider=True)
        self.assertTrue(self.binding.verify_prefixes(expected,allow_provider=True))
        for family,chain in (("ipv4","INPUT"),("ipv4","DOCKER-USER"),("ipv6","DOCKER-USER")):
            for prefix in ((),(("-j","ACCEPT"),),tuple(reversed(expected[family][chain]))):
                if prefix==expected[family][chain]:
                    continue
                actual={f:dict(v) for f,v in expected.items()}
                actual[family][chain]=prefix
                with self.assertRaises(ValueError):
                    self.binding.verify_prefixes(actual,allow_provider=True)
        with self.assertRaises(ValueError):
            self.binding.verify_prefixes(self.binding.rules(),allow_provider=True)

    def test_atomic_transactions_only_change_two_ipv4_rules(self):
        closed=self.binding.rules()
        opened=self.binding.rules(allow_provider=True)
        for target,state,operation in ((True,closed,b"-I DOCKER-USER 1 "),
                                       (False,opened,b"-D DOCKER-USER ")):
            frame=self.binding.transition_payload(state,allow_provider=target)
            lines=frame.splitlines()
            self.assertEqual(lines[0],b"*filter")
            self.assertEqual(lines[-1],b"COMMIT")
            self.assertEqual(len(lines),4)
            self.assertTrue(all(line.startswith(operation) and line.endswith(b"-j ACCEPT")
                                for line in lines[1:3]))
            self.assertNotIn(b"DROP",frame)
            self.assertNotIn(b"INPUT",frame)
        with self.assertRaises(ValueError):
            self.binding.transition_payload(opened,allow_provider=True)
        with self.assertRaises(ValueError):
            self.binding.transition_payload(closed,allow_provider=False)
        drift={f:dict(chains) for f,chains in closed.items()}
        drift["ipv4"]["DOCKER-USER"]+=closed["ipv4"]["DOCKER-USER"][:1]
        with self.assertRaises(ValueError):
            self.binding.transition_payload(drift,allow_provider=True)

    def test_reject_noncanonical_or_broad_scope(self):
        for change in ({"bridge":"docker0"},{"uplink":"bk-e89abcdef"},
                       {"subnet":"10.0.0.0/8"},{"proxy":"10.252.217.1"},
                       {"proxy":"172.18.0.2"},{"provider":"169.254.169.254"},
                       {"provider":"api.dropi.co"},{"run":"pilot-other"}):
            with self.subTest(change=change),self.assertRaises(ValueError):
                replace(self.binding,**change)
        with self.assertRaises(ValueError):
            self.binding.rules(allow_provider=1)


if __name__=="__main__": unittest.main()
