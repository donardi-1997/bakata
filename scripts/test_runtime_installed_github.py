"""Destructive fixture ONLY on a fresh GitHub-hosted Ubuntu 24.04 VM.

Uses the installed wrapper, production fixed paths/names and unmodified adapter.
Never run on a workstation, self-hosted runner or existing installation.
"""
import datetime as dt
import fcntl
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import select
from pathlib import Path
import shutil
import subprocess
import threading
import time
import urllib.request
import uuid

import bakata_prod_upstream as upstream
import bakata_prod_runtime_adapter as adapter
from bakata_prod_release_executor import (_point, BACKUP_ROOT, ACTIVATION, JOURNAL, LOCK,
                                          PACKAGE_GUARD, PACKAGE_GUARD_SHA256)
from dev_slot import SlotManager
from test_bci_runtime_manifest import build_release, unseal
from test_runtime_adapter_docker import AdapterDockerProof, CLI, GUARD

ROOT = Path(__file__).resolve().parents[1]
WRAPPER = Path("/usr/local/sbin/bakata-prod-release")
PACKAGE = Path("/usr/local/lib/bakata")
GUARD_STATE = Path("/var/lib/bakata-c1-package-barrier")
GUARD_DIR = PACKAGE_GUARD.parent
DISPATCHER = GUARD_DIR / "dispatch.py"
DISPATCH_LEASE = GUARD_STATE / "dispatch.lock"
RECOVERY_DIR = Path("/usr/local/lib/bakata-c1-recovery")
RECOVERY_REVIEW_DIR = Path("/etc/bakata-commerce")
PROVISIONING_STATE = Path("/var/lib/bakata-c1-ci-provisioning")
PROVISIONING_DROPINS = tuple(Path("/etc/systemd/system") / (unit + ".d") for unit in (
    "bakata-prod-runtime.service", "bakata-wordpress-upstream-prepare.service",
    "bakata-wordpress-upstream.service", "bakata-wordpress-upstream.socket",
    "bakata-scheduler-runner.service", "bakata-scheduler-runner.timer"))
PROVISIONING_OWNED = (GUARD_DIR, GUARD_STATE, RECOVERY_DIR, RECOVERY_REVIEW_DIR,
                      PROVISIONING_STATE, LOCK, *PROVISIONING_DROPINS)
RESERVED = (Path("/srv/bakata"), Path("/etc/bakata"), Path("/var/lib/bakata"),
            adapter.STATE, Path("/run/bakata-prod-runtime-adapter"), BACKUP_ROOT,
            PACKAGE, WRAPPER, *PROVISIONING_OWNED)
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


def install_independent_guard():
    raw = (ROOT / "infra/c1-package-guard/check.py").read_bytes()
    require(hashlib.sha256(raw).hexdigest() == PACKAGE_GUARD_SHA256,
            "independent-guard-pin-mismatch")
    GUARD_DIR.mkdir(mode=0o755)
    GUARD_STATE.mkdir(mode=0o700)
    with PACKAGE_GUARD.open("xb") as stream:
        stream.write(raw)
    PACKAGE_GUARD.chmod(0o644)
    require(hashlib.sha256(PACKAGE_GUARD.read_bytes()).hexdigest() == PACKAGE_GUARD_SHA256,
            "installed-independent-guard-drift")
    raw_dispatch = (ROOT / "infra/c1-package-guard/dispatch.py").read_bytes()
    with DISPATCHER.open("xb") as stream:
        stream.write(raw_dispatch)
    DISPATCHER.chmod(0o644)
    require(DISPATCHER.read_bytes() == raw_dispatch, "installed-dispatcher-drift")
    with DISPATCH_LEASE.open("xb"):
        pass
    DISPATCH_LEASE.chmod(0o600)


