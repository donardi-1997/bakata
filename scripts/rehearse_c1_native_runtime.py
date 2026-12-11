"""Native WordPress/MariaDB fixture on an exclusive GitHub-hosted runner.

No production data, provider HTTP, Woo orders, published ports or host access.
Actual C1 profile, executor, Docker, PHP, Apache, database, and named volumes.
The outer receipt/pointer is fixture-controlled, not the live release CLI.
"""
import json
import os
from pathlib import Path
import secrets
import signal
import shutil
import tempfile
import time

import rehearse_c1_prod_topology as f
from bakata_c1_runtime_profile import CommerceRuntime
from bakata_c1_release_callbacks import ReleaseCallbacks
from bakata_c1_descriptor import PreparedStore, require_boot_clear
from bakata_c1_stopped_recovery import recover_pending
from test_bakata_prod_release_executor import backup_fixture, NOW
from test_bci_runtime_manifest import build_release
from bakata_prod_release_executor import verify_release

up, outer, journal = f.up, f.outer, f.ledger_module
f.TOPOLOGY = "6f72e53e56e41cfcfdba915173badbed99b0184d"
WP, DB = up.WP_IMAGE, up.DB_IMAGE
MARKER = "c1-native-data-preserved"
BOOT_LOCK = Path("/run/lock/bakata-c1-native-boot-proof.lock")
BOOT_UNIT = "bakata-c1-native-boot-proof.service"
BOOT_UNIT_PATH = Path("/run/systemd/system") / BOOT_UNIT


def mark(value):
    print("C1_NATIVE_PROOF", value, flush=True)


def retry(fn, seconds=90):
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        if fn():
            return
        time.sleep(1)
    raise RuntimeError("native-readiness-deadline")


def php(identity, code):
    return f.docker("exec", "--user", "33:33", identity, "php", "-r", code).stdout


def verify_marker(identity, release):
    code = ("require '/var/www/html/wp-load.php'; "
            "echo json_encode([get_option('bakata_c1_fixture'),"
            "hash_file('sha256',WP_PLUGIN_DIR.'/bakata-core/bakata-core.php')]);")
    import hashlib
    expected = hashlib.sha256((release/"wp-content/plugins/bakata-core/bakata-core.php").read_bytes()).hexdigest()
    assert json.loads(php(identity, code)) == [MARKER, expected]


