"""CI-only TLS-within-TLS upstream. No provider DNS or numeric public dial."""
import asyncio
import os
from pathlib import Path
import ssl
import sys
sys.path.insert(0,"/opt/bakata")
from intelligence.research_proxy import PilotProxy,HEADER_LIMIT,close
from intelligence.research_proxy_auth import authenticated_handler,server_context
from intelligence.research_live_proxy import ReservationAdmission,ReservedProxy


async def main():
    if os.environ.get("BAKATA_CI_LIVE_PROXY_LAB")!="1":
        raise ValueError("Synthetic lab required")
    until=int(os.environ["BAKATA_PILOT_UNTIL"])
    pki=Path("/run/bakata-proxy-server")
    local=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    local.minimum_version=ssl.TLSVersion.TLSv1_2
    local.load_cert_chain("/lab-upstream/upstream.pem","/lab-upstream/upstream.key")
    async def upstream(reader,writer):
        try:
            raw=await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"),3)
            if not raw.startswith(b"GET /integrations/products/index HTTP/") or b"dropi-integration-key:" in raw.lower():
                return
            body=b"synthetic-tls-ok"
            writer.write(b"HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Length: "+str(len(body)).encode()+b"\r\n\r\n"+body)
            await writer.drain()
        finally:
            await close(writer)
    async with await asyncio.start_server(upstream,"127.0.0.1",0,ssl=local,limit=4096) as server:
        port=server.sockets[0].getsockname()[1]
        async def resolve():return ["8.8.8.8"]
        async def dial(ip):
            if ip!="8.8.8.8":raise ValueError("Synthetic sentinel only")
            return await asyncio.open_connection("127.0.0.1",port)
        relay=PilotProxy(until=until,resolve=resolve,dial=dial)
        admission=ReservationAdmission("/run/bakata-pilot/ledger.sqlite","pilot-ci-tls",until)
        ctx=server_context(cert=str(pki/"server.pem"),key=str(pki/"server.key"),ca=str(pki/"ca.pem"))
        handler=authenticated_handler(ReservedProxy(admission,relay),(pki/"client-sha256").read_text().strip())
        async with await asyncio.start_server(handler,"0.0.0.0",8443,ssl=ctx,limit=HEADER_LIMIT,backlog=2,
                ssl_handshake_timeout=3,ssl_shutdown_timeout=1):
            print("synthetic-nested-tls-ready",flush=True)
            await asyncio.sleep(90)
if __name__=="__main__":asyncio.run(main())
