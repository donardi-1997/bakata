"""Socket-activated, unprivileged, CDN-only image reader. No credentials or redirects."""
import http.client
import ipaddress
import re
import socket
import ssl
import sys
import time
from urllib.parse import urlsplit, unquote, quote

HOST = "d39ru7awumhhs2.cloudfront.net"
MAX_BYTES = 4 * 1024 * 1024

def path_for(url):
    p = urlsplit(url)
    if p.scheme != "https" or p.netloc != HOST or p.query or p.fragment:
        raise ValueError("not approved CDN")
    path = unquote(p.path, errors="strict")
    if not path.startswith("/") or path.startswith("//") or re.search(r"[\x00-\x1f\x7f\\?#:]", path):
        raise ValueError("unsafe path")
    parts = path[1:].split("/")
    if any(x in ("", ".", "..") for x in parts):
        raise ValueError("unsafe segment")
    canonical = "/" + "/".join(quote(x, safe="") for x in parts)
    if canonical != p.path:
        raise ValueError("noncanonical path")
    return canonical

class PinnedHTTPS(http.client.HTTPSConnection):
    def __init__(self, ip):
        super().__init__(HOST, timeout=5, context=ssl.create_default_context())
        self.ip = ip
    def connect(self):
        raw = socket.create_connection((self.ip,443),timeout=self.timeout)
        try:
            self.sock = self._context.wrap_socket(raw,server_hostname=HOST)
        except BaseException:
            raw.close()
            raise

# The worker unit is capped at 15 s (RuntimeMaxSec) and WordPress waits
# 12 s for the header: the whole failover must fit well inside both.
FETCH_SECONDS = 10

def _download(conn, path):
    conn.request("GET",path,headers={"Accept":"image/jpeg,image/png,image/webp","Accept-Encoding":"identity","User-Agent":"Bakata-Media/1.0"})
    r = conn.getresponse()
    try:
        if r.status!=200 or r.getheader("Content-Type","").split(";")[0].strip().lower() not in ("image/jpeg","image/png","image/webp") or r.getheader("Content-Encoding","identity").lower()!="identity":
            raise ValueError("not supported image")
        length=r.getheader("Content-Length")
        if length is not None and not 0<int(length)<=MAX_BYTES:
            raise ValueError("image too large")
        data=r.read(MAX_BYTES+1)
        if not 0<len(data)<=MAX_BYTES or (length is not None and len(data)!=int(length)):
            raise ValueError("invalid length")
        return data
    finally:
        # A Connection: close response is detached from the connection.
        r.close()

def fetch(url):
    path = path_for(url)
    deadline = time.monotonic() + FETCH_SECONDS
    ips = sorted({x[4][0] for x in socket.getaddrinfo(HOST,443,socket.AF_INET,socket.SOCK_STREAM)})
    if not ips or len(ips)>32 or any(not ipaddress.ip_address(x).is_global or ipaddress.ip_address(x).is_multicast for x in ips):
        raise ValueError("unsafe DNS answer")
    # Every answer was validated: a transport failure on one address must not
    # hide another. Content errors do not fail over. One bounded deadline.
    for ip in ips:
        remaining = deadline - time.monotonic()
        if remaining <= 0.2:
            break
        conn = PinnedHTTPS(ip)
        conn.timeout = max(0.2, min(5, remaining))
        try:
            return _download(conn, path)
        except (OSError, ssl.SSLError):
            # Transport only (a rejected response is not retried).
            continue
        finally:
            conn.close()
    raise ValueError("cdn unavailable")

def main():
    try:
        raw=sys.stdin.buffer.readline(2049)
        if not raw.endswith(b"\n") or len(raw)>2048:
            raise ValueError("invalid request")
        data=fetch(raw[:-1].decode("ascii"))
        sys.stdout.buffer.write(str(len(data)).encode()+b"\n"+data)
        sys.stdout.buffer.flush()
    except Exception:
        # Do not return URLs, DNS answers or exception details to WordPress.
        try:
            sys.stdout.buffer.write(b"0\n")
            sys.stdout.buffer.flush()
        except OSError:
            pass
if __name__=="__main__":
    main()