class NativeBackend(f.RealFixtureBackend):
    def __init__(self, root, record):
        super().__init__(root, record)
        self.captured = None

    def runtime(self, record):
        return CommerceRuntime(record, releases=up.RELEASES, current=self.current,
                               state=self.root/"unused-env-state")

    def profile(self, info, record, role):
        actual = self.runtime(record)
        release = up.RELEASES / record["new_release" if role == "candidate" else "old_release"]
        actual._validate(info, release)
        assert info["Image"] == f.one("image", WP)["Id"]
        for name, nid in ((up.NETWORK, record["base_network_id"]),
                          (up.C1_APP, record["old_policy"]["app_network_id"])):
            assert f.one("network", name)["Id"] == nid

    def prepare_recovery(self, record, database_id, start_wordpress_id):
        # This fixture covers stable canonical slots after daemon restart.
        # The reviewed boot validator checks exact images, immutable mounts,
        # DB volume, gateway profile and stopped endpoints before any start.
        policy = up.read_commerce_policy()
        canonical = f.row(up.WP)
        db = f.row(up.DB)
        assert db["id"] == database_id
        assert not canonical["running"] and not db["running"]
        assert canonical["id"] == policy["wordpress_id"]
        assert canonical["id"] in (record["old_policy"]["wordpress_id"], record["candidate_id"])
        release = up.RELEASES / record["new_release" if canonical["id"] == record["candidate_id"] else "old_release"]
        assert f.boot.validate_pinned(f.one("network",up.NETWORK),canonical,db,release,
                                      commerce=up.commerce_context()) == (False,False)
        self.profile(f.one("container",canonical["id"]),record,
                     "candidate" if canonical["id"] == record["candidate_id"] else "original")
        if start_wordpress_id is not None:
            assert start_wordpress_id == canonical["id"]
        f.docker("start", database_id)
        retry(lambda: f.docker("exec", database_id, "healthcheck.sh", "--connect", "--innodb_initialized",
                               check=False).returncode == 0)
        if start_wordpress_id is not None:
            f.docker("start", start_wordpress_id)
            retry(lambda: f.docker("exec",start_wordpress_id,"php","-r",
                                  'if(!@fsockopen("127.0.0.1",80))exit(1);',
                                  check=False).returncode == 0)

    def verify_original(self, record):
        identity = record["old_policy"]["wordpress_id"]
        release = up.RELEASES / record["old_release"]
        f.validate(release, active=True)
        assert self.runtime(record).verify_runtime(identity, release) == identity
        verify_marker(identity, release)
        self.captured = f.one("container", identity)

    def create_candidate(self, record):
        assert self.captured is not None
        candidate = self.runtime(record).create_candidate(
            self.captured, up.RELEASES / record["new_release"])
        assert not (self.root/"unused-env-state").exists()
        info = f.one("container", candidate)
        assert not info["State"]["Running"]
        assert up.C1_APP not in info["NetworkSettings"]["Networks"]
        self.captured = None
        return candidate

    def verify_candidate(self, record):
        identity = record["candidate_id"]
        release = up.RELEASES / record["new_release"]
        f.validate(release, active=True)
        assert self.runtime(record).verify_runtime(identity, release) == identity
        verify_marker(identity, release)


def setup_gateway(fixture):
    f.docker("build", "--pull=false", "-t", f.BASE, str(f.SERVICE), timeout=600)
    context = fixture/"image"
    context.mkdir()
    (context/"Dockerfile").write_text(f"FROM {f.BASE}\nCOPY unbound.conf /etc/commerce/unbound.conf\n")
    (context/"unbound.conf").write_text("""server:
  interface: 127.0.0.1
  port: 5353
  do-ip6: no
  username: unbound
  chroot: ""
  directory: /tmp
  pidfile: /run/unbound.pid
  use-syslog: no
  logfile: ""
  serve-expired: no
  cache-min-ttl: 0
  cache-max-ttl: 10
  access-control: 127.0.0.0/8 allow
  module-config: "iterator"
  local-zone: "api.dropi.co." static
  local-data: "api.dropi.co. 10 IN A 93.184.216.2"
  local-zone: "." refuse
""")
    f.docker("build", "--pull=false", "-t", f.FIXTURE, str(context), timeout=600)
    gid = int(f.docker("run", "--rm", "--network", "none", "--entrypoint", "/usr/bin/id", f.BASE, "-g", "proxy").stdout.strip())
    f.STATE.mkdir(mode=0o700)
    f.provision(f.STATE/"pki", gid, 33, 365, 90)
    f.ENV["COMMERCE_IMAGE"] = f.one("image", f.FIXTURE)["Id"]
    f.ENV["COMMERCE_SECRETS_DIR"] = str(f.STATE/"pki/proxy")
    f.run(*f.COMPOSE, "up", "-d", "--no-build", "--pull", "never")
    return f.one("container", f.docker("ps", "-q", "--filter", "label=com.docker.compose.project="+f.PROJECT,
                  "--filter", "label=com.docker.compose.service=gateway").stdout.strip())["Id"]


