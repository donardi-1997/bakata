"""Opt-in real Docker proof of the production runtime adapter.

Only exclusive bakata-sbx-<id>-prod resources; no provider, published port or
PROD/TEST access. It is not a commercial activation or payment test.
"""
import hashlib
import json
import os
from pathlib import Path
import time
import unittest
import uuid

from bakata_candidate_runtime_layer import stage_mp_layer, verify_runtime_release
from bakata_prod_release_executor import _point
from bakata_prod_runtime_adapter import RuntimeAdapter
from test_bci_runtime_manifest import build_release, unseal
from test_runtime_wp_db_rehearsal import WordPressDatabaseRehearsal, WP, DB

# Same digest as compose.yaml's CLI service; no locally derived tag.
CLI = "wordpress@sha256:fc50189ac8d3256891d0d964f8d80cf62189eb6262f53c7fd8bfc40debd71029"

GUARD = b"""<?php
define('DISABLE_WP_CRON', true);
add_filter('pre_wp_mail', function () { return true; }, PHP_INT_MAX);
add_filter('pre_http_request', function () {
 return new WP_Error('fixture_egress_denied', 'No external HTTP in adapter proof');
}, PHP_INT_MAX);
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
                "wp-content/plugins/bakata-core/bakata-core.php": b"<?php // adapter core",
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
            self.docker("run", "-d", "--pull=never", "--name", self.wp, "--network", self.network,
                        "--label", "bakata.purpose=isolated-wp-recovery",
                        "--label", "bakata.release=" + first.name, "--restart", "no",
                        *mounts, "-e", "WORDPRESS_DB_HOST=" + self.db,
                        "-e", "WORDPRESS_DB_NAME=proof", "-e", "WORDPRESS_DB_USER=proof",
                        "-e", "WORDPRESS_DB_PASSWORD=" + self.password, WP)
            self.wp_created = True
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
            state = root / "adapter-state"
            state.mkdir(mode=0o700)
            adapter = RuntimeAdapter(container=self.wp, volume=self.wp_volume,
                                     network=self.network, image=WP, releases=root,
                                     current=self.current, state=state,
                                     desktop_bind_translation=True)
            initial = adapter.apply(first)
            self.assertEqual(self.docker("inspect", self.wp, "--format", "{{.Id}}").decode().strip(),
                             initial)
            official_hash = self.seller_hash()
            _point(self.current, second)
            candidate_id = adapter.apply(second)
            self.assertNotEqual(candidate_id, initial)
            candidate_hash = hashlib.sha256(
                (second / "wp-content/plugins/woocommerce-mercadopago/src/Configs/Seller.php")
                .read_bytes()).hexdigest()
            self.assertEqual(self.seller_hash(), candidate_hash)
            _point(self.current, first)
            rollback_id = adapter.apply(first)
            self.assertNotEqual(rollback_id, candidate_id)
            self.assertEqual(self.seller_hash(), official_hash)
            # Simulated process death after stopping the old container.
            _point(self.current, second)
            adapter.fault = lambda point: (_ for _ in ()).throw(KeyboardInterrupt())
            with self.assertRaises(KeyboardInterrupt):
                adapter.apply(second)
            adapter.fault = None
            _point(self.current, first)
            recovered_id = adapter.apply(first)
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
            print(json.dumps({"proof": "real-runtime-adapter-swap-recovery",
                              "canonical_ids": [initial, candidate_id, rollback_id, recovered_id],
                              "distinct": len({initial, candidate_id, rollback_id, recovered_id}),
                              "official_seller_sha256": official_hash,
                              "commercial_data_marker": "preserved",
                              "database_container_replaced": False,
                              "production_activation": False}))
        finally:
            if self.wp_created:
                self.docker("rm", "-f", self.wp)
            for kind, name in reversed(owned):
                self.docker("rm", "-f", name) if kind == "container" else self.docker(kind, "rm", name)
            unseal(root)
            temporary.cleanup()


if __name__ == "__main__":
    unittest.main(verbosity=2)
