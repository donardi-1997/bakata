"""Real WP/Woo/HPOS upgrades on new local resources, never PROD or TEST.

Requires pinned local ZIPs; restores the snapshot ONLY into a second new DB.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time
import unittest
import uuid
import zipfile

from bakata_prod_release_executor import _point, WRITE_CLASSES, assess_data_recovery
from test_bci_runtime_manifest import build_release, unseal
from test_runtime_wp_db_rehearsal import WordPressDatabaseRehearsal, DB

INPUTS = {
    "wp-old.zip": ("BAKATA_WP_OLD_ZIP", "3e95777a3acb3b05d5cdbd31b16fc1e9b71122ebe3c1f18c6f53dee3eab0d111"),
    "woo-old.zip": ("BAKATA_WOO_OLD_ZIP", "66e91b45b057b64c73d4521111cea5bdc78c4c89de8fa2ca4b18b9422706d722"),
    "woo-new.zip": ("BAKATA_WOO_NEW_ZIP", "1502600c738840f7f9ebfa2f11e1aaff087221a5fc5a2006c51be2d874ae2a09"),
}


@unittest.skipUnless(os.name == "posix" and os.getenv("BAKATA_REAL_MIGRATIONS") == "1",
                     "opt-in isolated real migrations")
class RealCommerceMigrations(WordPressDatabaseRehearsal):
    __unittest_skip__ = False
    test_migration_requires_data_restore_not_just_code_rollback = None

    def docker(self, *args, input=None):
        process = subprocess.run(["docker", *args], input=input, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, timeout=120)
        if process.returncode:
            error = process.stderr.decode(errors="replace")
            error = error.replace(getattr(self, "password", ""), "[redacted]") if getattr(self, "password", "") else error
            error = re.sub(r"\b[0-9a-f]{32}\b", "[redacted]", error)
            raise RuntimeError("isolated Docker operation failed: " + args[0] + "\n" + error[-4000:])
        return process.stdout

    def cli(self, *args):
        return self.docker(
            "run", "--rm", "--pull=never", "--network", self.network, "--user", "33:33",
            "--mount", f"type=volume,source={self.wp_volume},target=/var/www/html",
            "--mount", f"type=bind,source={self.fixtures},target=/fixtures,readonly",
            "--mount", f"type=bind,source={self.guard},target=/var/www/html/wp-content/mu-plugins,readonly",
            "-e", "WORDPRESS_DB_HOST=" + self.db_target, "-e", "WORDPRESS_DB_NAME=proof",
            "-e", "WORDPRESS_DB_USER=proof", "-e", "WORDPRESS_DB_PASSWORD=" + self.password,
            "-e", "BAKATA_MIGRATION_FIXTURE=1", "-e", "HOME=/tmp",
            "--entrypoint", "wp", self.cli_image, *args)

    def snapshot(self, stage="snapshot", new_id=0):
        raw = self.cli("eval", "$args = " + json.dumps([stage, str(new_id)]) +
                       "; require '/fixtures/runtime-migrations-fixture.php';")
        return json.loads(raw.decode().splitlines()[-1])

    def test_real_upgrades_preserve_source_deltas_and_block_blind_restore(self):
        self.prefix = "bakata-a3-migrations-" + uuid.uuid4().hex[:12]
        self.network, self.wp, self.db = self.prefix + "-net", self.prefix + "-wp", self.prefix + "-db"
        self.db_target = self.db
        self.wp_volume = self.prefix + "-wp-data"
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
            for name, (env, expected) in INPUTS.items():
                source = Path(os.environ[env])
                self.assertEqual(hashlib.sha256(source.read_bytes()).hexdigest(), expected)
                shutil.copyfile(source, self.fixtures / name)
                (self.fixtures / name).chmod(0o644)
            with zipfile.ZipFile(self.fixtures / "wp-old.zip") as archive:
                for entry in archive.infolist():
                    parts = Path(entry.filename).parts
                    self.assertFalse(Path(entry.filename).is_absolute())
                    self.assertNotIn("..", parts)
                    self.assertFalse((entry.external_attr >> 16) & 0o170000 == 0o120000)
                archive.extractall(self.fixtures / "old-core")
            shutil.copyfile(Path(__file__).with_name("runtime-migrations-fixture.php"),
                            self.fixtures / "runtime-migrations-fixture.php")
            (self.fixtures / "runtime-migrations-fixture.php").chmod(0o644)
            plugin = b"""<?php
