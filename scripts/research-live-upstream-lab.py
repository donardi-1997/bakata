"""CI-only synthetic HTTPS upstream on a separate internal network."""
import asyncio
import json
import os
import ssl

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
    if os.environ.get("BAKATA_CI_LIVE_UPSTREAM")!="1":
        raise ValueError("Synthetic upstream disabled")
    require_closed_routes()
    ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version=ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain("/lab-upstream/upstream.pem","/lab-upstream/upstream.key")
    next_offset=0
    async def handle(reader,writer):
        nonlocal next_offset
        try:
            raw=await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"),3)
            lines=raw.decode("ascii").split("\r\n")
            headers={}
            for line in lines[1:]:
                if not line:continue
                name,value=line.split(":",1)
                name=name.lower()
                if name in headers:return
                headers[name]=value.strip()
            if lines[0].startswith("GET /integrations/products/index HTTP/") and "dropi-integration-key" not in headers:
                body=b"synthetic-tls-ok"
            elif lines[0].startswith("POST /integrations/products/index HTTP/"):
                if headers.get("dropi-integration-key")!="ci-only-token-canary" or headers.get("content-type")!="application/json;charset=UTF-8":
                    return
                size=int(headers.get("content-length","0"))
                if not 0<size<=1024:return
                data=json.loads(await asyncio.wait_for(reader.readexactly(size),3))
                expected={"startData":next_offset,"pageSize":10,"order_type":"asc","order_by":"id",
                    "keywords":"","active":True,"no_count":True,"integration":True,"get_stock":False}
                if next_offset not in (0,10,20) or data!=expected:
                    print("Synthetic POST rejected: offset or body",flush=True)
                    return
                offset=next_offset
                next_offset+=10
                print("Synthetic POST accepted: offset="+str(offset),flush=True)
                items=[{"id":1000+offset+i,"name":"Synthetic product "+str(1000+i),"sku":"00"+str(1000+i),
                    "type":"SIMPLE","stock":5,"sale_price":"7000.25","suggested_price":17000,
                    "description":"opaque-canary","user":{"name":"Synthetic warehouse","email":"private-canary"}}
                    for i in range(3 if offset==20 else 10)]
                body=json.dumps({"isSuccess":True,"objects":items},separators=(",",":")).encode()
            else:
                return
            writer.write(b"HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Type: application/json\r\nContent-Length: "+str(len(body)).encode()+b"\r\n\r\n"+body)
            await writer.drain()
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass
    async with await asyncio.start_server(handle,"0.0.0.0",9443,ssl=ctx,
            limit=4096,ssl_handshake_timeout=3,ssl_shutdown_timeout=1):
        print("synthetic-upstream-ready",flush=True)
        await asyncio.sleep(300)

if __name__=="__main__":
    asyncio.run(main())
