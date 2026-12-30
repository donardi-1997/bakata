"""SMTP relay contracts for the commerce gateway.

Offline unit tests always run. The disposable Docker topology (internal app
network, real gateway image and nft rules, local TLS SMTP stand-in with
self-generated certificates, PHPMailer client) runs only when
BAKATA_MAIL_RELAY_DOCKER=1 and BAKATA_MAIL_RELAY_IMAGE names a local image
built from this checkout. It never contacts a real mail server.
"""
import importlib.util
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SERVICE = ROOT / "services/commerce-proxy"
spec = importlib.util.spec_from_file_location("commerce_gateway_mail", SERVICE / "gateway.py")
gateway = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gateway)


class RelayContractTests(unittest.TestCase):
    def test_constants_and_existing_providers_unchanged(self):
        self.assertEqual(gateway.MAIL_HOST, "mail.spacemail.com.")
        self.assertEqual((gateway.MAIL_PORT, gateway.MAIL_CLIENT, gateway.MAIL_BIND),
                         (465, "172.30.246.3", ("172.30.246.2", 465)))
        self.assertEqual(set(gateway.HOSTS), {"api.dropi.co.", "api.mercadopago.com.",
                                              "graph.facebook.com.", "lookaside.fbsbx.com."})
        self.assertNotIn(gateway.MAIL_HOST, gateway.PROVIDERS)
        self.assertEqual(gateway.ALL_HOSTS, gateway.HOSTS + (gateway.MAIL_HOST,))

    def test_guard_allows_only_relay_user_to_mail_set_on_465(self):
        text = gateway.guard_script(1000, 1001, 1002)
        self.assertIn("set spacemail { type ipv4_addr; flags timeout; }", text)
        self.assertIn("meta skuid 1002 ip daddr @spacemail tcp dport 465 accept", text)
        accepts = [line for line in text.splitlines()
                   if "skuid 1002" in line]
        self.assertEqual(accepts, ["meta skuid 1002 ip daddr @spacemail tcp dport 465 accept"])
        self.assertIn("ip saddr 172.30.246.3 tcp dport 465 accept", text)
        self.assertIn("ip saddr 172.30.246.3 tcp dport 8443 accept", text)
        self.assertEqual(text.count("policy drop"), 3)
        # Squid keeps exactly its two HTTPS provider rules.
        squid = [line for line in text.splitlines() if "skuid 1000" in line]
        self.assertEqual(sorted(squid), sorted(
            f"meta skuid 1000 ip daddr @{name} tcp dport 443 accept"
            for name in gateway.PROVIDERS.values()))

    def test_mail_set_uses_same_atomic_expiring_replacement(self):
        with patch.object(gateway, "nft") as nft:
            gateway.replace_addresses(gateway.MAIL_HOST, ["1.1.1.1"], 10)
            self.assertIn("flush set inet commerce spacemail\nadd element inet commerce spacemail",
                          nft.call_args.args[0])
            self.assertIn("timeout 10s", nft.call_args.args[0])
            with self.assertRaises(ValueError):
                gateway.replace_addresses(gateway.MAIL_HOST, ["10.0.0.1"], 10)
            nft.assert_called_once()
            gateway.clear_addresses(gateway.MAIL_HOST)
            nft.assert_called_with("flush set inet commerce spacemail\n")

    def test_dns_controller_answers_only_exact_mail_name(self):
        self.assertEqual(gateway.provider_for("MAIL.spacemail.com."), gateway.MAIL_HOST)
        for name in ["spacemail.com.", "x.mail.spacemail.com.", "mail.spacemail.com.evil."]:
            self.assertIsNone(gateway.provider_for(name))

    def test_refresh_covers_mail_but_it_never_gates_health(self):
        self.assertIn(gateway.MAIL_HOST, gateway.SNAPSHOTS)
        future = time.monotonic() + 60
        snapshots = {"api.dropi.co.": (("1.1.1.1",), future),
                     "api.mercadopago.com.": ((), 0.0),
                     gateway.MAIL_HOST: ((), 0.0)}
        with patch.dict(gateway.SNAPSHOTS, snapshots, clear=True), \
             patch.object(gateway, "health") as health:
            self.assertTrue(gateway.publish_health())
            self.assertFalse(health.call_args.kwargs["providers"]["spacemail"]["ok"])

    def test_only_the_gateway_alias_client_is_served(self):
        self.assertTrue(gateway.relay_peer_allowed(("172.30.246.3", 40000)))
        for peer in [("172.30.246.4", 1), ("172.30.246.2", 1), ("127.0.0.1", 1),
                     ("10.0.0.1", 1)]:
            self.assertFalse(gateway.relay_peer_allowed(peer))

    def test_unauthorized_peer_is_closed_without_upstream_connection(self):
        left, right = socket.socketpair()
        calls = []
        gateway.relay_connection(left, ("172.30.246.4", 1), lambda: calls.append(1))
        self.assertEqual(calls, [])
        right.settimeout(2)
        self.assertEqual(right.recv(10), b"")
        right.close()

    def test_bytes_are_spliced_both_ways_without_inspection(self):
        client, client_peer = socket.socketpair()
        upstream, upstream_peer = socket.socketpair()
        thread = threading.Thread(target=gateway.relay_connection,
                                  args=(client_peer, (gateway.MAIL_CLIENT, 1), lambda: upstream_peer))
        thread.start()
        payload = bytes(range(256)) * 300  # opaque, TLS-like bytes
        client.sendall(payload)
        got = b""
        upstream.settimeout(3)
        while len(got) < len(payload):
            got += upstream.recv(65536)
        self.assertEqual(got, payload)
        upstream.sendall(b"reply")
        client.settimeout(3)
        self.assertEqual(client.recv(10), b"reply")
        client.shutdown(socket.SHUT_WR)
        upstream.settimeout(3)
        self.assertEqual(upstream.recv(10), b"")
        upstream.shutdown(socket.SHUT_WR)
        thread.join(5)
        self.assertFalse(thread.is_alive())
        client.close()
        upstream.close()

    def test_upstream_failure_closes_client(self):
        client, peer = socket.socketpair()
        def fail():
            raise OSError("down")
        gateway.relay_connection(peer, (gateway.MAIL_CLIENT, 1), fail)
        client.settimeout(2)
        self.assertEqual(client.recv(10), b"")
        client.close()

    def test_installer_contract_files_unchanged(self):
        compose = (SERVICE / "compose.yaml").read_text()
        self.assertNotIn("ports:", compose)
        self.assertIn("NET_BIND_SERVICE", compose)
        self.assertIn("SETUID", compose)
        self.assertIn("COPY gateway.py /opt/commerce/gateway.py", (SERVICE / "Dockerfile").read_text())


