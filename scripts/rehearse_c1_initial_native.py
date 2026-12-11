"""Evidence-only first C1 activation on an exclusive GitHub-hosted runner.

Exercises exact InitialExecutor/InitialBackend, real Docker, WP, MariaDB,
and real systemd fence units. Only the fixture endpoint resolver, fixture
release/backup authority and containment callbacks are substituted.
No production credentials, provider requests, production entrypoint or
commercial traffic authority. Cold trials restart Docker with DB and WP
stopped; gateway readiness remains an explicit fixture precondition.
"""
import contextlib
import hashlib
import http.client
import json
import os
from pathlib import Path
import secrets
import signal
import sys
import tempfile

import rehearse_c1_native_runtime as native
from bakata_c1_initial_activation import ActivationJournal, SCHEMA, expected_policy
from bakata_c1_initial_backend import InitialBackend
from bakata_c1_initial_executor import InitialExecutor
from bakata_c1_access_fence import AccessFence, UNITS, SOCKET
from bakata_prod_release_executor import operations_lock, verify_release

f, up, outer = native.f, native.up, native.outer
f.TOPOLOGY = "1191630a22ccc43532ab8e2ec525c0d67c662a16"
SCENARIOS = ("success", "after-park", "after-policy-before-record", "verified",
             "committed", "archive-cleared", "after-create-before-record", "dynamic-rollback",
             "cold-after-park", "cold-verified", "cold-committed", "cold-archive-cleared",
             "cold-after-create-before-record", "cold-dynamic-rollback")


def mark(message):
    print("C1_INITIAL_NATIVE_PROOF", message, flush=True)


@contextlib.contextmanager
def fixture_units(ledger, address):
    # The disposable runner must not contain any installed production units.
    assert not f.run("/usr/bin/ss", "-H", "-ltn", "sport = :8080").stdout
    paths = [Path("/run/systemd/system") / unit for unit in UNITS]
    for unit, path in zip(UNITS, paths):
        assert not path.exists() and not path.is_symlink()
        assert f.run("systemctl", "show", "-p", "LoadState", "--value", unit).stdout.strip() == "not-found"
    installed = []
    try:
        for unit, dest in zip(UNITS, paths):
            source = (f.ROOT / "infra/nginx/systemd" / unit).read_text()
            source = source.replace("/var/lib/bakata-c1-swap/access-fence", str(AccessFence(ledger).path))
            source = "\n".join(line for line in source.splitlines() if not line.startswith(("BindsTo=", "After="))) + "\n"
            if unit.endswith("-prepare.service"):
                original = "ExecStart=/usr/bin/python3 /usr/local/lib/bakata/bakata_prod_upstream.py"
                assert original in source
                source = source.replace(original, "ExecStart=/bin/sh -c 'echo BAKATA_UPSTREAM=" + address + ":80 > /run/bakata-wordpress-upstream/endpoint.env'")
            if unit == SOCKET:
                source = source.replace("[Unit]", "[Unit]\nRequires=bakata-wordpress-upstream-prepare.service\nAfter=bakata-wordpress-upstream-prepare.service")
            with os.fdopen(os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644), "w") as stream:
                installed.append(dest)
                stream.write(source)
        f.run("systemctl", "daemon-reload")
        f.run("systemctl", "start", SOCKET)
        yield
    finally:
        if installed:
            f.run("systemctl", "stop", *(p.name for p in installed), check=False)
            for path in installed:
                path.unlink()
            f.run("systemctl", "daemon-reload")


def env_digest(identity):
    info = f.one("container", identity)
    return hashlib.sha256(json.dumps(sorted(info["Config"]["Env"])).encode()).digest()


def http_probe():
    conn = http.client.HTTPConnection("127.0.0.1", 8080, timeout=10)
    try:
        conn.request("GET", "/", headers={"Host": "localhost"})
        return conn.getresponse().status in (200, 301, 302)
    finally:
        conn.close()


