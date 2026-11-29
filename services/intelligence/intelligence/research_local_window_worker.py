"""Explicit, offline multi-window rehearsal with a separate synthetic worker.

Never invokes WordPress, a supplier, a URL, credentials, or arbitrary commands.
The operator supplies one short-lived authorization per window; no background
execution and no automatic retry of an ambiguous reservation.
"""
import argparse
from contextlib import closing
from datetime import datetime,timezone
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import time

from .dropify_capture import approval,PAUSE_SECONDS
from .dropify_catalog import unique
from .research_local_census import LocalCensus
from .research_local_receipts import LocalReceipts
from .research_receipts import plan_checked,timestamp
from .storage import encode

MAX_PAGE=3
MAX_WINDOW=2
MAX_AUTH_SECONDS=300
MAX_RESPONSE=32768
FIELDS={"schema","mode","census","store","first","last","until","operator","nonce"}


def authorize(value,*,now):
    timestamp(now)
    if not isinstance(value,dict) or set(value)!=FIELDS:
        raise ValueError("Exact fixture authorization required")
    if (value["schema"]!="bakata-fixture-window-v1" or value["mode"]!="synthetic-only"
        or value["store"]!="7" or not isinstance(value["census"],str)
        or not re.fullmatch(r"fixture-[a-z0-9-]{1,24}",value["census"])
        or type(value["first"]) is not int or type(value["last"]) is not int
        or not 1<=value["first"]<=value["last"]<=MAX_PAGE
        or value["last"]-value["first"]+1>MAX_WINDOW
        or type(value["until"]) is not int or not now<value["until"]<=now+MAX_AUTH_SECONDS
        or not isinstance(value["operator"],str) or not re.fullmatch(r"[a-z0-9-]{1,32}",value["operator"])
        or not isinstance(value["nonce"],str) or not re.fullmatch(r"[0-9a-f]{32}",value["nonce"])):
        raise ValueError("Invalid or expired fixture authorization")
    return dict(value)


def binding(auth):
    return hashlib.sha256(encode(auth).encode()).hexdigest()


def _request(auth,plan,receipt):
    return {"authorization":auth,"plan":plan,"receipt":receipt}