def create_native(fixture, release):
    # Synthetic DB credentials only. Initial bootstrap uses root-private,
    # short-lived env files, not shell argv or logs.
    password = secrets.token_hex(24)
    db_env = fixture/"db.env"
    wp_env = fixture/"wp.env"
    for path, values in ((db_env, {"MARIADB_DATABASE": "proof", "MARIADB_USER": "proof",
                                   "MARIADB_PASSWORD": password, "MARIADB_ROOT_PASSWORD": password}),
                         (wp_env, {"WORDPRESS_DB_HOST": up.DB, "WORDPRESS_DB_NAME": "proof",
                                   "WORDPRESS_DB_USER": "proof", "WORDPRESS_DB_PASSWORD": password,
                                   "WORDPRESS_CONFIG_EXTRA": "define('DISABLE_WP_CRON',true); define('WP_HTTP_BLOCK_EXTERNAL',true);"})):
        with os.fdopen(os.open(path, os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW, 0o600), "w") as stream:
            stream.write("".join(k+"="+v+"\n" for k,v in values.items()))
    try:
        f.docker("run", "-d", "--pull=never", "--name", up.DB, "--network", up.NETWORK,
                 "--ip", "172.20.0.2", "--restart", "no", "--label", "bakata.purpose="+up.PURPOSE,
                 "--mount", f"type=volume,source={f.DBVOL},target=/var/lib/mysql",
                 "--env-file", str(db_env), DB)
        retry(lambda: f.docker("exec", up.DB, "healthcheck.sh", "--connect", "--innodb_initialized",
                               check=False).returncode == 0)
        args = ["create", "--pull=never", "--name", up.WP, "--network", up.NETWORK,
                "--ip", "172.20.0.3", "--restart", "no", "--label", "bakata.purpose="+up.PURPOSE,
                "--mount", f"type=volume,source={f.WPVOL},target=/var/www/html",
                "--env-file", str(wp_env)]
        for relative in up.CODE_MOUNTS:
            args += ["--mount", f"type=bind,source={release/relative},target=/var/www/html/{relative},readonly"]
        args += ["--mount", f"type=bind,source={up.C1_CLIENT_SOURCE},target={up.C1_CLIENT_TARGET},readonly"]
        identity = f.docker(*args, WP).stdout.strip()
    finally:
        db_env.unlink(missing_ok=True)
        wp_env.unlink(missing_ok=True)
    f.docker("network", "connect", "--ip", "172.30.246.3", up.C1_APP, identity)
    f.docker("start", identity)
    retry(lambda: f.docker("exec", identity, "php", "-r",
                          'if(!@fsockopen("127.0.0.1",80))exit(1);',
                          check=False).returncode == 0)
    # Install WP locally without email or external HTTP. No actual shop data.
    code = """define('WP_INSTALLING',true);
require '/var/www/html/wp-load.php';
require_once ABSPATH.'wp-admin/includes/upgrade.php';
add_filter('pre_wp_mail','__return_true',PHP_INT_MAX);
add_filter('pre_http_request',function(){return new WP_Error('fixture','blocked');},PHP_INT_MAX);
if(!is_blog_installed()){wp_install('C1 fixture','proof','proof@example.invalid',false,'',bin2hex(random_bytes(24)));}
update_option('siteurl','http://localhost'); update_option('home','http://localhost');
update_option('bakata_c1_fixture','c1-native-data-preserved');
echo get_option('bakata_c1_fixture');"""
    assert php(identity, code).strip().endswith(MARKER)
    mark("native_install_marker_written")
    return identity