def cold_restart(record, fence):
    # Only the exclusive fixture owns these containers. Keep the actual
    # upstream fence closed across the daemon restart and readiness checks.
    tx=record["transaction"]
    fence.verify_closed(tx)
    identities=[]
    backend=InitialBackend()
    for name in (up.WP,f.PREVIOUS,f.NEXT):
        info=backend.inspect(name)
        if info:
            identities.append(info["Id"])
            if info["State"]["Running"]:
                f.docker("stop",info["Id"])
    f.docker("stop",record["database_id"])
    before=f.run("systemctl","show","-p","InvocationID","--value","docker.service").stdout.strip()
    f.run("systemctl","restart","docker.service",timeout=120)
    after=f.run("systemctl","show","-p","InvocationID","--value","docker.service").stdout.strip()
    assert before and after and before!=after
    fence.verify_closed(tx)
    for identity in identities+[record["database_id"]]:
        assert not f.one("container",identity)["State"]["Running"]
    # Gateway startup is external to this recovery candidate. Reestablish
    # only the known fixture gateway if the daemon stopped it.
    gateway=record["gateway_id"]
    assert f.one("container",gateway)["Image"]==record["gateway_image"]
    if not f.one("container",gateway)["State"]["Running"]:
        f.docker("start",gateway)
    native.retry(lambda: f.one("container",gateway)["State"].get("Health",{}).get("Status")=="healthy")
    fence.verify_closed(tx)
    mark("daemon_restarted_db_wp_stopped")


def run_trial(root, release, gateway, scenario):
    cold=scenario.startswith("cold-")
    label=scenario
    scenario=scenario.removeprefix("cold-")
    old = native.create_native(root, release, legacy=True, dynamic=scenario == "dynamic-rollback")
    f.validate(release, active=False)
    native.verify_marker(old, release)
    base, app, out = (f.one("network", name) for name in (up.NETWORK, up.C1_APP, up.C1_OUT))
    binding = f.one("container", old)["NetworkSettings"]["Networks"][up.NETWORK]
    assert binding["IPAddress"]
    record = dict(schema=SCHEMA, transaction=secrets.token_hex(32), phase="prepared",
                  release=release.name, original_id=old, candidate_id=None,
                  base_ip=binding["IPAddress"], base_network_id=base["Id"],
                  database_id=f.row(up.DB)["id"], gateway_id=gateway,
                  gateway_image=f.one("container", gateway)["Image"],
                  app_network_id=app["Id"], outbound_network_id=out["Id"],
                  legacy_aliases=["proof-wp"], legacy_static=scenario != "dynamic-rollback")
    assert up.read_commerce_policy() is None
    assert bool((binding.get("IPAMConfig") or {}).get("IPv4Address")) == record["legacy_static"]
    before_env = env_digest(old)
    current = root / "current"
    outer._point(current, release)
    ledger = ActivationJournal(root / "initial-activation.json")
    tx = record["transaction"]
    fence = AccessFence(ledger)

    def preflight(row):
        # Fixture-scoped authority: exact verified release and synthetic data;
        # does not replace the production backup/host/application gate.
        assert up.resolve_release(current, up.RELEASES) == release
        verify_release(release)
        assert row["release"] == release.name

    def containment(row):
        # Fixture-only route checks, not a production containment attestation.
        assert f.one("network", up.NETWORK)["Internal"] is True
        assert f.one("network", up.C1_APP)["Internal"] is True
        for name in (up.WP, f.PREVIOUS, f.NEXT, up.DB, gateway):
            info = InitialBackend(current=current).inspect(name)
            if info:
                assert not info["HostConfig"].get("PortBindings")
                assert not info["HostConfig"].get("Privileged")

    def checkpoint(phase):
        if phase != "prepared":
            fence.verify_closed(tx)
        target = "after-park" if scenario == "dynamic-rollback" else scenario
        if phase == target:
            os.kill(os.getpid(), signal.SIGKILL)

    def executor(hook=None):
        return InitialExecutor(ActivationJournal(ledger.path), InitialBackend(current=current),
                               lock_factory=lambda: operations_lock(root / "operations.lock"),
                               preflight=preflight, verify_containment=containment, checkpoint=hook)

    with fixture_units(ledger, record["base_ip"]):
        assert http_probe()
        if scenario == "success":
            result = executor().activate(record)
        else:
            pid = os.fork()
            if pid == 0:
                try:
                    executor(checkpoint).activate(record)
                except BaseException as exc:
                    # Avoid printing Docker inspection or credentials.
                    print("C1_INITIAL_CHILD_FAILED", type(exc).__name__, str(exc), flush=True)
                    os._exit(2)
                os._exit(3)
            _, status = os.waitpid(pid, 0)
            assert os.WIFSIGNALED(status) and os.WTERMSIG(status) == signal.SIGKILL, scenario
            fence.verify_closed(tx)
            mark("SIGKILL_" + label)
            if cold:
                cold_restart(record,fence)
            if scenario == "after-create-before-record":
                # No recorded exact candidate ID: deliberately fail closed;
                # never auto-adopt or remove the unrecorded container.
                unrecorded = f.one("container", f.NEXT)["Id"]
                try:
                    executor().recover(tx,cold=cold)
                except ValueError as exc:
                    assert "unknown-container" in str(exc)
                else:
                    raise AssertionError("unrecorded candidate adopted")
                assert f.one("container", f.NEXT)["Id"] == unrecorded
                assert f.one("container", f.PREVIOUS)["Id"] == old
                assert ledger.read()["candidate_id"] is None
                assert up.read_commerce_policy() is None
                fence.verify_closed(tx)
                if cold:
                    assert not f.one("container",record["database_id"])["State"]["Running"]
                    assert not f.one("container",unrecorded)["State"]["Running"]
                mark(label+"_unrecorded_candidate_preserved_fail_closed_PASS")
                return
            result = executor().recover(tx,cold=cold)

        committed = scenario in ("success", "committed")
        # archive-cleared is reached after a successful commit in the child.
        committed = committed or scenario == "archive-cleared"
        assert result["state"] == ("committed" if committed else "rolled-back")
        assert result["commercial_recovery_verified"] is False
        selected = result["wordpress_id"]
        archived = executor().archive(tx).read()
        assert archived and ledger.read() is None and not fence.path.exists()
        assert (selected != old) == committed
        assert up.read_commerce_policy() == (expected_policy(archived) if committed else None)
        assert f.row(up.WP)["id"] == selected and f.row(up.DB)["id"] == record["database_id"]
        assert f.one("container", gateway)["Id"] == gateway
        assert up.resolve_release(current, up.RELEASES) == release
        assert env_digest(selected) == before_env
        native.verify_marker(selected, release)
        f.validate(release, active=committed)
        for name in (f.PREVIOUS, f.NEXT):
            assert InitialBackend(current=current).inspect(name) is None
        if committed:
            assert InitialBackend(current=current).inspect(old) is None
        else:
            observed = f.one("container", old)["NetworkSettings"]["Networks"][up.NETWORK]
            assert observed["IPAddress"] == record["base_ip"]
            assert "proof-wp" in observed["Aliases"]
            assert bool((observed.get("IPAMConfig") or {}).get("IPv4Address")) == record["legacy_static"]
        assert http_probe()
        assert executor().recover(tx) == result
        assert http_probe()
        mark(label + "_PASS")


