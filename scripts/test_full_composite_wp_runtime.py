"""Opt-in unified WP/Woo/DB/first-party/MP mounts and executor recovery.

Uses a verified BPR input, never the mutable checkout as application code.
No provider, published ports, real credentials, charges or PROD/TEST access.
"""
import datetime as dt
import gzip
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

import bakata_prod_release_executor as executor
from bakata_candidate_runtime_layer import stage_mp_layer, verify_runtime_release
from bakata_release_mounts import composite_mount_override
from bpr_qa_artifact import read_verified
from test_bci_runtime_manifest import build_release, unseal
from test_mp_admin_outage_sandbox import MercadoPagoOutageSandbox
from test_runtime_wp_db_rehearsal import WP, DB


@unittest.skipUnless(os.name == "posix" and os.getenv("BAKATA_FULL_COMPOSITE_TEST") == "1",
                     "opt-in unified local runtime proof")
class FullCompositeWordPress(MercadoPagoOutageSandbox):
    __unittest_skip__ = False
    test_actual_boot_and_admin_under_provider_faults = None

    def docker(self, *args, input=None):
        result = subprocess.run(["docker", *args], input=input, capture_output=True, timeout=150)
        if result.returncode:
            error = result.stderr.decode(errors="replace")
            if getattr(self, "password", ""):
                error = error.replace(self.password, "[redacted]")
            error = re.sub(r"\b[0-9a-f]{32}\b", "[redacted]", error)
            raise RuntimeError("isolated Docker operation failed: " + args[0] + "\n" + error[-3000:])
        return result.stdout

    def mount_args(self):
        release = self.current.resolve(strict=True)
        override = composite_mount_override(release)
        self.assertEqual(override["services"]["wordpress"], override["services"]["cli"])
        args = ["--mount", f"type=volume,source={self.wp_volume},target=/var/www/html",
                "--mount", f"type=bind,source={self.guard},target=/var/www/html/wp-content/mu-plugins,readonly",
                "--mount", f"type=bind,source={release}/runtime-manifest.json,target=/bakata/runtime-manifest.json,readonly"]
        for mount in override["services"]["wordpress"]["volumes"]:
            args += ["--mount", f"type=bind,source={mount['source']},target={mount['target']},readonly"]
        return args

    def check_container(self, name, image):
        info = json.loads(self.docker("inspect", name))[0]
        self.assertEqual(info["Image"], image)
        self.assertEqual(info["HostConfig"]["PortBindings"], {})
        self.assertEqual(sorted(info["NetworkSettings"]["Networks"]), [self.network])
        expected = composite_mount_override(self.current.resolve())["services"]["wordpress"]["volumes"]
        for mount in expected:
            actual = next(m for m in info["Mounts"] if m["Destination"] == mount["target"])
            self.assertEqual(actual["Type"], "bind")
            self.assertFalse(actual["RW"])
            if actual["Source"] != mount["source"]:
                self.assertIn(b"Docker Desktop", self.docker("info", "--format", "{{.OperatingSystem}}"))
                self.assertTrue(actual["Source"].startswith(
                    "/run/desktop/mnt/host/wsl/docker-desktop-bind-mounts/"))
        return info["Id"]

    def cli(self, *args):
        name = self.prefix + "-cli-" + uuid.uuid4().hex[:8]
        self.docker("create", "--pull=never", "--name", name, "--network", self.network,
                    "--user", "33:33", *self.mount_args(),
                    "--mount", f"type=bind,source={self.fixtures},target=/fixtures,readonly",
                    "-e", "WORDPRESS_DB_HOST=" + self.db, "-e", "WORDPRESS_DB_NAME=proof",
                    "-e", "WORDPRESS_DB_USER=proof", "-e", "WORDPRESS_DB_PASSWORD=" + self.password,
                    "-e", "HOME=/tmp", "--entrypoint", "wp", self.cli_image, *args)
        try:
            cid = self.check_container(name, self.cli_image)
            result = self.docker("start", "-a", name)
            self.cli_ids.append(cid)
            return result
        finally:
            self.docker("rm", "-f", name)

    def probe(self):
        integrity = r"""
$raw = file_get_contents('/bakata/runtime-manifest.json');
$manifest = json_decode($raw,true,512,JSON_THROW_ON_ERROR);
$verifiedFiles = 0;
foreach ($manifest['files'] as $entry) {
 if (!str_starts_with($entry['path'],'wp-content/plugins/bakata-core/')
  && !str_starts_with($entry['path'],'wp-content/themes/bakata/')
  && !str_starts_with($entry['path'],'wp-content/plugins/woocommerce-mercadopago/')) continue;
 $path = '/var/www/html/'.$entry['path'];
 if (hash_file('sha256',$path) !== $entry['sha256'] || filesize($path) !== $entry['bytes'])
  throw new RuntimeException('Effective mounted inventory mismatch');
 $verifiedFiles++;
}
"""
        result = json.loads(self.cli("eval", integrity + r"""
if (!is_plugin_active('bakata-core/bakata-core.php') || !is_plugin_active('woocommerce/woocommerce.php')
 || !is_plugin_active('woocommerce-mercadopago/woocommerce-mercadopago.php')
 || get_stylesheet() !== 'bakata') throw new RuntimeException('Runtime activation mismatch');
$block = new \MercadoPago\Woocommerce\Blocks\BasicBlock();
$block->initialize();
if (!$block->setGateway()) throw new RuntimeException('Blocks gateway missing');
foreach (WC()->payment_gateways()->payment_gateways() as $id=>$gateway)
 if (str_starts_with($id,'woo-mercado-pago-') && $gateway->enabled==='yes')
  throw new RuntimeException('Unexpected enabled gateway');
$files = ['wp-content/plugins/bakata-core/bakata-core.php',
 'wp-content/themes/bakata/style.css',
 'wp-content/plugins/woocommerce-mercadopago/src/Configs/Seller.php'];
$hashes = [];
foreach ($files as $file) $hashes[$file] = hash_file('sha256',ABSPATH.$file);
echo wp_json_encode(['hashes'=>$hashes,'wp'=>$GLOBALS['wp_version'],'woo'=>WC_VERSION,
 'wp_db'=>(int)get_option('db_version'),'woo_db'=>get_option('woocommerce_db_version'),
 'orders'=>count(wc_get_orders(['limit'=>1,'return'=>'ids'])),
 'manifest_sha256'=>hash('sha256',$raw),'verified_mounted_files'=>$verifiedFiles]);
"""))
        release = self.current.resolve()
        verified = verify_runtime_release(release)
        self.assertEqual(result["manifest_sha256"], verified["manifest_sha256"])
        wp_integrity = json.loads(self.docker(
            "exec", self.wp, "php", "-r", integrity +
            "echo json_encode(['manifest_sha256'=>hash('sha256',$raw),'verified_mounted_files'=>$verifiedFiles]);"))
        self.assertEqual(wp_integrity["manifest_sha256"], result["manifest_sha256"])
        self.assertEqual(wp_integrity["verified_mounted_files"], result["verified_mounted_files"])
        self.assertGreater(result["verified_mounted_files"], 154)
        for name, expected in result["hashes"].items():
            self.assertEqual(hashlib.sha256((release / name).read_bytes()).hexdigest(), expected)
            actual = self.docker("exec", self.wp, "php", "-r",
                                'echo hash_file("sha256","/var/www/html/' + name + '");').decode()
            self.assertEqual(actual, expected)
        self.assertEqual(result["orders"], 0)
        self.assertEqual((result["wp"], result["woo"]), ("7.1.5", "11.3.1"))
        return result

    def apply(self, release):
        self.assertEqual(self.current.resolve(), release)
        verify_runtime_release(release)
        if self.wp_created:
            self.docker("rm", "-f", self.wp)
            self.wp_created = False
        self.docker("run", "-d", "--pull=never", "--name", self.wp, "--network", self.network,
                    *self.mount_args(), "-e", "WORDPRESS_DB_HOST=" + self.db,
                    "-e", "WORDPRESS_DB_NAME=proof", "-e", "WORDPRESS_DB_USER=proof",
                    "-e", "WORDPRESS_DB_PASSWORD=" + self.password, WP)
        self.wp_created = True
        self.wp_ids.append(self.check_container(self.wp, WP))
        for _ in range(45):
            try:
                self.docker("exec", self.wp, "php", "-r",
                            'if (!@fsockopen("127.0.0.1",80)) exit(1);')
                break
            except RuntimeError:
                time.sleep(1)
        else:
            self.fail("isolated WordPress readiness timeout")
        if self.installed:
            self.observations.append(self.probe())

    def test_full_runtime_mount_transition_and_recovery(self):
        self.prefix = "bakata-sbx-" + uuid.uuid4().hex[:12] + "-prod"
        self.network, self.wp, self.db = self.prefix + "-net", self.prefix + "-wp", self.prefix + "-db"
        self.wp_volume = self.prefix + "-wp-data"
        self.password = uuid.uuid4().hex
        self.cli_image = self.docker("image", "inspect", "bakata-wp-cli:7.1.5",
                                     "--format", "{{.Id}}").decode().strip()
        self.wp_created, self.installed = False, False
        self.wp_ids, self.cli_ids, self.observations = [], [], []
        owned = []
        temporary = tempfile.TemporaryDirectory(prefix="bakata-release-stage-")
        root = Path(temporary.name)
        root.chmod(0o700)
        self.current = root / "current"
        self.fixtures, self.guard = root / "fixtures", root / "guard"
        self.fixtures.mkdir(mode=0o755)
        self.guard.mkdir(mode=0o755)
        try:
            report, files = read_verified(Path(os.environ["BAKATA_BPR_ZIP"]),
                                          os.environ["BAKATA_BPR_SHA"], os.environ["BAKATA_BPR_COMMIT"])
            base = build_release(root, files, source_commit=report["source_commit"],
                                 bpr_sha=report["artifact_sha256"],
                                 aux_sha=hashlib.sha256(b'{"files":[]}').hexdigest())
            base_pin = verify_runtime_release(base)["manifest_sha256"]
            official = stage_mp_layer(root, base, base_pin, os.environ["BAKATA_MP_ZIP"], "official-8.11.0")
            patched = stage_mp_layer(root, base, base_pin, os.environ["BAKATA_MP_CANDIDATE_ZIP"],
                                    "outage-candidate-8.11.0")
            previous, target = Path(official["release_dir"]), Path(patched["release_dir"])
            woo = Path(os.environ["BAKATA_WOO_ZIP"])
            self.assertEqual(hashlib.sha256(woo.read_bytes()).hexdigest(),
                             "1502600c738840f7f9ebfa2f11e1aaff087221a5fc5a2006c51be2d874ae2a09")
            shutil.copyfile(woo, self.fixtures / "woo.zip")
            shutil.copyfile(Path(__file__).with_name("mp-outage-http-fixture.php"),
                            self.fixtures / "http.php")
            for path in self.fixtures.iterdir():
                path.chmod(0o644)
            (self.guard / "guard.php").write_text("""<?php
define('DISABLE_WP_CRON', true);
add_filter('pre_wp_mail', function () { return true; }, PHP_INT_MAX);
add_filter('pre_http_request', function ($pre,$args,$url) {
 if (str_starts_with($url,'https://api.mercadopago.com/plugins-credentials-wrapper/credentials?')
  && get_option('bakata_mp_fault')==='200')
  return ['headers'=>[],'body'=>'{}','response'=>['code'=>200,'message'=>'Fixture']];
 return new WP_Error('fixture_egress_denied','Synthetic unavailable provider');
}, PHP_INT_MAX, 3);
""")
            self.docker("network", "create", "--internal", self.network)
            owned.append(("network", self.network))
            self.assertTrue(json.loads(self.docker("network", "inspect", self.network))[0]["Internal"])
            for volume in (self.wp_volume, self.prefix + "-db-data"):
                self.docker("volume", "create", volume)
                owned.append(("volume", volume))
            db_id = self.docker("run", "-d", "--pull=never", "--name", self.db,
                               "--network", self.network,
                               "--mount", f"type=volume,source={self.prefix}-db-data,target=/var/lib/mysql",
                               "-e", "MARIADB_DATABASE=proof", "-e", "MARIADB_USER=proof",
                               "-e", "MARIADB_PASSWORD=" + self.password,
                               "-e", "MARIADB_ROOT_PASSWORD=" + self.password, DB).decode().strip()
            owned.append(("container", self.db))
            for _ in range(60):
                try:
                    self.docker("exec", self.db, "healthcheck.sh", "--connect", "--innodb_initialized")
                    break
                except RuntimeError:
                    time.sleep(1)
            else:
                self.fail("isolated DB readiness timeout")
            executor._point(self.current, previous)
            self.apply(previous)
            self.docker("cp", str(self.fixtures / "http.php"),
                        self.wp + ":/var/www/html/mp-outage-http-fixture.php")
            self.cli("core", "install", "--url=http://proof.invalid", "--title=Full composite proof",
                     "--admin_user=proof", "--admin_password=" + uuid.uuid4().hex,
                     "--admin_email=proof@example.invalid", "--skip-email")
            self.cli("plugin", "install", "/fixtures/woo.zip", "--activate")
            self.cli("option", "update", "woocommerce_default_country", "CO")
            self.cli("option", "update", "woocommerce_currency", "COP")
            self.cli("option", "update", "bakata_mp_fault", "200")
            self.cli("plugin", "activate", "bakata-core", "woocommerce-mercadopago")
            self.cli("theme", "activate", "bakata")
            for name, value in {
                "_mp_public_key_prod": "APP_USR-offline-synthetic-key",
                "_mp_access_token_prod": "APP_USR-offline-synthetic-token",
                "_mp_public_key_test": "TEST-offline-synthetic-key",
                "_mp_access_token_test": "TEST-offline-synthetic-token", "_site_id_v1": "MCO",
            }.items():
                self.cli("option", "update", name, value)
            self.installed = True
            initial = self.probe()
            self.observations.append(initial)
            self.request("gateway")  # consume only the one-time activation redirect
            self.assertEqual(self.request("gateway")["status"], 200)
            self.cli("option", "update", "bakata_mp_fault", "timeout")
            self.cli("transient", "delete", "mp_credentials_expired_result")
            self.assertEqual(self.request("gateway")["status"], 500)
            # Snapshot only this new disposable database/files; no restore follows.
            now = dt.datetime.now(dt.timezone.utc)
            backup = root / now.strftime("backup-%Y%m%dT%H%M%SZ")
            backup.mkdir(mode=0o700)
            dump = self.docker("exec", self.db, "sh", "-c",
                               'exec mariadb-dump -uroot -p"$MARIADB_ROOT_PASSWORD" --single-transaction proof')
            (backup / "database.sql.gz").write_bytes(gzip.compress(dump))
            archive = self.docker("exec", self.wp, "tar", "-czf", "-", "-C", "/var/www/html", ".")
            (backup / "wordpress.tar.gz").write_bytes(archive)
            (backup / "SHA256SUMS").write_text("".join(
                f"{executor.digest(backup / name)}  {name}\n" for name in executor.BACKUP_FILES))
            marker, journal, lock = root / "marker", root / "journal.json", root / "ops.lock"
            def smoke():
                candidate = self.current.resolve() == target
                self.cli("option", "update", "bakata_mp_fault", "timeout" if candidate else "200")
                self.cli("transient", "delete", "mp_credentials_expired_result")
                response = self.request("gateway")
                self.assertEqual(response["status"], 200, response)
                self.assertEqual(response["warning"], candidate)
                self.assertEqual(self.request("main")["status"], 200)
                home = json.loads(self.docker(
                    "exec", "-e", "BAKATA_MP_OUTAGE_FIXTURE=1", self.wp, "php",
                    "/var/www/html/mp-outage-http-fixture.php", "/"))
                self.assertEqual(home["status"], 200, home)
                self.assertFalse(home["fatal"], home)
                if candidate:
                    raise ValueError("injected downstream smoke failure")
            with self.assertRaisesRegex(ValueError, "smoke-failed-rolled-back"):
                executor.install(release=target, backup=backup, current=self.current,
                                 marker=marker, journal=journal,
                                 lock_factory=lambda: executor.operations_lock(lock),
                                 runtime_apply=self.apply, migration_policy="no-data-change", smoke=smoke)
            self.assertEqual(self.current.resolve(), previous)
            self.assertEqual(executor.read_journal(journal)["recovery_scope"], "runtime-only")
            def interrupted(release):
                self.apply(release)
                raise KeyboardInterrupt()
            with self.assertRaises(KeyboardInterrupt):
                executor.install(release=target, backup=backup, current=self.current,
                                 marker=marker, journal=journal,
                                 lock_factory=lambda: executor.operations_lock(lock),
                                 runtime_apply=interrupted, migration_policy="no-data-change", smoke=smoke)
            self.assertTrue(marker.exists())
            recovered = executor.recover(current=self.current, journal=journal, marker=marker,
                                         lock_factory=lambda: executor.operations_lock(lock),
                                         runtime_apply=self.apply, smoke=smoke)
            self.assertEqual(recovered["state"], "rolled-back")
            self.assertFalse(recovered["commercial_recovery_verified"])
            self.assertFalse(marker.exists())
            final = self.probe()
            self.assertEqual(final, initial)
            self.assertEqual(len(set(self.wp_ids)), 5)
            self.assertEqual(json.loads(self.docker("inspect", self.db))[0]["Id"], db_id)
            print(json.dumps({"proof": "unified-full-composite-wp-woo-db-runtime",
                              "bpr_source_commit": report["source_commit"],
                              "bpr_sha256": report["artifact_sha256"], "first_party_files": report["files"],
                              "wp_container_ids": self.wp_ids, "verified_cli_instances": len(self.cli_ids),
                              "core_theme_active": True, "blocks_boot": True,
                              "verified_mounted_files_per_consumer": final["verified_mounted_files"],
                              "official_runtime_sha256": official["manifest_sha256"],
                              "candidate_runtime_sha256": patched["manifest_sha256"],
                              "home_and_admin_http": 200,
                              "vendor_readonly": True, "db_recreated_or_restored": False,
                              "runtime_rollback": "verified", "interruption_recovery": "verified",
                              "commercial_recovery_verified": False, "provider_payments_tested": False}))
        finally:
            if self.wp_created:
                self.docker("rm", "-f", self.wp)
            for kind, name in reversed(owned):
                self.docker("rm", "-f", name) if kind == "container" else self.docker(kind, "rm", name)
            unseal(root)
            temporary.cleanup()


if __name__ == "__main__":
    unittest.main(verbosity=2)