STANDIN = "172.31.247.10"
OTHER_HOST = "172.31.247.11"
# 172.30.0.0/16 may be taken on a shared Docker host: the topology uses the same
# /28 layout on this prefix; the wrapper rewrites the gateway literals to match.
APP = "10.246.246."
PHP_IMAGE = "wordpress:php8.3-apache"
CERTS = r"""set -e
cd /out
openssl req -x509 -newkey rsa:2048 -nodes -keyout ca.key -out ca.pem -subj /CN=test-ca -days 2 \
  -addext basicConstraints=critical,CA:TRUE -addext keyUsage=keyCertSign 2>/dev/null
mk() { openssl req -newkey rsa:2048 -nodes -keyout $1.key -out $1.csr -subj /CN=$1 2>/dev/null
  printf "subjectAltName=$2\nextendedKeyUsage=serverAuth\n" > $1.ext
  openssl x509 -req -in $1.csr -CA ca.pem -CAkey ca.key -CAcreateserial -out $1.pem -days 2 -extfile $1.ext 2>/dev/null; }
mk mail DNS:*.spacemail.com
mk wrong DNS:wrong.example
mk proxy DNS:bakata-commerce-proxy
printf 'wordpress:%s\n' "$(openssl passwd -apr1 pw)" > proxy-users
chmod 644 *
"""
# Local TLS SMTP stand-in for mail.spacemail.com. Test code only.
STANDIN_PY = r"""
import socket, ssl, sys, threading
cert = sys.argv[1]
ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
ctx.load_cert_chain(f"/pki/{cert}.pem", f"/pki/{cert}.key")
def smtp(conn):
    f = conn.makefile("rwb", buffering=0)
    def say(line): f.write(line.encode() + b"\r\n")
    try:
        say("220 standin ESMTP")
        while True:
            line = f.readline().decode().strip()
            verb = line.split(" ")[0].upper()
            if not line: return
            if verb == "EHLO" or verb == "HELO":
                say("250-standin"); say("250-AUTH PLAIN LOGIN"); say("250 8BITMIME")
            elif verb == "AUTH":
                if line.upper().startswith("AUTH LOGIN"):
                    say("334 VXNlcm5hbWU6"); f.readline(); say("334 UGFzc3dvcmQ6"); f.readline()
                say("235 ok")
            elif verb in ("MAIL", "RCPT", "RSET", "NOOP"): say("250 ok")
            elif verb == "DATA":
                say("354 go"); body = b""
                while not body.endswith(b"\r\n.\r\n"): body += f.readline()
                subject = [l for l in body.decode().splitlines() if l.startswith("Subject:")]
                print("RECEIVED", subject[0] if subject else "", flush=True)
                say("250 queued")
            elif verb == "QUIT": say("221 bye"); return
            else: say("500 no")
    except Exception as exc:
        print("SMTP-ERR", type(exc).__name__, flush=True)
    finally: conn.close()
def https(conn):
    try:
        conn.recv(4096)
        conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 11\r\nConnection: close\r\n\r\nstandin-443")
    finally: conn.close()
def serve(port, handler, tls):
    s = socket.socket(); s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(("0.0.0.0", port)); s.listen(16)
    def loop():
        while True:
            c, _ = s.accept()
            def one(c=c):
                try:
                    handler(ctx.wrap_socket(c, server_side=True) if tls else c)
                except Exception as exc:
                    print("TLS-FAIL", port, type(exc).__name__, flush=True); c.close()
            threading.Thread(target=one, daemon=True).start()
    threading.Thread(target=loop, daemon=True).start()
serve(465, smtp, True); serve(443, https, True)
def plain(c): c.sendall(b"220 plain\r\n"); c.close()
serve(25, plain, False); serve(587, plain, False)
threading.Event().wait()
"""
# Test-only wrapper: the real module, rules and relay; DNS answers are fabricated
# so the stand-in (a private address) is accepted. Child processes re-enter here.
WRAPPER = r"""
import importlib.util, sys
spec = importlib.util.spec_from_file_location("gateway", "/opt/commerce/gateway.py")
gw = importlib.util.module_from_spec(spec); spec.loader.exec_module(gw)
gw.__file__ = "/test/wrapper.py"
APP = "10.246.246."
gw.MAIL_CLIENT = APP + "3"
gw.MAIL_BIND = (APP + "2", 465)
_guard = gw.guard_script
gw.guard_script = lambda *args: _guard(*args).replace("172.30.246.", APP)
STANDIN = "%s"
gw.public_ipv4 = lambda address: address == STANDIN
def resolve_once(host):
    import dns.message, dns.rrset
    reply = dns.message.make_response(dns.message.make_query(host, "A", use_edns=False))
    reply.answer.append(dns.rrset.from_text(host, 60, "IN", "A", STANDIN))
    return reply
gw.resolve_once = resolve_once
raise SystemExit(gw.main())
""" % STANDIN


