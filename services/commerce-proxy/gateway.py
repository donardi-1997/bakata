"""Commerce-only fail-closed DNS/IP-set supervisor. No Intelligence imports."""
import ipaddress
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import threading
import time

HOST = "api.dropi.co."
STATE = Path("/run/commerce-health.json")
LOCK = threading.Lock()
SNAPSHOT = ((), 0.0)


def public_ipv4(address):
    ip = ipaddress.ip_address(address)
    return (ip.version == 4 and ip.is_global and not ip.is_multicast
            and not ip.is_reserved and not ip.is_unspecified)


def nft(script):
    subprocess.run(["nft", "-f", "-"], input=script.encode(), check=True,
                   capture_output=True, timeout=5)


def replace_addresses(addresses, ttl):
    if not addresses or len(addresses) > 32 or not all(public_ipv4(a) for a in addresses):
        raise ValueError("invalid provider addresses")
    elements = ", ".join(f"{a} timeout {ttl}s" for a in sorted(set(addresses)))
    nft("flush set inet commerce provider\n"
        f"add element inet commerce provider {{ {elements} }}\n")


def install_guard():
    import pwd
    squid_uid = pwd.getpwnam("proxy").pw_uid
    dns_uid = pwd.getpwnam("unbound").pw_uid
    # Dedicated network namespace only. Guard installed before either daemon.
    nft(f"""destroy table inet commerce
table inet commerce {{
set provider {{ type ipv4_addr; flags timeout; }}
chain output {{ type filter hook output priority -150; policy drop;
oifname "lo" accept
ip daddr 172.30.246.0/28 ct state established,related accept
meta skuid {dns_uid} ip daddr {{ 1.1.1.1, 1.0.0.1 }} udp dport 53 accept
meta skuid {dns_uid} ip daddr {{ 1.1.1.1, 1.0.0.1 }} tcp dport 53 accept
# Provider traffic is re-authorized per packet: element expiry cuts live tunnels.
meta skuid {squid_uid} ip daddr @provider tcp dport 443 accept
counter drop
}}
chain input {{ type filter hook input priority -150; policy drop;
iifname "lo" accept
ct state established,related accept
ip saddr 172.30.246.3 tcp dport 8443 accept
counter drop
}}
chain forward {{ type filter hook forward priority -150; policy drop; }}
}}""")


def health(ok, ttl=0):
    temporary = STATE.with_suffix(".tmp")
    temporary.write_text(json.dumps({"ok": ok, "until": time.time() + ttl}))
    temporary.replace(STATE)


def resolve_once():
    import dns.message
    import dns.query
    # Stateless single UDP exchange: no Resolver/nameserver state or EDNS.
    query = dns.message.make_query(HOST, "A", use_edns=False)
    # Truncated answers must fail closed, never be used as a partial address list.
    response = dns.query.udp(query, "127.0.0.1", port=5353, timeout=2,
                             raise_on_truncation=True)
    if response.rcode() != 0 or not response.answer:
        raise ValueError("dns unavailable")
    return response


def refresh():
    import dns.rdatatype
    global SNAPSHOT
    while True:
        delay = 2
        try:
            answer = resolve_once()
            addresses = tuple(str(row) for rrset in answer.answer
                              if rrset.rdtype == dns.rdatatype.A for row in rrset)
            # DNS chain TTL, not just final RRset; never extend a CNAME TTL.
            ttl = min(300, *(rr.ttl for rr in answer.answer))
            if ttl < 1:
                raise ValueError("expired DNS response")
            replace_addresses(addresses, ttl)
            with LOCK:
                SNAPSHOT = (addresses, time.monotonic() + ttl)
            health(True, ttl)
            print(json.dumps({"event": "dns_updated", "count": len(addresses), "ttl": ttl}), flush=True)
            delay = max(.5, ttl / 2)
        except Exception as exc:
            with LOCK:
                SNAPSHOT = ((), 0.0)
            try:
                nft("flush set inet commerce provider\n")
            except Exception:
                # Cannot prove kernel policy: terminate PID1 and namespace.
                os._exit(1)
            health(False)
            # Class only: never log DNS answers, upstreams or exception text.
            print(json.dumps({"event": "dns_unavailable", "egress": "denied",
                              "reason": type(exc).__name__}), flush=True)
        time.sleep(delay)


def bind_dns():
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.bind(("127.0.0.1", 53))
    except BaseException:
        sock.close()
        raise
    return sock


def serve_dns(sock):
    import dns.message
    import dns.rcode
    import dns.rdatatype
    import dns.rrset
    while True:
        data, peer = sock.recvfrom(4096)
        try:
            query = dns.message.from_wire(data)
            reply = dns.message.make_response(query)
            with LOCK:
                addresses, expiry = SNAPSHOT
            if len(query.question) != 1 or str(query.question[0].name).lower() != HOST:
                reply.set_rcode(dns.rcode.REFUSED)
            elif not addresses or expiry <= time.monotonic():
                reply.set_rcode(dns.rcode.SERVFAIL)
            elif query.question[0].rdtype == dns.rdatatype.A:
                reply.answer.append(dns.rrset.from_text(
                    HOST, max(0, int(expiry-time.monotonic())), "IN", "A", *addresses))
            elif query.question[0].rdtype != dns.rdatatype.AAAA:
                reply.set_rcode(dns.rcode.REFUSED)
            sock.sendto(reply.to_wire(), peer)
        except Exception:
            # Malformed DNS input is not logged.
            continue


def supervised_dns(sock):
    try:
        serve_dns(sock)
    finally:
        # A dead DNS listener must never leave a healthy-looking DNS worker.
        # Empty the namespace permission before terminating; PID1 also cleans up.
        try:
            nft("flush set inet commerce provider\n")
            health(False)
        finally:
            os._exit(1)


def register_fault_handler():
    """SIGUSR1 dumping exists only on POSIX; keep the gateway importable elsewhere."""
    import faulthandler
    if hasattr(faulthandler, "register") and hasattr(signal, "SIGUSR1"):
        faulthandler.register(signal.SIGUSR1, all_threads=True)


def dns_worker():
    register_fault_handler()
    # Bind synchronously before any refresh can publish a healthy snapshot.
    sock = bind_dns()
    threading.Thread(target=supervised_dns, args=(sock,), daemon=True).start()
    refresh()


def main():
    register_fault_handler()
    if "--dns-worker" in sys.argv:
        dns_worker()
        return 0
    if "--health" in sys.argv:
        try:
            state = json.loads(STATE.read_text())
            return 0 if state["ok"] and state["until"] > time.time() else 1
        except (OSError, ValueError, KeyError):
            return 1
    install_guard()
    health(False)
    children = []
    def stop(*_, exit_code=0):
        try:
            health(False)
        finally:
            try:
                nft("flush set inet commerce provider\n")
            except Exception:
                pass
            for child in children:
                child.terminate()
            for child in children:
                try:
                    child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait(timeout=5)
            raise SystemExit(exit_code)
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    children.append(subprocess.Popen(["unbound", "-d", "-c", "/etc/commerce/unbound.conf"]))
    # Resolver/DNS policy runs in its own supervised process, not PID1.
    children.append(subprocess.Popen([sys.executable, __file__, "--dns-worker"]))
    children.append(subprocess.Popen(["squid", "-N", "-f", "/etc/commerce/squid.conf"]))
    while all(child.poll() is None for child in children):
        time.sleep(1)
    stop(exit_code=1)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
