"""Disposable C1 kernel, DNS and restart proof. Run only on a dedicated CI runner.
The exact candidate image is built unchanged. A synthetic Unbound zone and
internal networks replace external DNS/provider; no production credentials.
"""
import json
import hashlib
import gzip
import shutil
import os
from pathlib import Path
import subprocess
import time
import tempfile
import uuid

ROOT = Path(__file__).resolve().parents[2]
SERVICE = ROOT / "services/commerce-proxy"
PREFIX = "c1proof-" + uuid.uuid4().hex[:10]
IMAGE = PREFIX + ":test"
CLIENT_IMAGE = PREFIX + ":client"
APP = PREFIX + "-app"
OUT = PREFIX + "-out"
GATEWAY = PREFIX + "-gateway"
CLIENT = PREFIX + "-client"
PROVIDER = PREFIX + "-provider"
VOLUME = PREFIX + "-fixture"
CANDIDATE = "b1220f8d244dd864b6d47d41d677c03155580f7c"
receipt = {"candidate": CANDIDATE, "scope": "synthetic_internal_networks", "checks": {}, "cleanup": False}


def run(*args, timeout=180, check=True):
    p = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    if check and p.returncode:
        raise RuntimeError(f"{args[0]} {args[1]} failed: {p.stderr[-1000:]}")
    return p


def docker(*args, **kwargs):
    return run("docker", *args, **kwargs)


def mark(name, value=True):
    receipt["checks"][name] = value
    print(json.dumps({"check": name, "result": value}), flush=True)


def wait(predicate, label, seconds=45):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if predicate():
            return
        time.sleep(1)
    raise RuntimeError(label + " timeout")


def healthy():
    return docker("exec", GATEWAY, "/usr/bin/python3", "/opt/commerce/gateway.py",
                  "--health", check=False, timeout=10).returncode == 0


def curl(auth="wordpress:fixture-only", url="https://api.dropi.co/", direct=False):
    args = ["exec", CLIENT, "curl", "--silent", "--show-error", "--output", "/dev/null",
            "--write-out", "%{http_connect} %{http_code}", "--connect-timeout", "4", "--max-time", "10"]
    if direct:
        args += ["--noproxy", "*", "--resolve", "api.dropi.co:443:93.184.216.2"]
    else:
        args += ["--noproxy", "", "--proxy", "https://bakata-commerce-proxy:8443",
                 "--proxy-cacert", "/fixture/proxy.pem"]
        if auth is not None:
            args += ["--proxy-user", auth]
    args += ["--cacert", "/fixture/provider.pem", url]
    p = docker(*args, timeout=15, check=False)
    result = (p.returncode, p.stdout.strip())
    # Synthetic fixture only; no production tokens or credentials in stderr.
    if result != (0, "200 200") and auth == "wordpress:fixture-only" and not direct and url == "https://api.dropi.co/":
        print(json.dumps({"probe": "authenticated_connect", "exit": p.returncode,
                          "http": p.stdout.strip(), "error": p.stderr[-350:]}), flush=True)
    return result


def ready():
    if docker("inspect", "--format", "{{.State.Running}}", CLIENT).stdout.strip() != "true":
        raise RuntimeError("synthetic client exited before readiness")
    return healthy() and curl() == (0, "200 200")


def internal(name):
    return json.loads(docker("network", "inspect", name).stdout)[0]["Internal"] is True


def signal_resolver(sig):
    # Namespace-local resolver only. No host process or Docker daemon signal.
    code = """import os, pathlib, signal, sys
pids=[int(p.name) for p in pathlib.Path('/proc').iterdir() if p.name.isdigit() and (p/'comm').exists() and (p/'comm').read_text().strip()=='unbound']
assert len(pids)==1, pids
os.kill(pids[0], getattr(signal,sys.argv[1]))
"""
    docker("exec", GATEWAY, "/usr/bin/python3", "-c", code, sig)


def kernel_empty():
    p = docker("exec", GATEWAY, "nft", "-j", "list", "set", "inet", "commerce", "provider",
               check=False)
    if p.returncode:
        return False
    sets = [item["set"] for item in json.loads(p.stdout)["nftables"] if "set" in item]
    return len(sets) == 1 and not sets[0].get("elem")