if (!defined('DISABLE_WP_CRON')) define('DISABLE_WP_CRON', true);
add_filter('pre_http_request', function () { return new WP_Error('fixture_network_denied'); }, PHP_INT_MAX);
add_filter('pre_wp_mail', function () { return true; }, PHP_INT_MAX);
add_action('rest_api_init', function () {
 register_rest_route('bakata-proof/v1','/state', ['methods'=>'GET',
 'permission_callback'=>'__return_true','callback'=>function(){return ['fixture'=>true];}]);
});
"""
            release = build_release(root, {"wp-content/mu-plugins/proof.php": plugin})
            self.guard = release / "wp-content/mu-plugins"
            self.current = root / "current"
            _point(self.current, release)
            self.docker("network", "create", "--internal", self.network)
            owned.append(("network", self.network))
            self.assertTrue(json.loads(self.docker("network", "inspect", self.network))[0]["Internal"])
            for volume in (self.wp_volume, self.prefix + "-db-data", self.prefix + "-clone-data"):
                self.docker("volume", "create", volume)
                owned.append(("volume", volume))
            def start_db(name, volume):
                self.docker("run", "-d", "--pull=never", "--name", name, "--network", self.network,
                            "--mount", f"type=volume,source={volume},target=/var/lib/mysql",
                            "-e", "MARIADB_DATABASE=proof", "-e", "MARIADB_USER=proof",
                            "-e", "MARIADB_PASSWORD=" + self.password,
                            "-e", "MARIADB_ROOT_PASSWORD=" + self.password, DB)
                owned.append(("container", name))
                for _ in range(60):
                    try:
                        self.docker("exec", name, "healthcheck.sh", "--connect", "--innodb_initialized")
                        return
                    except RuntimeError:
                        time.sleep(1)
                self.fail("isolated database readiness timeout")
            start_db(self.db, self.prefix + "-db-data")
            self.apply()
            # Replace only disposable core files. No live upgrade/downgrade.
            self.docker("cp", str(self.fixtures / "old-core/wordpress") + "/.", self.wp + ":/var/www/html")
            self.docker("exec", self.wp, "chown", "33:33", "/var/www/html", "/var/www/html/wp-content")
            self.docker("exec", self.wp, "chown", "-R", "33:33", "/var/www/html/wp-content/plugins")
            self.cli("core", "install", "--url=http://proof.invalid", "--title=Migration fixture",
                     "--admin_user=proof", "--admin_password=" + uuid.uuid4().hex,
                     "--admin_email=proof@example.invalid", "--skip-email")
            core_before = int(self.cli("option", "get", "db_version").decode().strip())
            self.assertEqual(self.cli("core", "version").decode().strip(), "6.9")
            self.assertEqual(core_before, 60717)
            # Upgrade core first: Woo 11.2 requires WordPress >= 7.0.
            # Execute a genuine schema migration, never falsify db_version.
            self.docker("exec", self.wp, "sh", "-c", "cp -a /usr/src/wordpress/. /var/www/html/")
            self.docker("exec", self.wp, "chown", "33:33", "/var/www/html", "/var/www/html/wp-content")
            self.docker("exec", self.wp, "chown", "-R", "33:33", "/var/www/html/wp-content/plugins")
            self.cli("core", "update-db")
            self.cli("plugin", "install", "/fixtures/woo-old.zip", "--activate")
            self.cli("option", "update", "woocommerce_custom_orders_table_enabled", "no")
            self.cli("option", "update", "woocommerce_custom_orders_table_data_sync_enabled", "yes")
            self.cli("option", "update", "woocommerce_default_country", "CO")
            self.cli("option", "update", "woocommerce_currency", "COP")
            before = self.snapshot("baseline")
            self.assertEqual((before["wp_code"], before["wp_db"]), ("7.1.5", 61833))
            self.assertEqual(before["woo_code"], "11.2.0")
            self.assertFalse(before["hpos"])
            dump = self.docker("exec", self.db, "sh", "-c",
                               'exec mariadb-dump -uroot -p"$MARIADB_ROOT_PASSWORD" --single-transaction --add-drop-table proof')
            self.assertIn(b"CREATE TABLE", dump)
            self.cli("plugin", "install", "/fixtures/woo-new.zip", "--force", "--activate")
            updates = self.cli("wc", "update").decode()
            match = re.search(r"(\d+) update functions completed", updates)
            self.assertIsNotNone(match, "Real Woo migration callbacks must execute")
            self.assertGreater(int(match.group(1)), 0)
            self.cli("wc", "hpos", "sync")
            self.cli("wc", "hpos", "verify_data")
            self.cli("wc", "hpos", "enable")
            after = self.snapshot()
            self.assertEqual((after["wp_code"], after["wp_db"]), ("7.1.5", 61833))
            self.assertEqual(after["woo_code"], "11.3.1")
            self.assertTrue(after["hpos"])
            self.assertEqual(after["pending_sync"], 0)
            self.assertEqual(after["baseline_order_id"], before["baseline_order_id"])
            delta = self.snapshot("post-backup")
            self.cli("wc", "hpos", "sync")
            self.cli("wc", "hpos", "verify_data")
            delta = self.snapshot(new_id=delta["new_order_id"])
            self.assertEqual(delta["baseline_status"], "processing")
            self.assertEqual(delta["new_order_status"], "processing")
            self.assertEqual(delta["refunds"], 1)
            self.assertEqual(delta["stock"], 8)
            self.assertTrue(delta["local_webhook_receipt"])
            self.assertGreater(delta["delta"]["scheduled_action"], 0)
            self.assertEqual(delta["pending_sync"], 0)
            writes = dict.fromkeys(WRITE_CLASSES, 0)
            writes.update(orders=1, payments=2, webhooks=1, inventory=3, refunds=1, scheduled_jobs=1)
            safety = assess_data_recovery(writes=writes, fence_verified=True)
            self.assertFalse(safety["production_automatic_restore"])
            self.assertEqual(safety["decision"], "reconciliation-required")
            # NEVER overwrite source: restore old snapshot into a second NEW DB.
            clone = self.prefix + "-clone"
            start_db(clone, self.prefix + "-clone-data")
            self.docker("exec", "-i", clone, "sh", "-c",
                        'exec mariadb -uroot -p"$MARIADB_ROOT_PASSWORD" proof', input=dump)
            self.db_target = clone
            recovered = self.snapshot(new_id=delta["new_order_id"])
            self.assertIsNone(recovered["new_order_id"])
            self.assertEqual(recovered["baseline_status"], "pending")
            self.assertEqual(recovered["stock"], 10)
            self.assertEqual(recovered["refunds"], 0)
            self.assertFalse(recovered["local_webhook_receipt"])
            self.db_target = self.db
            preserved = self.snapshot(new_id=delta["new_order_id"])
            self.assertEqual(preserved, delta)
            print(json.dumps({"proof": "real-wp-woo-hpos-upgrades",
                              "wp_db": [core_before, after["wp_db"]],
                              "woo_versions": [before["woo_code"], after["woo_code"]],
                              "woo_update_callbacks": int(match.group(1)), "hpos_verified": True,
                              "source_post_backup_writes_preserved": True,
                              "snapshot_clone_loses_post_backup_writes": True,
                              "production_restore_decision": safety["decision"],
                              "commercial_recovery_verified": False,
                              "provider_payments_or_webhooks_tested": False}))
        finally:
            if self.wp_created:
                self.docker("rm", "-f", self.wp)
            for kind, name in reversed(owned):
                self.docker("rm", "-f", name) if kind == "container" else self.docker(kind, "rm", name)
            unseal(root)
            temporary.cleanup()


if __name__ == "__main__":
    unittest.main(verbosity=2)
