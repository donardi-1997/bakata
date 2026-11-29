"""Disposable comparison-core benchmark; NEVER use capture evidence or existing DBs.

No AWS, network, provider, external input data or connector authorization.
Measures history only, not capture throughput, receipt validation or Fargate.
"""
import argparse
from contextlib import closing
import hashlib
import json
from pathlib import Path
import resource
import tempfile
import time

from intelligence.research_local_history import LocalHistory
from intelligence.storage import encode

SIZES=(10000,50000,100000)
BASE=1795748400


def fixture(size,round_no):
    if type(size) is not int or not 1<=size<=100000 or round_no not in (1,2,3):
        raise ValueError("Invalid synthetic workload")
    # Round 2 removes every 20th ID and replaces it with a new ID. On round 3
    # the original IDs return. Existing IDs divisible by 10 change price;
    # IDs divisible by 7 change stock in round 2 only.
    ids=range(1,size+1) if round_no!=2 else (
        i for i in range(1,size+size//20+1) if i>size or i%20)
    at=BASE+round_no*86400
    name=f"fixture-benchmark-{size}-{round_no}"
    rows=[]
    for ident in ids:
        modified=round_no==2 and ident<=size
        row=dict(external_id=str(ident),sku=f"fixture-{ident}",title=f"Synthetic product {ident}",
                 type="simple",base_price="8000" if modified and ident%10==0 else "7000",
                 suggested_price="17000",simple_stock=0 if modified and ident%7==0 else 5,
                 categories=["Fixture"],warehouse="Synthetic warehouse")
        # Synthetic row hash, not a receipt or verified page hash.
        sha=hashlib.sha256(encode([name,row]).encode()).hexdigest()
        rows.append((row,at,sha))
    digest=hashlib.sha256(encode([name,[x[2] for x in rows]]).encode()).hexdigest()
    state={"census":name,"state":"terminal-page-observed"}
    return state,digest,at,at,rows


def expected(size):
    missing=size//20
    prices=size//10-missing
    stock=size//7-size//140
    overlap=size//70-size//140
    changes=prices+stock-overlap
    # Round 3 restores the same modified IDs and removes the replacement IDs.
    return [
        dict(new=size,changed=0,unchanged=0,reappeared=0,not_observed=0,price_changes=0,stock_changes=0),
        dict(new=missing,changed=changes,unchanged=size-missing-changes,reappeared=0,
             not_observed=missing,price_changes=prices,stock_changes=stock),
        dict(new=0,changed=changes,unchanged=size-missing-changes,reappeared=missing,
             not_observed=missing,price_changes=prices,stock_changes=stock),
    ]


def require(condition,message):
    if not condition:
        raise RuntimeError(message)


def benchmark(size):
    if type(size) is not int or not 1<=size<=100000:
        raise ValueError("Invalid benchmark size")
    report={"products_per_round":size,"mode":"synthetic-comparison-core",
            "capture_verified":False,"provider_queries":0,"rounds":[]}
    with tempfile.TemporaryDirectory(prefix="bakata-history-bench-") as tmp:
        path=Path(tmp)/"history.sqlite"
        with closing(LocalHistory.initialize(path)) as h:
            for number,target in enumerate(expected(size),1):
                started=time.perf_counter()
                workload=fixture(size,number)
                generated=time.perf_counter()-started
                started=time.perf_counter()
                summary=h._apply_round(*workload)
                elapsed=time.perf_counter()-started
                require(all(summary[k]==v for k,v in target.items()),"Unexpected synthetic change counts")
                require(summary["observed"]==size and not summary["coverage_verified"],"Unexpected synthetic coverage")
                started=time.perf_counter()
                require(h._apply_round(*workload)==summary,"Import replay changed result")
                replay=time.perf_counter()-started
                report["rounds"].append({"number":number,"generation_seconds":round(generated,6),
                    "import_seconds":round(elapsed,6),"replay_seconds":round(replay,6),
                    "rows_per_second":round(size/max(elapsed,1e-9),2),"database_bytes":path.stat().st_size,
                    "counts":summary})
                del workload
            require(h.db.execute("SELECT COUNT(*) FROM products").fetchone()[0]==size+size//20,"Unexpected product count")
            require(h.db.execute("SELECT COUNT(*) FROM events").fetchone()[0]==3*size+2*(size//20),"Unexpected event count")
        started=time.perf_counter()
        with closing(LocalHistory(path)) as h:
            require(h.db.execute("PRAGMA quick_check").fetchone()==("ok",),"Database check failed")
            require(len(h.history("1"))==3,"History missing after reopen")
            report["unique_product_ids"]=h.db.execute("SELECT COUNT(*) FROM products").fetchone()[0]
            report["events"]=h.db.execute("SELECT COUNT(*) FROM events").fetchone()[0]
            report["database_bytes"]=path.stat().st_size
        report["reopen_check_seconds"]=round(time.perf_counter()-started,6)
    # Linux ru_maxrss is peak KiB for this entire process, so run each size
    # separately for a per-size measurement. Not Python-only heap usage.
    report["process_peak_rss_kib"]=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return report


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--size",type=int,choices=SIZES,required=True)
    a=p.parse_args()
    print(json.dumps(benchmark(a.size),sort_keys=True,indent=2))


if __name__=="__main__": main()
