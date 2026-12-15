"""Opt-in real Docker proof of the production runtime adapter.

Only exclusive bakata-sbx-<id>-prod resources; no provider, published port or
PROD/TEST access. It is not a commercial activation or payment test.
"""
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import unittest
import uuid

from bakata_candidate_runtime_layer import stage_mp_layer, verify_runtime_release
import bakata_prod_upstream as upstream
from bakata_prod_release_executor import _point
from bakata_prod_runtime_adapter import RuntimeAdapter
from test_bci_runtime_manifest import build_release, unseal
from test_runtime_wp_db_rehearsal import WordPressDatabaseRehearsal, WP, DB
from dev_slot import SlotManager

# Same digest as compose.yaml's CLI service; no locally derived tag.
CLI = "wordpress@sha256:fc50189ac8d3256891d0d964f8d80cf62189eb6262f53c7fd8bfc40debd71029"

GUARD = b"""<?php
define('DISABLE_WP_CRON', true);
add_filter('pre_wp_mail', function () { return true; }, PHP_INT_MAX);
add_filter('pre_http_request', function () {
 return new WP_Error('fixture_egress_denied', 'No external HTTP in adapter proof');
}, PHP_INT_MAX);
"""

HTTP_IDENTITY = b"""<?php
/* Plugin Name: Bakat\xc3\xa1 isolated adapter identity */
add_action('rest_api_init', function () {
 register_rest_route('bakata-proof/v1', '/identity', [
  'methods' => 'GET', 'permission_callback' => '__return_true',
  'callback' => function () { return [
   'seller_sha256' => hash_file('sha256',
    WP_PLUGIN_DIR . '/woocommerce-mercadopago/src/Configs/Seller.php'),
   'marker' => get_option('bakata_adapter_marker'),
   'woocommerce_active' => class_exists('WooCommerce')
  ]; }
 ]);
});
"""


@unittest.skipUnless(os.name == "posix" and os.getenv("BAKATA_ADAPTER_DOCKER_TEST") == "1",
                     "opt-in real runtime-adapter proof")
