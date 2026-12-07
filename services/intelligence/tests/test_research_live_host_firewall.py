import json
import shlex
import unittest
from unittest.mock import patch

from intelligence.research_live_egress import EgressBinding
from intelligence.research_live_host_firewall import DenyAdapter


class FakeHost:
    def __init__(self):
        self.chains={family:{"INPUT":[("-j","ACCEPT")],
                             "FORWARD":[("-j","DOCKER-USER"),("-j","ACCEPT")],
                             "DOCKER-USER":[("-j","RETURN")]}
                     for family in ("ipv4","ipv6")}
        self.links=[{"ifname":"lo"},{"ifname":"ens5"}]
        self.mutations=[]
        self.fail_at=None
        self.backend="nf_tables"

    def __call__(self,args):
        if args==["/usr/sbin/ip","-j","link","show"]:
            return json.dumps(self.links)
        family="ipv6" if args[0].endswith("ip6tables") else "ipv4"
        if args[1:]==["--version"]:
            return "iptables v1.8.10 ("+self.backend+")"
        assert args[1:5]==["-w","2","-t","filter"]
        op,chain,*rest=args[5:]
        rules=self.chains[family][chain]
        if op=="-S":
            head=["-N "+chain] if chain=="DOCKER-USER" else ["-P "+chain+" DROP"]
            return "\n".join(head+[shlex.join(("-A",chain)+r) for r in rules])
        self.mutations.append((family,op,chain,tuple(rest)))
        if self.fail_at==len(self.mutations):
            raise RuntimeError("Synthetic ambiguous mutation")
        if op=="-I":
            assert rest[0]=="1"
            rules.insert(0,tuple(rest[1:]))
        elif op=="-D":
            rules.remove(tuple(rest))
        else:
            raise AssertionError("Unexpected command")
        return ""


class DenyAdapterTests(unittest.TestCase):
    def setUp(self):
        self.binding=EgressBinding("bk-e89abcdef","ens5","10.252.217.0/24",
                                   "10.252.217.2","8.8.8.8","pilot-0123456789abcdef")
        self.host=FakeHost()
        with patch("intelligence.research_live_host_firewall.os.geteuid",return_value=0):
            self.adapter=DenyAdapter(self.binding,self.host)

    def test_install_verify_cleanup_preserves_unrelated_rules(self):
        original=json.dumps(self.host.chains,sort_keys=True)
        self.adapter.install()
        self.assertTrue(self.adapter.verify())
        self.assertEqual(len(self.host.mutations),6)
        self.assertTrue(all(m[1]=="-I" and m[3][-1]=="DROP" for m in self.host.mutations))
        self.adapter.remove_after_teardown()
        self.assertEqual(json.dumps(self.host.chains,sort_keys=True),original)
        self.assertEqual(len(self.host.mutations),12)

    def test_existing_bridge_blocks_install_and_removal(self):
        self.host.links.append({"ifname":self.binding.bridge})
        for operation in (self.adapter.install,self.adapter.remove_after_teardown):
            with self.assertRaises(ValueError):
                operation()
        self.assertEqual(self.host.mutations,[])

    def test_wrong_backend_or_forward_order_fails_before_mutation(self):
        self.host.backend="legacy"
        with self.assertRaises(ValueError):
            self.adapter.install()
        self.host.backend="nf_tables"
        self.host.chains["ipv6"]["FORWARD"].reverse()
        with self.assertRaises(ValueError):
            self.adapter.install()
        self.assertEqual(self.host.mutations,[])

    def test_partial_install_is_not_retried_or_automatically_removed(self):
        self.host.fail_at=3
        with self.assertRaises(RuntimeError):
            self.adapter.install()
        self.assertEqual(len(self.host.mutations),3)
        with self.assertRaises(ValueError):
            self.adapter.install()
        self.assertEqual(len(self.host.mutations),3)
        self.host.fail_at=None
        self.adapter.remove_after_teardown()
        self.assertFalse(any(self.binding.tag in r for chains in self.host.chains.values()
                             for rules in chains.values() for r in rules))

    def test_drift_and_duplicate_rules_block_verification(self):
        self.adapter.install()
        rules=self.host.chains["ipv4"]["DOCKER-USER"]
        rules.insert(0,("-j","ACCEPT"))
        with self.assertRaises(ValueError):
            self.adapter.verify()
        rules.pop(0)
        rules.append(rules[0])
        with self.assertRaises(ValueError):
            self.adapter.verify()
        before=len(self.host.mutations)
        with self.assertRaises(ValueError):
            self.adapter.remove_after_teardown()
        self.assertEqual(len(self.host.mutations),before)

    def test_nonroot_denied(self):
        with patch("intelligence.research_live_host_firewall.os.geteuid",return_value=33):
            with self.assertRaises(ValueError):
                DenyAdapter(self.binding,self.host)


if __name__=="__main__": unittest.main()
