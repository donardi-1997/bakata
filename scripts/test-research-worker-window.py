"""Hosted CI-only WordPress mTLS multi-window coordinator. No AWS or live calls."""
from contextlib import closing
import json
import os
from pathlib import Path
import sys
import time

from intelligence.dropify_capture import durable,read_record,PAUSE_SECONDS
from intelligence.dropify_catalog import MAX_BYTES,unique
from intelligence.research_worker import wait_file
from intelligence.research_local_receipts import LocalReceipts
from intelligence.research_local_census import LocalCensus
from intelligence.research_local_history import LocalHistory
from intelligence.research_local_window_worker import begin_window,authorize,binding
from intelligence.storage import encode
from intelligence.research_local_uncertainty import inspect_uncertainty
from intelligence.research_local_managed_censuses import ManagedCensuses

NAME="fixture-multi"
CRASH_EXIT=83
MISSING_EXIT=84


def require(condition,message):
    if not condition: raise ValueError(message)


def capture(ledger,run,until,window,nonce,exchange,*,crash=False,missing=False):
    require(not (crash or missing) or window=="3-3","Crash injection restricted to final window")
    first,last=(1,2) if window=="1-2" else (3,3)
    path=Path(exchange)
    LocalReceipts._path(path/"ready.json")
    require(path.resolve()!=ledger.parent.resolve() and path.resolve() not in ledger.resolve().parents
            and ledger.parent.resolve() not in path.resolve().parents,"Evidence outside exchange required")
    deadline=min(time.time()+180,until)
    ready=wait_file(path/"ready.json",deadline)
    require(json.loads(read_record(ready,4096),object_pairs_hook=unique)=={"run":run,"store":"7"},"Unexpected worker identity")
    durable(path/"coordinator.json",encode({"run":run}).encode())
    require(not any(path.glob("request-*")) and not any(path.glob("response-*")) and not any(path.glob("claim-*")),"Nonempty exchange")
    with closing(ManagedCensuses.initialize(ledger.parent) if first==1 else ManagedCensuses(ledger.parent)) as gate:
        if first==1: gate.claim(NAME,now=int(time.time()))
        with gate.active(NAME) as c:
            capture_active(c,gate,run,until,first,last,nonce,path,deadline,crash,missing)


def capture_active(c,gate,run,until,first,last,nonce,path,deadline,crash,missing):
        r=c.r
        authorization=dict(schema="bakata-fixture-window-v1",mode="synthetic-only",census=NAME,store="7",
                           first=first,last=last,until=until,operator="ci",nonce=nonce)
        auth,plan=gate.begin(c,authorization,now=int(time.time()))
        require(plan["run"]==run,"Unexpected run identity")
        for page in range(first,last+1):
            if page>first: time.sleep(PAUSE_SECONDS)
            require(time.time()<deadline,"Window deadline")
            now=int(time.time())
            authorize(auth,now=now)
            receipt=c.reserve(page,now=now)
            request={"run":run,"store":"7","page":page,"attempt":receipt["attempt"],"reserved_at":receipt["reserved_at"],"until":until}
            durable(path/f"request-{page:04d}.json",encode(request).encode())
            response=wait_file(path/f"response-{page:04d}.json",min(deadline,time.time()+45))
            raw=read_record(response,MAX_BYTES)
            require(b"canary" not in raw,"Unexpected sensitive fixture field")
            if crash or missing:
                # Prove the authenticated worker completed exactly one page
                # before injecting the coordinator fault. No retry or new IPC.
                done=wait_file(path/"done.json",deadline)
                marker=wait_file(path/"mtls-pages.json",deadline)
                require(json.loads(read_record(done,4096),object_pairs_hook=unique)=={"run":run,"calls":1},"Unexpected crash fixture completion")
                require(json.loads(read_record(marker,4096),object_pairs_hook=unique)=={"pages":1},"Missing crash fixture mTLS marker")
                require(all(b"canary" not in f.read_bytes() for f in path.glob("*.json")),"Unexpected credential in IPC")
                if missing:
                    # Response exists only in the disposable exchange.
                    os._exit(MISSING_EXIT)
                def crash_after_evidence(plan_arg,page_arg,*args):
                    if plan_arg!=plan or page_arg!=3:
                        raise ValueError("Unexpected crash scope")
                    # LocalReceipts.persist calls _finish only after durable
                    # evidence commit and exact readback.
                    os._exit(CRASH_EXIT)
                r._finish=crash_after_evidence
            result=c.persist(page,receipt["attempt"],raw,now=int(time.time()))
            require(not crash,"Expected coordinator crash did not occur")
            require(result["rows"]==(3 if page==3 else 10),"Unexpected fixture count")
        done=wait_file(path/"done.json",deadline)
        require(json.loads(read_record(done,4096),object_pairs_hook=unique)=={"run":run,"calls":last-first+1},"Unexpected completion")
        marker=wait_file(path/"mtls-pages.json",deadline)
        require(json.loads(read_record(marker,4096),object_pairs_hook=unique)=={"pages":last-first+1},"Missing mTLS completion marker")
        require(all(b"canary" not in f.read_bytes() for f in path.glob("*.json")),"Unexpected credential in IPC")
        summary=c.close_window(now=int(time.time()))
        require(summary["unique_ids"]==(20 if first==1 else 23),"Unexpected census cardinality")
        print(encode(summary),flush=True)


