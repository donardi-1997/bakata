"""CI-only synthetic HTTPS upstream on a separate internal network."""
import asyncio
import os
import ssl

async def main():
    if os.environ.get("BAKATA_CI_LIVE_UPSTREAM")!="1":
        raise ValueError("Synthetic upstream disabled")
    ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version=ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain("/lab-upstream/upstream.pem","/lab-upstream/upstream.key")
    async def handle(reader,writer):
        try:
            raw=await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"),3)
            if not raw.startswith(b"GET /integrations/products/index HTTP/") or b"dropi-integration-key:" in raw.lower():
                return
            body=b"synthetic-tls-ok"
            writer.write(b"HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Length: "+str(len(body)).encode()+b"\r\n\r\n"+body)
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
        await asyncio.sleep(120)

if __name__=="__main__":
    asyncio.run(main())
