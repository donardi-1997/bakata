"""Opt-in actual Woo/Blocks/admin boot; network-isolated, no provider credentials."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile
import time
import unittest
import uuid
import zipfile

from patch_mp_admin_outage import build, PATCHED, ROOT
from test_bci_runtime_manifest import build_release, unseal
from test_runtime_wp_db_rehearsal import WordPressDatabaseRehearsal, DB


@unittest.skipUnless(os.name == "posix" and os.getenv("BAKATA_MP_OUTAGE_TEST") == "1",
                     "opt-in isolated MP/Woo admin boot")
class MercadoPagoOutageSandbox(WordPressDatabaseRehearsal):
    __unittest_skip__ = False
    test_migration_requires_data_restore_not_just_code_rollback = None

    def cli(self, *args):
        return self.docker(
            "run", "--rm", "--pull=never", "--network", self.network, "--user", "33:33",
            "--mount", f"type=volume,source={self.wp_volume},target=/var/www/html",
            "--mount", f"type=bind,source={self.fixtures},target=/fixtures,readonly",
            "--mount", f"type=bind,source={self.guard},target=/var/www/html/wp-content/mu-plugins,readonly",
            "-e", "WORDPRESS_DB_HOST=" + self.db, "-e", "WORDPRESS_DB_NAME=proof",
            "-e", "WORDPRESS_DB_USER=proof", "-e", "WORDPRESS_DB_PASSWORD=" + self.password,
            "-e", "HOME=/tmp", "--entrypoint", "wp", self.cli_image, *args)

    def request(self, page):
        path = ('/wp-admin/admin.php?page=wc-settings&tab=checkout&section=woo-mercado-pago-basic'
                if page == "gateway" else '/wp-admin/admin.php?page=mercadopago-settings')
        raw = self.docker("exec", "-e", "BAKATA_MP_OUTAGE_FIXTURE=1", self.wp, "php",
                          "/var/www/html/mp-outage-http-fixture.php", path)
        return json.loads(raw)

    def test_actual_boot_and_admin_under_provider_faults(self):
        prefix = "bakata-sbx-" + uuid.uuid4().hex[:12] + "-prod"
        self.network, self.wp, self.db = prefix + "-net", prefix + "-wp", prefix + "-db"
        self.wp_volume = prefix + "-wp-data"
        self.password = uuid.uuid4().hex
        self.cli_image = self.docker("image", "inspect", "bakata-wp-cli:7.1.5",
                                     "--format", "{{.Id}}").decode().strip()
        self.wp_created = False
        owned = []
        temporary = tempfile.TemporaryDirectory()
        root = Path(temporary.name)
        self.fixtures = root / "fixtures"
        self.fixtures.mkdir(mode=0o755)
        try:
            woo = Path(os.environ["BAKATA_WOO_ZIP"])
            self.assertEqual(hashlib.sha256(woo.read_bytes()).hexdigest(),
                             "1502600c738840f7f9ebfa2f11e1aaff087221a5fc5a2006c51be2d874ae2a09")
            upstream = Path(os.environ["BAKATA_MP_ZIP"])
            candidate = self.fixtures / "mp-candidate.zip"
            candidate_sha = build(upstream, candidate)
            with zipfile.ZipFile(upstream) as original, zipfile.ZipFile(candidate) as patched:
                self.assertEqual(original.namelist(), patched.namelist())
                changed = {name[len(ROOT):] for name in original.namelist()
                           if original.read(name) != patched.read(name)}
                self.assertEqual(changed, set(PATCHED))
            shutil.copyfile(upstream, self.fixtures / "mp-upstream.zip")
            shutil.copyfile(woo, self.fixtures / "woo.zip")
            for path in self.fixtures.iterdir():
                path.chmod(0o644)
            plugin = b"""<?php
if (!defined('DISABLE_WP_CRON')) define('DISABLE_WP_CRON', true);
add_filter('pre_wp_mail', function () { return true; }, PHP_INT_MAX);
add_filter('pre_http_request', function ($pre, $args, $url) {
 if (str_starts_with($url,'https://api.mercadopago.com/plugins-credentials-wrapper/credentials?')) {
  $mode = get_option('bakata_mp_fault','timeout');
  if (in_array($mode, ['200','401','429','500'], true))
   return ['headers'=>[], 'body'=>'{}', 'response'=>['code'=>(int)$mode,'message'=>'Fixture']];
  return new WP_Error('fixture_'.$mode, 'Synthetic unavailable provider');
 }
 return new WP_Error('fixture_egress_denied','All non-fixture HTTP blocked');
}, PHP_INT_MAX, 3);
add_action('rest_api_init', function () {
 register_rest_route('bakata-proof/v1','/state',['methods'=>'GET',
 'permission_callback'=>'__return_true','callback'=>function(){return ['fixture'=>true];}]);
});
"""
            release = build_release(root, {"wp-content/mu-plugins/proof.php": plugin})
            self.guard = release / "wp-content/mu-plugins"
            self.current = root / "current"
            from bakata_prod_release_executor import _point
            _point(self.current, release)
            self.docker("network", "create", "--internal", self.network)
            owned.append(("network", self.network))
            self.assertTrue(json.loads(self.docker("network", "inspect", self.network))[0]["Internal"])
            for volume in (self.wp_volume, prefix + "-db-data"):
                self.docker("volume", "create", volume)
                owned.append(("volume", volume))
            self.docker("run", "-d", "--pull=never", "--name", self.db, "--network", self.network,
                        "--mount", f"type=volume,source={prefix}-db-data,target=/var/lib/mysql",
                        "-e", "MARIADB_DATABASE=proof", "-e", "MARIADB_USER=proof",
                        "-e", "MARIADB_PASSWORD=" + self.password,
                        "-e", "MARIADB_ROOT_PASSWORD=" + self.password, DB)
            owned.append(("container", self.db))
            for _ in range(60):
                try:
                    self.docker("exec", self.db, "healthcheck.sh", "--connect", "--innodb_initialized")
                    break
                except RuntimeError:
                    time.sleep(1)
            else:
                self.fail("isolated database timeout")
            self.apply()
            self.docker("cp", str(Path(__file__).with_name("mp-outage-http-fixture.php")),
                        self.wp + ":/var/www/html/mp-outage-http-fixture.php")
            self.cli("core", "install", "--url=http://proof.invalid", "--title=MP offline fixture",
                     "--admin_user=proof", "--admin_password=" + uuid.uuid4().hex,
                     "--admin_email=proof@example.invalid", "--skip-email")
            self.cli("plugin", "install", "/fixtures/woo.zip", "--activate")
            self.cli("option", "update", "woocommerce_default_country", "CO")
            self.cli("option", "update", "woocommerce_currency", "COP")
            for name, value in {
                "_mp_public_key_prod": "APP_USR-offline-synthetic-key",
                "_mp_access_token_prod": "APP_USR-offline-synthetic-token",
                "_mp_public_key_test": "TEST-offline-synthetic-key",
                "_mp_access_token_test": "TEST-offline-synthetic-token",
                "_site_id_v1": "MCO",
            }.items():
                self.cli("option", "update", name, value)
            self.cli("plugin", "install", "/fixtures/mp-upstream.zip", "--activate")
            credential_hash = self.cli("eval", """
