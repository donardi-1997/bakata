"""CI-only two-network TLS relay. No real provider DNS or public dial."""
import asyncio
import ipaddress
import os
from pathlib import Path
import socket
import sys
sys.path.insert(0,"/opt/bakata")
from intelligence.research_proxy import PilotProxy,HEADER_LIMIT
from intelligence.research_proxy_auth import authenticated_handler,server_context
from intelligence.research_live_proxy import ReservationAdmission,ReservedProxy


def require_closed_routes():
    with open("/proc/net/route") as f:
        if any(len(row)>1 and row[1]=="00000000" for row in
               (line.split() for line in f)):
            raise ValueError("Unexpected IPv4 default route")
    try:
        with open("/proc/net/ipv6_route") as f:
            if any(len(row)>=10 and row[0]=="0"*32 and row[1]=="00" and row[9]!="lo"
                   for row in (line.split() for line in f)):
                raise ValueError("Unexpected IPv6 default route")
    except FileNotFoundError:
        pass


async def main():
    if os.environ.get("BAKATA_CI_LIVE_PROXY_LAB")!="1":
        raise ValueError("Synthetic lab required")
    require_closed_routes()
    until=int(os.environ["BAKATA_PILOT_UNTIL"])
    private=ipaddress.IPv4Address(os.environ["BAKATA_CI_PRIVATE_IP"])
    upstream=ipaddress.IPv4Address(os.environ["BAKATA_CI_UPSTREAM_IP"])
    if (not private.is_private or not upstream.is_private or private==upstream
            or private.is_loopback or upstream.is_loopback):
        raise ValueError("Synthetic private endpoints required")
    pki=Path("/run/bakata-proxy-server")
    async def resolve():
        # Only a synthetic Docker alias is resolved. The public-looking
        # sentinel is passed to PilotProxy's IP policy but never dialed.
        records=await asyncio.get_running_loop().getaddrinfo(
            "upstream.research.invalid",9443,family=socket.AF_INET,type=socket.SOCK_STREAM)
        if {r[4][0] for r in records}!={str(upstream)}:
            raise ValueError("Synthetic upstream DNS mismatch")
        return ["8.8.8.8"]
    async def dial(ip):
        if ip!="8.8.8.8":
            raise ValueError("Synthetic sentinel only")
        return await asyncio.open_connection(str(upstream),9443)
    relay=PilotProxy(until=until,resolve=resolve,dial=dial)
    run=os.environ.get("BAKATA_CI_LAB_RUN","pilot-ci-tls")
    if run not in ("pilot-ci-tls","pilot-ci-capture"):
        raise ValueError("Synthetic run required")
    admission=ReservationAdmission("/run/bakata-pilot/ledger.sqlite",run,until)
    ctx=server_context(cert=str(pki/"server.pem"),key=str(pki/"server.key"),ca=str(pki/"ca.pem"))
    handler=authenticated_handler(ReservedProxy(admission,relay),(pki/"client-sha256").read_text().strip())
    async with await asyncio.start_server(handler,str(private),8443,ssl=ctx,limit=HEADER_LIMIT,
            backlog=2,ssl_handshake_timeout=3,ssl_shutdown_timeout=1):
        print("synthetic-nested-tls-ready",flush=True)
        await asyncio.sleep(180)

if __name__=="__main__":asyncio.run(main())
