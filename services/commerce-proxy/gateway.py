"""Commerce-only fail-closed DNS/IP-set supervisor. No Intelligence imports."""
import ipaddress
import json
import os
from pathlib import Path
import signal
import socket
import select
import subprocess
import sys
import threading
import time

# Exact provider destinations, each backed by its own expiring kernel set.
PROVIDERS = {
    "api.dropi.co.": "dropi",
    "api.mercadopago.com.": "mercadopago",
    "graph.facebook.com.": "whatsapp",
    "lookaside.fbsbx.com.": "whatsapp_media",
}
HOSTS = tuple(PROVIDERS)
# Raw TCP relay for SMTPS. No TLS termination: the client verifies the origin.
MAIL_HOST = "mail.spacemail.com."
MAIL_SET = "spacemail"
MAIL_PORT = 465
MAIL_CLIENT = "172.30.246.3"
MAIL_BIND = ("172.30.246.2", MAIL_PORT)
MAIL_USER = "nobody"
ALL_HOSTS = HOSTS + (MAIL_HOST,)
SETS = {**PROVIDERS, MAIL_HOST: MAIL_SET}
MAX_RELAYS = 8
RELAY_IDLE_SECONDS = 120
RELAY_MAX_SECONDS = 300
# Recovery/attach requires Dropi; Mercado Pago and Meta are allowlisted but not gating.
REQUIRED_PROVIDER = "api.dropi.co."
STATE = Path("/run/commerce-health.json")
LOCK = threading.Lock()
SNAPSHOTS = {host: ((), 0.0) for host in ALL_HOSTS}
MAX_ADDRESSES = 32
MAX_TTL = 300
MAX_CNAME_HOPS = 8
RETRY_SECONDS = 2


def public_ipv4(address):
    ip = ipaddress.ip_address(address)
    return (ip.version == 4 and ip.is_global and not ip.is_multicast
            and not ip.is_reserved and not ip.is_unspecified)


def provider_set(host):
    if host not in SETS:
        raise ValueError("unknown provider")
    return SETS[host]


def nft(script):
    subprocess.run(["nft", "-f", "-"], input=script.encode(), check=True,
                   capture_output=True, timeout=5)


def replace_addresses(host, addresses, ttl):
    name = provider_set(host)
    if (not addresses or len(addresses) > MAX_ADDRESSES
            or type(ttl) is not int or not 1 <= ttl <= MAX_TTL
            or not all(public_ipv4(a) for a in addresses)):
        raise ValueError("invalid provider addresses")
    elements = ", ".join(f"{a} timeout {ttl}s" for a in sorted(set(addresses)))
    nft(f"flush set inet commerce {name}\n"
        f"add element inet commerce {name} {{ {elements} }}\n")


def clear_addresses(host):
    nft(f"flush set inet commerce {provider_set(host)}\n")


def guard_script(squid_uid, dns_uid, relay_uid):
    sets = "\n".join(f"set {name} {{ type ipv4_addr; flags timeout; }}"
                     for name in SETS.values())
    provider_rules = "\n".join(
        f"meta skuid {squid_uid} ip daddr @{name} tcp dport 443 accept"
        for name in PROVIDERS.values())
    # Dedicated network namespace only. Guard installed before either daemon.
    return f"""destroy table inet commerce
table inet commerce {{
{sets}
chain output {{ type filter hook output priority -150; policy drop;
oifname "lo" accept
ip daddr 172.30.246.0/28 ct state established,related accept
meta skuid {dns_uid} ip daddr {{ 1.1.1.1, 1.0.0.1 }} udp dport 53 accept
meta skuid {dns_uid} ip daddr {{ 1.1.1.1, 1.0.0.1 }} tcp dport 53 accept
# Provider traffic is re-authorized per packet: element expiry cuts live tunnels.
{provider_rules}
meta skuid {relay_uid} ip daddr @{MAIL_SET} tcp dport {MAIL_PORT} accept
counter drop
}}
chain input {{ type filter hook input priority -150; policy drop;
iifname "lo" accept
ct state established,related accept
ip saddr 172.30.246.3 tcp dport 8443 accept
ip saddr {MAIL_CLIENT} tcp dport {MAIL_PORT} accept
counter drop
}}
chain forward {{ type filter hook forward priority -150; policy drop; }}
}}"""


def install_guard():
    import pwd
    squid_uid = pwd.getpwnam("proxy").pw_uid
    dns_uid = pwd.getpwnam("unbound").pw_uid
    nft(guard_script(squid_uid, dns_uid, pwd.getpwnam(MAIL_USER).pw_uid))


def health(ok, ttl=0, providers=None):
    state = {"ok": ok, "until": time.time() + ttl}
    if providers is not None:
        state["providers"] = providers
    temporary = STATE.with_suffix(".tmp")
    temporary.write_text(json.dumps(state, sort_keys=True))
    temporary.replace(STATE)