def trial(fixture, old, new, phase):
    root = fixture/("native-"+phase)
    root.mkdir(mode=0o700)
    policy = up.read_commerce_policy()
    record = {"schema": journal.SCHEMA, "transaction": secrets.token_hex(32),
              "phase": "prepared", "old_release": old.name, "new_release": new.name,
              "old_policy": policy, "candidate_id": None, "base_ip": "172.20.0.3",
              "base_network_id": f.one("network", up.NETWORK)["Id"], "database_id": f.row(up.DB)["id"]}
    backend = NativeBackend(root, record)
    ledger = journal.Journal(root/"transaction.json")
    outer._point(backend.current, new)
    receipt = {"schema": outer.RECEIPT_SCHEMA, "c1_transaction": record["transaction"],
               "target": str(new), "previous": str(old), "runtime_required": True,
               "migration_policy": "no-data-change", "state": "verifying"}
    outer.write_journal(backend.outer_path, receipt)
    def kill_here(checkpoint):
        if checkpoint == phase:
            os.kill(os.getpid(), signal.SIGKILL)
    pid = os.fork()
    if pid == 0:
        try:
            with outer.operations_lock(BOOT_LOCK):
                swap = f.Swap(ledger, backend, kill_here)
                swap.stage(record)
                if phase == "committed":
                    outer.write_journal(backend.outer_path, dict(receipt, state="succeeded"))
                    swap.recover()
            os._exit(3)
        except BaseException:
            import traceback
            traceback.print_exc()
            os._exit(2)
    _, status = os.waitpid(pid, 0)
    assert os.WIFSIGNALED(status) and os.WTERMSIG(status) == signal.SIGKILL, phase
    backend = NativeBackend(root, record)
    ledger = journal.Journal(root/"transaction.json")
    with outer.operations_lock(BOOT_LOCK):
        if phase != "committed":
            outer._point(backend.current, old)
        swap = f.Swap(ledger, backend)
        result = swap.recover()
        assert result["state"] == ("committed" if phase == "committed" else "rolled-back")
        assert swap.recover() == result
    assert f.row(up.DB)["id"] == record["database_id"]
    assert f.row(up.WP)["networks"][up.NETWORK]["IPAddress"] == record["base_ip"]
    assert f.one("container", policy["gateway_id"])["Id"] == policy["gateway_id"]
    release = new if phase == "committed" else old
    verify_marker(f.row(up.WP)["id"], release)
    mark("SIGKILL_"+phase+"_PASS")