def main():
    assert run("git", "rev-parse", "HEAD", timeout=10).stdout.strip() == CANDIDATE
    assert os.environ.get("GITHUB_ACTIONS") == "true", "dedicated GitHub runner required"
    docker("build", "--pull=false", "-t", IMAGE, str(SERVICE), timeout=600)
    receipt["image_id"] = docker("image", "inspect", IMAGE, "--format", "{{.Id}}").stdout.strip()
    docker("run", "--rm", "--network", "none", "--cap-add", "NET_ADMIN",
           "--entrypoint", "/usr/bin/python3", "--mount",
           f"type=bind,source={SERVICE},target=/opt/commerce,readonly",
           IMAGE, "/opt/commerce/test_kernel.py")
    mark("real_kernel")
    # Curl belongs to the disposable client, not the production gateway.
    with tempfile.TemporaryDirectory(prefix=PREFIX) as build_dir:
        Path(build_dir, "Dockerfile").write_text(
            f"FROM {IMAGE}\nRUN apt-get update && apt-get install -y --no-install-recommends curl ca-certificates && rm -rf /var/lib/apt/lists/*\n"
        )
        docker("build", "--pull=false", "-t", CLIENT_IMAGE, build_dir, timeout=600)
    receipt["client_image_id"] = docker("image", "inspect", CLIENT_IMAGE, "--format", "{{.Id}}").stdout.strip()
    version = docker("run", "--rm", "--network", "none", "--entrypoint", "curl", CLIENT_IMAGE, "--version").stdout.splitlines()[0]
    mark("synthetic_client_curl", version)
    docker("network", "create", "--internal", "--subnet", "172.30.246.0/28", APP)
    docker("network", "create", "--internal", "--subnet", "93.184.216.0/28", OUT)
    assert internal(APP) and internal(OUT)
    docker("volume", "create", VOLUME)
    fixture = """set -eu
umask 077
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=bakata-commerce-proxy -addext subjectAltName=DNS:bakata-commerce-proxy -keyout /fixture/proxy.key -out /fixture/proxy.pem >/dev/null 2>&1
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=api.dropi.co -addext subjectAltName=DNS:api.dropi.co -keyout /fixture/provider.key -out /fixture/provider.pem >/dev/null 2>&1
printf 'wordpress:%s\\n' "$(openssl passwd -apr1 fixture-only)" > /fixture/proxy-users
chown root:proxy /fixture/proxy.key /fixture/proxy-users
chmod 640 /fixture/proxy.key /fixture/proxy-users
chmod 644 /fixture/proxy.pem /fixture/provider.pem
chmod 755 /fixture
cat > /fixture/unbound.conf <<'EOF'
server:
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
EOF
chmod 644 /fixture/unbound.conf
"""
    docker("run", "--rm", "--network", "none", "-v", VOLUME+":/fixture",
           "--entrypoint", "/bin/sh", IMAGE, "-c", fixture)
    docker("run", "-d", "--name", PROVIDER, "--network", OUT, "--ip", "93.184.216.2",
           "-v", VOLUME+":/fixture:ro", "--entrypoint", "/usr/bin/openssl", IMAGE,
           "s_server", "-accept", "443", "-cert", "/fixture/provider.pem", "-key", "/fixture/provider.key", "-www", "-quiet")
    docker("run", "-d", "--name", CLIENT, "--network", APP, "--ip", "172.30.246.3",
           "-v", VOLUME+":/fixture:ro", "--entrypoint", "/bin/sh", CLIENT_IMAGE, "-c", "command -v curl && exec sleep 900")
    # Mount only the synthetic resolver config; candidate image bytes stay unchanged.
    config = SERVICE / (PREFIX + "-unbound.conf")
    try:
        config.write_text(docker("run", "--rm", "--network", "none", "-v", VOLUME+":/fixture:ro",
                                 "--entrypoint", "/bin/cat", IMAGE, "/fixture/unbound.conf").stdout)
        docker("create", "--name", GATEWAY, "--network", APP, "--ip", "172.30.246.2",
               "--network-alias", "bakata-commerce-proxy", "--restart", "no",
               "--cap-drop", "ALL", *[f"--cap-add={c}" for c in ("NET_ADMIN", "NET_BIND_SERVICE", "SETUID", "SETGID", "CHOWN", "DAC_OVERRIDE", "KILL")],
               "--security-opt", "no-new-privileges:true", "--read-only",
               "--pids-limit", "80", "--memory", "256m", "--cpus", "1",
               "--tmpfs", "/run:rw,nosuid,nodev,noexec,size=16m", "--tmpfs", "/tmp:rw,nosuid,nodev,noexec,size=16m",
               "--tmpfs", "/var/log/squid:rw,nosuid,nodev,noexec,size=8m", "--tmpfs", "/var/spool/squid:rw,nosuid,nodev,noexec,size=8m",
               "-v", VOLUME+":/run/commerce-secrets:ro",
               "--mount", f"type=bind,source={config},target=/etc/commerce/unbound.conf,readonly", IMAGE)
        docker("network", "connect", OUT, GATEWAY)
        docker("start", GATEWAY)
        wait(ready, "initial authenticated TLS")
        mark("authenticated_https_connect")
        assert curl(None)[1].startswith("407 "), "missing proxy auth not denied"
        assert curl("wordpress:wrong")[1].startswith("407 "), "wrong auth not denied"
        mark("proxy_auth_denied")
        assert curl(url="https://example.invalid/")[1].startswith("403 "), "unexpected CONNECT allowed"
        mark("other_authority_denied")
        assert curl(direct=True)[0] != 0, "client direct provider route exists"
        mark("direct_route_denied")
        signal_resolver("SIGSTOP")
        wait(lambda: not healthy() and kernel_empty(), "resolver loss fail closed", 35)
        assert curl()[0] != 0, "provider accessible during resolver failure"
        mark("resolver_loss_fail_closed")
        signal_resolver("SIGCONT")
        wait(ready, "resolver recovery")
        mark("resolver_recovery")
        for i in range(3):
            docker("restart", "-t", "10", GATEWAY)
            wait(ready, f"restart {i+1}")
            mark(f"restart_{i+1}")
        docker("stop", "-t", "10", GATEWAY)
        assert internal(APP)
        assert APP in json.loads(docker("inspect", CLIENT).stdout)[0]["NetworkSettings"]["Networks"]
        assert curl()[0] != 0
        docker("start", GATEWAY)
        wait(ready, "stop/start")
        mark("client_attachment_preserved")
    finally:
        config.unlink(missing_ok=True)


