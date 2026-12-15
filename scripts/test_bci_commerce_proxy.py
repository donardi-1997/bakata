"""Fast offline contracts for the independent commerce egress candidate."""
import importlib.util
from pathlib import Path
import sys
import time
import types
import unittest
from unittest.mock import Mock, call, patch

ROOT = Path(__file__).resolve().parents[1]
SERVICE = ROOT / "services/commerce-proxy"
spec = importlib.util.spec_from_file_location("commerce_gateway", SERVICE / "gateway.py")
gateway = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gateway)
manage_spec = importlib.util.spec_from_file_location('commerce_manage', SERVICE / 'manage.py')
manage = importlib.util.module_from_spec(manage_spec)
manage_spec.loader.exec_module(manage)


class _Reply:
    def __init__(self):
        self.rcode = None
        self.answer = []

    def set_rcode(self, code):
        self.rcode = code

    def to_wire(self):
        return b"reply"


class _Question:
    def __init__(self, name, rdtype):
        self.name = name
        self.rdtype = rdtype


def fake_dns(question, replies):
    """Minimal dns package so serve_dns runs without dnspython installed."""
    dns = types.ModuleType("dns")
    message = types.ModuleType("dns.message")
    def make_response(query):
        reply = _Reply()
        replies.append(reply)
        return reply
    message.from_wire = lambda data: types.SimpleNamespace(question=[question])
    message.make_response = make_response
    rcode = types.ModuleType("dns.rcode")
    rcode.REFUSED, rcode.SERVFAIL = "REFUSED", "SERVFAIL"
    rdatatype = types.ModuleType("dns.rdatatype")
    rdatatype.A, rdatatype.AAAA = "A", "AAAA"
    rrset = types.ModuleType("dns.rrset")
    rrset.from_text = lambda *arguments: arguments
    dns.message, dns.rcode, dns.rdatatype, dns.rrset = message, rcode, rdatatype, rrset
    return {"dns": dns, "dns.message": message, "dns.rcode": rcode,
            "dns.rdatatype": rdatatype, "dns.rrset": rrset}