def docker(*args, timeout=120, check=True, user=None):
    result = subprocess.run(["docker", *args], capture_output=True, text=True,
                            timeout=timeout, encoding="utf-8", errors="replace")
    if check and result.returncode:
        raise RuntimeError(f"docker {' '.join(args[:3])}: {result.stderr[-400:]}")
    return result


class Topology:
    """Disposable internal app network + gateway + stand-in + PHP client."""

    def __init__(self, image, relay=True):
        self.image = image
        self.relay = relay  # the base image has no relay: wait for the proxy only
        self.tag = f"egm{os.getpid()}"
        self.net_app, self.net_out = f"{self.tag}-app", f"{self.tag}-out"
        self.gateway, self.standin = f"{self.tag}-gw", f"{self.tag}-standin"
        self.client, self.other = f"{self.tag}-client", f"{self.tag}-other"
        self.extra = f"{self.tag}-extra"
        self.dir = Path(tempfile.mkdtemp(prefix="egm-"))
        self.created = []

    def start(self):
        pki = self.dir / "pki"
        pki.mkdir()
        (self.dir / "wrapper.py").write_text(WRAPPER)
        (self.dir / "standin.py").write_text(STANDIN_PY)
        (self.dir / "squid.conf").write_text(
            (SERVICE / "squid.conf").read_text().replace("172.30.246.", APP))
        docker("run", "--rm", "--network", "none", "-v", f"{pki}:/out", "--entrypoint", "sh",
               PHP_IMAGE, "-c", CERTS)
        docker("network", "create", "--internal", "--subnet", "10.246.246.0/28", self.net_app)
        docker("network", "create", "--subnet", "172.31.247.0/24", self.net_out)
        self.created += [("network", self.net_app), ("network", self.net_out)]
        self.start_standin("mail")
        docker("run", "-d", "--name", self.extra, "--network", self.net_out, "--ip", OTHER_HOST,
               "-v", f"{pki}:/pki:ro", "-v", f"{self.dir / 'standin.py'}:/standin.py:ro",
               "--entrypoint", "python3", self.image, "/standin.py", "mail")
        docker("create", "--name", self.gateway, "--network", self.net_out,
               "--cap-drop", "ALL", "--cap-add", "NET_ADMIN", "--cap-add", "NET_BIND_SERVICE",
               "--cap-add", "SETUID", "--cap-add", "SETGID", "--cap-add", "CHOWN",
               "--cap-add", "DAC_OVERRIDE", "--cap-add", "KILL",
               "--security-opt", "no-new-privileges:true", "--read-only", "--pids-limit", "80",
               "--memory", "256m",
               "--tmpfs", "/run:rw,nosuid,nodev,noexec,size=16m",
               "--tmpfs", "/tmp:rw,nosuid,nodev,noexec,size=16m",
               "--tmpfs", "/var/log/squid:rw,nosuid,nodev,noexec,size=8m",
               "--tmpfs", "/var/spool/squid:rw,nosuid,nodev,noexec,size=8m",
               "-v", f"{pki}:/run/commerce-secrets:ro",
               "-v", f"{self.dir / 'wrapper.py'}:/test/wrapper.py:ro",
               "-v", f"{self.dir / 'squid.conf'}:/etc/commerce/squid.conf:ro",
               "--entrypoint", "/usr/bin/python3", self.image, "/test/wrapper.py")
        self.created.append(("container", self.gateway))
        docker("network", "connect", "--ip", APP + "2", "--alias", "bakata-commerce-proxy",
               self.net_app, self.gateway)
        docker("start", self.gateway)
        for name, ip in ((self.client, APP + "3"), (self.other, APP + "4")):
            docker("run", "-d", "--name", name, "--network", self.net_app, "--ip", ip,
                   "-v", f"{ROOT}:/candidate:ro", "-v", f"{ROOT / 'scripts'}:/s:ro",
                   "-v", f"{pki}:/pki:ro", "--entrypoint", "sleep", PHP_IMAGE, "3600")
            self.created.append(("container", name))
        self.wait_ready()

    def start_standin(self, cert):
        docker("rm", "-f", self.standin, check=False)
        docker("run", "-d", "--name", self.standin, "--network", self.net_out, "--ip", STANDIN,
               "-v", f"{self.dir / 'pki'}:/pki:ro", "-v", f"{self.dir / 'standin.py'}:/standin.py:ro",
               "--entrypoint", "python3", self.image, "/standin.py", cert)
        if ("container", self.standin) not in self.created:
            self.created.append(("container", self.standin))

    def wait_ready(self):
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            port = 465 if self.relay else 8443
            probe = docker("exec", self.client, "bash", "-c",
                           f"timeout 2 bash -c '</dev/tcp/{APP}2/{port}' && echo up",
                           check=False)
            sets = docker("exec", self.gateway, "nft", "list", "set", "inet", "commerce",
                          "spacemail" if self.relay else "dropi", check=False)
            if "up" in probe.stdout and STANDIN in sets.stdout:
                return
            time.sleep(1)
        raise RuntimeError("gateway not ready: " + docker("logs", self.gateway, check=False).stdout[-800:])

    def php(self, mode, container=None):
        result = docker("exec", container or self.client, "php", "-d", "openssl.cafile=/pki/ca.pem",
                        "/s/test-mail-relay.php", mode, timeout=60, check=False)
        return result

    def reaches(self, container, host, port, user=None):
        command = ["exec"] + (["-u", user] if user else []) + [container, "python3", "-c",
            "import socket,sys;socket.create_connection((sys.argv[1],int(sys.argv[2])),timeout=3).close()",
            host, str(port)]
        return docker(*command, check=False, timeout=30).returncode == 0

    def client_reaches(self, container, host, port):
        result = docker("exec", container, "bash", "-c",
                        f"timeout 3 bash -c '</dev/tcp/{host}/{port}' && echo up", check=False)
        return "up" in result.stdout

    def https_probes(self):
        out = {}
        base = ["exec", self.client, "curl", "-sS", "-m", "10", "--proxy-cacert", "/pki/ca.pem",
                "--proxy", "https://bakata-commerce-proxy:8443"]
        cases = {
            "no_credentials_denied": ["https://api.dropi.co/"],
            "bad_credentials_denied": ["-U", "wordpress:wrong", "https://api.dropi.co/"],
            "third_party_denied": ["-U", "wordpress:pw", "https://example.com/"],
            "mail_host_denied_on_proxy": ["-U", "wordpress:pw", "https://mail.spacemail.com/"],
            "provider_connect_allowed": ["-k", "-U", "wordpress:pw", "https://api.dropi.co/"],
        }
        for name, extra in cases.items():
            result = docker(*base, *extra, check=False, timeout=40)
            out[name] = (result.returncode, result.stdout.strip(),
                         "403" in result.stderr or "407" in result.stderr)
        return out

    def stop(self):
        for kind, name in reversed(self.created):
            docker("rm", "-f", name, check=False) if kind == "container" else None
        docker("rm", "-f", self.extra, check=False)
        for kind, name in reversed(self.created):
            if kind == "network":
                docker("network", "rm", name, check=False)
        shutil.rmtree(self.dir, ignore_errors=True)