def integrated_trial(fixture, old, new, phase, cold=False):
    """Drive actual install/recover and durable receipts; no synthetic outer transitions."""
    root = fixture/("cold-"+phase if cold else "integrated-"+phase)
    root.mkdir(mode=0o700)
    policy = up.read_commerce_policy()
    record = {"schema": journal.SCHEMA, "transaction": secrets.token_hex(32),
              "phase": "prepared", "old_release": old.name, "new_release": new.name,
              "old_policy": policy, "candidate_id": None, "base_ip": "172.20.0.3",
              "base_network_id": f.one("network", up.NETWORK)["Id"], "database_id": f.row(up.DB)["id"]}
    with outer.operations_lock(BOOT_LOCK):
        PreparedStore(journal.Journal(root/"transaction.json")).save(record)
    backup = backup_fixture(root/"backups")
    marker = root/"installation-in-progress"
    outer._point(root/"current", old)

    def arguments(checkpoint=None, fail_smoke=False):
        # Reconstruct from fixture-owned durable descriptor on every process.
        prepared = PreparedStore(journal.Journal(root/"transaction.json")).read(record["transaction"])
        backend = NativeBackend(root, prepared)
        ledger = journal.Journal(root/"transaction.json")
        callbacks = ReleaseCallbacks(prepared, ledger, backend, checkpoint)
        def smoke():
            release = backend.current.resolve(strict=True)
            f.validate(release, active=True)
            identity = f.row(up.WP)["id"]
            verify_marker(identity, release)
            if fail_smoke and release == new:
                raise ValueError("injected-native-smoke-failure")
        return dict(current=backend.current, journal=backend.outer_path, marker=marker,
                    lock_factory=lambda: outer.operations_lock(BOOT_LOCK),
                    smoke=smoke, runtime_apply=callbacks.apply,
                    runtime_preflight=callbacks.preflight, c1_finalize=callbacks.finalize)

    def install(args):
        return outer.install(**args, release=new, backup=backup, now=NOW,
                             migration_policy="no-data-change", c1_transaction=record["transaction"])

    if phase == "success":
        result = install(arguments())
        assert result["state"] == "succeeded"
    elif phase == "smoke-failure":
        try:
            install(arguments(fail_smoke=True))
        except ValueError as exc:
            assert str(exc) == "smoke-failed-rolled-back"
        else:
            raise AssertionError("injected smoke failure accepted")
    else:
        def kill_here(checkpoint):
            if checkpoint == phase:
                os.kill(os.getpid(), signal.SIGKILL)
        pid = os.fork()
        if pid == 0:
            try:
                install(arguments(kill_here))
                os._exit(3)
            except BaseException:
                import traceback
                traceback.print_exc()
                os._exit(2)
        _, status = os.waitpid(pid, 0)
        assert os.WIFSIGNALED(status) and os.WTERMSIG(status) == signal.SIGKILL, phase
        assert marker.exists()
        assert marker.read_bytes() == outer.c1_marker_bytes(record["transaction"])
        decision = outer.read_journal(root/"outer.json")
        assert decision["state"] == ("succeeded" if phase in ("outer-terminal", "committed", "archive-sealed", "archive-cleared") else "verifying")
        if cold:
            f.docker("stop", up.WP, up.DB)
            before = f.run("systemctl","show","-p","InvocationID","--value","docker.service").stdout.strip()
            restarted = f.run("systemctl","restart","docker.service",timeout=120,check=False)
            if restarted.returncode:
                # Diagnostic metadata only, never dump container environments.
                print(f.run("systemctl","show","docker.service","-p","Result","-p","ActiveState","-p","SubState","-p","ExecMainStatus","-p","NRestarts",check=False).stdout, flush=True)
                raise RuntimeError("isolated-docker-daemon-restart-failed")
            after = f.run("systemctl","show","-p","InvocationID","--value","docker.service").stdout.strip()
            assert before and after and before != after
            assert not f.row(up.WP)["running"] and not f.row(up.DB)["running"]
            result = recover_pending(ledger=journal.Journal(root/"transaction.json"),
                                     outer_path=root/"outer.json", marker=marker,
                                     current=root/"current",
                                     lock_factory=lambda: outer.operations_lock(BOOT_LOCK),
                                     backend_factory=lambda prepared: NativeBackend(root,prepared),
                                     smoke=arguments()["smoke"])
        else:
            result = outer.recover(**arguments())
        assert result["state"] == ("succeeded" if phase in ("outer-terminal", "committed", "archive-sealed", "archive-cleared") else "rolled-back")
    assert not marker.exists()
    expected = new if phase in ("outer-terminal", "committed", "archive-sealed", "archive-cleared", "success") else old
    expected_state = "succeeded" if expected == new else "rolled-back"
    assert outer.read_journal(root/"outer.json")["state"] == expected_state
    assert (root/"current").resolve() == expected
    assert outer.recover(**arguments())["state"] == expected_state
    assert not marker.exists()
    assert not (root/"transaction.json").exists()
    assert (root/("terminal-"+record["transaction"]+".json")).is_file()
    assert require_boot_clear(ledger=journal.Journal(root/"transaction.json"),
                              outer_path=root/"outer.json", marker=marker,
                              policy_present=True, current=expected) == "clear"
    assert f.row(up.DB)["id"] == record["database_id"]
    assert f.row(up.WP)["networks"][up.NETWORK]["IPAddress"] == record["base_ip"]
    assert f.one("container", policy["gateway_id"])["Id"] == policy["gateway_id"]
    verify_marker(f.row(up.WP)["id"], expected)
    f.validate(expected, active=True)
    mark(("COLD_" if cold else "INTEGRATED_")+phase+"_PASS")
    return expected


