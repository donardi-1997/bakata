"""Lab-only synthetic catalog server; no real supplier transport."""
import asyncio
import json
import os
from pathlib import Path
import sys
import time

sys.path.insert(0,"/opt/bakata")
from intelligence.research_proxy import PilotProxy, HEADER_LIMIT, close
from intelligence.research_proxy_auth import authenticated_handler, server_context

PKI=Path("/pki")

def window_pages(window):
    if window in ("","1-2"): return (1,2)
    if window=="3-3": return (3,)
    raise ValueError("Unknown synthetic window")

def page_response(page,window=""):
    if type(page) is not int or page not in window_pages(window):
        raise ValueError("Outside synthetic window")
    items=[]
    for i in range(10 if page==1 or (window=="1-2" and page==2) else 3):
        ident=1000+(page-1)*10+i
        items.append(dict(id=ident,name=f"Fixture product {ident}",sku=f"00{ident}",type="SIMPLE",
            stock=5,sale_price="7000.25",suggested_price=17000,description="opaque-canary",
            user={"name":"Fixture warehouse","email":"private-canary"}))
    return (json.dumps({"isSuccess":True,"objects":items},separators=(",",":"))+"\n").encode()

async def main():
    until=int(os.environ["BAKATA_RESEARCH_UNTIL"])
    if os.environ.get("BAKATA_RESEARCH_LOCAL_MTLS")!="1" or not time.time()<until<=time.time()+1800:
        raise ValueError("Local fixture disabled")
    ctx=server_context(cert=str(PKI/"leaf.pem"),key=str(PKI/"leaf.key"),ca=str(PKI/"ca.pem"))
    window=os.environ.get("BAKATA_RESEARCH_WINDOW","")
    pages=window_pages(window)
    served=0
    async def upstream(reader,writer):
        nonlocal served
        try:
            request=await asyncio.wait_for(reader.readuntil(b"\n"),3)
            if served>=len(pages) or time.time()>=until or request!=f"bakata-fixture-page-{pages[served]}\n".encode():
                return
            served+=1
            writer.write(page_response(pages[served-1],window))
            await asyncio.wait_for(writer.drain(),3)
        finally:
            await close(writer)
    async with await asyncio.start_server(upstream,"127.0.0.1",0,limit=64) as local:
        port=local.sockets[0].getsockname()[1]
        async def resolve(): return ["8.8.8.8"]
        async def dial(ip):
            if ip!="8.8.8.8": raise ValueError("Invalid sentinel")
            return await asyncio.open_connection("127.0.0.1",port)
        proxy=PilotProxy(until=until,resolve=resolve,dial=dial)
        handler=authenticated_handler(proxy,(PKI/"peer.txt").read_text().strip())
        async with await asyncio.start_server(handler,"172.30.254.2",8443,ssl=ctx,
                ssl_handshake_timeout=3,ssl_shutdown_timeout=1,limit=HEADER_LIMIT) as server:
            print("local-catalog-proxy-ready",flush=True)
            await asyncio.sleep(max(0,until-time.time()))

if __name__=="__main__":
    try: asyncio.run(main())
    except Exception: raise SystemExit("Local catalog proxy blocked") from None