def publish_health():
    """Record every provider, but aggregate readiness from the required one.

    Mercado Pago stays allowlisted and its set is still cleared when it fails;
    that failure must not block Dropi recovery or the WordPress attach.
    """
    now = time.monotonic()
    wall = time.time()
    with LOCK:
        snapshots = dict(SNAPSHOTS)
    providers = {}
    for host, (addresses, expiry) in snapshots.items():
        fresh = bool(addresses) and expiry > now
        providers[SETS[host]] = {
            "ok": fresh,
            "until": wall + (expiry - now) if fresh else 0,
        }
    addresses, expiry = snapshots.get(REQUIRED_PROVIDER, ((), 0.0))
    if addresses and expiry > now:
        health(True, expiry - now, providers=providers)
        return True
    health(False, providers=providers)
    return False


def health_ok(state):
    """CLI aggregate: required provider first, then the published top level."""
    if not isinstance(state, dict):
        return False
    providers = state.get("providers")
    if providers is not None:
        required = (providers.get(PROVIDERS[REQUIRED_PROVIDER])
                    if isinstance(providers, dict) else None)
        if not isinstance(required, dict):
            return False
        if not required.get("ok") or required.get("until", 0) <= time.time():
            return False
    return bool(state.get("ok")) and state.get("until", 0) > time.time()


def resolve_once(host):
    import dns.message
    import dns.query
    # Stateless single UDP exchange: no Resolver/nameserver state or EDNS.
    query = dns.message.make_query(host, "A", use_edns=False)
    # Truncated answers must fail closed, never be used as a partial address list.
    response = dns.query.udp(query, "127.0.0.1", port=5353, timeout=2,
                             raise_on_truncation=True)
    if response.rcode() != 0 or not response.answer:
        raise ValueError("dns unavailable")
    return response


def canonical_host(name):
    return str(name).lower().rstrip(".") + "."


def cname_targets(answer):
    import dns.rdatatype
    targets = {}
    for rrset in answer.answer:
        if rrset.rdtype != dns.rdatatype.CNAME:
            continue
        owner = canonical_host(rrset.name)
        rows = [canonical_host(row) for row in rrset]
        if len(rows) != 1 or owner in targets:
            raise ValueError("ambiguous CNAME")
        targets[owner] = rows[0]
    return targets


def a_records(answer, host):
    """Return A rows owned by the host or by its in-answer CNAME chain."""
    import dns.rdatatype
    chain = {canonical_host(host)}
    current = canonical_host(host)
    targets = cname_targets(answer)
    for _ in range(MAX_CNAME_HOPS):
        if current not in targets:
            break
        current = targets[current]
        if current in chain:
            raise ValueError("CNAME loop")
        chain.add(current)
    else:
        if current in targets:
            raise ValueError("CNAME chain too long")
    records = []
    for rrset in answer.answer:
        if rrset.rdtype != dns.rdatatype.A:
            continue
        if canonical_host(rrset.name) not in chain:
            # An owner outside the chain from the queried host is not ours.
            raise ValueError("unexpected A record owner")
        records.extend(str(row) for row in rrset)
    return tuple(records)


def answer_ttl(answer):
    # DNS chain TTL, not just final RRset; never extend a CNAME TTL.
    ttl = min(MAX_TTL, *(rr.ttl for rr in answer.answer))
    if ttl < 1:
        raise ValueError("expired DNS response")
    return ttl


def refresh_host(host):
    """Refresh one provider; a failure never touches another provider."""
    try:
        answer = resolve_once(host)
        addresses = a_records(answer, host)
        ttl = answer_ttl(answer)
        replace_addresses(host, addresses, ttl)
        with LOCK:
            SNAPSHOTS[host] = (addresses, time.monotonic() + ttl)
        print(json.dumps({"event": "dns_updated", "provider": SETS[host],
                          "count": len(addresses), "ttl": ttl}), flush=True)
        return max(.5, ttl / 2)
    except Exception as exc:
        with LOCK:
            SNAPSHOTS[host] = ((), 0.0)
        try:
            clear_addresses(host)
        except Exception:
            # Cannot prove kernel policy: terminate PID1 and namespace.
            os._exit(1)
        # Class only: never log DNS answers, upstreams or exception text.
        print(json.dumps({"event": "dns_unavailable",
                          "provider": SETS[host], "egress": "denied",
                          "reason": type(exc).__name__}), flush=True)
        return RETRY_SECONDS


def refresh():
    deadlines = {host: 0.0 for host in ALL_HOSTS}
    while True:
        now = time.monotonic()
        for host in ALL_HOSTS:
            if deadlines[host] <= now:
                deadlines[host] = time.monotonic() + refresh_host(host)
        publish_health()
        time.sleep(max(.25, min(deadlines.values()) - time.monotonic()))


def bind_dns():
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.bind(("127.0.0.1", 53))
    except BaseException:
        sock.close()
        raise
    return sock