def prove_systemd_boot(fixture, release):
    root = fixture/"integrated-success"
    ids = (f.row(up.WP)["id"], f.row(up.DB)["id"])
    policy = up.read_commerce_policy()
    before_network = f.one("network",up.NETWORK)["Id"]
    # Match production's Host and forwarded-protocol headers, but never
    # contact the public domain. WP HTTP egress remains blocked.
    php(ids[0], "require '/var/www/html/wp-load.php'; update_option('siteurl','https://bakata.store'); update_option('home','https://bakata.store');")
    scripts = fixture/"boot-code"
    scripts.mkdir(mode=0o700)
    for name in ("bakata_prod_boot.py", "bakata_prod_upstream.py",
                 "bakata_prod_release_executor.py", "bakata_c1_descriptor.py",
                 "bakata_c1_swap_journal.py", "bakata_c1_terminal_archive.py"):
        shutil.copy2(f.ROOT/"scripts"/name, scripts/name)
    wrapper = scripts/"fixture_entrypoint.py"
    wrapper.write_text(
        "import sys, os, functools\n"
        "from pathlib import Path\n"
        "import bakata_prod_boot as boot\n"
        "import bakata_prod_upstream as up\n"
        "from bakata_prod_release_executor import operations_lock\n"
        "from bakata_c1_descriptor import require_boot_clear\n"
        "from bakata_c1_swap_journal import Journal\n"
        "assert os.geteuid() == 0 and len(sys.argv) == 2\n"
        + "root = Path(" + repr(str(root)) + ")\n"
        + "up.RELEASES = Path(" + repr(str(up.RELEASES)) + ")\n"
        + "resolve = up.resolve_release\n"
        + "up.resolve_release = functools.partial(resolve, root/'current', up.RELEASES)\n"
        + "lock = lambda: operations_lock(Path(" + repr(str(BOOT_LOCK)) + "))\n"
        + "gate = lambda: require_boot_clear(ledger=Journal(root/'transaction.json'), outer_path=root/'outer.json', marker=root/'installation-in-progress')\n"
        + "if sys.argv[1] == 'start': boot.start(lock_factory=lock, boot_gate=gate)\n"
        + "elif sys.argv[1] == 'stop': boot.stop(lock_factory=lock)\n"
        + "else: raise ValueError('fixture-operation')\n"
    )
    source = (f.ROOT/"infra/nginx/systemd/bakata-prod-runtime.service").read_text()
    unit = source.replace("/usr/local/lib/bakata/bakata_prod_boot.py", str(wrapper))
    assert unit != source and "ProtectSystem=strict" in unit
    assert not BOOT_UNIT_PATH.exists() and not BOOT_UNIT_PATH.is_symlink()
    with os.fdopen(os.open(BOOT_UNIT_PATH, os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW, 0o644), "w") as stream:
        stream.write(unit)
    try:
        f.run("systemd-analyze", "verify", str(BOOT_UNIT_PATH))
        f.run("systemctl","daemon-reload")
        f.docker("stop", up.WP, up.DB)
        before = f.run("systemctl","show","-p","InvocationID","--value","docker.service").stdout.strip()
        f.run("systemctl","restart","docker.service", timeout=120)
        after = f.run("systemctl","show","-p","InvocationID","--value","docker.service").stdout.strip()
        assert before and after and before != after
        assert not f.row(up.WP)["running"] and not f.row(up.DB)["running"]
        mark("docker_daemon_restarted_runtime_stopped")
        marker = root/"installation-in-progress"
        with os.fdopen(os.open(marker, os.O_CREAT|os.O_EXCL|os.O_WRONLY|os.O_NOFOLLOW, 0o600), "w"):
            pass
        try:
            assert f.run("systemctl","start",BOOT_UNIT,check=False,timeout=90).returncode != 0
            assert not f.row(up.WP)["running"] and not f.row(up.DB)["running"]
            mark("systemd_pending_transaction_refused")
        finally:
            marker.unlink()
        f.run("systemctl","reset-failed",BOOT_UNIT)
        with outer.operations_lock(BOOT_LOCK):
            assert f.run("systemctl","start",BOOT_UNIT,check=False,timeout=90).returncode != 0
            assert not f.row(up.WP)["running"] and not f.row(up.DB)["running"]
            mark("systemd_busy_release_lock_refused")
        f.run("systemctl","reset-failed",BOOT_UNIT)
        result = f.run("systemctl","start",BOOT_UNIT,check=False,timeout=300)
        if result.returncode:
            # Diagnostic from service only; no docker inspect/env/log dump.
            print(f.run("journalctl","-u",BOOT_UNIT,"-n","25","--no-pager",check=False).stdout[-4000:])
            raise RuntimeError("native-systemd-boot-failed")
        assert f.run("systemctl","is-active",BOOT_UNIT).stdout.strip() == "active"
        f.validate(release, active=True)
        assert (f.row(up.WP)["id"], f.row(up.DB)["id"]) == ids
        assert f.one("network",up.NETWORK)["Id"] == before_network
        assert up.read_commerce_policy() == policy
        verify_marker(ids[0], release)
        mark("systemd_native_restart_data_preserved")
        f.run("systemctl","stop",BOOT_UNIT,timeout=100)
        assert not f.row(up.WP)["running"] and not f.row(up.DB)["running"]
        mark("systemd_ordered_stop_pass")
    finally:
        f.run("systemctl","stop",BOOT_UNIT,check=False,timeout=100)
        BOOT_UNIT_PATH.unlink(missing_ok=True)
        f.run("systemctl","daemon-reload",check=False)


