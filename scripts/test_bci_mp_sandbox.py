import os
import json
import shutil
import subprocess
from pathlib import Path
import tempfile
import unittest

import yaml

import mp_sandbox


ROOT = Path(__file__).resolve().parents[1]
SANDBOX = ROOT / "infra" / "mp-sandbox"


class MpSandboxTest(unittest.TestCase):
    def test_generated_env_is_local_and_unique(self):
        first = mp_sandbox.generated_env(port=18091)
        second = mp_sandbox.generated_env(port=18092)
        self.assertEqual(first["WP_URL"], "http://localhost:18091")
        self.assertEqual(second["WP_URL"], "http://localhost:18092")
        self.assertEqual(first["MP_WP_PORT"], "18091")
        for key in ("WP_ADMIN_PASSWORD", "DB_PASSWORD", "DB_ROOT_PASSWORD"):
            self.assertGreaterEqual(len(first[key]), 24)
            self.assertNotEqual(first[key], second[key])
        self.assertEqual(first["BAKATA_MP_SANDBOX_REFUNDS"], "0")

    def test_env_roundtrip(self):
        values = mp_sandbox.generated_env(port=18093)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / ".env"
            mp_sandbox.write_env(values, path)
            self.assertEqual(mp_sandbox.read_env(path), values)
            self.assertFalse(path.read_text(encoding="utf-8").startswith("WP_ADMIN_PASSWORD"))

    def test_urls_follow_the_single_local_origin(self):
        urls = mp_sandbox.urls({"WP_URL": "http://localhost:18094"})
        self.assertEqual(urls["admin"], "http://localhost:18094/wp-admin/")
        self.assertEqual(urls["mp_settings"],
                         "http://localhost:18094/wp-admin/admin.php?page=mercadopago-settings")
        self.assertNotIn("//wp-admin", urls["admin"])

    def test_archive_hash_rejects_a_different_archive(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "plugin.zip"
            path.write_bytes(b"not the official archive")
            with self.assertRaises(ValueError):
                mp_sandbox.verify_archive(path, "mercadopago")
            with self.assertRaises(ValueError):
                mp_sandbox.verify_archive(path, "unknown")

    def test_compose_is_localhost_only_and_isolated(self):
        document = yaml.safe_load((SANDBOX / "compose.yaml").read_text(encoding="utf-8"))
        services = document["services"]
        for name, service in services.items():
            self.assertIn("@sha256:", service["image"], name)
            self.assertNotIn("privileged", service, name)
            self.assertNotEqual(service.get("network_mode"), "host", name)
            self.assertNotEqual(service.get("pid"), "host", name)
        self.assertEqual(list(services["wordpress"]["ports"]),
                         ["127.0.0.1:${MP_WP_PORT:-8091}:80"])
        for name in ("db", "cli"):
            self.assertFalse(services[name].get("ports"), name)
        self.assertTrue(document["networks"]["mp_private"]["internal"])
        self.assertEqual(services["db"]["networks"], ["mp_private"])
        self.assertIn("mp_edge", services["wordpress"]["networks"])
        environment = services["wordpress"]["environment"]
        self.assertIn("WP_HTTP_BLOCK_EXTERNAL", environment["WORDPRESS_CONFIG_EXTRA"])
        self.assertIn("api.mercadopago.com", environment["WORDPRESS_CONFIG_EXTRA"])

    def test_guard_fails_closed_and_never_logs_tokens(self):
        guard = (SANDBOX / "mu-plugins" / "mp-sandbox-guard.php").read_text(encoding="utf-8")
        for required in (
            "hash_equals",
            "pre_http_request",
            "pre_wp_mail",
            "api.mercadopago.com",
            "test_user",
            "checkbox_checkout_test_mode",
            "woocommerce_available_payment_gateways",
            "woocommerce_store_api_checkout_order_processed",
        ):
            self.assertIn(required, guard)
        for forbidden in ("error_log(", "var_dump(", "print_r("):
            self.assertNotIn(forbidden, guard)

    def test_setup_installs_the_pinned_official_plugin_without_tokens(self):
        setup = (SANDBOX / "bootstrap.sh").read_text(encoding="utf-8")
        self.assertIn("woocommerce-mercadopago", setup)
        self.assertIn('= "8.11.0"', setup)
        self.assertIn('= "11.3.1"', setup)
        self.assertIn("woocommerce_custom_orders_table_enabled yes", setup)
        self.assertIn("checkbox_checkout_test_mode yes", setup)
        self.assertNotIn("_mp_access_token", setup)
        self.assertNotIn("_mp_public_key", setup)

    def test_order_verifier_is_canonical_and_prints_no_credentials(self):
        verifier = (SANDBOX / "tools" / "verify-order.php").read_text(encoding="utf-8")
        for required in (
            "--self-test",
            "WCQA-",
            "test_user",
            "transaction_amount_refunded",
            "get_total_refunded",
            "wp_remote_get",
            "bakata_mp_sandbox_payment_failures",
        ):
            self.assertIn(required, verifier)
        for forbidden in ("var_dump(", "print_r(", "echo $token", "error_log("):
            self.assertNotIn(forbidden, verifier)

    @unittest.skipUnless(shutil.which("php"), "PHP CLI not installed")
    def test_order_verifier_executes_offline_without_wordpress(self):
        result = subprocess.run(
            ["php", str(SANDBOX / "tools" / "verify-order.php"), "--self-test"],
            capture_output=True, text=True, timeout=30, check=True,
        )
        self.assertEqual(json.loads(result.stdout), {"self_test": "ok", "cases": 58})

    def test_sandbox_env_is_gitignored(self):
        ignore = (SANDBOX / ".gitignore").read_text(encoding="utf-8").splitlines()
        self.assertIn(".env", ignore)
        self.assertIn("fixtures/", ignore)
        self.assertEqual(os.path.basename(mp_sandbox.ENV_PATH), ".env")


if __name__ == "__main__":
    unittest.main()