def recover(ledger,window,nonce,run):
    """Separate post-stop process. Does not accept exchange or transport."""
    require(window=="3-3","Final window recovery only")
    with closing(LocalReceipts(ledger)) as r:
        c=LocalCensus(r,NAME)
        state=c.status()
        require(state["state"]=="open" and state["windows"]==1 and state["rows"]==20
                and state["next_page"]==3 and state["active"] is not None,"Unexpected interrupted census")
        plan=state["active"]
        auth=r._read(r._key("7","WINDOW-AUTH#"+nonce))
        require(auth is not None and plan["run"]==run and auth["sha256"]==binding(auth["authorization"])==plan["source_ref"],
                "Recovery authorization mismatch")
        old=r.status(plan,3)
        require(old["requires_reconciliation"] and old["run"]["next_page"]==3
                and old["page"]["state"]=="reserved","Expected durable unresolved reservation")
        attempt=old["page"]["attempt"]
        key=r._object_key(plan,3)
        raw,sha,version=r._read_evidence(key,attempt)
        before=r.db.execute("SELECT key,attempt,version,sha FROM evidence ORDER BY key").fetchall()
        require(len(before)==3 and b"canary" not in raw,"Unexpected saved evidence")
        # Even with saved evidence, an ambiguous reservation cannot be sent again.
        try:
            c.reserve(3,now=int(time.time()))
        except ValueError:
            pass
        else:
            raise ValueError("Ambiguous page was reserved twice")
        result=c.recover(3,attempt,now=int(time.time()))
        require(result["state"]=="terminal-page-observed" and result["rows"]==3
                and result["sha256"]==sha and result["version_id"]==version and result["provider_queries"]==0,
                "Recovered evidence identity mismatch")
        require(r._read_evidence(key,attempt,version)==(raw,sha,version)
                and r.db.execute("SELECT key,attempt,version,sha FROM evidence ORDER BY key").fetchall()==before,
                "Recovery changed evidence")
        summary=c.close_window(now=int(time.time()))
        require(summary["state"]=="terminal-page-observed" and summary["windows_archived"]==2
                and summary["unique_ids"]==23 and summary["provider_queries"]==0,"Recovery checkpoint mismatch")
        for action in (lambda:c.recover(3,attempt,now=int(time.time())),
                       lambda:c.reserve(3,now=int(time.time())),
                       lambda:c.close_window(now=int(time.time()))):
            try:
                action()
            except ValueError:
                pass
            else:
                raise ValueError("Closed census accepted repeated operation")
    print("Recovered final window without connector or IPC: exact saved hash/version, 23 IDs, provider_queries=0",flush=True)
    verify(ledger,window,nonce,run)