def main():
    with tempfile.TemporaryDirectory(prefix="c1-native-", dir="/var/lib") as tmp:
        fixture = Path(tmp)
        releases = fixture/"releases"
        releases.mkdir(mode=0o700)
        up.RELEASES = releases
        def release(tag):
            return build_release(releases, {
                "wp-content/themes/bakata/style.css": b"/* Theme Name: C1 proof */",
                "wp-content/plugins/bakata-core/bakata-core.php": ("<?php /* C1 "+tag+" */").encode()})
        old, new = release("old"), release("new")
        verify_release(old)
        verify_release(new)
        f.docker("pull", WP, timeout=600)
        f.docker("pull", DB, timeout=600)
        gateway = setup_gateway(fixture)
        f.docker("network", "create", "--internal", "--subnet", str(up.SUBNET), up.NETWORK)
        for name in (f.WPVOL, f.DBVOL):
            f.docker("volume", "create", name)
        identity = create_native(fixture, old)
        policy = {"schema":"bakata-c1-wordpress-topology-v1", "wordpress_id":identity,
                  "gateway_id":gateway, "gateway_image":f.ENV["COMMERCE_IMAGE"],
                  "app_network_id":f.one("network",up.C1_APP)["Id"],
                  "outbound_network_id":f.one("network",up.C1_OUT)["Id"]}
        f.replace_policy(policy)
        f.validate(old, active=True)
        verify_marker(identity, old)
        mark("wordpress_mariadb_initialized")
        cold_phase = os.environ.get("C1_COLD_PHASE", "")
        if cold_phase:
            assert cold_phase in ("before-inner-journal", "verified", "outer-terminal", "archive-cleared")
            integrated_trial(fixture, old, new, cold_phase, cold=True)
            mark("pending_daemon_restart_recovery_PASS")
            return
        for phase in ("before-inner-journal", "verified", "smoke-failure", "outer-terminal",
                      "committed", "archive-sealed", "archive-cleared", "success"):
            active = integrated_trial(fixture, old, new, phase)
            if active == new:
                old, new = new, old
        mark("native_runtime_data_preserved")
        mark("real_release_executor_callbacks_PASS")
        prove_systemd_boot(fixture, old)


if __name__ == "__main__":
    f.safe_preflight()
    assert not BOOT_LOCK.exists() and not BOOT_LOCK.is_symlink()
    assert not BOOT_UNIT_PATH.exists() and not BOOT_UNIT_PATH.is_symlink()
    try:
        main()
    finally:
        try:
            f.cleanup()
        finally:
            BOOT_LOCK.unlink(missing_ok=True)
    mark("PASS")
