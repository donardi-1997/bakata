"""Five-round synthetic compaction benchmark; never opens existing data."""
import argparse
from contextlib import closing
import hashlib
import json
from pathlib import Path
import resource
import tempfile
import time

from intelligence.research_local_history import LocalHistory
from intelligence.research_local_retention import compact,file_hash
from intelligence.storage import encode
from research_history_benchmark import SIZES,BASE,fixture,expected,require


def workload(size,n):
    state,digest,at,last,rows=fixture(size,min(n,3))
    if n<=3: return state,digest,at,last,rows
    name=f"fixture-benchmark-{size}-{n}"
    at=BASE+n*86400
    rows=[(row,at,hashlib.sha256(encode([name,row]).encode()).hexdigest()) for row,_,_ in rows]
    digest=hashlib.sha256(encode([name,[x[2] for x in rows]]).encode()).hexdigest()
    return {"census":name,"state":"terminal-page-observed"},digest,at,at,rows


def benchmark(size):
    if type(size) is not int or not 1<=size<=100000:
        raise ValueError("Invalid workload")
    with tempfile.TemporaryDirectory(prefix="bakata-retention-bench-") as tmp:
        root=Path(tmp)
        path=root/"history.sqlite"
        out=root/"out"
        out.mkdir(mode=0o700)
        started=time.perf_counter()
        with closing(LocalHistory.initialize(path)) as h:
            for n in range(1,6):
                h._apply_round(*workload(size,n))
        build=time.perf_counter()-started
        before=file_hash(path)
        start=time.perf_counter()
        report=compact(path,out,cutoff=BASE+10*86400,now=BASE+60*86400)
        elapsed=time.perf_counter()-start
        require(file_hash(path)==before,"Source changed")
        require(report["events_before"]==5*size+4*(size//20),"Unexpected full event count")
        require(report["events_removed"]==2*expected(size)[1]["unchanged"],"Unexpected retention count")
        require(report["events_retained"]==report["events_before"]-report["events_removed"],"Unexpected retained count")
        require(report["full"]["sha256"]==file_hash(out/"full.sqlite"),"Full snapshot mismatch")
        require(report["compact"]["sha256"]==file_hash(out/"compact.sqlite"),"Compact snapshot mismatch")
        full=report["full"]["bytes"]
        reduced=report["compact"]["bytes"]
        return {"mode":"synthetic-retention-benchmark","products_per_round":size,"rounds":5,
                "build_seconds":round(build,6),"compaction_seconds":round(elapsed,6),
                "full_bytes":full,"compact_bytes":reduced,"copy_reduction_pct":round(100*(full-reduced)/full,3),
                "events_before":report["events_before"],"events_removed":report["events_removed"],
                "events_retained":report["events_retained"],"process_peak_rss_kib":resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
                "source_unchanged":True,"capture_verified":False,"provider_queries":0}


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--size",type=int,choices=SIZES,required=True)
    print(json.dumps(benchmark(p.parse_args().size),sort_keys=True,indent=2))
