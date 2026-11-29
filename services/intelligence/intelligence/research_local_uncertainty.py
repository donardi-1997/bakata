"""Inspect synthetic census uncertainty without recovering or releasing a lock."""
from .research_local_census import LocalCensus
from .research_receipts import plan_checked,timestamp


def inspect_uncertainty(census,*,now):
    timestamp(now)
    if type(census) is not LocalCensus:
        raise ValueError("Private local census required")
    r=census.r
    with r._transaction():
        state=census.status()
        plan=state["active"]
        result={"schema":"bakata-fixture-uncertainty-v1","census":state["census"],
                "committed_products":state["rows"],"committed_windows":state["windows"],
                "as_of":now,"provider_queries":0,"live_authorized":False,
                "coverage_verified":False,"automatic_retry":False,"import_allowed":False}
        if plan is None:
            return dict(result,disposition="no-active-window",page=None,
                        authorization_expired=None,import_allowed=state["state"] in ("terminal-page-observed","page-ceiling-reached"))
        plan_checked(plan)
        if state["state"]!="open" or plan["store"]!=census.store:
            raise ValueError("Invalid active window")
        controlkey,runkey,_=r._keys(plan,plan["first"])
        run=r._read(runkey)
        control=r._read(controlkey)
        if run is None or run["plan"]!=plan:
            raise ValueError("Active run missing")
        expired=now>=plan["until"]
        if run["state"] in ("window-complete","terminal-page-observed"):
            if not control or control["state"]!="idle":
                raise ValueError("Completed run has unresolved control")
            return dict(result,disposition="checkpoint-review",page=None,authorization_expired=expired)
        if run["state"]!="open":
            raise ValueError("Invalid active run state")
        page=run["next_page"]
        if type(page) is not int or not plan["first"]<=page<=plan["last"]:
            raise ValueError("Invalid active page")
        _,_,pagekey=r._keys(plan,page)
        receipt=r._read(pagekey)
        if receipt is None:
            if control is not None and control["state"]!="idle":
                raise ValueError("Unmatched active reservation")
            return dict(result,disposition="unreserved-window-review",page=page,authorization_expired=expired)
        attempt=receipt["attempt"]
        reservation=r._reserved(plan,page,attempt)
        key=r._object_key(plan,page)
        if r.db.execute("SELECT 1 FROM evidence WHERE key=?",(key,)).fetchone() is None:
            return dict(result,disposition="blocked-no-evidence",page=page,
                        authorization_expired=expired,evidence_verified=False)
        raw,sha,version=r._read_evidence(key,attempt)
        r._validate(raw,plan,page,reservation[2],reservation[3],now)
        return dict(result,disposition="saved-evidence-review",page=page,
                    authorization_expired=expired,evidence_verified=True,
                    evidence_sha256=sha,evidence_version=version)
