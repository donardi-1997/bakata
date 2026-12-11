"""Combine an operator-downloaded catalog with explicit research queries, offline."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

from .demand_trends import fields, unique_object
from .international_product_match import observation, prepare, MAX_ROWS, MAX_BYTES
from .international_semantic_match import MAX_QUERIES, time_checked

EXPORT_MAX=25165824


def combine(export_raw,query_raw,*,now):
    time_checked(now)
    if not isinstance(export_raw,bytes) or not 0<len(export_raw)<=EXPORT_MAX or not isinstance(query_raw,bytes) or not 0<len(query_raw)<=512*1024:
        raise ValueError("Input size")
    export=json.loads(export_raw,object_pairs_hook=unique_object)
    fields(export,("schema","exported_at","rows","coverage_verified","commercial_authorized","dispatch_authorized"))
    if export["schema"]!="bakata-visible-catalog-export-v1" or any(export[k] is not False for k in ("coverage_verified","commercial_authorized","dispatch_authorized")):
        raise ValueError("Export scope")
    at=export["exported_at"]
    if type(at) is not int or not 0<=now-at<=86400:
        raise ValueError("Export stale or future")
    rows=export["rows"]
    if not isinstance(rows,list) or len(rows)>MAX_ROWS:
        raise ValueError("Rows")
    seen=set()
    for row in rows:
        _,observed=observation(row)
        if row["identity"] in seen or observed.timestamp()>at+300:
            raise ValueError("Observation scope")
        seen.add(row["identity"])
    queries=json.loads(query_raw,object_pairs_hook=unique_object)
    if not isinstance(queries,list) or not 1<=len(queries)<=MAX_QUERIES:
        raise ValueError("Query scope")
    for q in queries: prepare(q)
    if len({q["query_ref"] for q in queries})!=len(queries):
        raise ValueError("Duplicate queries")
    out=json.dumps({"queries":queries,"rows":rows},ensure_ascii=False,separators=(",",":"),allow_nan=False).encode("utf-8")
    if len(out)>MAX_BYTES:
        raise ValueError("Matching input exceeds budget")
    return out


def read(path,cap):
    with Path(path).open("rb") as f:
        return f.read(cap+1)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--catalog",required=True)
    p.add_argument("--queries",required=True)
    args=p.parse_args()
    try:
        out=combine(read(args.catalog,EXPORT_MAX),read(args.queries,512*1024),now=int(datetime.now(timezone.utc).timestamp()))
        sys.stdout.buffer.write(out+b"\n")
    except (ValueError,TypeError,KeyError,OverflowError,RecursionError,OSError):
        p.exit(1,"Catalog export: revisión local rechazada; no se generó entrada.\n")
if __name__=="__main__": main()