def worker(request,*,now):
    """Pure synthetic response in a separate process; no transport."""
    if not isinstance(request,dict) or set(request)!={"authorization","plan","receipt"}:
        raise ValueError("Unexpected worker request")
    auth=authorize(request["authorization"],now=now)
    plan=plan_checked(request["plan"])
    r=request["receipt"]
    if (plan["store"],plan["first"],plan["last"],plan["until"],plan["operator"],plan["source_ref"])!=(
        auth["store"],auth["first"],auth["last"],auth["until"],auth["operator"],binding(auth)):
        raise ValueError("Authorization binding mismatch")
    if not re.fullmatch(re.escape(auth["census"])+r"-w[0-9]{4}",plan["run"]):
        raise ValueError("Census identity mismatch")
    if (not isinstance(r,dict) or set(r)!={"plan","page","attempt","reserved_at","state"}
        or r["plan"]!=plan or r["state"]!="reserved" or type(r["page"]) is not int
        or not plan["first"]<=r["page"]<=plan["last"] or not isinstance(r["attempt"],str)
        or not re.fullmatch(r"[0-9a-f]{32}",r["attempt"])
        or type(r["reserved_at"]) is not int or not 0<r["reserved_at"]<=now<auth["until"]
        or now-r["reserved_at"]>20):
        raise ValueError("Invalid fixture reservation")
    page=r["page"]
    count=10 if page<MAX_PAGE else 3
    rows=[dict(external_id=str(i),sku=f"fixture-{i}",title=f"Synthetic product {i}",type="simple",
        base_price="7000.25",suggested_price="17000",simple_stock=5,categories=["Fixture"],warehouse="Fixture")
        for i in range((page-1)*10+1,(page-1)*10+1+count)]
    data={"schema":"bakata-dropify-bridge-v1","store_id":"7","page":page,"page_size":10,
        "offset":(page-1)*10,"possible_next":count==10,
        "captured_at":datetime.fromtimestamp(now,timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "approval_ref":approval(plan["run"],page),"query_sha256":hashlib.sha256(b"").hexdigest(),"rows":rows}
    return encode(data).encode()


def invoke(request,*,timeout):
    if not 0<timeout<=20:
        raise ValueError("Bounded worker timeout required")
    package=Path(__file__).resolve().parents[1]
    command=[sys.executable,"-I","-c",
        "import sys;sys.path.insert(0,sys.argv[1]);from intelligence.research_local_window_worker import child;child()",
        str(package)]
    proc=subprocess.run(command,input=encode(request).encode(),stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
        env={"PATH":"/usr/bin:/bin","LANG":"C.UTF-8"},timeout=timeout,check=False)
    if proc.returncode!=0 or not 0<len(proc.stdout)<=MAX_RESPONSE:
        raise ValueError("Fixture worker blocked; reservation requires review")
    return proc.stdout


def child():
    raw=sys.stdin.buffer.read(16385)
    if not 0<len(raw)<=16384:
        raise ValueError("Invalid worker request length")
    request=json.loads(raw,object_pairs_hook=unique)
    sys.stdout.buffer.write(worker(request,now=int(time.time())))


def begin_window(census,authorization,*,now):
    if type(census) is not LocalCensus:
        raise ValueError("Private local census required")
    auth=authorize(authorization,now=now)
    state=census.status()
    if (state["census"]!=auth["census"] or state["max_page"]!=MAX_PAGE or
        state["next_page"]!=auth["first"] or state["active"] is not None or state["state"]!="open"):
        raise ValueError("Authorization does not match next unclaimed window")
    # Refuse reuse of a nonce across different windows. The nonce is bound in
    # a separate immutable ledger record BEFORE registering a window. A crash
    # between these commits consumes the authorization, never reuses it.
    ledger=census.r
    key=ledger._key("7","WINDOW-AUTH#"+auth["nonce"])
    ledger._txn(ledger._put(key,None,{"authorization":auth,"sha256":binding(auth)}))
    plan=census.start_window(last=auth["last"],until=auth["until"],now=now,
                             operator=auth["operator"],source_ref=binding(auth))
    return auth,plan


def run_window(census,authorization,*,clock=time.time,sleep=time.sleep):
    auth,plan=begin_window(census,authorization,now=timestamp(int(clock())))
    calls=0
    for page in range(plan["first"],plan["last"]+1):
        if calls: sleep(PAUSE_SECONDS)
        now=timestamp(int(clock()))
        authorize(auth,now=now)
        receipt=census.reserve(page,now=now)
        # Reserve before invoking worker. Failure or timeout leaves durable
        # reservation; subsequent invocations never resend this page.
        remaining=auth["until"]-clock()
        raw=invoke(_request(auth,plan,receipt),timeout=min(20,remaining))
        calls+=1
        result=census.persist(page,receipt["attempt"],raw,now=timestamp(int(clock())))
        if result["state"]!="open": break
    summary=census.close_window(now=timestamp(int(clock())))
    return {"mode":"synthetic-only","worker_calls":calls,"authorization_sha256":binding(auth),
            "census":summary,"provider_queries":0,"live_authorized":False}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--db",required=True,type=Path)
    p.add_argument("--census",required=True)
    sub=p.add_subparsers(dest="command",required=True)
    sub.add_parser("init")
    sub.add_parser("status")
    sub.add_parser("review")
    run=sub.add_parser("run-window")
    for field in ("first","last","until"):
        run.add_argument("--"+field,type=int,required=True)
    run.add_argument("--operator",required=True)
    run.add_argument("--nonce",required=True)
    a=p.parse_args()
    if not re.fullmatch(r"fixture-[a-z0-9-]{1,24}",a.census):
        p.error("Explicit synthetic census name required")
    if a.command=="init":
        with closing(LocalReceipts.initialize(a.db)) as r:
            result=LocalCensus(r,a.census).initialize(max_page=MAX_PAGE)
    else:
        with closing(LocalReceipts(a.db)) as r:
            c=LocalCensus(r,a.census)
            if a.command=="status": result=c.summary()
            elif a.command=="review":
                from .research_local_uncertainty import inspect_uncertainty
                result=inspect_uncertainty(c,now=int(time.time()))
            else:
                auth={"schema":"bakata-fixture-window-v1","mode":"synthetic-only","census":a.census,
                    "store":"7","first":a.first,"last":a.last,"until":a.until,"operator":a.operator,"nonce":a.nonce}
                result=run_window(c,auth)
    print(encode(result))


if __name__=="__main__": main()