def provider_for(name):
    name = str(name).lower()
    return name if name in SETS else None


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
            host = (provider_for(query.question[0].name)
                    if len(query.question) == 1 else None)
            with LOCK:
                addresses, expiry = SNAPSHOTS[host] if host else ((), 0.0)
            if host is None:
                reply.set_rcode(dns.rcode.REFUSED)
            elif not addresses or expiry <= time.monotonic():
                reply.set_rcode(dns.rcode.SERVFAIL)
            elif query.question[0].rdtype == dns.rdatatype.A:
                reply.answer.append(dns.rrset.from_text(
                    host, max(0, int(expiry-time.monotonic())), "IN", "A", *addresses))
            elif query.question[0].rdtype != dns.rdatatype.AAAA:
                reply.set_rcode(dns.rcode.REFUSED)
            sock.sendto(reply.to_wire(), peer)
        except Exception:
            # Malformed DNS input is not logged.
            continue


def deny_all():
    for host in ALL_HOSTS:
        clear_addresses(host)


def supervised_dns(sock):
    try:
        serve_dns(sock)
    finally:
        # A dead DNS listener must never leave a healthy-looking DNS worker.
        # Empty every provider permission before terminating; PID1 also cleans up.
        try:
            deny_all()
            health(False)
        finally:
            os._exit(1)


def dns_worker():
    import faulthandler
    faulthandler.register(signal.SIGUSR1, all_threads=True)
    # Bind synchronously before any refresh can publish a healthy snapshot.
    sock = bind_dns()
    threading.Thread(target=supervised_dns, args=(sock,), daemon=True).start()
    refresh()


def relay_peer_allowed(peer):
    return peer[0] == MAIL_CLIENT


def relay_destinations():
    """Ask the local DNS controller: only validated, unexpired A answers."""
    import dns.message
    import dns.query
    import dns.rdatatype
    query = dns.message.make_query(MAIL_HOST, "A", use_edns=False)
    response = dns.query.udp(query, "127.0.0.1", port=53, timeout=2,
                             raise_on_truncation=True)
    if response.rcode() != 0:
        raise ValueError("mail destination unavailable")
    return [str(row) for rrset in response.answer
            if rrset.rdtype == dns.rdatatype.A for row in rrset][:MAX_ADDRESSES]


def connect_upstream():
    # Destination and port are constants; the kernel set re-checks every packet.
    last = OSError("no mail destination")
    for address in relay_destinations():
        try:
            return socket.create_connection((address, MAIL_PORT), timeout=5)
        except OSError as exc:
            last = exc
    raise last


def splice(left, right):
    """Copy opaque bytes both ways until both directions end or time runs out."""
    started = time.monotonic()
    open_reads = {left: right, right: left}
    while open_reads:
        remaining = RELAY_MAX_SECONDS - (time.monotonic() - started)
        if remaining <= 0:
            return
        ready, _, _ = select.select(list(open_reads), [], [],
                                    min(RELAY_IDLE_SECONDS, remaining))
        if not ready:
            return
        for source in ready:
            sink = open_reads[source]
            data = source.recv(65536)
            if data:
                sink.sendall(data)
                continue
            del open_reads[source]
            try:
                sink.shutdown(socket.SHUT_WR)
            except OSError:
                pass


def relay_connection(client, peer, connect=connect_upstream):
    upstream = None
    try:
        if not relay_peer_allowed(peer):
            return
        upstream = connect()
        splice(client, upstream)
    except Exception as exc:
        # Class only: never log peers, destinations or mail content.
        print(json.dumps({"event": "mail_relay_closed",
                          "reason": type(exc).__name__}), flush=True)
    finally:
        for sock in (client, upstream):
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass


def relay_worker():
    import faulthandler
    import pwd
    faulthandler.register(signal.SIGUSR1, all_threads=True)
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(MAIL_BIND)
    listener.listen(MAX_RELAYS)
    # Bound as root; the nft rule for upstream traffic matches this uid only.
    user = pwd.getpwnam(MAIL_USER)
    os.setgroups([])
    os.setgid(user.pw_gid)
    os.setuid(user.pw_uid)
    slots = threading.BoundedSemaphore(MAX_RELAYS)
    while True:
        client, peer = listener.accept()
        if not slots.acquire(blocking=False):
            client.close()
            continue
        def run(client=client, peer=peer):
            try:
                relay_connection(client, peer)
            finally:
                slots.release()
        threading.Thread(target=run, daemon=True).start()


def main():
    import faulthandler
    faulthandler.register(signal.SIGUSR1, all_threads=True)
    if "--dns-worker" in sys.argv:
        dns_worker()
        return 0
    if "--mail-relay" in sys.argv:
        relay_worker()
        return 0
    if "--health" in sys.argv:
        try:
            return 0 if health_ok(json.loads(STATE.read_text())) else 1
        except (OSError, ValueError, KeyError, TypeError):
            return 1
    install_guard()
    health(False)
    children = []
    def stop(*_, exit_code=0):
        try:
            health(False)
        finally:
            try:
                deny_all()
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
    children.append(subprocess.Popen([sys.executable, __file__, "--mail-relay"]))
    children.append(subprocess.Popen(["squid", "-N", "-f", "/etc/commerce/squid.conf"]))
    while all(child.poll() is None for child in children):
        time.sleep(1)
    stop(exit_code=1)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
