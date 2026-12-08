"""Dedicated live proxy candidate, separate from the synthetic entrypoint.

No startup on import. The deployment must mount a reviewed ledger read-only,
use a dedicated private network, mTLS PKI per run and an independent watchdog.
No AWS deployment or provider call is performed by tests.
"""
import asyncio
from contextlib import closing
import ipaddress
import os
from pathlib import Path
import re
import sqlite3
import stat
import time

from .research_proxy import PilotProxy, HEADER_LIMIT, close
from .research_proxy_auth import authenticated_handler, server_context
from .research_egress import AUTHORITY, approved_destination


class ReservationAdmission:
    """One tunnel per authoritative reserved page; never retry a used attempt."""
    def __init__(self, ledger, run, until, *, clock=time.time):
        if not re.fullmatch(r"pilot-[A-Za-z0-9_-]{1,58}",run) or type(until) is not int or not clock()<until<=clock()+1800:
            raise ValueError("Bounded live proxy scope required")
        self.path=Path(ledger)
        self.run,self.until,self.clock=run,until,clock
        self.used=set()
        self.pages=set()

    def admit(self):
        now=int(self.clock())
        if now>=self.until or len(self.pages)>=10 or self.path.is_symlink() or not self.path.is_file():
            return False
        try:
            with closing(sqlite3.connect(self.path.as_uri()+"?mode=ro",uri=True,timeout=1)) as db:
                db.execute("PRAGMA query_only=ON")
                version=db.execute("PRAGMA user_version").fetchone()[0]
                if db.execute("PRAGMA application_id").fetchone()[0]!=0x424B4C50 or version not in (1,2):
                    return False
                first_expr="p.first" if version==2 else "1"
                rows=db.execute("""SELECT p.run,p.until,p.state,p.next_page,p.last,
                       r.state,r.attempt,r.reserved_at,"""+first_expr+"""
                    FROM pilot p JOIN pages r ON r.page=p.next_page WHERE p.slot=1""").fetchall()
            if len(rows)!=1:
                return False
            run,until,state,page,last,receipt,attempt,at,first=rows[0]
            if (run!=self.run or until!=self.until or state!="reserved" or receipt!="reserved"
                or type(page) is not int or type(last) is not int or type(first) is not int
                or not 1<=first<=page<=last<=2000 or last-first>=10
                or (version==1 and (first!=1 or last>3))
                or not isinstance(attempt,str) or not re.fullmatch(r"[0-9a-f]{32}",attempt)
                or type(at) is not int or not 0<=now-at<=45 or attempt in self.used or page in self.pages
                or page!=len(self.pages)+first):
                return False
            self.used.add(attempt)
            self.pages.add(page)
            return True
        except Exception:
            return False


class ReservedProxy:
    def __init__(self,admission,relay):
        self.admission,self.relay=admission,relay

    async def handle(self,reader,writer):
        if not self.admission.admit():
            await close(writer)
            return
        await self.relay.handle(reader,writer)


def pinned_resolver(address):
    """The trusted host supplies one reviewed public IPv4, never a hostname.

    No runtime DNS lookup and no fallback. TLS at the worker still verifies
    api.dropi.co. A changed destination requires a new reviewed pilot.
    """
    if not isinstance(address,str):
        raise ValueError("Pinned provider IPv4 required")
    approved=approved_destination("CONNECT",AUTHORITY,[address])
    if approved!=(address,):
        raise ValueError("Canonical pinned IPv4 required")

    async def resolve():
        return [address]

    return resolve


GATE=Path("/run/bakata-proxy-gate/ready")
MAX_GATE_WAIT=25


def start_gate_ready(path,run,until):
    """Only an exact, root-owned marker in a private per-run mount admits bind.

    The trusted controller publishes the marker atomically AFTER installing
    and independently verifying the proxy namespace's DNS and egress guards.
    Never reuse the marker, directory or pilot. A missing marker is closed;
    malformed, linked or unexpected content is a terminal error.
    """
    try:
        fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    except FileNotFoundError:
        return False
    with os.fdopen(fd,"rb") as f:
        s=os.fstat(f.fileno())
        if (not stat.S_ISREG(s.st_mode) or s.st_uid!=0 or s.st_gid!=0
                or s.st_nlink!=1 or stat.S_IMODE(s.st_mode)!=0o444
                or not 0<s.st_size<=128):
            raise ValueError("Invalid proxy start marker")
        raw=f.read(129)
    if raw!=f"{run} {until}\n".encode("ascii"):
        raise ValueError("Proxy start marker scope mismatch")
    return True


async def wait_start_gate(run,until):
    deadline=time.monotonic()+MAX_GATE_WAIT
    while time.time()<until and time.monotonic()<deadline:
        if start_gate_ready(GATE,run,until):
            return
        await asyncio.sleep(.1)
    raise ValueError("Proxy start authorization missing or expired")


async def main():
    # Separate, explicit live candidate; never select via fixture flags.
    if os.environ.get("BAKATA_RESEARCH_LIVE_PROXY")!="1" or "BAKATA_RESEARCH_PROXY_FIXTURE" in os.environ or "BAKATA_RESEARCH_FIXTURE" in os.environ:
        raise ValueError("Live proxy disabled")
    run=os.environ["BAKATA_PILOT_RUN"]
    until=int(os.environ["BAKATA_PILOT_UNTIL"])
    bind=ipaddress.IPv4Address(os.environ["BAKATA_LIVE_PROXY_BIND"])
    if not any(bind in ipaddress.IPv4Network(n) for n in ("10.0.0.0/8","172.16.0.0/12","192.168.0.0/16")):
        raise ValueError("Dedicated private bind required")
    admission=ReservationAdmission("/run/bakata-pilot/ledger.sqlite",run,until)
    pki=Path("/run/bakata-proxy-server")
    ctx=server_context(cert=str(pki/"server.pem"),key=str(pki/"server.key"),ca=str(pki/"ca.pem"))
    pin=(pki/"client-sha256").read_text().strip()
    resolve=pinned_resolver(os.environ.get("BAKATA_LIVE_PROVIDER_IPV4"))
    relay=PilotProxy(until=until,resolve=resolve,max_attempts=10)
    handler=authenticated_handler(ReservedProxy(admission,relay),pin)
    await wait_start_gate(run,until)
    if time.time()>=until:
        raise ValueError("Proxy start deadline expired")
    async with await asyncio.start_server(handler,str(bind),8443,ssl=ctx,
            ssl_handshake_timeout=3,ssl_shutdown_timeout=1,limit=HEADER_LIMIT,backlog=2):
        await asyncio.sleep(max(0,until-time.time()))


if __name__=="__main__":
    try:
        asyncio.run(main())
    except Exception:
        raise SystemExit("Live catalog proxy blocked or uncertain") from None
