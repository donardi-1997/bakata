"""Fast offline contracts for the independent commerce egress candidate."""
import importlib.util
import os
import shutil
import subprocess
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
SERVICE = ROOT / "services/commerce-proxy"
spec = importlib.util.spec_from_file_location("commerce_gateway", SERVICE / "gateway.py")
gateway = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gateway)
manage_spec = importlib.util.spec_from_file_location('commerce_manage', SERVICE / 'manage.py')
manage = importlib.util.module_from_spec(manage_spec)
manage_spec.loader.exec_module(manage)


class CommerceProxyTests(unittest.TestCase):
    def test_catalog_reader_source_parity(self):
        canonical = ROOT / "tools/dropify-quarantine/bakata-session-catalog-pilot.php"
        packaged = ROOT / "infra/commerce-proxy/mu-plugins/bakata-session-catalog-pilot.php"
        self.assertEqual(canonical.read_bytes(), packaged.read_bytes(),
                         "C1 must not overwrite the validated catalog reader with an older version")

    def test_catalog_reader_synthetic_scale(self):
        php = shutil.which("php")
        if php is None and os.environ.get("CI") != "true":
            self.skipTest("local PHP unavailable; required in CI")
        self.assertIsNotNone(php, "PHP required for catalog regression in CI")
        for fixture, args, receipt in [
            ("test_session_catalog_pilot.php", [], "SESSION_CATALOG_PROJECTION_PASS"),
            ("test_session_catalog_workflow.php", [], "SESSION_CATALOG_DEFAULT_DENIAL_PASS"),
            ("test_session_catalog_workflow.php", ["authorized-synthetic"], "SESSION_CATALOG_1000_SYNTHETIC_PASS"),
            ("test_session_catalog_workflow.php", ["full-authorized-synthetic"], "SESSION_CATALOG_10000_SYNTHETIC_PASS"),
        ]:
            with self.subTest(fixture=fixture, args=args):
                result = subprocess.run([php, str(SERVICE / fixture), *args],
                                        cwd=ROOT, text=True, capture_output=True, timeout=120)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn(receipt, result.stdout)

    def test_dns_bind_failure_closes_socket(self):
        sock = Mock()
        sock.bind.side_effect = OSError("fixture")
        with patch.object(gateway.socket, "socket", return_value=sock):
            with self.assertRaises(OSError):
                gateway.bind_dns()
        sock.close.assert_called_once()

    def test_dns_worker_does_not_refresh_if_listener_bind_fails(self):
        # This test exercises startup ordering, not OS signal delivery.
        # The real Linux faulthandler registration is platform-specific.
        sigusr1 = getattr(gateway.signal, "SIGUSR1", 10)
        with patch.object(gateway.signal, "SIGUSR1", sigusr1, create=True), \
             patch("faulthandler.register", create=True) as register, \
             patch.object(gateway, "bind_dns", side_effect=OSError("fixture")), \
             patch.object(gateway, "refresh") as refresh:
            with self.assertRaises(OSError):
                gateway.dns_worker()
            refresh.assert_not_called()
            register.assert_called_once_with(sigusr1, all_threads=True)

    def test_listener_exit_clears_health_and_terminates(self):
        with patch.object(gateway, "serve_dns", side_effect=OSError("fixture")), \
             patch.object(gateway, "nft") as nft, patch.object(gateway, "health") as health, \
             patch.object(gateway.os, "_exit", side_effect=SystemExit(1)) as terminate:
            with self.assertRaises(SystemExit):
                gateway.supervised_dns(Mock())
            nft.assert_called_once_with("flush set inet commerce provider\n")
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
