"""Destructive fixture ONLY on a fresh GitHub-hosted Ubuntu 24.04 VM.

Uses the installed wrapper, production fixed paths/names and unmodified adapter.
Never run on a workstation, self-hosted runner or existing installation.
"""
import datetime as dt
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
import uuid

import bakata_prod_upstream as upstream
import bakata_prod_runtime_adapter as adapter
from bakata_prod_release_executor import _point, BACKUP_ROOT, ACTIVATION, JOURNAL, LOCK
from dev_slot import SlotManager
from test_bci_runtime_manifest import build_release, unseal
from test_runtime_adapter_docker import AdapterDockerProof, CLI, GUARD

ROOT = Path(__file__).resolve().parents[1]
WRAPPER = Path("/usr/local/sbin/bakata-prod-release")
PACKAGE = Path("/usr/local/lib/bakata")
RESERVED = (Path("/srv/bakata"), Path("/etc/bakata"), Path("/var/lib/bakata"),
            adapter.STATE, Path("/run/bakata-prod-runtime-adapter"), BACKUP_ROOT,
            PACKAGE, WRAPPER, LOCK)
WOO_SHA = "1502600c738840f7f9ebfa2f11e1aaff087221a5fc5a2006c51be2d874ae2a09"
CORE_PATH = "wp-content/plugins/bakata-core/bakata-core.php"
HTTP_CORE = b"""<?php
/* Plugin Name: Bakata isolated installed proof */
add_action('rest_api_init', function () {
 register_rest_route('bakata-proof/v1', '/identity', [
  'methods' => 'GET', 'permission_callback' => '__return_true',
  'callback' => function () { return [
   'core_sha256' => hash_file('sha256', __FILE__),
   'release' => '__VERSION__',
   'marker' => get_option('bakata_adapter_marker'),
   'woocommerce_active' => class_exists('WooCommerce')
  ]; }
 ]);
});
"""


def require(value, reason):
    if not value:
        raise RuntimeError(reason)


def _serving_release(proof):
    # Release whose code currently serves the fixed proxy IP, derived from the
    # running container's bakata-core bind mount (canonical or -a3-next).
    for name in (proof.wp, proof.wp + "-a3-next"):
        try:
            info = json.loads(proof.docker("inspect", name))[0]
        except Exception:
            continue
        if not info.get("State", {}).get("Running"):
            continue
        networks = info.get("NetworkSettings", {}).get("Networks", {})
        if networks.get(proof.network, {}).get("IPAddress") != proof.proxy_address:
            continue
        mounts = {m["Destination"]: m["Source"] for m in info.get("Mounts", [])}
        source = mounts.get("/var/www/html/wp-content/plugins/bakata-core")
        if source:
            return Path(source).parent.parent.parent
    return None


def native_host_guard():
    require(os.name == "posix" and os.geteuid() == 0, "github-hosted-root-only")
    require(os.environ.get("GITHUB_ACTIONS") == "true"
            and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted",
            "github-hosted-only")
    require(os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch",
            "manual-dispatch-only")
    require(Path("/opt/hostedtoolcache").is_dir()
            and Path(os.environ.get("GITHUB_WORKSPACE", "")).resolve() == ROOT,
            "unexpected-runner-workspace")
    release = Path("/etc/os-release").read_text()
    require('ID=ubuntu\n' in release and 'VERSION_ID="24.04"' in release,
            "ubuntu-24.04-only")
    require(not any(os.environ.get(key) for key in
                    ("DOCKER_HOST", "DOCKER_CONTEXT", "DOCKER_TLS_VERIFY", "DOCKER_CERT_PATH")),
            "remote-docker-environment-forbidden")
    context = json.loads(subprocess.check_output(["docker", "context", "inspect"]))
    require(len(context) == 1 and context[0]["Endpoints"]["docker"]["Host"]
            == "unix:///var/run/docker.sock", "native-local-docker-only")
    info = json.loads(subprocess.check_output(["docker", "info", "--format", "{{json .}}"]))
    require(info["OSType"] == "linux" and "desktop" not in
            (info["OperatingSystem"] + info["Name"]).lower(), "docker-desktop-forbidden")
    for path in RESERVED:
        require(not os.path.lexists(path), "reserved-path-present:" + str(path))
    # Fresh hosted daemon only: no pre-existing workloads, even under other names.
    require(not subprocess.check_output(["docker", "ps", "-aq"]).strip(),
            "existing-containers-forbidden")
    for kind, name in (("network", upstream.NETWORK), ("volume", adapter.VOLUME),
                       ("volume", "bakata-installed-proof-db-data")):
        existing = subprocess.run(["docker", kind, "inspect", name], capture_output=True)
        require(existing.returncode != 0, "reserved-docker-resource-present")
    return {"daemon_id": info["ID"], "docker_os": info["OperatingSystem"]}