def blocked(ledger,window,nonce,run):
    """Verify missing evidence remains blocked, including after simulated expiry."""
    require(window=="3-3","Final window only")
    with closing(LocalReceipts(ledger)) as r:
        c=LocalCensus(r,NAME)
        state=c.status()
        require(state["rows"]==20 and state["windows"]==1 and state["active"] is not None
                and state["state"]=="open","Unexpected blocked checkpoint")
        plan=state["active"]
        auth=r._read(r._key("7","WINDOW-AUTH#"+nonce))
        require(auth is not None and plan["run"]==run and binding(auth["authorization"])==auth["sha256"]==plan["source_ref"],
                "Uncertain authorization mismatch")
        receipt=r.status(plan,3)["page"]
        require(receipt["state"]=="reserved","Missing ambiguous reservation")
        attempt=receipt["attempt"]
        before=r.db.execute("SELECT * FROM ledger ORDER BY pk,sk").fetchall()
        evidence=r.db.execute("SELECT key,attempt,version,sha FROM evidence ORDER BY key").fetchall()
        require(len(evidence)==2,"Unexpected evidence count")
        with closing(LocalHistory.initialize(ledger.parent/"history.sqlite")) as h:
            for now in (int(time.time()),max(int(time.time()),plan["until"]+1)):
                review=inspect_uncertainty(c,now=now)
                require(review["disposition"]=="blocked-no-evidence" and review["page"]==3
                        and review["committed_products"]==20 and not review["evidence_verified"]
                        and not review["import_allowed"] and not review["automatic_retry"],
                        "Incorrect uncertainty diagnosis")
                fresh=dict(auth["authorization"],nonce="f"*32,until=now+120)
                for action in (lambda:c.reserve(3,now=now),
                               lambda:c.recover(3,attempt,now=now),
                               lambda:c.close_window(now=now),
                               lambda:begin_window(c,fresh,now=now),
                               lambda:h.import_census(c,now=now)):
                    try:
                        action()
                    except ValueError:
                        pass
                    else:
                        raise ValueError("Uncertain census accepted unsafe operation")
                require(r.db.execute("SELECT * FROM ledger ORDER BY pk,sk").fetchall()==before
                        and r.db.execute("SELECT key,attempt,version,sha FROM evidence ORDER BY key").fetchall()==evidence,
                        "Blocked operations changed durable state")
                require(all(h.db.execute("SELECT COUNT(*) FROM "+table).fetchone()[0]==0
                            for table in ("rounds","products","events")),"Partial census imported")
            require(review["authorization_expired"],"Expired authorization not tested")
    with closing(ManagedCensuses(ledger.parent)) as gate:
        for action in (lambda:gate.claim("fixture-alternate",now=int(time.time())+600),
                       lambda:gate.release(NAME,now=int(time.time())+600)):
            try:
                action()
            except ValueError:
                pass
            else:
                raise ValueError("Global admission bypassed uncertainty")
        require(not (ledger.parent/"fixture-alternate.sqlite").exists(),"Alternate ledger created")
        with gate.active(NAME) as c:
            require(inspect_uncertainty(c,now=int(time.time()))["disposition"]=="blocked-no-evidence",
                    "Reopening lost uncertainty")
    print("Missing evidence remains blocked: 20 committed IDs, 2 evidences, no retry/import even after expiry",flush=True)


def verify(ledger,window,nonce,run):
    with closing(LocalReceipts(ledger)) as r:
        c=LocalCensus(r,NAME)
        summary=c.summary()
        require(summary["windows_archived"]==(1 if window=="1-2" else 2),"Wrong checkpoint")
        require(summary["unique_ids"]==(20 if window=="1-2" else 23),"Wrong cardinality")
        auth=r._read(r._key("7","WINDOW-AUTH#"+nonce))
        plan=r._read(r._key("7","RUN#"+run))["plan"]
        require(auth["sha256"]==binding(auth["authorization"])==plan["source_ref"],"Missing authorization binding")
        require(r.db.execute("SELECT COUNT(*) FROM evidence").fetchone()[0]==(2 if window=="1-2" else 3),"Wrong evidence count")
        if window=="3-3":
            with closing(LocalHistory.initialize(ledger.parent/"history.sqlite")) as h:
                result=h.import_census(c,now=int(time.time()))
                require(result["new"]==23 and result["provider_queries"]==0,"History import mismatch")
                require(h.import_census(c,now=int(time.time()))==result,"History replay changed summary")
                require(h.db.execute("SELECT COUNT(*) FROM rounds").fetchone()[0]==1
                        and h.db.execute("SELECT COUNT(*) FROM events").fetchone()[0]==23,"Duplicate history events")
                ids=[int(x[0]) for x in h.db.execute("SELECT id FROM products ORDER BY id")]
                require(ids==list(range(1000,1023)),"Global identity mismatch")
            require(summary["state"]=="terminal-page-observed","Missing terminal checkpoint")
        print("Verified independent window checkpoint:",window,"provider_queries=0",flush=True)
    if window=="3-3":
        with closing(ManagedCensuses(ledger.parent)) as gate:
            require(gate.release(NAME,now=int(time.time()))["products"]==23,"Global release failed")


def main():
    require(os.environ.get("GITHUB_ACTIONS")=="true" and os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted"
            and (os.getuid(),os.getgid())==(33,33),"Hosted CI identity required")
    mode,ledger,run,until,window,nonce,*extra=sys.argv[1:]
    require(window in ("1-2","3-3") and run==NAME+("-w0001" if window=="1-2" else "-w0002"),"Fixed fixture range required")
    if mode in ("capture","crash","missing") and len(extra)==1:
        capture(Path(ledger),run,int(until),window,nonce,extra[0],crash=mode=="crash",missing=mode=="missing")
    elif mode=="blocked" and not extra: blocked(Path(ledger),window,nonce,run)
    elif mode=="recover" and not extra: recover(Path(ledger),window,nonce,run)
    elif mode=="verify" and not extra: verify(Path(ledger),window,nonce,run)
    else: raise ValueError("Invalid operation")

if __name__=="__main__": main()