def export_candidate():
    # Export the exact tested gateway image, never a container or the fixture.
    # Check the embedded production config against the reviewed Git checkout.
    export = Path(os.environ["RUNNER_TEMP"]) / "c1-reviewed-image"
    export.mkdir(mode=0o700, exist_ok=False)
    embedded = {}
    for filename, destination in (("gateway.py", "/opt/commerce/gateway.py"),
                                  ("squid.conf", "/etc/commerce/squid.conf"),
                                  ("unbound.conf", "/etc/commerce/unbound.conf")):
        expected = hashlib.sha256((SERVICE / filename).read_bytes()).hexdigest()
        observed = docker("run", "--rm", "--network", "none", "--entrypoint", "/usr/bin/sha256sum",
                          IMAGE, destination).stdout.split()[0]
        if expected != observed:
            raise RuntimeError("production image bytes differ from checkout")
        embedded[filename] = observed
    raw = export / "gateway.tar"
    docker("image", "save", "--output", str(raw), IMAGE, timeout=180)
    archive = export / "gateway.tar.gz"
    with raw.open("rb") as inp, gzip.open(archive, "wb", compresslevel=6) as out:
        shutil.copyfileobj(inp, out)
    raw.unlink()
    digest = hashlib.sha256()
    with archive.open("rb") as inp:
        for chunk in iter(lambda: inp.read(1024 * 1024), b""):
            digest.update(chunk)
    receipt["package"] = {
        "file": archive.name, "sha256": digest.hexdigest(),
        "bytes": archive.stat().st_size, "embedded_sha256": embedded,
        "workflow_run_id": os.environ["GITHUB_RUN_ID"],
        "workflow_run_attempt": os.environ["GITHUB_RUN_ATTEMPT"],
        "source_sha": CANDIDATE, "image_id": receipt["image_id"],
        "scope": "staging_only_no_secrets_no_activation",
    }
    (export / "SHA256SUMS").write_text(digest.hexdigest() + "  " + archive.name + "\n")
    return export


def cleanup():
    for name in (GATEWAY, CLIENT, PROVIDER):
        docker("rm", "-f", name, check=False)
    for name in (APP, OUT):
        docker("network", "rm", name, check=False)
    docker("volume", "rm", VOLUME, check=False)
    docker("image", "rm", CLIENT_IMAGE, check=False)
    docker("image", "rm", IMAGE, check=False)
    receipt["cleanup"] = all(
        docker(kind, "inspect", name, check=False).returncode != 0
        for kind, name in [("container", GATEWAY), ("container", CLIENT), ("container", PROVIDER),
                           ("network", APP), ("network", OUT), ("volume", VOLUME), ("image", CLIENT_IMAGE), ("image", IMAGE)])


if __name__ == "__main__":
    try:
        main()
        export = export_candidate()
        receipt["status"] = "PASS"
    except Exception as exc:
        receipt["status"] = "FAIL"
        receipt["error"] = str(exc)[:1000]
        print(receipt["error"], flush=True)
        for name in (GATEWAY, CLIENT, PROVIDER):
            state = docker("inspect", "--format", "{{.State.Status}} {{.State.ExitCode}} {{.State.Error}}", name, check=False)
            print(json.dumps({"container": name, "state": state.stdout.strip()}), flush=True)
            logs = docker("logs", "--tail", "60", name, check=False)
            print((logs.stdout + logs.stderr)[-6000:], flush=True)
        for argv in [
            ["exec", CLIENT, "getent", "hosts", "bakata-commerce-proxy"],
            ["exec", GATEWAY, "/usr/bin/python3", "-c", "import socket; s=socket.create_connection(('127.0.0.1',8443),2); s.close(); print('listener open')"],
            ["exec", GATEWAY, "nft", "list", "table", "inet", "commerce"],
            ["exec", GATEWAY, "squid", "-k", "parse", "-f", "/etc/commerce/squid.conf"],
        ]:
            probe = docker(*argv, check=False, timeout=15)
            print(json.dumps({"diagnostic": argv[2:4], "exit": probe.returncode,
                              "output": (probe.stdout + probe.stderr)[-3000:]}), flush=True)
        raise
    finally:
        cleanup()
        print(json.dumps(receipt, sort_keys=True), flush=True)
        if not receipt["cleanup"]:
            raise RuntimeError("fixture cleanup incomplete")
    if receipt["status"] == "PASS":
        (export / "receipt.json").write_text(json.dumps(receipt, indent=2, sort_keys=True) + "\n")
