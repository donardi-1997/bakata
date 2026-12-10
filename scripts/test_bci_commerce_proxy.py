"""Fast offline contracts for the independent commerce egress candidate."""
import importlib.util
from pathlib import Path
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SERVICE = ROOT / "services/commerce-proxy"
spec = importlib.util.spec_from_file_location("commerce_gateway", SERVICE / "gateway.py")
gateway = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gateway)


class CommerceProxyTests(unittest.TestCase):
    def test_only_public_ipv4(self):
        for value in ["127.0.0.1", "169.254.169.254", "10.1.2.3", "172.20.0.2",
                      "192.168.1.1", "100.64.0.1", "224.0.0.1", "::1", "2606:4700::1111"]:
            with self.subTest(address=value):
                self.assertFalse(gateway.public_ipv4(value))
        self.assertTrue(gateway.public_ipv4("1.1.1.1"))

    def test_atomic_set_update(self):
        with patch.object(gateway, "nft") as nft:
            gateway.replace_addresses(["1.1.1.1", "1.0.0.1"], 10)
            transaction = nft.call_args.args[0]
            self.assertIn("flush set inet commerce provider\nadd element", transaction)
            self.assertIn("timeout 10s", transaction)
            self.assertEqual(nft.call_count, 1)

    def test_private_mixed_answer_denied_without_update(self):
        with patch.object(gateway, "nft") as nft:
            for addresses in [[], ["1.1.1.1", "127.0.0.1"], ["::1"]]:
                with self.assertRaises(ValueError):
                    gateway.replace_addresses(addresses, 10)
            nft.assert_not_called()

    def test_only_dropify_authority(self):
        text = (SERVICE / "squid.conf").read_text()
        self.assertIn("acl exact_provider dstdomain api.dropi.co\n", text)
        self.assertIn("acl secure_port port 443\n", text)
        self.assertIn("http_access deny all", text)
        self.assertIn("wordpress_identity connect_only secure_port exact_provider", text)
        self.assertNotIn("ssl_bump", text)
        self.assertIn("access_log none", text)

    def test_no_docker_restart_bypass_or_published_ports(self):
        text = (SERVICE / "compose.yaml").read_text()
        self.assertIn('restart: "no"', text)
        self.assertNotIn("ports:", text)
        self.assertNotIn("privileged:", text)
        self.assertNotIn("docker.sock", text)
        self.assertIn("internal: true", text)


if __name__ == "__main__":
    unittest.main()
