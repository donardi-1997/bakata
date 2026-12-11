"""Real Docker inventory proof; disposable GitHub-hosted runner only."""
import json
import secrets
import signal
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

TOPOLOGY = "349b950128385880abc5d6d02851aaf934618c94"
GATEWAY = "b1220f8d244dd864b6d47d41d677c03155580f7c"
ROOT, SOURCE = map(Path, sys.argv[1:])
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(SOURCE / "services/commerce-proxy"))
import bakata_prod_upstream as up
import bakata_prod_boot as boot
from provision_pki import provision
import bakata_c1_swap_journal as ledger_module
from bakata_c1_swap_executor import Swap, DockerIdentity
import bakata_prod_release_executor as outer

STATE = Path("/etc/bakata-commerce")
PROJECT = "bakata-commerce-proxy"
WPVOL = "bakata-recovery-wp-data-v3-20261208"
DBVOL = "bakata-recovery-db-data-v3-20261208"
BASE = "c1-topology-proof:base"
FIXTURE = "c1-topology-proof:fixture"
FOREIGN = "c1-topology-proof-foreign"
PREVIOUS = up.WP + "-c1-previous"
NEXT = up.WP + "-c1-next"
SERVICE = SOURCE / "services/commerce-proxy"
ENV = dict(os.environ)
COMPOSE = ["docker", "compose", "-f", str(SERVICE / "compose.yaml"), "-p", PROJECT]
owned = []


def run(*args, check=True, timeout=180):
    p = subprocess.run(args, capture_output=True, text=True, env=ENV, timeout=timeout)
    if check and p.returncode:
        raise RuntimeError(f"{args[0]} {args[1]} failed: {p.stderr[-800:]}")
    return p


def docker(*args, **kw):
    return run("docker", *args, **kw)


def one(kind, name):
    return json.loads(docker(kind, "inspect", name).stdout)[0]


def row(name):
    return json.loads(docker("inspect", "--type=container", "--format", boot.FORMAT, name).stdout)


def mark(name):
    print("C1_TOPOLOGY_PROOF", name, flush=True)


def validate(release, running=True, active=False):
    net, wp, db = one("network", up.NETWORK), row(up.WP), row(up.DB)
    context = up.commerce_context()
    assert (context is not None) == active
    assert boot.validate_pinned(net, wp, db, release, commerce=context) == (running, running)
    if running:
        expected = wp["networks"][up.NETWORK]["IPAddress"] + ":80"
        assert up.resolve(net, wp, db, release, commerce=context) == expected


def deny(release):
    try:
        validate(release, active=True)
    except (ValueError, KeyError):
        return
    raise AssertionError("unexpected topology accepted")


def safe_preflight():
    assert os.geteuid() == 0
    assert os.environ.get("GITHUB_ACTIONS") == "true"
    assert os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
    for path, sha in ((ROOT, TOPOLOGY), (SOURCE, GATEWAY)):
        assert run("git", "-c", "safe.directory=" + str(path), "-C", str(path),
                   "rev-parse", "HEAD").stdout.strip() == sha
    assert not STATE.exists() and not STATE.is_symlink()
    for kind, names in (("container", (up.WP, up.DB, FOREIGN, PREVIOUS, NEXT)),
                        ("network", (up.NETWORK, up.C1_APP, up.C1_OUT)),
                        ("volume", (WPVOL, DBVOL)), ("image", (BASE, FIXTURE))):
        for name in names:
            assert docker(kind, "inspect", name, check=False).returncode != 0
    assert not docker("ps", "-aq", "--filter", "label=com.docker.compose.project="+PROJECT).stdout.strip()


def create_wp(release, active=False):
    args = ["create", "--name", up.WP, "--network", up.NETWORK,
            "--ip", "172.20.0.3", "--restart", "no", "--label",
            "bakata.purpose="+up.PURPOSE, "--mount",
            f"type=volume,source={WPVOL},target=/var/www/html"]
    for relative in up.CODE_MOUNTS:
        args += ["--mount", f"type=bind,source={release/relative},target=/var/www/html/{relative},readonly"]
    if active:
        args += ["--mount", f"type=bind,source={up.C1_CLIENT_SOURCE},target={up.C1_CLIENT_TARGET},readonly"]
    docker(*args, "--entrypoint", "/bin/sleep", BASE, "900")
    docker("start", up.WP)


