"""Opt-in real WP/MariaDB rehearsal; only new disposable local resources.

No published port, provider request, Woo order, real data or PROD/TEST access.
"""
import json
import hashlib
import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
import uuid

from bakata_prod_release_executor import _point, verify_release
from test_bci_runtime_manifest import build_release, unseal

WP = "sha256:5514072bf6fadd563e98959724880fbc0afb99455a8644e878d373aabf7706d5"
DB = "sha256:3142de550b6cd60c30636e2b260eb2f923fe10a5675e88dc86a8ea09eacda8c5"


@unittest.skipUnless(os.name == "posix" and os.getenv("BAKATA_WP_DB_REHEARSAL") == "1",
                     "opt-in isolated WordPress/MariaDB rehearsal")
class WordPressDatabaseRehearsal(unittest.TestCase):
    def docker(self, *args, input=None):
        # Never include command arguments/secrets in raised diagnostics.
        process = subprocess.run(["docker", *args], input=input, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, timeout=120)
        if process.returncode:
            raise RuntimeError("isolated Docker operation failed: " + args[0])
        return process.stdout

    def cli(self, *args):
        return self.docker(
            "run", "--rm", "--pull=never", "--network", self.network,
            "--user", "33:33", "--mount", f"type=volume,source={self.wp_volume},target=/var/www/html",
            "-e", "WORDPRESS_DB_HOST=" + self.db, "-e", "WORDPRESS_DB_NAME=proof",
            "-e", "WORDPRESS_DB_USER=proof", "-e", "WORDPRESS_DB_PASSWORD=" + self.password,
            "--entrypoint", "wp", self.cli_image, *args)

    def state(self):
        raw = self.docker("exec", self.wp, "php", "-r",
                          'echo file_get_contents("http://127.0.0.1/?rest_route=/bakata-proof/v1/state");')
        return json.loads(raw)

    def apply(self):
        release = self.current.resolve(strict=True)
        verified = verify_release(release)
        self.assertEqual(verified["manifest_schema"], "bakata-composite-runtime-v1")
        if self.wp_created:
            self.docker("rm", "-f", self.wp)
            self.wp_created = False
        cid = self.docker(
            "run", "-d", "--pull=never", "--name", self.wp, "--network", self.network,
            "--mount", f"type=volume,source={self.wp_volume},target=/var/www/html",
            "--mount", f"type=bind,source={release}/wp-content/mu-plugins,target=/var/www/html/wp-content/mu-plugins,readonly",
            "-e", "WORDPRESS_DB_HOST=" + self.db, "-e", "WORDPRESS_DB_NAME=proof",
            "-e", "WORDPRESS_DB_USER=proof", "-e", "WORDPRESS_DB_PASSWORD=" + self.password,
            WP).decode().strip()
        self.wp_created = True
        info = json.loads(self.docker("inspect", self.wp))[0]
        self.assertEqual(info["Image"], WP)
        self.assertEqual(info["HostConfig"]["PortBindings"], {})
        mount = next(m for m in info["Mounts"] if m["Destination"].endswith("/mu-plugins"))
        self.assertFalse(mount["RW"])
        expected_source = str(release / "wp-content/mu-plugins")
        if mount["Source"] != expected_source:
            # Docker Desktop translates WSL paths into daemon-private binds.
            # Do not generalize that exception to a Linux production host.
            daemon = self.docker("info", "--format", "{{.OperatingSystem}}").decode()
            self.assertIn("Docker Desktop", daemon)
            self.assertTrue(mount["Source"].startswith(
                "/run/desktop/mnt/host/wsl/docker-desktop-bind-mounts/"))
        expected_hash = hashlib.sha256(
            (release / "wp-content/mu-plugins/proof.php").read_bytes()).hexdigest()
        executed_hash = self.docker(
            "exec", self.wp, "php", "-r",
            'echo hash_file("sha256","/var/www/html/wp-content/mu-plugins/proof.php");').decode()
        self.assertEqual(executed_hash, expected_hash)
        for _ in range(45):
            try:
                self.docker("exec", self.wp, "php", "-r",
                            'if(!@fsockopen("127.0.0.1",80)) exit(1);')
                break
            except RuntimeError:
                time.sleep(1)
        else:
            self.fail("isolated WordPress startup timeout")
        return cid

    def test_migration_requires_data_restore_not_just_code_rollback(self):
        self.prefix = "bakata-a3-wpdb-" + uuid.uuid4().hex[:12]
        self.network = self.prefix + "-net"
        self.wp, self.db = self.prefix + "-wp", self.prefix + "-db"
        self.wp_volume, db_volume = self.prefix + "-wp-data", self.prefix + "-db-data"
        self.password = uuid.uuid4().hex
        self.cli_image = self.docker("image", "inspect", "bakata-wp-cli:7.1.5",
                                     "--format", "{{.Id}}").decode().strip()
        self.wp_created = False
        owned = []
        temporary = tempfile.TemporaryDirectory()
        root = Path(temporary.name)
        self.current = root / "current"
        plugin = """<?php
add_action('rest_api_init', function () {
    register_rest_route('bakata-proof/v1', '/state', [
        'methods' => 'GET', 'permission_callback' => '__return_true',
        'callback' => function () { return ['release' => '%s',
            'schema' => get_option('bakata_proof_schema', '1')]; }
    ]);
});
"""
        first = build_release(root, {"wp-content/mu-plugins/proof.php": (plugin % "first").encode()})
        second = build_release(root, {"wp-content/mu-plugins/proof.php": (plugin % "second").encode()})
        try:
            self.docker("network", "create", "--internal", self.network)
            owned.append(("network", self.network))
            info = json.loads(self.docker("network", "inspect", self.network))[0]
            self.assertTrue(info["Internal"])
            for volume in (self.wp_volume, db_volume):
                self.docker("volume", "create", volume)
                owned.append(("volume", volume))
            self.docker("run", "-d", "--pull=never", "--name", self.db, "--network", self.network,
                        "--mount", f"type=volume,source={db_volume},target=/var/lib/mysql",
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
                self.fail("isolated database readiness timeout")
            _point(self.current, first)
            ids = [self.apply()]
            # Core install writes only this new disposable volume/database.
            self.cli("core", "install", "--url=http://proof.invalid", "--title=Isolated proof",
                     "--admin_user=proof", "--admin_password=" + uuid.uuid4().hex,
                     "--admin_email=proof@example.invalid", "--skip-email")
            self.cli("option", "update", "bakata_proof_schema", "1", "--skip-plugins", "--skip-themes")
            self.assertEqual(self.state(), {"release": "first", "schema": "1"})
            dump = self.docker(
                "exec", self.db, "sh", "-c",
                'exec mariadb-dump -uroot -p"$MARIADB_ROOT_PASSWORD" --single-transaction --add-drop-table proof')
            self.assertIn(b"CREATE TABLE", dump)
            _point(self.current, second)
            ids.append(self.apply())
            self.cli("option", "update", "bakata_proof_schema", "2", "--skip-plugins", "--skip-themes")
            self.assertEqual(self.state(), {"release": "second", "schema": "2"})
            _point(self.current, first)
            ids.append(self.apply())
            self.assertEqual(self.state(), {"release": "first", "schema": "2"})
            # Code rollback is partial until database is restored. Quiesce WP.
            self.docker("stop", self.wp)
            self.docker("exec", "-i", self.db, "sh", "-c",
                        'exec mariadb -uroot -p"$MARIADB_ROOT_PASSWORD" proof', input=dump)
            self.docker("start", self.wp)
            for _ in range(30):
                try:
                    self.assertEqual(self.state(), {"release": "first", "schema": "1"})
                    break
                except (RuntimeError, ValueError):
                    time.sleep(1)
            else:
                self.fail("restored WP/DB smoke timeout")
            self.assertEqual(len(set(ids)), 3)
            print(json.dumps({"proof": "isolated-wp-db-migration-recovery",
                              "container_ids": ids, "internal_network": True,
                              "code_only_rollback": "partial-recovery",
                              "after_data_restore": {"release": "first", "schema": "1"},
                              "production_ready": False, "woocommerce_tested": False}))
        finally:
            if self.wp_created:
                self.docker("rm", "-f", self.wp)
            for kind, name in reversed(owned):
                self.docker("rm", "-f", name) if kind == "container" else self.docker(kind, "rm", name)
            unseal(root)
            temporary.cleanup()


if __name__ == "__main__":
    unittest.main(verbosity=2)