def main(scenario):
    with tempfile.TemporaryDirectory(prefix="c1-initial-native-", dir="/var/lib") as tmp:
        root = Path(tmp)
        releases = root / "releases"
        releases.mkdir(mode=0o700)
        up.RELEASES = releases
        release = native.build_release(releases, {
            "wp-content/themes/bakata/style.css": b"/* Theme Name: C1 initial proof */",
            "wp-content/plugins/bakata-core/bakata-core.php": b"<?php /* C1 initial fixture */"})
        verify_release(release)
        for image in (native.WP, native.DB):
            f.docker("pull", image, timeout=600)
            info = f.one("image", image)
            assert any(v.endswith("@" + image.split("@", 1)[1]) for v in info["RepoDigests"])
            assert info["Os"] == "linux" and info["Architecture"] == "amd64"
        gateway = native.setup_gateway(root)
        native.retry(lambda: f.one("container", gateway)["State"].get("Health", {}).get("Status") == "healthy")
        f.docker("network", "create", "--internal", "--subnet", str(up.SUBNET), up.NETWORK)
        for name in (f.WPVOL, f.DBVOL):
            f.docker("volume", "create", name)
        run_trial(root, release, gateway, scenario)


if __name__ == "__main__":
    scenario = os.environ.get("C1_INITIAL_SCENARIO", "")
    assert scenario in SCENARIOS
    f.safe_preflight()
    try:
        main(scenario)
    finally:
        f.cleanup()
    mark("PASS")
