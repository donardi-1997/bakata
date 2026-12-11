"""Real Docker inventory proof; disposable GitHub-hosted runner only."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

TOPOLOGY = "7f1ccb3530c49ef5cf34ea502f6cbcc4d535fd40"
GATEWAY = "b1220f8d244dd864b6d47d41d677c03155580f7c"
ROOT, SOURCE = map(Path, sys.argv[1:])
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(SOURCE / "services/commerce-proxy"))
import bakata_prod_upstream as up
import bakata_prod_boot as boot
from provision_pki import provision

STATE = Path("/etc/bakata-commerce")
PROJECT = "bakata-commerce-proxy"
WPVOL = "bakata-recovery-wp-data-v3-20261208"
DBVOL = "bakata-recovery-db-data-v3-20261208"
BASE = "c1-topology-proof:base"
FIXTURE = "c1-topology-proof:fixture"
FOREIGN = "c1-topology-proof-foreign"
PREVIOUS = up.WP + "-c1-previous"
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
    for kind, names in (("container", (up.WP, up.DB, FOREIGN, PREVIOUS)),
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


def cleanup():
    for name in (FOREIGN, up.WP, up.DB, PREVIOUS):
        docker("rm", "-f", name, check=False)
    run(*COMPOSE, "down", check=False)
    for name in (up.C1_APP, up.C1_OUT, up.NETWORK):
        docker("network", "rm", name, check=False)
    for name in (WPVOL, DBVOL):
        docker("volume", "rm", name, check=False)
    for name in (FIXTURE, BASE):
        docker("image", "rm", name, check=False)
    for kind, names in (("container", (up.WP, up.DB, FOREIGN, PREVIOUS)),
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
