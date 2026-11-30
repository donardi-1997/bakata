"""Only the isolated synthetic Docker rehearsal, not an AWS or WordPress client."""
import asyncio
import os
from pathlib import Path
import socket
import ssl
import sys
import time

PKI = Path("/pki")
PROXY_IP = "172.30.253.2"
HEADER = b"CONNECT api.dropi.co:443 HTTP/1.1\r\nHost: api.dropi.co:443\r\n\r\n"
EXPECTED = b"bakata-fixture-ok"


def deadline():
    until = int(os.environ["BAKATA_RESEARCH_UNTIL"])
    if not time.time() < until <= time.time()+1800:
        raise ValueError("Fixture deadline invalid")
    return until


def exact(sock, size):
    result = bytearray()
    while len(result) < size:
        part = sock.recv(size-len(result))
        if not part:
            raise ValueError("Incomplete fixture response")
        result.extend(part)
    return bytes(result)


def client_context(*, certificate):
    ctx = ssl.create_default_context(cafile=str(PKI/"ca.pem"))
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.verify_flags |= ssl.VERIFY_X509_STRICT
    if certificate:
        ctx.load_cert_chain(str(PKI/"leaf.pem"),str(PKI/"leaf.key"))
    return ctx


def connect(ctx, name):
    with socket.create_connection((PROXY_IP,8443),timeout=3) as raw:
        raw.settimeout(3)
        return ctx.wrap_socket(raw,server_hostname=name)


def reject(ctx, name):
    # TLS 1.3 can defer the missing-certificate alert until the first read.
    try:
        with connect(ctx,name) as sock:
            sock.sendall(HEADER)
            if b"200 Connection Established" in sock.recv(128):
                raise AssertionError("Unexpected tunnel authorization")
            # A clean EOF or a non-200 HTTP reply is not proof of TLS rejection.
            raise AssertionError("Expected TLS alert")
    except (ssl.SSLError, ConnectionResetError, BrokenPipeError):
        return


def probe():
    name = (PKI/"peer.txt").read_text().strip()
    if not name.startswith("proxy.fixture-") or not name.endswith(".invalid"):
        raise ValueError("Synthetic SAN required")
    until=deadline()
    valid = client_context(certificate=True)
    # Startup only: wait for a completed mTLS handshake, never retry an actual
    # CONNECT request. A raw TCP socket can succeed while asyncio is still
    # constructing the TLS listener.
    ready_by=min(until,time.time()+15)
    while True:
        try:
            with connect(valid,name):
                break
        except (OSError,ssl.SSLError):
            if time.time()>=ready_by:
                raise
            time.sleep(.2)
    reject(valid, "wrong.fixture.invalid")
    reject(client_context(certificate=False),name)
    if time.time()>=until:
        raise ValueError("Fixture expired")
    with connect(valid,name) as sock:
        sock.sendall(HEADER)
        reply = b""
        while not reply.endswith(b"\r\n\r\n"):
            if len(reply)>=2048:
                raise ValueError("Oversized fixture header")
            reply += exact(sock,1)
        if reply != b"HTTP/1.1 200 Connection Established\r\n\r\n":
            raise ValueError("CONNECT rejected")
        sock.sendall(b"bakata-fixture-probe")
        if exact(sock,len(EXPECTED)) != EXPECTED:
            raise ValueError("Unexpected synthetic response")
    print("fixture-mtls-probe-ok",flush=True)


def proxy():
    deadline()
    # -I ignores current directory/PYTHONPATH. Import only image-baked code.
    sys.path.insert(0,"/opt/bakata")
    from intelligence.research_proxy import main
    os.environ.update({
        "BAKATA_RESEARCH_PROXY_ENABLED":"1",
        "BAKATA_RESEARCH_PROXY_FIXTURE":"1",
        "BAKATA_PROXY_CERT_FILE":str(PKI/"leaf.pem"),
        "BAKATA_PROXY_KEY_FILE":str(PKI/"leaf.key"),
        "BAKATA_PROXY_CA_FILE":str(PKI/"ca.pem"),
        "BAKATA_PROXY_CLIENT_SHA256":(PKI/"peer.txt").read_text().strip(),
    })
    asyncio.run(main())


if __name__=="__main__":
    try:
        if sys.argv[1:]==["proxy"]:
            proxy()
        elif sys.argv[1:]==["probe"]:
            probe()
        else:
            raise ValueError("Unknown fixture role")
    except Exception as exc:
        # The class is sufficient for diagnosing disposable-lab startup
        # failures; never render an exception message, path, certificate or key.
        raise SystemExit("Synthetic lab peer failed: "+type(exc).__name__) from None