echo hash('sha256',wp_json_encode(array_map('get_option',[
'_mp_public_key_prod','_mp_access_token_prod','_mp_public_key_test','_mp_access_token_test'])));
""")
            # Public localhost request traverses the actual WP/Woo/Blocks boot.
            before = self.request("gateway")
            self.assertEqual(before["status"], 500, before)
            self.cli("plugin", "install", "/fixtures/mp-candidate.zip", "--force", "--activate")
            # Fresh Woo/plugin activation may consume a one-time admin redirect.
            # Never follow redirects externally or forward authentication cookies.
            warmup = self.request("gateway")
            if warmup["status"] == 302:
                self.assertEqual(warmup["redirect_path"], "/wp-admin/admin.php", warmup)
            results = {}
            for mode in ("timeout", "dns", "tls", "blocked", "429", "500", "401", "200"):
                self.cli("option", "update", "bakata_mp_fault", mode)
                self.cli("transient", "delete", "mp_credentials_expired_result")
                response = self.request("gateway")
                self.assertEqual(response["status"], 200, (mode, response))
                self.assertFalse(response["fatal"], (mode, response))
                self.assertEqual(response["warning"], mode not in ("200", "401"))
                if mode not in ("200", "401"):
                    cached = self.cli("eval", "echo json_encode(get_transient('mp_credentials_expired_result'));")
                    self.assertEqual(cached.decode().strip(), "false")
                else:
                    cached = json.loads(self.cli(
                        "eval", "echo json_encode(get_transient('mp_credentials_expired_result'));"))
                    self.assertEqual(cached["type"], "mp_card_info" if mode == "401" else "title")
                results[mode] = response["status"]
            self.cli("option", "update", "bakata_mp_fault", "timeout")
            main = self.request("main")
            self.assertEqual(main["status"], 200, main)
            boot = self.cli("eval", """
if (!class_exists('Automattic\\\\WooCommerce\\\\Blocks\\\\Payments\\\\Integrations\\\\AbstractPaymentMethodType'))
 throw new RuntimeException('Blocks missing');
$gateways = WC()->payment_gateways()->payment_gateways();
$block = new \\MercadoPago\\Woocommerce\\Blocks\\BasicBlock();
$block->initialize();
if (!$block->setGateway() instanceof \\MercadoPago\\Woocommerce\\Gateways\\BasicGateway)
 throw new RuntimeException('Block gateway resolution failed');
foreach ($gateways as $id=>$gateway) if (str_starts_with($id,'woo-mercado-pago-') && $gateway->enabled==='yes')
 throw new RuntimeException('Unexpected enabled gateway');
echo 'blocks-and-disabled-gateways-ok';
""")
            self.assertIn(b"blocks-and-disabled-gateways-ok", boot)
            unchanged = self.cli("eval", """
if (wc_get_orders(['limit'=>1,'return'=>'ids']) !== [])
 throw new RuntimeException('Unexpected order');
echo hash('sha256',wp_json_encode(array_map('get_option',[
'_mp_public_key_prod','_mp_access_token_prod','_mp_public_key_test','_mp_access_token_test'])));
""")
            self.assertEqual(unchanged, credential_hash)
            print(json.dumps({"upstream_gateway_http": before["status"], "candidate_http": results,
                              "main_admin_http": main["status"], "blocks_boot": "ok",
                              "candidate_sha256": candidate_sha,
                              "changed_files": sorted(changed), "provider_calls": 0,
                              "payments_certified": False, "prod_changed": False}))
        finally:
            if self.wp_created:
                self.docker("rm", "-f", self.wp)
            for kind, name in reversed(owned):
                self.docker("rm", "-f", name) if kind == "container" else self.docker(kind, "rm", name)
            unseal(root)
            temporary.cleanup()


if __name__ == "__main__":
    unittest.main(verbosity=2)
