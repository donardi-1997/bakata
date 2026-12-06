"""Explicit one-shot scheduling of verified, already captured synthetic censuses.

No network, provider, timer, background thread or capture invocation. A private
dedicated scheduler ledger, history database and per-slot census files live in
one trusted local directory. A claim is durable before the import side effect.
"""
import argparse
from contextlib import closing, contextmanager
import json
from pathlib import Path
import re
import time

from .research_local_census import LocalCensus
from .research_local_history import LocalHistory, verified_round
from .research_local_receipts import LocalReceipts
from .research_receipts import timestamp

MIN_INTERVAL=21600
MAX_INTERVAL=86400
MAX_RUNS=4
GRACE=300
MAX_RUNTIME=120
KEY="SCHEDULE"
STORE="7"


class LocalSchedule:
    def __init__(self,root):
        self.root=Path(root)
        self.ledger=LocalReceipts(self.root/"schedule.sqlite")
        self.key=self.ledger._key(STORE,KEY)
        try:
            self.status()
        except BaseException:
            self.close()
            raise

    @classmethod
    def initialize(cls,root,*,name,first_due,interval,runs,until,now):
        timestamp(now)
        timestamp(first_due)
        timestamp(until)
        if (not isinstance(name,str) or not re.fullmatch(r"fixture-[a-z0-9-]{1,24}",name)
                or type(interval) is not int or not MIN_INTERVAL<=interval<=MAX_INTERVAL
                or type(runs) is not int or not 1<=runs<=MAX_RUNS
                or not now<=first_due<=now+MAX_INTERVAL
                or not first_due+(runs-1)*interval+MAX_RUNTIME<=until<=now+7*86400):
            raise ValueError("Explicit bounded schedule required")
        root=Path(root)
        # Initialize once, never adopt an unrelated history or recreate a lost ledger.
        LocalReceipts._path(root/"schedule.sqlite")
        if any(root.iterdir()):
            raise ValueError("Fresh private schedule directory required")
        with closing(LocalHistory.initialize(root/"history.sqlite")), closing(LocalReceipts.initialize(root/"schedule.sqlite")) as r:
            state={"name":name,"interval":interval,"until":until,"runs":runs,"slot":1,
                   "due":first_due,"state":"ready","claim":None,"last":None}
            r._txn(r._put(r._key(STORE,KEY),None,state))
        return cls(root)

    def close(self):
        self.ledger.close()

    def status(self):
        s=self.ledger._read(self.key)
        if s is None or s.get("state") not in ("ready","claimed","complete","expired","review"):
            raise ValueError("Missing or invalid scheduler state")
        return s

    def _event(self,slot,phase):
        return self.ledger._key(STORE,f"SCHEDULE#{slot:04d}#{phase}")

    def events(self):
        result=[]
        s=self.status()
        for slot in range(1,s["runs"]+1):
            for phase in ("claim","finish"):
                event=self.ledger._read(self._event(slot,phase))
                if event is not None:
                    result.append(event)
        return result

    def _name(self,s):
        return f"{s['name']}-r{s['slot']:04d}"

    def _finish(self,s,*,now,summary,reconciled=False):
        timestamp(now)
        claim=s["claim"]
        if s["state"]!="claimed" or now<claim["started"]:
            raise ValueError("No matching active claim")
        if summary.get("census")!=claim["census"] or summary.get("provider_queries")!=0:
            raise ValueError("Unexpected history result")
        # Late import is durable evidence, but does not authorize another run.
        on_time=now<claim["deadline"] and now<s["until"]
        next_due=s["due"]+s["interval"]
        status=("review" if not on_time else "complete" if s["slot"]==s["runs"]
                else "expired" if next_due+MAX_RUNTIME>s["until"] else "ready")
        event={"slot":s["slot"],"phase":"finish","census":claim["census"],
               "digest":claim["digest"],"at":now,"reconciled":reconciled,
               "on_time":on_time,"summary":summary}
        updated=dict(s,state=status,slot=s["slot"]+1 if status=="ready" else s["slot"],
                     due=next_due if status=="ready" else s["due"],claim=None,last=event)
        self.ledger._txn(self.ledger._put(self._event(s["slot"],"finish"),None,event),
                         self.ledger._put(self.key,s,updated))
        return self.status()

    @contextmanager
    def _census_input(self,name,managed):
        if managed is None:
            with closing(LocalReceipts(self.root/(name+".sqlite"))) as r:
                yield LocalCensus(r,name)
        else:
            from .research_local_managed_censuses import ManagedCensuses
            if type(managed) is not ManagedCensuses:
                raise ValueError("Managed synthetic registry required")
            with managed.active(name) as census:
                if census.status()["state"]!="terminal-page-observed":
                    raise ValueError("Verified terminal managed census required")
                yield census

    def tick(self,*,clock=time.time,managed=None):
        now=timestamp(int(clock()))
        s=self.status()
        if s["state"]!="ready":
            return s
        if now<s["due"]:
            return s
        if now>=s["until"] or now>=s["due"]+GRACE or now+MAX_RUNTIME>s["until"]:
            self.ledger._txn(self.ledger._put(self.key,s,dict(s,state="expired")))
            return self.status()
        name=self._name(s)
        path=self.root/(name+".sqlite")
        # Missing input does not authorize a capture; remain ready within grace.
        if managed is None and not path.exists() and not path.is_symlink():
            return s
        with self._census_input(name,managed) as census, closing(LocalHistory(self.root/"history.sqlite")) as history:
            verified=verified_round(census,now=now)
            _,digest,first,last,_=verified
            if first<s["due"] or last>now:
                raise ValueError("Census must belong to this slot, not stale evidence")
            started=timestamp(int(clock()))
            if started<now or started>=s["due"]+GRACE or started+MAX_RUNTIME>s["until"]:
                raise ValueError("Slot expired during evidence verification")
            claim={"slot":s["slot"],"phase":"claim","census":name,"digest":digest,
                   "started":started,"deadline":started+MAX_RUNTIME}
            claimed=dict(s,state="claimed",claim=claim)
            self.ledger._txn(self.ledger._put(self._event(s["slot"],"claim"),None,claim),
                             self.ledger._put(self.key,s,claimed))
            # The immutable verified material is passed directly to the same
            # comparison core; no second fetch or change of input identity.
            if int(clock())>=claim["deadline"]:
                raise ValueError("Claim expired before import")
            summary=history._apply_round(*verified)
            return self._finish(claimed,now=timestamp(int(clock())),summary=summary)

    def reconcile(self,*,now):
        """Adopt an already committed exact history result, never retry import."""
        timestamp(now)
        s=self.status()
        if s["state"]!="claimed":
            raise ValueError("No interrupted claim")
        claim=s["claim"]
        with closing(LocalHistory(self.root/"history.sqlite")) as h:
            row=h.db.execute("SELECT digest,summary FROM rounds WHERE census=?",(claim["census"],)).fetchone()
            if row is None or row[0]!=claim["digest"]:
                raise ValueError("No matching committed history; claim remains blocked")
            summary=json.loads(row[1])
        return self._finish(s,now=now,summary=summary,reconciled=True)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root",type=Path,required=True)
    sub=parser.add_subparsers(dest="command",required=True)
    init=sub.add_parser("init")
    init.add_argument("--name",required=True)
    for field in ("first-due","interval","runs","until"):
        init.add_argument("--"+field,type=int,required=True)
    for name in ("status","tick","reconcile"):
        sub.add_parser(name)
    args=parser.parse_args()
    now=int(time.time())
    if args.command=="init":
        schedule=LocalSchedule.initialize(args.root,name=args.name,first_due=args.first_due,
            interval=args.interval,runs=args.runs,until=args.until,now=now)
    else:
        schedule=LocalSchedule(args.root)
    with closing(schedule):
        if args.command=="tick": result=schedule.tick()
        elif args.command=="reconcile": result=schedule.reconcile(now=now)
        else: result={"schedule":schedule.status(),"events":schedule.events()}
        print(json.dumps(result,sort_keys=True))


if __name__=="__main__":
    main()