class AdapterDockerProof(WordPressDatabaseRehearsal):
    __unittest_skip__ = False
    test_migration_requires_data_restore_not_just_code_rollback = None

    def cli(self, *args):
        release = self.current.resolve(strict=True)
        mounts = []
        for relative in ("wp-content/themes/bakata", "wp-content/plugins/bakata-core",
                         "wp-content/plugins/woocommerce-mercadopago"):
            mounts += ["--mount", f"type=bind,source={release / relative},"
                       f"target=/var/www/html/{relative},readonly"]
        return self.docker(
            "run", "--rm", "--pull=never", "--network", self.network, "--user", "33:33",
            "--mount", f"type=volume,source={self.wp_volume},target=/var/www/html", *mounts,
            "-e", "WORDPRESS_DB_HOST=" + self.db, "-e", "WORDPRESS_DB_NAME=proof",
            "-e", "WORDPRESS_DB_USER=proof", "-e", "WORDPRESS_DB_PASSWORD=" + self.password,
            "-e", "HOME=/tmp", "--entrypoint", "wp", self.cli_image, *args)

    def seller_hash(self):
        return self.docker("exec", self.wp, "php", "-r",
                           'echo hash_file("sha256","/var/www/html/wp-content/plugins/'
                            'woocommerce-mercadopago/src/Configs/Seller.php");').decode()

    def assert_live_identity(self, release, expected_id):
        info = json.loads(self.docker("inspect", self.wp))[0]
        self.assertEqual(info["Id"], expected_id)
        self.assertEqual(info["HostConfig"]["PortBindings"], {})
        self.assertEqual(info["HostConfig"]["NetworkMode"], self.network)
        self.assertEqual(info["Config"]["Labels"]["bakata.release"], release.name)
        commerce = getattr(self, "commerce", None)
        if commerce is not None:
            self.assertEqual(info["NetworkSettings"]["Networks"][commerce.network]["IPAddress"],
                             commerce.address)
            mount = next(row for row in info["Mounts"]
                         if row["Destination"] == commerce.mount_target)
            self.assertEqual((mount["Type"], mount["RW"]), ("bind", False))
            # Docker Desktop rewrites WSL bind sources to an opaque daemon path.
            self.assertTrue(mount["Source"] == str(commerce.mount_source)
                            or mount["Source"].startswith(
                                "/run/desktop/mnt/host/wsl/docker-desktop-bind-mounts/"))
        for relative in ("wp-content/themes/bakata", "wp-content/plugins/bakata-core",
                         "wp-content/plugins/woocommerce-mercadopago"):
            mount = next(m for m in info["Mounts"]
                         if m["Destination"] == "/var/www/html/" + relative)
            self.assertEqual(mount["Type"], "bind")
            self.assertFalse(mount["RW"])
        self.assertEqual(self.seller_hash(), hashlib.sha256(
            (release / "wp-content/plugins/woocommerce-mercadopago/src/Configs/Seller.php")
            .read_bytes()).hexdigest())
        # Real HTTP response through Apache; no published port or provider.
        response = self.docker("exec", self.wp, "php", "-r",
                              '$s=@fsockopen("127.0.0.1",80); if(!$s)exit(1);'
                              'fwrite($s,"GET / HTTP/1.0\\r\\nHost: proof.invalid\\r\\n\\r\\n");'
                              'echo fgets($s); fclose($s);').decode().strip()
        self.assertRegex(response, r"^HTTP/1\.[01] (200|301|302) ")
        identity = json.loads(self.docker(
            "exec", self.wp, "php", "-r",
            'echo file_get_contents("http://127.0.0.1/?rest_route=/bakata-proof/v1/identity");'))
        self.assertEqual(identity, {"seller_sha256": self.seller_hash(),
                                    "marker": "preserved", "woocommerce_active": True})
        self.assertEqual(self.cli(
            "eval", 'echo hash_file("sha256", WP_PLUGIN_DIR . '
            '"/woocommerce-mercadopago/src/Configs/Seller.php");').decode().strip(),
                         identity["seller_sha256"])
        self.assertEqual(self.cli("option", "get", "bakata_adapter_marker").decode().strip(),
                         "preserved")

    def test_adapter_real_swap_interruption_and_exact_recovery(self):
        prefix = "bakata-sbx-" + uuid.uuid4().hex[:12] + "-prod"
        self.network, self.wp, self.db = prefix + "-net", prefix + "-wp", prefix + "-db"
        self.wp_volume = prefix + "-wp-data"
        db_volume = prefix + "-db-data"
        self.password = uuid.uuid4().hex
        self.cli_image = self.docker("image", "inspect", CLI,
                                     "--format", "{{.Id}}").decode().strip()
        self.wp_created = False
        owned = []
        temporary = tempfile_dir = None
        import tempfile
        temporary = tempfile.TemporaryDirectory(prefix="bakata-release-stage-")
        root = Path(temporary.name)
        root.chmod(0o700)
        try:
            base = build_release(root, {
                "wp-content/themes/bakata/style.css": b"/* adapter theme */",
                "wp-content/plugins/bakata-core/bakata-core.php": HTTP_IDENTITY,
                "wp-content/mu-plugins/guard.php": GUARD,
            })
            pin = verify_runtime_release(base)["manifest_sha256"]
            official = stage_mp_layer(root, base, pin, os.environ["BAKATA_MP_ZIP"],
                                      "official-8.11.0")
            candidate = stage_mp_layer(root, base, pin, os.environ["BAKATA_MP_CANDIDATE_ZIP"],
                                       "outage-candidate-8.11.0")
            first, second = Path(official["release_dir"]), Path(candidate["release_dir"])
            self.current = root / "current"
            _point(self.current, first)
            self.docker("network", "create", "--internal", self.network)
            owned.append(("network", self.network))
            # Reviewed opt-in commerce profile with sandbox-local names/paths;
            # production keeps the fixed constants from bakata_prod_upstream.
            commerce_network = prefix + "-commerce"
            self.docker("network", "create", "--internal", commerce_network)
            owned.append(("network", commerce_network))
            commerce_subnet = ipaddress.ip_network(json.loads(self.docker(
                "network", "inspect", commerce_network))[0]["IPAM"]["Config"][0]["Subnet"])
            commerce_source = root / "commerce-pki"
            commerce_source.mkdir()
            # Minimal structurally valid client material: content validation
            # runs as www-data on every connected verify.
            pem = ("-----BEGIN CERTIFICATE-----\nZml4dHVyZQ==\n"
                   "-----END CERTIFICATE-----\n")
            (commerce_source / "proxy-ca.pem").write_text(pem)
            (commerce_source / "provider-ca.pem").write_text(pem)
            (commerce_source / "config.json").write_text(json.dumps({
                "proxy": "https://bakata-commerce-proxy:8443",
                "credential": "wordpress:synthetic-only",
                "proxy_ca": "/run/bakata-commerce-client/proxy-ca.pem",
                "provider_ca": "/run/bakata-commerce-client/provider-ca.pem"}))
            commerce_ip = str(commerce_subnet[3])
            self.commerce = commerce = upstream.Commerce(
                commerce_network, commerce_ip, commerce_subnet,
                str(commerce_source), "/run/bakata-commerce-client")
            for volume in (self.wp_volume, db_volume):
                self.docker("volume", "create", volume)
                owned.append(("volume", volume))
            db_id = self.docker("run", "-d", "--pull=never", "--name", self.db,
                                "--network", self.network,
                                "--mount", f"type=volume,source={db_volume},target=/var/lib/mysql",
                                "-e", "MARIADB_DATABASE=proof", "-e", "MARIADB_USER=proof",
                                "-e", "MARIADB_PASSWORD=" + self.password,
                                "-e", "MARIADB_ROOT_PASSWORD=" + self.password,
                                DB).decode().strip()
            owned.append(("container", self.db))
            for _ in range(60):
                try:
                    self.docker("exec", self.db, "healthcheck.sh", "--connect", "--innodb_initialized")
                    break
                except RuntimeError:
                    time.sleep(1)
            else:
                self.fail("isolated DB readiness timeout")
            release = self.current.resolve(strict=True)
            mounts = ["--mount", f"type=volume,source={self.wp_volume},target=/var/www/html"]
            for relative in ("wp-content/themes/bakata", "wp-content/plugins/bakata-core",
                             "wp-content/plugins/woocommerce-mercadopago"):
                mounts += ["--mount", f"type=bind,source={release / relative},"
                           f"target=/var/www/html/{relative},readonly"]
            mounts += ["--mount", f"type=bind,source={commerce_source},"
                       f"target={commerce.mount_target},readonly"]
            purpose_label = (["--label", "bakata.purpose=" + upstream.PURPOSE]
                             if upstream.PURPOSE is not None else [])
            self.docker("run", "-d", "--pull=never", "--name", self.wp, "--network", self.network,
                        *purpose_label,
                        "--label", "bakata.release=" + first.name, "--restart", "no",
                        *mounts, "-e", "WORDPRESS_DB_HOST=" + self.db,
                        "-e", "WORDPRESS_DB_NAME=proof", "-e", "WORDPRESS_DB_USER=proof",
                        "-e", "WORDPRESS_DB_PASSWORD=" + self.password, WP)
            self.wp_created = True
            self.docker("network", "connect", "--ip", commerce.address,
                        commerce.network, self.wp)
            for _ in range(45):
                try:
                    self.docker("exec", self.wp, "php", "-r",
                                'if (!@fsockopen("127.0.0.1",80)) exit(1);')
                    break
                except RuntimeError:
                    time.sleep(1)
            else:
                self.fail("isolated WP readiness timeout")
            self.cli("core", "install", "--url=http://proof.invalid", "--title=Adapter proof",
                     "--admin_user=proof", "--admin_password=" + uuid.uuid4().hex,
                     "--admin_email=proof@example.invalid", "--skip-email")
            woo = Path(os.environ["BAKATA_WOO_ZIP"])
            self.assertEqual(hashlib.sha256(woo.read_bytes()).hexdigest(),
                             "1502600c738840f7f9ebfa2f11e1aaff087221a5fc5a2006c51be2d874ae2a09")
            self.docker("cp", str(woo), self.wp + ":/var/www/html/woocommerce.zip")
            self.cli("plugin", "install", "/var/www/html/woocommerce.zip", "--activate")
            self.cli("option", "update", "woocommerce_default_country", "CO")
            self.cli("option", "update", "woocommerce_currency", "COP")
            self.assertEqual(self.cli("plugin", "get", "woocommerce", "--field=version")
                             .decode().strip(), "11.3.1")
            self.cli("option", "update", "bakata_adapter_marker", "preserved")
            self.cli("plugin", "activate", "bakata-core")
            state = root / "adapter-state"
            state.mkdir(mode=0o700)
            adapter = RuntimeAdapter(container=self.wp, volume=self.wp_volume,
                                     network=self.network, image=WP, releases=root,
                                     current=self.current, state=state,
                                     desktop_bind_translation=True,
                                     commerce=commerce)
            initial = adapter.apply(first)
            self.assert_live_identity(first, initial)
            self.assertEqual(adapter.apply(first), initial)
            self.assertEqual(self.docker("inspect", self.wp, "--format", "{{.Id}}").decode().strip(),
                             initial)
            official_hash = self.seller_hash()
            _point(self.current, second)
            candidate_id = adapter.apply(second)
            self.assert_live_identity(second, candidate_id)
            self.assertEqual(adapter.apply(second), candidate_id)
            self.assertNotEqual(candidate_id, initial)
            candidate_hash = hashlib.sha256(
                (second / "wp-content/plugins/woocommerce-mercadopago/src/Configs/Seller.php")
                .read_bytes()).hexdigest()
            self.assertEqual(self.seller_hash(), candidate_hash)
            _point(self.current, first)
            rollback_id = adapter.apply(first)
            self.assert_live_identity(first, rollback_id)
            self.assertNotEqual(rollback_id, candidate_id)
            self.assertEqual(self.seller_hash(), official_hash)
            # Kill a separate real adapter process with a durable swap journal.
            # No injected fault/runtime/smoke callbacks are used.
            _point(self.current, second)
            parameters = dict(container=self.wp, volume=self.wp_volume, network=self.network,
                              image=WP, releases=str(root), current=str(self.current),
                              state=str(state), desktop_bind_translation=True,
                              commerce={"network": commerce.network,
                                        "address": commerce.address,
                                        "subnet": str(commerce.subnet),
                                        "mount_source": commerce.mount_source,
                                        "mount_target": commerce.mount_target})
            child = subprocess.Popen(
                [sys.executable, "-c",
                 "import json,sys; from bakata_prod_runtime_adapter import RuntimeAdapter;"
                 "RuntimeAdapter(**json.loads(sys.argv[1])).apply(sys.argv[2])",
                 json.dumps(parameters), str(second)],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parent)})
            try:
                deadline = time.monotonic() + 60
                while time.monotonic() < deadline and child.poll() is None:
                    if (state / "swap.json").exists():
                        # The journal precedes stopping/replacing the consumer.
                        child.kill()
                        break
                    time.sleep(0.005)
                child.communicate(timeout=15)
                self.assertLess(child.returncode, 0, "adapter exited before interruption")
                self.assertTrue((state / "swap.json").is_file())
            finally:
                if child.poll() is None:
                    child.kill()
                    child.communicate(timeout=15)
            _point(self.current, first)
            recovered_id = adapter.apply(first)
            self.assert_live_identity(first, recovered_id)
            self.assertEqual(adapter.apply(first), recovered_id)
            self.assertFalse((state / "swap.json").exists())
            self.assertTrue(recovered_id)
            self.assertEqual(self.seller_hash(), official_hash)
            self.assertEqual(self.cli("option", "get", "bakata_adapter_marker").decode().strip(),
                             "preserved")
            self.assertEqual(self.cli("plugin", "get", "woocommerce", "--field=version")
                             .decode().strip(), "11.3.1")
            self.assertIn("woocommerce",
                          self.cli("plugin", "list", "--status=active",
                                   "--field=name").decode().split())
            self.assertEqual(json.loads(self.docker("inspect", self.db))[0]["Id"], db_id)
            self.assertEqual(self.docker("inspect", self.wp, "--format", "{{.State.Running}}").decode().strip(),
                             "true")
            # One-time adoption of the real pre-adopt shape: commerce attached
            # without the reviewed PKI mount.
            self.docker("rm", "-f", self.wp)
            self.wp_created = False
            adopt_mounts = [
                "--mount", f"type=volume,source={self.wp_volume},target=/var/www/html"]
            for relative in ("wp-content/themes/bakata", "wp-content/plugins/bakata-core",
                             "wp-content/plugins/woocommerce-mercadopago"):
                adopt_mounts += ["--mount", f"type=bind,source={release / relative},"
                                 f"target=/var/www/html/{relative},readonly"]
            purpose_label = (["--label", "bakata.purpose=" + upstream.PURPOSE]
                             if upstream.PURPOSE is not None else [])
            self.docker("run", "-d", "--pull=never", "--name", self.wp,
                        "--network", self.network,
                        *purpose_label,
                        "--label", "bakata.release=" + first.name, "--restart", "no",
                        *adopt_mounts, "-e", "WORDPRESS_DB_HOST=" + self.db,
                        "-e", "WORDPRESS_DB_NAME=proof", "-e", "WORDPRESS_DB_USER=proof",
                        "-e", "WORDPRESS_DB_PASSWORD=" + self.password, WP)
            self.wp_created = True
            self.docker("network", "connect", "--ip", commerce.address,
                        commerce.network, self.wp)
            for _ in range(45):
                try:
                    self.docker("exec", self.wp, "php", "-r",
                                'if (!@fsockopen("127.0.0.1",80)) exit(1);')
                    break
                except RuntimeError:
                    time.sleep(1)
            else:
                self.fail("isolated WP readiness timeout before adopt")
            primary = json.loads(self.docker("inspect", self.wp))[0][
                "NetworkSettings"]["Networks"][self.network]["IPAddress"]
            adopting = RuntimeAdapter(
                container=self.wp, volume=self.wp_volume, network=self.network,
                image=WP, releases=root, current=self.current, state=state,
                desktop_bind_translation=True, commerce=commerce,
                primary_address=primary, database=self.db)
            adopted_id = adopting.adopt_commerce()
            self.assert_live_identity(first, adopted_id)
            previous = json.loads(self.docker("inspect", self.wp + "-a3-previous"))[0]
            self.assertFalse(previous["State"]["Running"])
            self.assertEqual(previous["NetworkSettings"]["Networks"], {})
            self.assertEqual(json.loads(self.docker("inspect", self.wp))[0]
                             ["NetworkSettings"]["Networks"][commerce.network]["IPAddress"],
                             commerce.address)
            self.assertFalse((state / "swap.json").exists())
            print(json.dumps({"proof": "real-runtime-adapter-swap-recovery",
                              "canonical_ids": [initial, candidate_id, rollback_id, recovered_id],
                              "distinct": len({initial, candidate_id, rollback_id, recovered_id}),
                              "official_seller_sha256": official_hash,
                              "commercial_data_marker": "preserved",
                               "database_container_replaced": False,
                               "idempotent_apply": True,
                               "http_cli_database_identity": True,
                               "interruption": "real-subprocess-killed-after-durable-journal",
                               "installed_entrypoint_tested": False,
                              "production_activation": False}))
        finally:
            for name in (self.wp + "-a3-next", self.wp + "-a3-previous"):
                if subprocess.run(["docker", "inspect", name],
                                  capture_output=True).returncode == 0:
                    self.docker("rm", "-f", name)
            if self.wp_created:
                self.docker("rm", "-f", self.wp)
            for kind, name in reversed(owned):
                self.docker("rm", "-f", name) if kind == "container" else self.docker(kind, "rm", name)
            unseal(root)
            temporary.cleanup()


if __name__ == "__main__":
    manager = SlotManager(owner="runtime-adapter-docker-proof")
    held = False
    try:
        if os.name == "posix" and os.getenv("BAKATA_ADAPTER_DOCKER_TEST") == "1":
            manager.acquire(timeout=120, command="test_runtime_adapter_docker.py")
            held = True
        unittest.main(verbosity=2)
    finally:
        if held:
            print(json.dumps({"heavy_slot_released": manager.release()}))