def replace_policy(policy):
    # Fixture-only atomic identity update. No credentials are read or copied.
    temporary = STATE / ".topology-proof-policy.tmp"
    with os.fdopen(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600), "w") as stream:
        json.dump(policy, stream, sort_keys=True)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, up.C1_POLICY)
    fd = os.open(STATE, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


class InjectedFailure(RuntimeError):
    pass


def rehearse_swap(old_release, new_release, failure=None):
    """Fixture transaction; NOT a production adapter or crash recovery."""
    original = up.read_commerce_policy()
    identity = original["wordpress_id"]
    old_ip = row(up.WP)["networks"][up.NETWORK]["IPAddress"]
    db_id = row(up.DB)["id"]
    assert old_ip == "172.20.0.3"
    assert docker("container", "inspect", PREVIOUS, check=False).returncode != 0
    validate(old_release, active=True)
    candidate_id = None

    def inject(phase):
        if failure == phase:
            raise InjectedFailure(phase)

    try:
        docker("stop", up.WP)
        docker("network", "disconnect", up.C1_APP, up.WP)
        docker("network", "disconnect", up.NETWORK, up.WP)
        docker("rename", up.WP, PREVIOUS)
        inject("after_detach")
        # The prior instance remains stopped with its data volume intact.
        create_wp(new_release, active=True)
        candidate_id = row(up.WP)["id"]
        assert candidate_id != identity
        docker("network", "connect", "--ip", "172.30.246.3", up.C1_APP, up.WP)
        inject("after_create")
        updated = dict(original, wordpress_id=candidate_id)
        replace_policy(updated)
        inject("after_policy")
        validate(new_release, active=True)
        assert row(up.DB)["id"] == db_id
        assert row(up.WP)["networks"][up.NETWORK]["IPAddress"] == old_ip
        assert up.read_commerce_policy() == updated
        docker("rm", PREVIOUS)
        mark("dual_network_swap_pass")
        return new_release
    except InjectedFailure:
        # Remove only our candidate, then restore exact previous container.
        if candidate_id is not None:
            assert row(up.WP)["id"] == candidate_id
            docker("rm", "-f", candidate_id)
        assert one("container", PREVIOUS)["Id"] == identity
        docker("rename", PREVIOUS, up.WP)
        docker("network", "connect", "--ip", old_ip, up.NETWORK, up.WP)
        docker("network", "connect", "--ip", "172.30.246.3", up.C1_APP, up.WP)
        replace_policy(original)
        docker("start", up.WP)
        validate(old_release, active=True)
        assert row(up.WP)["id"] == identity
        assert row(up.DB)["id"] == db_id
        assert up.read_commerce_policy() == original
        mark("rollback_" + failure + "_pass")
        return old_release


class RealFixtureBackend:
    """Hosted-runner-only backend. No production image, release or credentials."""
    def __init__(self, root, record):
        self.root = root
        self.record = record
        self.current = root / "current"
        self.outer_path = root / "outer.json"
        self.identity = DockerIdentity(docker, self.inspect, self.profile)

    def inspect(self, identity):
        # Query exact name/ID only; distinguish absent from daemon errors.
        result = docker("container", "inspect", identity, check=False)
        if result.returncode:
            assert "No such container" in result.stderr or "No such object" in result.stderr
            return None
        rows = json.loads(result.stdout)
        assert len(rows) == 1
        return rows[0]

    def profile(self, info, record, role):
        candidate = role == "candidate"
        expected = record["candidate_id"] if candidate else record["old_policy"]["wordpress_id"]
        assert info["Id"] == expected
        assert info["Image"] == one("image", BASE)["Id"]
        assert info["Name"] in ("/"+up.WP, "/"+PREVIOUS, "/"+NEXT)
        host, config = info["HostConfig"], info["Config"]
        assert host["NetworkMode"] == up.NETWORK
        assert host["Privileged"] is False and not host["CapAdd"] and not host["Devices"]
        assert host["RestartPolicy"]["Name"] == "no" and not host["PortBindings"]
        assert config["Labels"]["bakata.purpose"] == up.PURPOSE
        if candidate:
            assert config["Labels"]["bakata.c1.transaction"] == record["transaction"]
        release = up.RELEASES / record["new_release" if candidate else "old_release"]
        mounts = {m["Destination"]: m for m in info["Mounts"]}
        assert len(mounts) == len(info["Mounts"])
        assert set(mounts) == {"/var/www/html", up.C1_CLIENT_TARGET,
                               *("/var/www/html/"+p for p in up.CODE_MOUNTS)}
        assert mounts["/var/www/html"]["Name"] == WPVOL and mounts["/var/www/html"]["RW"] is True
        for target, source in [(up.C1_CLIENT_TARGET, up.C1_CLIENT_SOURCE),
                               *(("/var/www/html/"+p, str(release/p)) for p in up.CODE_MOUNTS)]:
            assert mounts[target]["Type"] == "bind" and mounts[target]["Source"] == source
            assert mounts[target]["RW"] is False
        nets = info["NetworkSettings"]["Networks"] or {}
        assert set(nets) <= {up.NETWORK, up.C1_APP}
        for network, nid, address in ((up.NETWORK, record["base_network_id"], record["base_ip"]),
                                       (up.C1_APP, record["old_policy"]["app_network_id"], "172.30.246.3")):
            if network in nets:
                binding = nets[network]
                running = info["State"]["Running"]
                # Name must still resolve to the pinned ID even if Docker has
                # not allocated the stopped endpoint's live NetworkID.
                assert one("network", network)["Id"] == nid
                observed = binding.get("NetworkID")
                assert observed == nid or (not running and observed == ""), (
                    "network identity drift", network, running, observed, nid)
                assert (binding.get("IPAMConfig") or {}).get("IPv4Address") == address, (
                    "configured address drift", network, running, binding.get("IPAMConfig"))
                if running:
                    assert binding["IPAddress"] == address
                elif observed == "":
                    mark("stopped_endpoint_deferred_" + network)

    def inventory(self, record):
        slots = {}
        for role, name in (("canonical", up.WP), ("previous", PREVIOUS), ("next", NEXT)):
            info = self.inspect(name)
            slots[role] = info["Id"] if info else None
            if info and info["Id"] == record["old_policy"]["wordpress_id"]:
                self.profile(info, record, "original")
            elif info and info["Id"] == record["candidate_id"]:
                self.profile(info, record, "candidate")
        base, app, out = (one("network", n) for n in (up.NETWORK, up.C1_APP, up.C1_OUT))
        db = one("container", up.DB)
        gateway = one("container", record["old_policy"]["gateway_id"])
        allowed = {record["old_policy"]["wordpress_id"], record["candidate_id"]}
        assert base["Internal"] and app["Internal"] and not out["Internal"]
        assert set(base.get("Containers") or {}) <= allowed | {db["Id"]}
        assert set(app.get("Containers") or {}) <= allowed | {gateway["Id"]}
        assert set(out.get("Containers") or {}) <= {gateway["Id"]}
        assert gateway["Image"] == record["old_policy"]["gateway_image"]
        return dict(slots=slots, policy=up.read_commerce_policy(),
                    pointer_release=self.current.resolve(strict=True).name,
                    outer=outer.read_journal(self.outer_path), database_id=db["Id"],
                    gateway_id=gateway["Id"], base_network_id=base["Id"],
                    app_network_id=app["Id"], outbound_network_id=out["Id"])

    def verify_original(self, record):
        self.profile(one("container", up.WP), record, "original")
        validate(up.RELEASES / record["old_release"], active=True)

    def verify_candidate(self, record):
        self.profile(one("container", up.WP), record, "candidate")
        validate(up.RELEASES / record["new_release"], active=True)
        docker("exec", "-u", "33:33", record["candidate_id"], "/bin/sh", "-c",
               "test -r /run/bakata-commerce-client/config.json && test ! -w /run/bakata-commerce-client/config.json")

    def detach_and_park(self, identity, record):
        self.identity.stop(identity, record, "original")
        self.identity.disconnect(identity, record, "original", up.C1_APP, record["old_policy"]["app_network_id"])
        self.identity.disconnect(identity, record, "original", up.NETWORK, record["base_network_id"])
        self.identity.rename(identity, record, "original", PREVIOUS)

    def create_candidate(self, record):
        release = up.RELEASES / record["new_release"]
        args = ["create", "--name", NEXT, "--network", up.NETWORK,
                "--ip", record["base_ip"], "--restart", "no",
                "--label", "bakata.purpose="+up.PURPOSE,
                "--label", "bakata.c1.transaction="+record["transaction"],
                "--mount", f"type=volume,source={WPVOL},target=/var/www/html"]
        for relative in up.CODE_MOUNTS:
            args += ["--mount", f"type=bind,source={release/relative},target=/var/www/html/{relative},readonly"]
        args += ["--mount", f"type=bind,source={up.C1_CLIENT_SOURCE},target={up.C1_CLIENT_TARGET},readonly"]
        identity = docker(*args, "--entrypoint", "/bin/sleep", BASE, "900").stdout.strip()
        info = one("container", identity)
        assert not info["State"]["Running"]
        assert up.C1_APP not in info["NetworkSettings"]["Networks"]
        return identity

    def attach_and_promote(self, identity, record):
        self.identity.connect(identity, record, "candidate", up.C1_APP,
                              record["old_policy"]["app_network_id"], "172.30.246.3")
        self.identity.rename(identity, record, "candidate", up.WP)

    def replace_policy(self, previous, policy, record):
        assert up.read_commerce_policy() == previous
        assert policy in (record["old_policy"],
                          dict(record["old_policy"], wordpress_id=record["candidate_id"]))
        replace_policy(policy)

    def start(self, identity, record):
        self.identity.start(identity, record,
                            "original" if identity == record["old_policy"]["wordpress_id"] else "candidate")

    def remove_candidate(self, identity, record):
        self.identity.stop(identity, record, "candidate")
        self.identity.remove_stopped(identity, record, "candidate")

    def restore_original(self, identity, record):
        self.identity.rename(identity, record, "original", up.WP)
        self.identity.connect(identity, record, "original", up.NETWORK, record["base_network_id"], record["base_ip"])
        self.identity.connect(identity, record, "original", up.C1_APP, record["old_policy"]["app_network_id"], "172.30.246.3")

    def retire_previous(self, identity, record):
        assert record["phase"] == "committed"
        self.identity.remove_stopped(identity, record, "original")


def prove_executor(old_release, new_release, fixture):
    up.RELEASES = old_release.parent
    for checkpoint in ("after-detach", "candidate-recorded", "after-policy-before-record", "verified",
                       "committed", "after-create-before-record"):
        if checkpoint == "after-create-before-record":
            # After the committed trial reverse the target names for this trial.
            old_release, new_release = new_release, old_release
        root = fixture / ("transaction-" + checkpoint)
        root.mkdir(mode=0o700)
        policy = up.read_commerce_policy()
        record = {"schema": ledger_module.SCHEMA, "transaction": secrets.token_hex(32),
                  "phase": "prepared", "old_release": old_release.name, "new_release": new_release.name,
                  "old_policy": policy, "candidate_id": None, "base_ip": "172.20.0.3",
                  "base_network_id": one("network", up.NETWORK)["Id"], "database_id": row(up.DB)["id"]}
        backend = RealFixtureBackend(root, record)
        ledger = ledger_module.Journal(root / "transaction.json")
        outer._point(backend.current, new_release)
        receipt = {"schema": outer.RECEIPT_SCHEMA, "c1_transaction": record["transaction"],
                   "target": str(new_release), "previous": str(old_release), "runtime_required": True,
                   "migration_policy": "no-data-change", "state": "verifying"}
        outer.write_journal(backend.outer_path, receipt)

        def kill_here(phase):
            if phase == checkpoint:
                os.kill(os.getpid(), signal.SIGKILL)

        pid = os.fork()
        if pid == 0:
            try:
                with outer.operations_lock(root / "lock"):
                    swap = Swap(ledger, backend, kill_here)
                    swap.stage(record)
                    if checkpoint == "committed":
                        outer.write_journal(backend.outer_path, dict(receipt, state="succeeded"))
                        swap.recover()
                os._exit(3)
            except BaseException:
                import traceback
                traceback.print_exc()
                os._exit(2)
        _, status = os.waitpid(pid, 0)
        assert os.WIFSIGNALED(status) and os.WTERMSIG(status) == signal.SIGKILL, checkpoint
        # Reopen both journal and backend; no child-process memory is available.
        backend = RealFixtureBackend(root, record)
        ledger = ledger_module.Journal(root / "transaction.json")
        with outer.operations_lock(root / "lock"):
            if checkpoint != "committed":
                outer._point(backend.current, old_release)
            swap = Swap(ledger, backend)
            if checkpoint == "after-create-before-record":
                unknown = one("container", NEXT)
                try:
                    swap.recover()
                except (ValueError, AssertionError):
                    assert one("container", NEXT)["Id"] == unknown["Id"]
                    assert one("container", PREVIOUS)["Id"] == policy["wordpress_id"]
                    mark("executor_unknown_candidate_latched_pass")
                    continue
                raise AssertionError("unknown candidate was accepted")
            result = swap.recover()
            assert result["state"] == ("committed" if checkpoint == "committed" else "rolled-back")
            # Repeated recovery must be safe.
            assert swap.recover() == result
        mark("executor_SIGKILL_" + checkpoint + "_pass")
    mark("executor_real_docker_recovery_pass")


def main():
    safe_preflight()
    with tempfile.TemporaryDirectory(prefix="c1-topology-") as temp:
        fixture = Path(temp)
        release = fixture / ("a"*40 + "-" + "b"*64)
        for relative in up.CODE_MOUNTS:
            (release / relative).mkdir(parents=True)
        # No production provider request: same gateway source, local-zone resolver fixture.
        docker("build", "--pull=false", "-t", BASE, str(SERVICE), timeout=600)
        (fixture / "Dockerfile").write_text(f"FROM {BASE}\nCOPY unbound.conf /etc/commerce/unbound.conf\n")
        (fixture / "unbound.conf").write_text("""server:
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
        # Separate build context, no release data or PKI inside the image.
        context = fixture / "image"
        context.mkdir()
        for name in ("Dockerfile", "unbound.conf"):
            shutil.move(fixture / name, context / name)
        docker("build", "--pull=false", "-t", FIXTURE, str(context), timeout=600)
        gid = int(docker("run", "--rm", "--network", "none", "--entrypoint", "/usr/bin/id", BASE, "-g", "proxy").stdout.strip())
        STATE.mkdir(mode=0o700)
        provision(STATE / "pki", gid, 33, 365, 90)
        ENV["COMMERCE_IMAGE"] = one("image", FIXTURE)["Id"]
        ENV["COMMERCE_SECRETS_DIR"] = str(STATE / "pki/proxy")
        docker("network", "create", "--internal", "--subnet", str(up.SUBNET), up.NETWORK)
        docker("volume", "create", WPVOL)
        docker("volume", "create", DBVOL)
        up.WP_IMAGE = up.DB_IMAGE = BASE
        docker("create", "--name", up.DB, "--network", up.NETWORK, "--ip", "172.20.0.2",
               "--restart", "no", "--label", "bakata.purpose="+up.PURPOSE,
               "--mount", f"type=volume,source={DBVOL},target=/var/lib/mysql",
               "--entrypoint", "/bin/sleep", BASE, "900")
        docker("start", up.DB)
        create_wp(release)
        validate(release)
        mark("baseline_real_inventory_pass")
        run(*COMPOSE, "up", "-d", "--no-build", "--pull", "never")
        gateway = docker("ps", "-q", "--filter", "label=com.docker.compose.project="+PROJECT,
                         "--filter", "label=com.docker.compose.service=gateway").stdout.strip()
        assert gateway
        # Synthetic client recreation exercises the mount/network shape, not a real release swap.
        docker("rm", "-f", up.WP)
        create_wp(release, active=True)
        docker("network", "connect", "--ip", "172.30.246.3", up.C1_APP, up.WP)
        policy = {"schema": "bakata-c1-wordpress-topology-v1",
                  "wordpress_id": one("container", up.WP)["Id"],
                  "gateway_id": one("container", gateway)["Id"],
                  "gateway_image": ENV["COMMERCE_IMAGE"],
                  "app_network_id": one("network", up.C1_APP)["Id"],
                  "outbound_network_id": one("network", up.C1_OUT)["Id"]}
        with os.fdopen(os.open(up.C1_POLICY, os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW, 0o600), "w") as stream:
            json.dump(policy, stream)
        validate(release, active=True)
        mark("active_real_inventory_pass")
        docker("exec", "-u", "33:33", up.WP, "/bin/sh", "-c",
               "test -r /run/bakata-commerce-client/config.json && test -r /run/bakata-commerce-client/proxy-ca.pem && test ! -w /run/bakata-commerce-client/config.json")
        mark("client_secret_mount_readonly_pass")
        up.C1_POLICY.chmod(0o644)
        deny(release)
        up.C1_POLICY.chmod(0o600)
        mark("insecure_policy_refused")
        docker("run", "-d", "--name", FOREIGN, "--network", up.C1_APP,
               "--entrypoint", "/bin/sleep", BASE, "900")
        deny(release)
        docker("rm", "-f", FOREIGN)
        validate(release, active=True)
        mark("foreign_app_endpoint_refused")
        docker("run", "-d", "--name", FOREIGN, "--network", up.C1_OUT,
               "--entrypoint", "/bin/sleep", BASE, "900")
        deny(release)
        docker("rm", "-f", FOREIGN)
        mark("foreign_outbound_endpoint_refused")
        run(*COMPOSE, "stop", "gateway")
        validate(release, active=True)
        mark("store_resolves_with_stopped_gateway")
        docker("stop", up.WP, up.DB)
        validate(release, running=False, active=True)
        mark("stopped_topology_boot_inventory_pass")
        docker("start", up.DB, up.WP)
        validate(release, active=True)
        mark("restored_client_topology_pass")
        run(*COMPOSE, "start", "gateway")
        validate(release, active=True)
        mark("restored_gateway_topology_pass")
        next_release = fixture / ("c"*40 + "-" + "d"*64)
        for relative in up.CODE_MOUNTS:
            (next_release / relative).mkdir(parents=True)
        for phase in ("after_detach", "after_create", "after_policy"):
            assert rehearse_swap(release, next_release, failure=phase) == release
        assert rehearse_swap(release, next_release) == next_release
        validate(next_release, active=True)
        mark("dual_network_transaction_proof_pass")
        prove_executor(next_release, release, fixture)


def cleanup():
    for name in (FOREIGN, up.WP, up.DB, PREVIOUS, NEXT):
        docker("rm", "-f", name, check=False)
    run(*COMPOSE, "down", check=False)
    for name in (up.C1_APP, up.C1_OUT, up.NETWORK):
        docker("network", "rm", name, check=False)
    for name in (WPVOL, DBVOL):
        docker("volume", "rm", name, check=False)
    for name in (FIXTURE, BASE):
        docker("image", "rm", name, check=False)
    for kind, names in (("container", (up.WP, up.DB, FOREIGN, PREVIOUS, NEXT)),
                        ("network", (up.NETWORK, up.C1_APP, up.C1_OUT)),
                        ("volume", (WPVOL, DBVOL))):
        for name in names:
            assert docker(kind, "inspect", name, check=False).returncode != 0, "cleanup incomplete"
    if STATE.exists():
        shutil.rmtree(STATE)
    mark("cleanup_pass")


if __name__ == "__main__":
    # Do not enter cleanup unless collision checks passed on disposable host.
    safe_preflight()
    try:
        main()
    finally:
        cleanup()
    mark("PASS")
