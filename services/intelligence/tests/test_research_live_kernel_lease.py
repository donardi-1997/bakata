import unittest

from intelligence.research_live_egress import EgressBinding
from intelligence.research_live_kernel_lease import KernelLease, MAX_LEASE_SECONDS


class KernelLeaseTests(unittest.TestCase):
    def setUp(self):
        self.binding=EgressBinding("bk-e89abcdef","ens5","10.252.217.0/24",
                                   "10.252.217.2","8.8.8.8","pilot-0123456789abcdef")
        self.lease=KernelLease(self.binding)

    def test_empty_set_and_independent_scoped_drop(self):
        payload=self.lease.install_payload().decode()
        self.assertTrue(payload.startswith("create table inet bk_guard_0123456789abcdef\n"))
        self.assertIn("add set inet bk_guard_0123456789abcdef lease { type ipv4_addr; flags timeout; }",payload)
        self.assertNotIn("add element",payload)
        self.assertEqual(payload.count("priority -10; policy accept;"),3)
        self.assertIn('iifname "bk-e89abcdef" drop',payload)
        self.assertIn('oifname "bk-e89abcdef" drop',payload)
        self.assertIn("ip daddr @lease tcp dport 443 ct state { new, established } accept",payload)
        self.assertIn("ip saddr @lease ip daddr 10.252.217.2 tcp sport 443 ct state established accept",payload)
        self.assertNotIn("flush ruleset",payload)

    def test_grant_exact_ip_and_deadline(self):
        self.assertEqual(self.lease.grant_payload(now=100,until=103),
                         b"add element inet bk_guard_0123456789abcdef lease { 8.8.8.8 timeout 3s }\n")
        for now,until in ((0,0),(1,0),(0,MAX_LEASE_SECONDS+1),(True,4),(0,1.5)):
            with self.subTest(now=now,until=until),self.assertRaises(ValueError):
                self.lease.grant_payload(now=now,until=until)

    def test_revoke_keeps_table_and_rules(self):
        self.assertEqual(self.lease.revoke_payload(),
                         b"flush set inet bk_guard_0123456789abcdef lease\n")
        with self.assertRaises(ValueError):
            KernelLease(None)


if __name__=="__main__":unittest.main()