class CommerceProxyTests(unittest.TestCase):
    def test_dns_bind_failure_closes_socket(self):
        sock = Mock()
        sock.bind.side_effect = OSError("fixture")
        with patch.object(gateway.socket, "socket", return_value=sock):
            with self.assertRaises(OSError):
                gateway.bind_dns()
        sock.close.assert_called_once()

    def test_dns_worker_does_not_refresh_if_listener_bind_fails(self):
        # faulthandler.register/SIGUSR1 are POSIX-only diagnostics.
        with patch.object(gateway, "bind_dns", side_effect=OSError("fixture")), \
             patch.object(gateway, "refresh") as refresh, \
             patch("faulthandler.register", create=True), \
             patch.object(gateway.signal, "SIGUSR1", 10, create=True):
            with self.assertRaises(OSError):
                gateway.dns_worker()
            refresh.assert_not_called()

    def test_listener_exit_clears_health_and_terminates(self):
        with patch.object(gateway, "serve_dns", side_effect=OSError("fixture")), \
             patch.object(gateway, "clear_addresses") as clear, \
             patch.object(gateway, "health") as health, \
             patch.object(gateway.os, "_exit", side_effect=SystemExit(1)) as terminate:
            with self.assertRaises(SystemExit):
                gateway.supervised_dns(Mock())
            self.assertEqual(clear.call_args_list,
                             [call(host) for host in gateway.HOSTS])
            health.assert_called_once_with(False)
            terminate.assert_called_once_with(1)

    def test_install_readiness_waits_and_rechecks_health(self):
        states = [{"State": {"Running": True, "Health": {"Status": "starting"}}},
                  {"State": {"Running": True, "Health": {"Status": "healthy"}}}]
        with patch.object(manage, "inspect", side_effect=states), \
             patch.object(manage.time, "sleep") as sleep, patch.object(manage, "docker") as docker:
            manage.wait_gateway_ready("fixture")
            sleep.assert_called_once_with(1)
            self.assertEqual(docker.call_count, 2)
            self.assertEqual(docker.call_args.args[-1], "--health")

    def test_unhealthy_gateway_times_out_without_exec(self):
        with patch.object(manage, "inspect", return_value={"State": {"Running": True, "Health": {"Status": "unhealthy"}}}), \
             patch.object(manage, "docker") as docker:
            with self.assertRaisesRegex(RuntimeError, "readiness timeout"):
                manage.wait_gateway_ready("fixture", timeout=0)
            docker.assert_not_called()

    def test_service_restart_preserves_wordpress_network(self):
        unit = (SERVICE / "bakata-commerce-proxy.service").read_text()
        self.assertIn("PartOf=docker.service", unit)
        self.assertIn("After=docker.service network-online.target", unit)
        self.assertIn("--no-build --pull never --exit-code-from gateway", unit)
        self.assertIn("ExecStop=/usr/bin/docker compose -f compose.yaml stop gateway", unit)
        self.assertNotIn("compose -f compose.yaml down", unit)
        self.assertIn("Restart=always", unit)

    def test_only_public_ipv4(self):
        for value in ["127.0.0.1", "169.254.169.254", "10.1.2.3", "172.20.0.2",
                      "192.168.1.1", "100.64.0.1", "224.0.0.1", "::1", "2606:4700::1111"]:
            with self.subTest(address=value):
                self.assertFalse(gateway.public_ipv4(value))
        self.assertTrue(gateway.public_ipv4("1.1.1.1"))
        self.assertTrue(gateway.public_ipv4("8.8.8.8"))

    def test_atomic_set_update_per_provider(self):
        for host in gateway.HOSTS:
            with self.subTest(host=host), patch.object(gateway, "nft") as nft:
                gateway.replace_addresses(host, ["1.1.1.1", "1.0.0.1"], 10)
                transaction = nft.call_args.args[0]
                name = gateway.PROVIDERS[host]
                self.assertIn(f"flush set inet commerce {name}\nadd element", transaction)
                self.assertIn("timeout 10s", transaction)
                self.assertEqual(nft.call_count, 1)

    def test_provider_sets_do_not_share_updates(self):
        dropi, mercado = gateway.HOSTS
        with patch.object(gateway, "nft") as nft:
            gateway.replace_addresses(dropi, ["1.1.1.1"], 10)
            gateway.replace_addresses(mercado, ["8.8.8.8"], 10)
            first, second = (item.args[0] for item in nft.call_args_list)
            self.assertIn(gateway.PROVIDERS[dropi], first)
            self.assertNotIn(gateway.PROVIDERS[mercado], first)
            self.assertIn(gateway.PROVIDERS[mercado], second)
            self.assertNotIn(gateway.PROVIDERS[dropi], second)

    def test_private_mixed_answer_denied_without_update(self):
        for host in gateway.HOSTS:
            with self.subTest(host=host), patch.object(gateway, "nft") as nft:
                for addresses in [[], ["1.1.1.1", "127.0.0.1"], ["::1"]]:
                    with self.assertRaises(ValueError):
                        gateway.replace_addresses(host, addresses, 10)
                nft.assert_not_called()

    def test_invalid_ttl_and_unknown_provider_denied(self):
        with patch.object(gateway, "nft") as nft:
            for ttl in [0, -1, gateway.MAX_TTL + 1]:
                with self.assertRaises(ValueError):
                    gateway.replace_addresses(gateway.HOSTS[0], ["1.1.1.1"], ttl)
            with self.assertRaises(ValueError):
                gateway.replace_addresses("third-party.invalid.", ["1.1.1.1"], 10)
            nft.assert_not_called()

    def test_exact_provider_names_only(self):
        self.assertEqual(set(gateway.HOSTS),
                         {"api.dropi.co.", "api.mercadopago.com."})
        for host in gateway.HOSTS:
            self.assertEqual(gateway.provider_for(host.upper()), host)
        for name in ["api.dropi.co.evil.", "sub.api.dropi.co.",
                     "api.mercadopago.com.evil.", "mercadopago.com.",
                     "example.invalid."]:
            with self.subTest(name=name):
                self.assertIsNone(gateway.provider_for(name))

    def serve(self, question, snapshots):
        replies = []
        sock = Mock()
        sock.recvfrom.side_effect = [(b"query", ("peer", 1)), StopIteration]
        with patch.dict(sys.modules, fake_dns(question, replies)), \
             patch.dict(gateway.SNAPSHOTS, snapshots, clear=True):
            with self.assertRaises(StopIteration):
                gateway.serve_dns(sock)
        sock.sendto.assert_called_once_with(b"reply", ("peer", 1))
        return replies[0]

    def test_dns_refuses_third_party_and_unapproved_types(self):
        dropi, mercado = gateway.HOSTS
        future = time.monotonic() + 60
        snapshots = {dropi: (("1.1.1.1",), future),
                     mercado: (("8.8.8.8",), future)}
        reply = self.serve(_Question("third-party.invalid.", "A"), snapshots)
        self.assertEqual(reply.rcode, "REFUSED")
        self.assertEqual(reply.answer, [])
        reply = self.serve(_Question(dropi, "AAAA"), snapshots)
        self.assertIsNone(reply.rcode)
        self.assertEqual(reply.answer, [])
        reply = self.serve(_Question(dropi, "TXT"), snapshots)
        self.assertEqual(reply.rcode, "REFUSED")

    def test_dns_provider_down_or_expired_does_not_affect_other(self):
        dropi, mercado = gateway.HOSTS
        future = time.monotonic() + 60
        for failed in [((), 0.0), (("1.1.1.1",), 0.0)]:
            with self.subTest(failed=failed):
                snapshots = {dropi: failed, mercado: (("8.8.8.8",), future)}
                reply = self.serve(_Question(dropi, "A"), snapshots)
                self.assertEqual(reply.rcode, "SERVFAIL")
                reply = self.serve(_Question(mercado, "A"), snapshots)
                self.assertIsNone(reply.rcode)
                self.assertEqual(reply.answer[0][0], mercado)
                self.assertEqual(reply.answer[0][-1], "8.8.8.8")

    def test_one_provider_failure_keeps_other_fresh(self):
        dropi, mercado = gateway.HOSTS
        def resolve(host):
            if host == dropi:
                raise OSError("fixture")
            return object()
        snapshots = {dropi: (("1.1.1.1",), time.monotonic() + 60),
                     mercado: (("8.8.8.8",), time.monotonic() + 60)}
        with patch.dict(gateway.SNAPSHOTS, snapshots, clear=True), \
             patch.object(gateway, "resolve_once", side_effect=resolve), \
             patch.object(gateway, "a_records", return_value=("8.8.8.8",)), \
             patch.object(gateway, "answer_ttl", return_value=30), \
             patch.object(gateway, "replace_addresses") as replace, \
             patch.object(gateway, "clear_addresses") as clear, \
             patch.object(gateway, "print"):
            gateway.refresh_host(dropi)
            self.assertEqual(gateway.SNAPSHOTS[dropi], ((), 0.0))
            self.assertTrue(gateway.SNAPSHOTS[mercado][0])
            gateway.refresh_host(mercado)
            clear.assert_called_once_with(dropi)
            replace.assert_called_once_with(mercado, ("8.8.8.8",), 30)
            self.assertGreater(gateway.SNAPSHOTS[mercado][1], time.monotonic())

    def test_health_requires_every_provider_fresh(self):
        dropi, mercado = gateway.HOSTS
        future = time.monotonic() + 60
        for snapshots, expected in [
            ({dropi: (("1.1.1.1",), future), mercado: (("8.8.8.8",), future)}, True),
            ({dropi: (("1.1.1.1",), future), mercado: ((), 0.0)}, False),
            ({dropi: ((), 0.0), mercado: (("8.8.8.8",), future)}, False),
            ({dropi: (("1.1.1.1",), 0.0), mercado: (("8.8.8.8",), future)}, False),
        ]:
            with self.subTest(expected=expected), \
                 patch.dict(gateway.SNAPSHOTS, snapshots, clear=True), \
                 patch.object(gateway, "health") as health:
                self.assertEqual(gateway.publish_health(), expected)
                if expected:
                    self.assertTrue(health.call_args.args[0])
                    self.assertGreater(health.call_args.args[1], 0)
                else:
                    health.assert_called_once_with(False)

    def test_only_exact_provider_authority(self):
        text = (SERVICE / "squid.conf").read_text()
        self.assertIn("acl exact_providers dstdomain api.dropi.co api.mercadopago.com\n", text)
        self.assertIn("acl secure_port port 443\n", text)
        self.assertIn("acl connect_only method CONNECT\n", text)
        self.assertIn("http_access allow wordpress_identity connect_only secure_port exact_providers", text)
        self.assertIn("http_access deny all", text)
        self.assertNotIn("ssl_bump", text)
        self.assertIn("access_log none", text)
        self.assertIn("cache deny all", text)
        self.assertEqual(text.count("https_port "), 1)
        self.assertNotIn("http_port", text)
        self.assertNotIn("0.0.0.0", text)

    def test_kernel_guard_separates_sets_and_denies_bypass(self):
        squid_uid, dns_uid = 1000, 1001
        text = gateway.guard_script(squid_uid, dns_uid)
        for name in gateway.PROVIDERS.values():
            self.assertIn(f"set {name} {{ type ipv4_addr; flags timeout; }}", text)
            self.assertIn(
                f"meta skuid {squid_uid} ip daddr @{name} tcp dport 443 accept", text)
        self.assertEqual(text.count("policy drop"), 3)
        self.assertNotIn("tcp dport 80", text)
        self.assertIn(
            f"meta skuid {dns_uid} ip daddr {{ 1.1.1.1, 1.0.0.1 }} udp dport 53 accept", text)
        self.assertNotIn(f"meta skuid {dns_uid} ip daddr @", text)
        for line in text.splitlines():
            if f"skuid {squid_uid}" in line and line.endswith("accept"):
                self.assertRegex(
                    line, r"ip daddr @(dropi|mercadopago) tcp dport 443 accept$")

    def test_no_docker_restart_bypass_or_published_ports(self):
        text = (SERVICE / "compose.yaml").read_text()
        self.assertIn('restart: "no"', text)
        self.assertNotIn("ports:", text)
        self.assertNotIn("privileged:", text)
        self.assertNotIn("docker.sock", text)
        self.assertIn("internal: true", text)


if __name__ == "__main__":
    unittest.main()