def verify_provisioned_recovery():
    """Fixed-path provisioning transaction on an admitted disposable CI VM.

    Must run before installing the mutable runtime. Synthetic review grants
    no write authority; do not use this fixture on an existing host.
    """
    import build_c1_independent_provisioning as provisioning
    import bakata_c1_independent_provisioning_transaction as transaction
    import stat
    native_host_guard()
    require(not os.path.lexists(PACKAGE) and not os.path.lexists(WRAPPER),
            "recovery-fixture-mutable-runtime-present")
    # Git checks run as the root fixture in the hosted checkout. Restrict
    # safe.directory to this exact checkout without changing global config.
    from unittest.mock import patch
    class HostedProvisioning(transaction.Provisioning):
        # Only this already admitted disposable fixture may select /.
        def check_root(self):
            require(self.root == Path("/") and os.geteuid() == os.getegid() == 0
                    and os.environ.get("GITHUB_ACTIONS") == "true"
                    and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
                    and os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch",
                    "provisioning-fixture-host")
            self.directory(self.root)

        @staticmethod
        def directory(path, mode=None):
            if path == Path("/run/lock"):
                info = path.lstat()
                require(stat.S_ISDIR(info.st_mode) and info.st_uid == info.st_gid == 0
                        and stat.S_IMODE(info.st_mode) in (0o700, 0o755, 0o1777)
                        and not os.listxattr(path, follow_symlinks=False),
                        "provisioning-fixture-lock-parent")
                return
            transaction.Provisioning.directory(path, mode)

    with patch.dict(os.environ, {"GIT_CONFIG_COUNT": "1",
                                  "GIT_CONFIG_KEY_0": "safe.directory",
                                  "GIT_CONFIG_VALUE_0": str(ROOT)}):
        source = subprocess.check_output(["git", "-C", str(ROOT), "rev-parse", "HEAD"],
                                         text=True, timeout=15).strip()
        archive, receipt = provisioning.archive_bytes(ROOT, source)
        tx = HostedProvisioning(Path("/"), ROOT, source, archive, hashlib.sha256(archive).hexdigest())
    tx.state = PROVISIONING_STATE
    require(len(tx.files) == 13
            and set(tx.dirs) == {str(p) for p in (GUARD_DIR, GUARD_STATE, GUARD_STATE / "transactions",
                                                RECOVERY_DIR, RECOVERY_REVIEW_DIR, *PROVISIONING_DROPINS)}
            and set(tx.locks) == {str(p) for p in (DISPATCH_LEASE, GUARD_STATE / "lock", LOCK)},
            "recovery-fixture-provisioning-inventory")
    for path in PROVISIONING_OWNED:
        require(not os.path.lexists(path), "recovery-fixture-path-raced:" + str(path))
    class Interrupted(Exception):
        pass
    bundle = RECOVERY_DIR / "recovery.zip"
    def interrupt(phase, path):
        if phase == "staged" and Path(path) == bundle:
            raise Interrupted()
    try:
        tx.execute("install", fault=interrupt)
    except Interrupted:
        pass
    else:
        raise RuntimeError("provisioning-fixture-interruption-not-reached")
    require(not bundle.exists() and transaction.fs.stage(bundle).is_file(),
            "provisioning-fixture-staging-unverified")
    intent = (tx.state / "intent.json").read_bytes()
    locks = tx.existing_locks()
    require(len(locks) == 3, "provisioning-fixture-locks-missing")
    installed = tx.execute("install")
    require(installed["state"] == "installed" and not installed["activation_authorized"]
            and tx.existing_locks() == locks and (tx.state / "intent.json").read_bytes() == intent,
            "provisioning-fixture-resume-unverified")
    for name, desired in tx.files.items():
        require(transaction.fs.snapshot(Path(name), transaction.LIMIT) == desired,
                "provisioning-fixture-file-drift:" + name)
    bootstrap = RECOVERY_DIR / "recovery_bootstrap.py"
    review = RECOVERY_REVIEW_DIR / "recovery-bundle-review.json"
    with review.open("xb") as stream:
        stream.write(provisioning.contract.encoded({
            "schema": "bakata-c1-recovery-bundle-review-v1",
            "source_commit": source,
            "bundle_sha256": receipt["recovery_bundle_sha256"],
            "bootstrap_sha256": receipt["files"][str(bootstrap)]["sha256"],
            "review": "synthetic isolated read-only GitHub proof",
        }))
        stream.flush()
        os.fchmod(stream.fileno(), 0o600)
        os.fsync(stream.fileno())
    result = subprocess.run(("/usr/bin/python3", "-I", "-S", "-B", str(bootstrap), "probe"),
                            cwd="/", env={"PATH": "/usr/bin:/bin", "LANG": "C"},
                            capture_output=True, text=True, timeout=45)
    require(result.returncode == 0, "recovery-fixture-probe-failed:" + result.stderr[-2000:])
    observed = json.loads(result.stdout)
    require(observed["state"] == "recovery-modules-verified"
            and observed["source_commit"] == source
            and observed["bundle_sha256"] == receipt["recovery_bundle_sha256"]
            and observed["host_archive_sha256"] == receipt["host_archive_sha256"]
            and observed["modules"] == 19 and observed["frozen_sources"] == 59
            and observed["native_execution_performed"] is False
            and observed["activation_authorized"] is False,
            "recovery-fixture-receipt-drift")
    # The synthetic tamper test restores exact bytes before the rollback.
    original_size = bundle.stat().st_size
    try:
        with bundle.open("ab") as stream:
            stream.write(b"synthetic tamper")
        denied = subprocess.run(("/usr/bin/python3", "-I", "-S", "-B", str(bootstrap), "probe"),
                                cwd="/", env={"PATH": "/usr/bin:/bin", "LANG": "C"},
                                capture_output=True, text=True, timeout=45)
        require(denied.returncode == 2 and "recovery-bundle-binding" in denied.stderr
                and not denied.stdout.strip(), "recovery-fixture-tamper-not-refused")
    finally:
        with bundle.open("r+b") as stream:
            stream.truncate(original_size)
            stream.flush()
            os.fsync(stream.fileno())
    require(hashlib.sha256(bundle.read_bytes()).hexdigest() == receipt["recovery_bundle_sha256"],
            "recovery-fixture-restored-bundle-drift")
    review.unlink()
    rolled = tx.execute("rollback")
    require(rolled["state"] == "rolled-back" and tx.existing_locks() == locks
            and (tx.state / "intent.json").read_bytes() == intent
            and all(not os.path.lexists(name) for name in tx.files),
            "provisioning-fixture-rollback-unverified")
    # Only the disposable fixture removes its own retained infrastructure.
    for path in reversed(PROVISIONING_OWNED):
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)
        else:
            path.unlink(missing_ok=True)
    require(all(not os.path.lexists(p) for p in PROVISIONING_OWNED),
            "provisioning-fixture-cleanup-unverified")
    return {"source_commit": source, "host_archive_sha256": receipt["host_archive_sha256"],
            "recovery_bundle_sha256": receipt["recovery_bundle_sha256"],
            "fixed_path_probe_verified": True, "tamper_refused": True,
            "native_provisioning_resume_verified": True, "native_provisioning_rollback_verified": True,
            "lock_inodes_preserved": True, "intent_preserved": True}


