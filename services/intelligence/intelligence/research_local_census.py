"""Synthetic-only multi-window census over the private local receipt ledger.

No provider, scheduler or connector. Explicit short-lived authorization per
window. Use a fresh ledger per census; direct receipt writes are outside this
cooperative protocol and must not be mixed with it.
"""
from datetime import datetime, timezone
import hashlib
import re

from .dropify_bridge import MAX_CATALOG_PAGE, decode
from .dropify_capture import MAX_PAGES_PER_RUN, approval, policy
from .research_local_receipts import LocalReceipts
from .research_receipts import timestamp


class LocalCensus:
    def __init__(self, receipts, census, store="7"):
        if type(receipts) is not LocalReceipts or store!="7" or not isinstance(census,str) or not re.fullmatch(r"fixture-[a-z0-9-]{1,40}",census):
            raise ValueError("Local synthetic census required")
        self.r,self.census,self.store=receipts,census,store
        self.key=receipts._key(store,"CENSUS")

    def initialize(self, *, max_page):
        if type(max_page) is not int or not 1<=max_page<=MAX_CATALOG_PAGE:
            raise ValueError("Explicit bounded page ceiling required")
        state={"census":self.census,"store":self.store,"max_page":max_page,
               "state":"open","next_page":1,"last_id":"0","last_at":0,
               "rows":0,"windows":0,"active":None}
        self.r._txn(self.r._put(self.key,None,state))
        return self.status()

    def status(self):
        state=self.r._read(self.key)
        if state is None or state.get("census")!=self.census or state.get("store")!=self.store:
            raise ValueError("Census identity mismatch")
        return state

    def start_window(self, *, last, until, now, operator, source_ref):
        timestamp(now)
        state=self.status()
        if state["state"]!="open" or state["active"] is not None:
            raise ValueError("Census blocked or active window")
        first=state["next_page"]
        if type(last) is not int or not first<=last<=min(state["max_page"],first+MAX_PAGES_PER_RUN-1):
            raise ValueError("Window must be contiguous and bounded")
        if type(until) is not int or not now<until<=now+1800:
            raise ValueError("Explicit current window authorization required")
        run=f"{self.census}-w{state['windows']+1:04d}"
        plan=policy(run,self.store,first,last,until,operator,source_ref)
        control,runkey,_=self.r._keys(plan,first)
        prior=self.r._read(control)
        if prior is not None and (prior.get("state")!="idle" or now<prior["not_before"]):
            raise ValueError("Store blocked by uncertainty or cooldown")
        newrun={"plan":plan,"state":"open","next_page":first,
                "last_id":state["last_id"],"last_at":state["last_at"]}
        # Registration and global activation are a single CAS transaction.
        self.r._txn(self.r._check(control,prior),self.r._put(runkey,None,newrun),
                    self.r._put(self.key,state,dict(state,active=plan)))
        return plan

    def _active(self):
        state=self.status()
        plan=state["active"]
        if state["state"]!="open" or plan is None:
            raise ValueError("No active census window")
        return state,plan

    def reserve(self,page,*,now):
        _,plan=self._active()
        return self.r.reserve(plan,page,now=now)

    def persist(self,page,attempt,raw,*,now):
        _,plan=self._active()
        return self.r.persist(plan,page,attempt,raw,now=now)

    def recover(self,page,attempt,*,now):
        _,plan=self._active()
        return self.r.recover(plan,page,attempt,now=now)

    def close_window(self,*,now):
        """Only adopt archived, reverified evidence. Never fetch or auto-retry."""
        timestamp(now)
        state,plan=self._active()
        controlkey,runkey,_=self.r._keys(plan,plan["first"])
        run=self.r._read(runkey)
        control=self.r._read(controlkey)
        if (run is None or run["plan"]!=plan or run["state"] not in ("window-complete","terminal-page-observed")
                or control is None or control.get("state")!="idle"):
            raise ValueError("Window not archived or requires reconciliation")
        end=run["next_page"]-1
        if not plan["first"]<=end<=plan["last"] or (run["state"]=="window-complete" and end!=plan["last"]):
            raise ValueError("Unexpected window checkpoint")
        last_id,last_at=state["last_id"],state["last_at"]
        rows=0
        checks=[]
        for page in range(plan["first"],end+1):
            _,_,key=self.r._keys(plan,page)
            receipt=self.r._read(key)
            if receipt is None or receipt.get("state")!="archived" or receipt.get("plan")!=plan or receipt.get("page")!=page:
                raise ValueError("Missing archived receipt")
            if receipt["object_key"]!=self.r._object_key(plan,page):
                raise ValueError("Unexpected evidence key")
            raw,digest,version=self.r._read_evidence(receipt["object_key"],receipt["attempt"],receipt["version_id"])
            if digest!=receipt["sha256"] or version!=receipt["version_id"]:
                raise ValueError("Evidence mismatch")
            # Reuse the same scope, chronology and cross-window ID validation.
            data,at,new_id=self.r._validate(raw,plan,page,{"last_id":last_id,"last_at":last_at},receipt,now)
            if receipt["captured_at"]!=at or receipt["rows"]!=len(data["rows"]):
                raise ValueError("Receipt metadata mismatch")
            terminal=not data["possible_next"]
            if terminal!=(page==end and run["state"]=="terminal-page-observed"):
                raise ValueError("Unexpected terminal page")
            rows+=len(data["rows"])
            last_id,last_at=new_id,at
            checks.append(self.r._check(key,receipt))
        if (run["last_id"],run["last_at"])!=(last_id,last_at):
            raise ValueError("Run checkpoint mismatch")
        following=end+1
        status=("terminal-page-observed" if run["state"]=="terminal-page-observed"
                else "page-ceiling-reached" if end==state["max_page"] else "open")
        updated=dict(state,state=status,next_page=following,last_id=last_id,last_at=last_at,
                     rows=state["rows"]+rows,windows=state["windows"]+1,active=None)
        self.r._txn(self.r._check(runkey,run),self.r._check(controlkey,control),
                    *checks,self.r._put(self.key,state,updated))
        return self.summary()

    def summary(self):
        s=self.status()
        return {"census":self.census,"state":s["state"],"unique_ids":s["rows"],
                "windows_archived":s["windows"],"pages_archived":s["next_page"]-1,
                "next_page":s["next_page"] if s["state"]=="open" else None,
                "active_window":s["active"] is not None,"last_id":s["last_id"],
                "coverage_verified":False,"provider_queries":0}