@unittest.skipUnless(os.environ.get("BAKATA_MAIL_RELAY_DOCKER") == "1",
                     "disposable Docker topology disabled")
class RelayTopologyTests(unittest.TestCase):
    """Real image, real nft rules, local TLS SMTP stand-in. Containers are removed."""

    @classmethod
    def setUpClass(cls):
        cls.topology = Topology(os.environ["BAKATA_MAIL_RELAY_IMAGE"])
        try:
            cls.topology.start()
        except BaseException:
            cls.topology.stop()
            raise

    @classmethod
    def tearDownClass(cls):
        cls.topology.stop()

    def standin_logs(self):
        return docker("logs", self.topology.standin, check=False).stdout

    def test_hook_unit_modes(self):
        for mode in ("unconfigured", "configured"):
            with self.subTest(mode=mode):
                result = self.topology.php(mode)
                self.assertEqual((result.returncode, result.stdout.strip()), (0, "ok"), result.stderr)

    def test_phpmailer_sends_through_relay_with_verification(self):
        result = self.topology.php("configured-send")
        sent = json.loads(result.stdout.strip().splitlines()[-1])
        self.assertTrue(sent["sent"], sent)
        self.assertIn("RECEIVED Subject: relay proof", self.standin_logs())

    def test_weak_prior_options_cannot_disable_verification(self):
        topology = self.topology
        try:
            topology.start_standin("wrong")
            time.sleep(2)
            result = topology.php("configured-send-weak")
            sent = json.loads(result.stdout.strip().splitlines()[-1])
            self.assertFalse(sent["sent"], sent)
        finally:
            topology.start_standin("mail")
            time.sleep(2)

    def test_wrong_certificate_name_fails(self):
        topology = self.topology
        try:
            topology.start_standin("wrong")
            time.sleep(2)
            result = topology.php("configured-send")
            sent = json.loads(result.stdout.strip().splitlines()[-1])
            self.assertFalse(sent["sent"], sent)
            self.assertNotIn("RECEIVED", docker("logs", topology.standin, check=False).stdout)
        finally:
            topology.start_standin("mail")
            time.sleep(2)

    def test_without_the_hook_wordpress_has_no_direct_internet(self):
        sent = json.loads(self.topology.php("unconfigured-send").stdout.strip().splitlines()[-1])
        self.assertFalse(sent["sent"], sent)

    def test_only_the_wordpress_address_reaches_465(self):
        topology = self.topology
        self.assertTrue(topology.client_reaches(topology.client, APP + "2", 465))
        self.assertFalse(topology.client_reaches(topology.other, APP + "2", 465))
        self.assertFalse(topology.client_reaches(topology.other, APP + "2", 8443))
        self.assertTrue(topology.client_reaches(topology.client, APP + "2", 8443))

    def test_other_gateway_ports_are_dropped(self):
        for port in (25, 587, 443, 80, 993, 22, 53):
            with self.subTest(port=port):
                self.assertFalse(self.topology.client_reaches(self.topology.client, APP + "2", port))

    def test_relay_can_only_reach_the_mail_destination_on_465(self):
        topology = self.topology
        self.assertTrue(topology.reaches(topology.gateway, STANDIN, 465, user="nobody"))
        for host, port in ((STANDIN, 25), (STANDIN, 587), (STANDIN, 443), (OTHER_HOST, 465),
                           (OTHER_HOST, 25), ("169.254.169.254", 80)):
            with self.subTest(host=host, port=port):
                self.assertFalse(topology.reaches(topology.gateway, host, port, user="nobody"))
        # Nobody else in the gateway may open the mail destination either.
        self.assertFalse(topology.reaches(topology.gateway, STANDIN, 465, user="root"))

    def test_https_proxy_behaviour(self):
        probes = self.topology.https_probes()
        self.assertEqual(probes["provider_connect_allowed"][:2], (0, "standin-443"), probes)
        for name in ("no_credentials_denied", "bad_credentials_denied", "third_party_denied",
                     "mail_host_denied_on_proxy"):
            self.assertNotEqual(probes[name][0], 0, (name, probes))
            self.assertTrue(probes[name][2], (name, probes))


@unittest.skipUnless(os.environ.get("BAKATA_MAIL_RELAY_DOCKER") == "1"
                     and os.environ.get("BAKATA_MAIL_RELAY_BASE_IMAGE"),
                     "baseline image for the differential check not provided")
class HttpsProxyDifferentialTests(unittest.TestCase):
    def test_https_proxy_matches_the_base_image(self):
        results = {}
        for label, image in (("base", os.environ.get("BAKATA_MAIL_RELAY_BASE_IMAGE")),
                             ("new", os.environ.get("BAKATA_MAIL_RELAY_IMAGE"))):
            topology = Topology(image, relay=label == "new")
            try:
                topology.start()
                results[label] = topology.https_probes()
            finally:
                topology.stop()
        self.assertEqual(results["base"], results["new"])


if __name__ == "__main__":
    unittest.main()