def cached_zip(folder, name, sha):
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    if path.exists():
        require(hashlib.sha256(path.read_bytes()).hexdigest() == sha,
                "cached-fixture-hash-mismatch")
        return path
    request = urllib.request.Request("https://downloads.wordpress.org/plugin/" + name)
    with urllib.request.urlopen(request, timeout=60) as response:
        require(response.geturl().startswith("https://downloads.wordpress.org/"),
                "unexpected-fixture-download-origin")
        data = response.read(100 * 1024 * 1024 + 1)
    require(len(data) <= 100 * 1024 * 1024
            and hashlib.sha256(data).hexdigest() == sha, "fixture-download-hash-mismatch")
    path.write_bytes(data)
    return path


def install_package():
    rows = json.loads((ROOT / "infra/ops-control/control-runtime-package-v1.json").read_text())["files"]
    require(any(row["destination"] == str(WRAPPER) for row in rows), "wrapper-not-packaged")
    # Validate all pins and destinations before writing the first installed file.
    for row in rows:
        target = Path(row["destination"])
        require(target.is_relative_to(PACKAGE) or target == WRAPPER,
                "unexpected-package-destination")
        expected_mode = "0755" if target == WRAPPER else "0644"
        raw = (ROOT / row["source"]).read_bytes()
        require(row["mode"] == expected_mode and len(raw) == row["bytes"]
                and hashlib.sha256(raw).hexdigest() == row["sha256"],
                "package-pin-or-mode-mismatch")
    for row in rows:
        target = Path(row["destination"])
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / row["source"], target)
        target.chmod(int(row["mode"], 8))
        require(hashlib.sha256(target.read_bytes()).hexdigest() == row["sha256"],
                "installed-package-bytes-mismatch")
    return {row["destination"]: row["sha256"] for row in rows}