def verify_kernel_freezer():
    """Only the fresh hosted VM and a uniquely owned synthetic worker."""
    import bakata_c1_kernel_writer_fence as fence
    fence.mount_identity()
    group = "/bakata-ci-freezer-" + uuid.uuid4().hex
    path = fence.ROOT / group[1:]
    path.mkdir(mode=0o755)
    child = None
    try:
        child = subprocess.Popen(
            ("/usr/bin/python3", "-I", "-B", "-c",
             "import os,time\nwhile True:\n os.write(1,b'x');time.sleep(0.02)"),
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0)
        fd = child.stdout.fileno()
        require(bool(select.select([fd], [], [], 5)[0]) and os.read(fd, 4096),
                "freezer-fixture-worker-not-ready")
        (path / "cgroup.procs").write_text(str(child.pid))
        require((path / "cgroup.procs").read_text().split() == [str(child.pid)],
                "freezer-fixture-foreign-process")
        original = fence.group_identity(group, frozen=False)
        def await_state(frozen):
            deadline = time.monotonic() + 10
            while True:
                try:
                    require(fence.group_identity(group, frozen=frozen) == original,
                            "freezer-fixture-group-drift")
                    return
                except ValueError:
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(0.02)
        (path / "cgroup.freeze").write_text("1")
        await_state(True)
        require((path / "cgroup.procs").read_text().split() == [str(child.pid)],
                "freezer-fixture-member-drift")
        # Drain only already-buffered bytes after the kernel confirms freeze.
        while select.select([fd], [], [], 0)[0]:
            require(bool(os.read(fd, 4096)), "freezer-fixture-worker-exited")
        require(not select.select([fd], [], [], 0.25)[0],
                "freezer-fixture-worker-ran-while-frozen")
        (path / "cgroup.freeze").write_text("0")
        await_state(False)
        require(bool(select.select([fd], [], [], 5)[0]) and os.read(fd, 4096),
                "freezer-fixture-worker-did-not-resume")
    finally:
        # Never thaw any cgroup except the uniquely created fixture.
        try:
            (path / "cgroup.freeze").write_text("0")
        finally:
            if child is not None:
                child.kill()
                child.wait(timeout=10)
                child.stdout.close()
            path.rmdir()


