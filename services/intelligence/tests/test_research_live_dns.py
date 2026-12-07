import unittest
from intelligence.research_live_dns import DnsBoundary


class DnsBoundaryTests(unittest.TestCase):
    def test_exact_static_hosts(self):
        b=DnsBoundary("10.252.218.3","8.8.8.8")
        self.assertEqual(b.host_args(),("--add-host","proxy.research.invalid:10.252.218.3",
                                       "--add-host","api.dropi.co:8.8.8.8"))
        for proxy,provider in (("127.0.0.1","8.8.8.8"),("10.0.0.3","127.0.0.1"),
                               ("10.0.0.3","api.dropi.co")):
            with self.assertRaises(ValueError):DnsBoundary(proxy,provider)

    def test_deny_pre_nat_and_both_protocols(self):
        b=DnsBoundary("10.252.218.3","8.8.8.8")
        r=b.rules()
        self.assertEqual(r["ipv4"][0],("-d","127.0.0.11/32","-j","DROP"))
        self.assertEqual(r["ipv4"][1:],r["ipv6"])
        self.assertTrue(b.verify_prefixes(r))
        with self.assertRaises(ValueError):b.verify_prefixes({"ipv4":r["ipv4"]})
        with self.assertRaises(ValueError):b.verify_prefixes({**r,"ipv4":r["ipv4"][1:]})
        with self.assertRaises(ValueError):b.verify_prefixes({**r,"ipv6":(("-j","ACCEPT"),)+r["ipv6"]})


if __name__=="__main__":unittest.main()