class InstalledRuntimeProof(AdapterDockerProof):
    def runTest(self):
        host = native_host_guard()  # Before any download, installation or mutation.
        manager = SlotManager(owner="installed-native-github-proof")
        manager.acquire(timeout=30, command=Path(__file__).name)
        owned = []
        filesystem_owned = False
        server = None
        try:
            # Reserve port before touching any fixed paths; never displace a service.
            proof = self
            class NoRedirect(urllib.request.HTTPRedirectHandler):
                def redirect_request(self, req, fp, code, msg, headers, newurl):
                    return None
            class Proxy(BaseHTTPRequestHandler):
                def do_GET(self):
                    try:
                        if proof.fail_candidate:
                            print("fixture-proxy serving=%s current=%s second=%s" % (
                                _serving_release(proof), upstream.CURRENT.resolve(),
                                proof.second), file=sys.stderr, flush=True)
                        if proof.fail_candidate and _serving_release(proof) == proof.second:
                            self.send_response(500)
                            self.end_headers()
                            return
                        ip = proof.proxy_address
                        require(ip is not None, "proxy-endpoint-not-initialized")
                        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
                        request = urllib.request.Request("http://" + ip + self.path,
                                                         headers={"Host": "localhost"})
                        with opener.open(request, timeout=15) as response:
                            body = response.read(2 * 1024 * 1024)
                            self.send_response(response.status)
                            self.end_headers()
                            self.wfile.write(body)
                    except Exception:
                        self.send_response(502)
                        self.end_headers()
                def log_message(self, *args):
                    pass
            self.fail_candidate = False
            self.proxy_address = None
            server = ThreadingHTTPServer(("127.0.0.1", 8080), Proxy)
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            cache = Path(os.environ["RUNNER_TEMP"]) / "installed-proof-inputs"
            woo = cached_zip(cache, "woocommerce.11.3.1.zip", WOO_SHA)
            for image in (upstream.WP_IMAGE, upstream.DB_IMAGE, CLI):
                if subprocess.run(["docker", "image", "inspect", image],
                                  capture_output=True).returncode:
                    subprocess.run(["docker", "pull", image], check=True)
            # Recheck absence immediately before claiming ownership.
            for path in RESERVED:
                require(not os.path.lexists(path), "reserved-path-raced:" + str(path))
            filesystem_owned = True
            installed = install_package()
            upstream.RELEASES.mkdir(parents=True)
            files = {"wp-content/themes/bakata/style.css":
                     b"/* Theme Name: Isolated proof */",
                     "wp-content/themes/bakata/index.php": b"<?php echo 'isolated proof';",
                     CORE_PATH: HTTP_CORE.replace(b"__VERSION__", b"first")}
            first = build_release(upstream.RELEASES, files, source_commit="a" * 40)
            self.second = build_release(
                upstream.RELEASES, {**files, CORE_PATH: HTTP_CORE.replace(b"__VERSION__", b"second")},
                source_commit="b" * 40)
            self.current = upstream.CURRENT
            _point(self.current, first)
            self.network, self.wp, self.db = upstream.NETWORK, upstream.WP, upstream.DB
            self.wp_volume = adapter.VOLUME
            db_volume = "bakata-installed-proof-db-data"
            self.password = uuid.uuid4().hex
            self.cli_image = self.docker("image", "inspect", CLI, "--format", "{{.Id}}").decode().strip()
            self.docker("network", "create", "--internal", "--subnet", str(upstream.SUBNET),
                        self.network)
            owned.append(("network", self.network))
            for volume in (self.wp_volume, db_volume):
                self.docker("volume", "create", volume)
                owned.append(("volume", volume))
            owned.append(("container", self.db))
            self.docker("run", "-d", "--pull=never", "--name", self.db,
                        "--network", self.network,
                        "--mount", f"type=volume,source={db_volume},target=/var/lib/mysql",
                        "-e", "MARIADB_DATABASE=proof", "-e", "MARIADB_USER=proof",
                        "-e", "MARIADB_PASSWORD=" + self.password,
                        "-e", "MARIADB_ROOT_PASSWORD=" + self.password, upstream.DB_IMAGE)
            self.wait_for(lambda: self.docker("exec", self.db, "healthcheck.sh",
                                              "--connect", "--innodb_initialized"))
            mounts = ["--mount", f"type=volume,source={self.wp_volume},target=/var/www/html"]
            for relative in upstream.CODE_MOUNTS:
                mounts += ["--mount", f"type=bind,source={first / relative},"
                           f"target=/var/www/html/{relative},readonly"]
            owned.append(("container", self.wp))
            purpose_label = (["--label", "bakata.purpose=" + upstream.PURPOSE]
                             if upstream.PURPOSE is not None else [])
            self.docker("run", "-d", "--pull=never", "--name", self.wp,
                        "--network", self.network, *purpose_label,
                        "--restart", "no", *mounts,
                        "-e", "WORDPRESS_DB_HOST=" + self.db, "-e", "WORDPRESS_DB_NAME=proof",
                        "-e", "WORDPRESS_DB_USER=proof", "-e",
                        "WORDPRESS_DB_PASSWORD=" + self.password, upstream.WP_IMAGE)
            self.proxy_address = json.loads(self.docker("inspect", self.wp))[0][
                "NetworkSettings"]["Networks"][self.network]["IPAddress"]
            self.wait_for(lambda: self.docker(
                "exec", self.wp, "php", "-r", 'if(!@fsockopen("127.0.0.1",80))exit(1);'))
            # Guard installed in the private WP data volume before core/Woo setup.
            self.docker("exec", self.wp, "mkdir", "-p", "/var/www/html/wp-content/mu-plugins")
            guard = cache / "guard.php"
            guard.write_bytes(GUARD)
            self.docker("cp", str(guard), self.wp + ":/var/www/html/wp-content/mu-plugins/guard.php")
            self.cli("core", "install", "--url=http://localhost", "--title=Isolated installed proof",
                     "--admin_user=proof", "--admin_password=" + uuid.uuid4().hex,
                     "--admin_email=proof@example.invalid", "--skip-email")
            self.cli("theme", "activate", "bakata")
            self.docker("cp", str(woo), self.wp + ":/var/www/html/woocommerce.zip")
            self.cli("plugin", "install", "/var/www/html/woocommerce.zip", "--activate")
            self.cli("plugin", "activate", "bakata-core")
            self.cli("option", "update", "bakata_adapter_marker", "preserved")
            self.cli("option", "update", "woocommerce_default_country", "CO")
            self.cli("option", "update", "woocommerce_currency", "COP")
            initial, db_id = self.identity(first)
            self.fresh_backup()
            self.policy(self.second)
            # Invalid authorization cannot mutate current, runtime or activation.
            policy = Path("/etc/bakata/migration-policy.json")
            valid = policy.read_bytes()
            policy.write_text(json.dumps({**json.loads(valid), "release_digest": "0" * 64}))
            self.invoke(self.second, 2, "migration-policy-unverified")
            require(self.identity(first)[0] == initial and not ACTIVATION.exists(),
                    "invalid-policy-mutated-runtime")
            policy.write_bytes(valid)
            # Candidate's real smoke gets HTTP 500; rollback's proxy sees first and 200.
            # The terminal smoke probes the public name first and only falls back
            # to this fixture proxy on gaierror, so suppress DNS for this invoke
            # only, scoped to the executor subprocess via sitecustomize on
            # PYTHONPATH (host resolver files are regenerated under us).
            self.fail_candidate = True
            suppress_dir = cache / "dns-suppress"
            suppress_dir.mkdir(parents=True, exist_ok=True)
            (suppress_dir / "sitecustomize.py").write_text(
                "import socket\n"
                "_orig_getaddrinfo = socket.getaddrinfo\n"
                "def _guarded(host, port, *args, **kwargs):\n"
                "    if host == 'bakata.store':\n"
                "        raise socket.gaierror('fixture-dns-suppressed')\n"
                "    return _orig_getaddrinfo(host, port, *args, **kwargs)\n"
                "socket.getaddrinfo = _guarded\n")
            self.invoke(self.second, 2, "smoke-failed-rolled-back",
                        env_extra={"PYTHONPATH": str(suppress_dir)})
            rollback, _ = self.identity(first)
            require(rollback != initial and not ACTIVATION.exists(),
                    "rollback-or-marker-contract-failed")
            require(json.loads(JOURNAL.read_text())["state"] == "rolled-back", "rollback-journal")
            self.fail_candidate = False
            self.invoke(self.second, 0)
            promoted, _ = self.identity(self.second)
            require(promoted != rollback and ACTIVATION.is_file(), "success-marker-contract-failed")
            self.invoke(self.second, 0)
            require(self.identity(self.second)[0] == promoted, "idempotence-recreated-container")
            self.policy(first)
            self.invoke(first, 0)
            restored, final_db = self.identity(first)
            require(restored != promoted and final_db == db_id, "restore-identity-failed")
            require(not Path("/var/lib/bakata/production/installation-in-progress").exists(),
                    "installation-marker-leaked")
            print(json.dumps({"proof": "native-installed-wrapper-runtime", **host,
                              "installed_files": installed, "callbacks_injected": False,
                              "ids": [initial, rollback, promoted, restored],
                              "database_preserved": True, "http_cli_database_identity": True,
                               "rollback_on_real_proxy_500": True, "idempotent": True,
                               "fixed_proxy_address": self.proxy_address,
                              "activation_only_after_success": True,
                              "interruption": "separate-real-adapter-subprocess-proof",
                              "production_access": False}, sort_keys=True))
        finally:
            if server:
                server.shutdown()
                server.server_close()
            # Only fresh resources claimed above; no prune and no foreign cleanup.
            errors = []
            containers_owned = any(kind == "container" and name == upstream.WP for kind, name in owned)
            if containers_owned:
                for name in (upstream.WP + "-a3-next", upstream.WP + "-a3-previous"):
                    if subprocess.run(["docker", "inspect", name], capture_output=True).returncode == 0:
                        try:
                            self.docker("rm", "-f", name)
                        except Exception:
                            errors.append(name)
            for kind, name in reversed(owned):
                try:
                    if kind != "container" or subprocess.run(
                            ["docker", "inspect", name], capture_output=True).returncode == 0:
                        self.docker("rm", "-f", name) if kind == "container" else self.docker(kind, "rm", name)
                except Exception:
                    errors.append(name)
            if filesystem_owned:
                for path in reversed(RESERVED):
                    try:
                        if path.is_dir() and not path.is_symlink():
                            unseal(path)
                            shutil.rmtree(path)
                        else:
                            path.unlink(missing_ok=True)
                    except Exception:
                        errors.append(str(path))
            print(json.dumps({"heavy_slot_released": manager.release(), "cleanup_errors": errors}))
            require(not errors, "fixture-cleanup-failed")

    def wait_for(self, operation):
        for _ in range(60):
            try:
                return operation()
            except RuntimeError:
                time.sleep(1)
        raise RuntimeError("fixture-readiness-timeout")

    def cli(self, *args):
        release = self.current.resolve(strict=True)
        mounts = []
        for relative in upstream.CODE_MOUNTS:
            mounts += ["--mount", f"type=bind,source={release / relative},"
                       f"target=/var/www/html/{relative},readonly"]
        return self.docker(
            "run", "--rm", "--pull=never", "--network", self.network, "--user", "33:33",
            "--mount", f"type=volume,source={self.wp_volume},target=/var/www/html", *mounts,
            "-e", "WORDPRESS_DB_HOST=" + self.db, "-e", "WORDPRESS_DB_NAME=proof",
            "-e", "WORDPRESS_DB_USER=proof", "-e", "WORDPRESS_DB_PASSWORD=" + self.password,
            "-e", "HOME=/tmp", "--entrypoint", "wp", self.cli_image, *args)

    def policy(self, release):
        path = Path("/etc/bakata/migration-policy.json")
        path.parent.mkdir(mode=0o700, exist_ok=True)
        path.write_text(json.dumps({"schema": "bakata-migration-policy-v1",
                                   "release_digest": hashlib.sha256(
                                       (release / "runtime-manifest.json").read_bytes()).hexdigest(),
                                   "policy": "no-data-change", "evidence": "synthetic GitHub VM fixture"}))
        path.chmod(0o600)

    def invoke(self, release, expected, reason=None, env_extra=None):
        env = {"PATH": "/usr/bin:/bin", "HOME": "/root", "LC_ALL": "C.UTF-8"}
        if env_extra:
            env.update(env_extra)
        result = subprocess.run([str(WRAPPER), release.name.split("-")[0], uuid.uuid4().hex * 2],
                                capture_output=True, text=True, timeout=180, env=env)
        require(result.returncode == expected, "installed-wrapper-unexpected-exit:" + result.stdout[:500])
        receipt = json.loads(result.stdout)
        if reason:
            require(receipt.get("reason") == reason, "installed-wrapper-unexpected-reason")
        else:
            require(receipt["state"] == "succeeded" and receipt["verified"], "success-not-verified")
        return receipt

    def identity(self, release):
        require(self.current.resolve() == release, "wrong-current-release")
        info = json.loads(self.docker("inspect", self.wp))[0]
        require(info["Config"]["Image"] == upstream.WP_IMAGE
                and not info["HostConfig"]["PortBindings"], "wrong-runtime-profile")
        require(info["NetworkSettings"]["Networks"][self.network]["IPAddress"]
                == self.proxy_address, "runtime-lost-fixed-proxy-address")
        for relative in upstream.CODE_MOUNTS:
            mount = next(row for row in info["Mounts"]
                         if row["Destination"] == "/var/www/html/" + relative)
            require(mount["Source"] == str(release / relative) and not mount["RW"],
                    "native-code-mount-identity-mismatch")
        digest = hashlib.sha256((release / CORE_PATH).read_bytes()).hexdigest()
        require(self.docker("exec", self.wp, "php", "-r",
                           'echo hash_file("sha256","/var/www/html/' + CORE_PATH + '");')
                .decode().strip() == digest, "web-filesystem-identity-mismatch")
        cli_hash = self.cli("eval", 'echo hash_file("sha256", WP_PLUGIN_DIR . '
                            '"/bakata-core/bakata-core.php");').decode().strip()
        require(cli_hash == digest, "cli-identity-mismatch")
        state = json.loads(self.docker("exec", self.wp, "php", "-r",
            'echo file_get_contents("http://127.0.0.1/?rest_route=/bakata-proof/v1/identity");'))
        require(state == {"core_sha256": digest, "marker": "preserved", "woocommerce_active": True,
                          "release": "second" if release == self.second else "first"},
                "http-database-identity-mismatch")
        require(self.cli("plugin", "get", "woocommerce", "--field=version").decode().strip()
                == "11.3.1", "wrong-woocommerce-version")
        return info["Id"], json.loads(self.docker("inspect", self.db))[0]["Id"]

    def fresh_backup(self):
        import gzip
        import io
        import tarfile
        folder = BACKUP_ROOT / ("backup-" + dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ"))
        folder.mkdir(parents=True)
        dump = self.docker("exec", self.db, "sh", "-c",
                          'exec mariadb-dump -uroot -p"$MARIADB_ROOT_PASSWORD" --single-transaction proof')
        with gzip.open(folder / "database.sql.gz", "wb") as stream:
            stream.write(dump)
        archive = self.docker("exec", self.wp, "tar", "-czf", "-", "-C", "/var/www/html",
                              "wp-config.php")
        # Backup contract expects wordpress/wp-config.php, retaining real fixture bytes.
        with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as source:
            raw = source.extractfile("wp-config.php").read()
        with tarfile.open(folder / "wordpress.tar.gz", "w:gz") as target:
            entry = tarfile.TarInfo("wordpress/wp-config.php")
            entry.size = len(raw)
            target.addfile(entry, io.BytesIO(raw))
        (folder / "SHA256SUMS").write_text("".join(
            hashlib.sha256((folder / name).read_bytes()).hexdigest() + "  " + name + "\n"
            for name in ("database.sql.gz", "wordpress.tar.gz")))


if __name__ == "__main__":
    InstalledRuntimeProof().runTest()