def verify_loaded_dispatch_templates():
    """Fresh hosted runner only; load synthetic definitions, never start them."""
    import bakata_c1_dispatch_admission as dispatch
    root = Path("/run/systemd/system")
    token = uuid.uuid4().hex
    created = []
    try:
        for index, (original, (start, stop)) in enumerate(dispatch.ROUTES.items()):
            name = "bakata-ci-c1-" + token + "-" + str(index) + ".service"
            unit = root / name
            folder = root / (name + ".d")
            require(not os.path.lexists(unit) and not os.path.lexists(folder),
                    "synthetic-unit-already-present")
            with unit.open("x") as stream:
                created.append(unit)
                stream.write("[Unit]\nDescription=Isolated C1 dispatcher proof\n"
                             "[Service]\nType=oneshot\n"
                             "RemainAfterExit=" + ("no" if start == "scheduler" else "yes")
                             + "\nExecStart=/usr/bin/false\n")
            folder.mkdir(mode=0o755)
            created.append(folder)
            template = (ROOT / "infra/c1-package-guard/dispatcher-systemd" /
                        (original + ".d") / dispatch.DROPIN)
            dropin = folder / dispatch.DROPIN
            with dropin.open("xb") as stream:
                created.append(dropin)
                stream.write(template.read_bytes())
        subprocess.run(("/usr/bin/systemctl", "daemon-reload"), check=True, timeout=30)
        for index, (original, (start, stop)) in enumerate(dispatch.ROUTES.items()):
            name = "bakata-ci-c1-" + token + "-" + str(index) + ".service"
            props = dispatch.show(dispatch.host.command, name, dispatch.COMMAND_PROPS)
            dispatch.require_exec(props["ExecStart"], start)
            dispatch.require_exec(props["ExecStop"], stop)
            for key in ("ExecStartPre", "ExecStartPost", "ExecCondition", "ExecReload", "ExecStopPost"):
                dispatch.require_exec(props[key], None)
            state = dispatch.show(dispatch.host.command, name,
                                  ("LoadState", "ActiveState", "SubState", "NeedDaemonReload", "DropInPaths"))
            require(state == {"LoadState": "loaded", "ActiveState": "inactive",
                              "SubState": "dead", "NeedDaemonReload": "no",
                              "DropInPaths": str(root / (name + ".d") / dispatch.DROPIN)},
                    "synthetic-dispatch-route-not-loaded")
        # Negative control: a real loaded extra command must never be
        # interpreted as an empty array, even on the affected systemd version.
        name = "bakata-ci-c1-" + token + "-0.service"
        extra = root / (name + ".d") / "99-ci-negative.conf"
        with extra.open("x") as stream:
            created.append(extra)
            stream.write("[Service]\nExecStartPre=/usr/bin/false\n")
        subprocess.run(("/usr/bin/systemctl", "daemon-reload"), check=True, timeout=30)
        props = dispatch.show(dispatch.host.command, name, dispatch.COMMAND_PROPS)
        try:
            dispatch.require_exec(props["ExecStartPre"], None)
        except ValueError as exc:
            require(str(exc) == "dispatch-admission-unexpected-command",
                    "synthetic-dispatch-negative-unexpected")
        else:
            raise ValueError("synthetic-dispatch-extra-command-accepted")
    finally:
        for path in reversed(created):
            if path.is_dir():
                path.rmdir()
            else:
                path.unlink()
        if created:
            subprocess.run(("/usr/bin/systemctl", "daemon-reload"), check=True, timeout=30)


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
                        if proof.fail_candidate and upstream.CURRENT.resolve() == proof.second:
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
            recovery_evidence = verify_provisioned_recovery()
            installed = install_package()
            install_independent_guard()
            verify_loaded_dispatch_templates()
            verify_kernel_freezer()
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
            self.docker("run", "-d", "--pull=never", "--name", self.wp,
                        "--network", self.network, "--label", "bakata.purpose=" + upstream.PURPOSE,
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
            # A real wrapper invocation with the independent guard installed
            # must refuse even a dangling pending record before release effects.
            pending = GUARD_STATE / "pending.json.foreign"
            pending.symlink_to(GUARD_STATE / "missing")
            self.invoke(self.second, 2, "c1-package-guard-blocked")
            require(self.identity(first)[0] == initial and not ACTIVATION.exists()
                    and not JOURNAL.exists(), "pending-package-mutated-runtime")
            self.invoke_dispatch(self.second, blocked=True)
            pending.unlink()
            with DISPATCH_LEASE.open("rb") as lease:
                fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
                self.invoke_dispatch(self.second, blocked=True)
            require(self.identity(first)[0] == initial and not ACTIVATION.exists()
                    and not JOURNAL.exists(), "dispatcher-block-mutated-runtime")
            # Invalid authorization cannot mutate current, runtime or activation.
            policy = Path("/etc/bakata/migration-policy.json")
            valid = policy.read_bytes()
            policy.write_text(json.dumps({**json.loads(valid), "release_digest": "0" * 64}))
            self.invoke(self.second, 2, "migration-policy-unverified")
            require(self.identity(first)[0] == initial and not ACTIVATION.exists(),
                    "invalid-policy-mutated-runtime")
            policy.write_bytes(valid)
            # Candidate's real smoke gets HTTP 500; rollback's proxy sees first and 200.
            self.fail_candidate = True
            self.invoke(self.second, 2, "smoke-failed-rolled-back")
            rollback, _ = self.identity(first)
            require(rollback != initial and not ACTIVATION.exists(),
                    "rollback-or-marker-contract-failed")
            require(json.loads(JOURNAL.read_text())["state"] == "rolled-back", "rollback-journal")
            self.fail_candidate = False
            self.invoke_dispatch(self.second, blocked=False)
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
            bridge_evidence = self.verify_live_bridge(first)
            print(json.dumps({"proof": "native-installed-wrapper-runtime", **host,
                              "installed_files": installed, "callbacks_injected": False,
                              "independent_guard_sha256": PACKAGE_GUARD_SHA256,
                              "pending_package_wrapper_refused": True,
                              "dispatcher_pending_refused": True,
                              "dispatcher_exclusive_lease_refused": True,
                              "dispatcher_release_verified": True,
                              "synthetic_dispatch_templates_loaded_verified": True,
                              "synthetic_kernel_freezer_verified": True,
                              "independent_recovery_provisioning": recovery_evidence,
                              "live_bridge_rehearsal": bridge_evidence,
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

    def verify_live_bridge(self, first):
        """Real stopped-volume enrollment and live PHP probe on owned WP.

        This legacy fixture deliberately does not simulate full C1 network
        admission, issue production reviews or call the release coordinator.
        Run only at the end of the existing hosted runtime proof.
        """
        import bakata_c1_bridge_enrollment as enrollment
        import bakata_c1_bridge_evidence as bridge
        import stat

        identity, database = self.identity(first)
        volume = json.loads(self.docker("volume", "inspect", self.wp_volume))[0]
        root = Path(volume["Mountpoint"])
        require(volume["Name"] == self.wp_volume == enrollment.VOLUME
                and volume["Driver"] == "local" and volume.get("Options") in ({}, None)
                and root == enrollment.ROOT, "bridge-fixture-volume-drift")
        require(not (first / "wp-content/plugins/bakata-core/src/Observability/C1SchedulerContainment.php").exists(),
                "bridge-fixture-original-has-native-guard")
        loader = (ROOT / "infra/ops-control/c1-first-release-bridge.php").read_bytes()
        guard = (ROOT / "wp-content/plugins/bakata-core/src/Observability/C1SchedulerContainment.php").read_bytes()
        require(enrollment.sha(loader) == enrollment.LOADER_SHA
                and enrollment.sha(guard) == enrollment.GUARD_SHA, "bridge-fixture-pins")
        # Fixture is wholly owned by this test. No other container may
        # retain the data volume during stopped enrollment.
        attached = self.docker("ps", "-aq", "--no-trunc", "--filter", "volume=" + self.wp_volume).decode().splitlines()
        require(attached == [identity], "bridge-fixture-foreign-volume-writer")
        self.docker("stop", "--time", "20", identity)
        stopped = json.loads(self.docker("inspect", identity))[0]
        require(stopped["Id"] == identity and stopped["State"]["Running"] is False
                and stopped["State"]["Restarting"] is False, "bridge-fixture-not-stopped")
        # The synthetic MU guard previously defined DISABLE_WP_CRON at
        # plugin-load time. Move that fixture constant to wp-config so
        # the real bridge loader sees both required constants first.
        config = root / "wp-config.php"
        mu = root / "wp-content/mu-plugins"
        previous_guard = mu / "guard.php"
        require(previous_guard.read_bytes() == GUARD, "bridge-fixture-existing-guard-drift")
        for p in (root, root / "wp-content", mu):
            row = p.lstat()
            require(stat.S_ISDIR(row.st_mode) and row.st_uid in (0, 33)
                    and row.st_gid == row.st_uid, "bridge-fixture-directory-custody")
        for p in (config, previous_guard):
            row = p.lstat()
            require(stat.S_ISREG(row.st_mode) and row.st_nlink == 1
                    and row.st_uid in (0, 33) and row.st_gid == row.st_uid,
                    "bridge-fixture-file-custody")
        original = config.read_bytes()
        require(original.startswith(b"<?php") and b"DISABLE_WP_CRON" not in original
                and b"WP_HTTP_BLOCK_EXTERNAL" not in original, "bridge-fixture-config-conflict")
        config.write_bytes(original.replace(b"<?php", b"<?php\n"
            b"define('DISABLE_WP_CRON', true);\n"
            b"define('WP_HTTP_BLOCK_EXTERNAL', true);\n", 1))
        previous_guard.write_bytes(GUARD.replace(b"define('DISABLE_WP_CRON', true);\n", b"", 1))
        # Only normalize the synthetic fixture's exact paths, never
        # recursively change ownership or touch arbitrary host files.
        for p in (root, root / "wp-content", mu):
            p.chmod(0o755)
        for p in (config, previous_guard):
            p.chmod(0o644)
        os.chown(mu, 0, 0)
        os.chown(previous_guard, 0, 0)
        policy = {"config_sha256": enrollment.sha(config.read_bytes()),
                  "loader_sha256": enrollment.LOADER_SHA,
                  "existing_mu": enrollment.tree(mu)}
        enrollment.enroll_files(root, policy, loader, guard)
        require(enrollment.inspect_layout(root, policy, installed=True) == enrollment.expected_tree(policy),
                "bridge-fixture-enrollment-drift")
        # Exact stopped WP ID is restarted, not a new candidate.
        self.docker("start", identity)
        self.wait_for(lambda: self.docker("exec", identity, "php", "-r",
                                          'if(!@fsockopen("127.0.0.1",80))exit(1);'))
        raw = self.docker("exec", "--user", "33:33", identity, "/usr/bin/timeout",
                          "--signal=TERM", "--kill-after=3s", "20s", "php", "-r", bridge.PROBE)
        observed = bridge.live.parse(raw)
        review = {"database": "proof", "prefix": "wp_"}
        bridge.validate_observation(observed, policy, review, bridge.COMPANION)
        require(bridge.live.active_actions(database, review) == 0,
                "bridge-fixture-active-actions")
        require(self.identity(first) == (identity, database)
                and enrollment.inspect_layout(root, policy, installed=True) == enrollment.expected_tree(policy),
                "bridge-fixture-runtime-drift")
        return {"stopped_enrollment_verified": True, "live_companion_probe_verified": True,
                "original_wordpress_preserved": True, "database_preserved": True,
                "in_progress": 0, "full_c1_topology_verified": False}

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

    def invoke(self, release, expected, reason=None):
        result = subprocess.run([str(WRAPPER), release.name.split("-")[0], uuid.uuid4().hex * 2],
                                capture_output=True, text=True, timeout=180,
                                env={"PATH": "/usr/bin:/bin", "HOME": "/root", "LC_ALL": "C.UTF-8"})
        require(result.returncode == expected, "installed-wrapper-unexpected-exit:" + result.stdout[:500])
        receipt = json.loads(result.stdout)
        if reason:
            require(receipt.get("reason") == reason, "installed-wrapper-unexpected-reason")
        else:
            require(receipt["state"] == "succeeded" and receipt["verified"], "success-not-verified")
        return receipt

    def invoke_dispatch(self, release, *, blocked):
        result = subprocess.run(
            ["/usr/bin/python3", "-I", "-B", str(DISPATCHER), "release",
             release.name.split("-")[0], uuid.uuid4().hex * 2],
            capture_output=True, text=True, timeout=180,
            env={"PATH": "/usr/bin:/bin", "HOME": "/root", "LC_ALL": "C"})
        if blocked:
            require(result.returncode == 2 and "c1-dispatcher-blocked" in result.stderr
                    and not result.stdout.strip(), "dispatcher-did-not-block")
        else:
            require(result.returncode == 0, "dispatcher-release-failed:" + result.stdout[:500])
            receipt = json.loads(result.stdout)
            require(receipt["state"] == "succeeded" and receipt["verified"],
                    "dispatcher-release-not-verified")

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
