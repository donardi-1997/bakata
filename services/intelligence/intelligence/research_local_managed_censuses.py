"""Single-store admission registry for the trusted local synthetic workspace.

Claim before creating a census ledger. A partial claim is not repaired
automatically. Only a fully reverified terminal census may release the slot.
This is a cooperative protocol, not a security boundary against the host owner.
"""
import argparse
from contextlib import closing,contextmanager
from pathlib import Path
import re
import time
import uuid

from .research_local_receipts import LocalReceipts
from .research_local_census import LocalCensus
from .research_local_history import verified_round
from .research_local_uncertainty import inspect_uncertainty
from .research_local_window_worker import authorize,binding,begin_window,run_window
from .research_receipts import timestamp
from .storage import encode

MAX_CENSUSES=100
REGISTRY="store-7-registry.sqlite"


def name_checked(name):
    if not isinstance(name,str) or not re.fullmatch(r"fixture-[a-z0-9-]{1,24}",name):
        raise ValueError("Explicit synthetic census name required")
    return name


class ManagedCensuses:
    @classmethod
    def initialize(cls,root):
        root=Path(root)
        path=LocalReceipts._path(root/REGISTRY)
        if any(root.iterdir()):
            raise ValueError("Fresh private managed workspace required")
        with closing(LocalReceipts.initialize(path)) as r:
            r._txn(r._put(r._key("7","GLOBAL"),None,{"state":"idle","not_before":0,"count":0}))
        return cls(root)

    def __init__(self,root):
        self.root=Path(root)
        self.r=LocalReceipts(self.root/REGISTRY)
        self.key=self.r._key("7","GLOBAL")
        try:
            self.status()
        except BaseException:
            self.r.close()
            raise

    def close(self):
        self.r.close()

    def status(self):
        s=self.r._read(self.key)
        if (s is None or s.get("state") not in ("idle","pending","bound")
            or type(s.get("count")) is not int or not 0<=s["count"]<=MAX_CENSUSES):
            raise ValueError("Unknown managed registry state")
        if s["state"]=="idle":
            if set(s)!={"state","not_before","count"} or type(s["not_before"]) is not int or s["not_before"]<0:
                raise ValueError("Invalid idle registry")
        else:
            expected={"state","count","census","token"}|({"device","inode"} if s["state"]=="bound" else set())
            if set(s)!=expected or not re.fullmatch(r"[0-9a-f]{32}",s["token"]):
                raise ValueError("Invalid census claim")
            name_checked(s["census"])
            if s["state"]=="bound" and any(type(s[k]) is not int or s[k]<0 for k in ("device","inode")):
                raise ValueError("Invalid ledger identity")
        return s

    def claim(self,name,*,now):
        name=name_checked(name)
        timestamp(now)
        old=self.status()
        if old["state"]!="idle" or now<old["not_before"] or old["count"]>=MAX_CENSUSES:
            raise ValueError("Global store admission blocked")
        path=self.root/(name+".sqlite")
        LocalReceipts._path(path)
        if path.exists():
            raise ValueError("Census ledger already exists")
        key=self.r._key("7","MANAGED#"+name)
        pending={"state":"pending","count":old["count"]+1,"census":name,"token":uuid.uuid4().hex}
        # Claim globally BEFORE initializing any census, not after its first call.
        self.r._txn(self.r._put(self.key,old,pending),self.r._put(key,None,pending))
        with closing(LocalReceipts.initialize(path)) as r:
            LocalCensus(r,name).initialize(max_page=3)
            r._txn(r._put(r._key("7","MANAGED-BINDING"),None,{"census":name,"token":pending["token"]}))
            info=path.stat()
        bound=dict(pending,state="bound",device=info.st_dev,inode=info.st_ino)
        self.r._txn(self.r._put(self.key,pending,bound),self.r._put(key,pending,bound))
        return {"state":"bound","census":name,"provider_queries":0}

    @contextmanager
    def active(self,name):
        name=name_checked(name)
        s=self.status()
        if s["state"]!="bound" or s["census"]!=name:
            raise ValueError("Global store admission blocked")
        if self.r._read(self.r._key("7","MANAGED#"+name))!=s:
            raise ValueError("Census registration mismatch")
        path=LocalReceipts._path(self.root/(name+".sqlite"))
        info=path.stat()
        if (info.st_dev,info.st_ino)!=(s["device"],s["inode"]):
            raise ValueError("Managed ledger identity mismatch")
        with closing(LocalReceipts(path)) as r:
            if r._read(r._key("7","MANAGED-BINDING"))!={"census":name,"token":s["token"]}:
                raise ValueError("Managed ledger binding mismatch")
            yield LocalCensus(r,name)

    def consume(self,census,authorization,*,now):
        auth=authorize(authorization,now=now)
        with self.active(auth["census"]) as active:
            if (active.status()!=census.status() or
                active.r._read(active.r._key("7","MANAGED-BINDING"))!=census.r._read(census.r._key("7","MANAGED-BINDING"))):
                raise ValueError("Managed census mismatch")
            s=self.status()
            state=active.status()
            if state["state"]!="open" or state["active"] is not None or state["next_page"]!=auth["first"]:
                raise ValueError("Window not eligible for admission")
            nonce=self.r._key("7","GLOBAL-NONCE#"+auth["nonce"])
            # One-use nonce across all censuses in this workspace.
            self.r._txn(self.r._check(self.key,s),self.r._put(nonce,None,{"census":auth["census"],"sha256":binding(auth)}))
        return auth

    def begin(self,census,authorization,*,now):
        auth=self.consume(census,authorization,now=now)
        return begin_window(census,auth,now=now)

    def run(self,name,authorization,*,clock=time.time,sleep=time.sleep):
        with self.active(name) as c:
            auth=self.consume(c,authorization,now=int(clock()))
            return run_window(c,auth,clock=clock,sleep=sleep)

    def release(self,name,*,now):
        timestamp(now)
        s=self.status()
        with self.active(name) as c:
            state,digest,_,last,rows=verified_round(c,now=now)
            if state["state"]!="terminal-page-observed":
                raise ValueError("Verified terminal census required")
            control=c.r._read(c.r._key("7","CONTROL"))
            if control is None or control["state"]!="idle":
                raise ValueError("Unresolved store control")
            if c.r.db.execute("SELECT COUNT(*) FROM evidence").fetchone()[0]!=state["next_page"]-1:
                raise ValueError("Unexpected evidence inventory")
            record=dict(s,state="released",digest=digest,rows=len(rows),released_at=now)
            idle={"state":"idle","count":s["count"],"not_before":max(now,control["not_before"],last+10)}
            self.r._txn(self.r._put(self.key,s,idle),self.r._put(self.r._key("7","MANAGED#"+name),s,record))
        return {"state":"released","census":name,"digest":digest,"products":len(rows),"provider_queries":0}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root",required=True,type=Path)
    sub=p.add_subparsers(dest="command",required=True)
    sub.add_parser("init")
    sub.add_parser("status")
    for cmd in ("claim","review","release"):
        sub.add_parser(cmd).add_argument("--census",required=True)
    run=sub.add_parser("run-window")
    run.add_argument("--census",required=True)
    for field in ("first","last","until"):
        run.add_argument("--"+field,type=int,required=True)
    run.add_argument("--operator",required=True)
    run.add_argument("--nonce",required=True)
    a=p.parse_args()
    now=int(time.time())
    with closing(ManagedCensuses.initialize(a.root) if a.command=="init" else ManagedCensuses(a.root)) as gate:
        if a.command in ("init","status"):
            s=gate.status()
            result={k:s[k] for k in ("state","count","census","not_before") if k in s}
        elif a.command=="claim": result=gate.claim(a.census,now=now)
        elif a.command=="release": result=gate.release(a.census,now=now)
        elif a.command=="review":
            with gate.active(a.census) as c: result=inspect_uncertainty(c,now=now)
        else:
            auth=dict(schema="bakata-fixture-window-v1",mode="synthetic-only",census=a.census,store="7",
                      first=a.first,last=a.last,until=a.until,operator=a.operator,nonce=a.nonce)
            result=gate.run(a.census,auth)
    print(encode(result))


if __name__=="__main__": main()
