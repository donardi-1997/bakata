"""Private, bounded read-only reporting for the synthetic research history.

No provider access, mutation, HTTP server, or production integration.
Report summaries retain original round counts even after compaction.
"""
import argparse
from contextlib import contextmanager
import json
import re
import sqlite3
import time
from pathlib import Path

from .dropify_catalog import unique
from .research_local_history import APP_ID,SCHEMA,MAX_BYTES,MAX_ROUNDS
from .research_local_retention import file_check
from .research_receipts import timestamp

MAX_PAGE=100
MAX_OUTPUT=1024*1024
MAX_OFFSET=2000000
FRESH_SECONDS=86400
FIELDS=("new","changed","unchanged","reappeared","not_observed")
KINDS=tuple(k.replace("_","-") for k in FIELDS)


def checked_limit(limit,offset):
    if type(limit) is not int or not 1<=limit<=MAX_PAGE or type(offset) is not int or not 0<=offset<=MAX_OFFSET:
        raise ValueError("Invalid bounded pagination")


def checked_id(value):
    if not isinstance(value,str) or not re.fullmatch(r"[1-9][0-9]{0,29}",value):
        raise ValueError("Invalid product identity")
    return value


@contextmanager
def read_snapshot(path):
    path=file_check(Path(path))
    db=sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=5,isolation_level=None)
    try:
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH,MAX_OUTPUT)
        stop=time.monotonic()+15
        db.set_progress_handler(lambda:int(time.monotonic()>=stop),10000)
        db.execute("BEGIN")
        if (db.execute("PRAGMA application_id").fetchone()[0],db.execute("PRAGMA user_version").fetchone()[0])!=(APP_ID,1):
            raise ValueError("Unknown local history schema")
        if db.execute("PRAGMA journal_mode").fetchone()[0]!="delete":
            raise ValueError("Unexpected journal mode")
        if {r[0] for r in db.execute("SELECT sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'")}!=set(SCHEMA):
            raise ValueError("Unexpected local history schema")
        if db.execute("PRAGMA page_count").fetchone()[0]*db.execute("PRAGMA page_size").fetchone()[0]>MAX_BYTES:
            raise ValueError("History exceeds capacity")
        yield db
    finally:
        db.close()


def _json(raw):
    value=json.loads(raw,object_pairs_hook=unique)
    if not isinstance(value,dict):
        raise ValueError("Invalid stored payload")
    return value


def _rounds(db,now):
    rows=db.execute("SELECT census,digest,state,first_at,last_at,summary FROM rounds ORDER BY last_at LIMIT ?",(MAX_ROUNDS+1,)).fetchall()
    if len(rows)>MAX_ROUNDS:
        raise ValueError("Round capacity exceeded")
    result=[]
    previous=0
    for name,digest,state,first,last,raw in rows:
        s=_json(raw)
        if (not isinstance(name,str) or not re.fullmatch(r"fixture-[a-z0-9-]{1,64}",name) or
            not re.fullmatch(r"[0-9a-f]{64}",digest) or not previous<first<=last<=now or
            state not in ("terminal-page-observed","page-ceiling-reached") or s.get("census")!=name or
            s.get("coverage_verified") is not False or type(s.get("provider_queries")) is not int or s["provider_queries"]!=0 or
            s.get("absence_assessed") is not (state=="terminal-page-observed")):
            raise ValueError("Invalid historical round")
        for field in ("observed",*FIELDS,"price_changes","stock_changes"):
            if type(s.get(field)) is not int or not 0<=s[field]<=2000000:
                raise ValueError("Invalid round count")
        if s["observed"]!=sum(s[k] for k in FIELDS if k!="not_observed") or (not s["absence_assessed"] and s["not_observed"]):
            raise ValueError("Inconsistent round count")
        if max(s["price_changes"],s["stock_changes"])>s["changed"]+s["reappeared"]:
            raise ValueError("Inconsistent change count")
        previous=last
        result.append({"census":name,"digest":digest,"state":state,"first_at":first,"last_at":last,"summary":s})
    return result


def overview(db,*,now):
    timestamp(now)
    rounds=_rounds(db,now)
    known,observed,absent,old,positive,zero,unknown=db.execute("""SELECT COUNT(*),
      COALESCE(SUM(presence='observed'),0),COALESCE(SUM(presence='not-observed'),0),
      COALESCE(SUM(last_at<?),0),
      COALESCE(SUM(presence='observed' AND last_at>=? AND json_type(payload,'$.simple_stock')='integer' AND json_extract(payload,'$.simple_stock')>0),0),
      COALESCE(SUM(presence='observed' AND last_at>=? AND json_type(payload,'$.simple_stock')='integer' AND json_extract(payload,'$.simple_stock')=0),0),
      COALESCE(SUM(presence='observed' AND last_at>=? AND json_type(payload,'$.simple_stock')='null'),0)
      FROM products""",(now-FRESH_SECONDS,)*4).fetchone()
    if observed+absent!=known or db.execute("SELECT 1 FROM products WHERE last_at>? OR first_at>last_at LIMIT 1",(now,)).fetchone():
        raise ValueError("Invalid product state")
    retained={name:dict.fromkeys(KINDS,0) for name in (r["census"] for r in rounds)}
    for name,kind,count in db.execute("SELECT census,kind,COUNT(*) FROM events GROUP BY census,kind"):
        if name not in retained or kind not in KINDS:
            raise ValueError("Unexpected event identity")
        retained[name][kind]=count
    removed=total=0
    for r in rounds:
        counts=retained[r["census"]]
        missing=0
        for field,kind in zip(FIELDS,KINDS):
            gap=r["summary"][field]-counts[kind]
            if gap<0 or (gap and field!="unchanged"):
                raise ValueError("Missing or unexpected relevant history events")
            missing+=gap
        r["retained_events"]=sum(counts.values())
        r["unretained_unchanged"]=missing
        removed+=missing
        total+=r["retained_events"]
    # Report only counts from observed local data, not actual supplier availability.
    return {"schema":"bakata-fixture-research-overview-v1","as_of":now,
        "source":"local-synthetic-history","coverage_verified":False,"provider_queries":0,
        "products":{"known_ids":known,"last_presence_observed":observed,"last_presence_not_observed":absent,
            "observation_older_than_24h":old,"recent_observed_positive_stock":positive,
            "recent_observed_zero_stock":zero,"recent_observed_unknown_stock":unknown},
        "history":{"rounds":len(rounds),"retained_events":total,"unretained_unchanged":removed,
            "database_bytes":db.execute("PRAGMA page_count").fetchone()[0]*db.execute("PRAGMA page_size").fetchone()[0],
            "capacity_bytes":MAX_BYTES,"freshness_threshold_seconds":FRESH_SECONDS},
        "latest_round":rounds[-1] if rounds else None,"rounds":rounds}


def products(db,*,now,query="",presence="all",limit=25,offset=0):
    timestamp(now)
    checked_limit(limit,offset)
    if presence not in ("all","observed","not-observed") or not isinstance(query,str) or len(query.encode())>120 or any(ord(c)<32 or ord(c)==127 for c in query):
        raise ValueError("Invalid product filters")
    values=db.execute("""SELECT id,payload,first_at,last_at,last_census,presence FROM products
       WHERE (?='all' OR presence=?) AND (?='' OR instr(lower(id),lower(?))>0
       OR instr(lower(json_extract(payload,'$.title')),lower(?))>0
       OR instr(lower(json_extract(payload,'$.sku')),lower(?))>0)
       ORDER BY length(id),id LIMIT ? OFFSET ?""",(presence,presence,query,query,query,query,limit+1,offset)).fetchall()
    result=[]
    for ident,raw,first,last,census,status in values[:limit]:
        row=_json(raw)
        if row.get("external_id")!=checked_id(ident) or not 0<first<=last<=now or status not in ("observed","not-observed"):
            raise ValueError("Invalid product record")
        result.append({"id":ident,"last_observation":row,"first_at":first,"last_at":last,
                       "last_census":census,"presence":status,"age_seconds":now-last,
                       "fresh_observation":now-last<=FRESH_SECONDS})
    return {"schema":"bakata-fixture-research-products-v1","source":"local-synthetic-history",
            "coverage_verified":False,"as_of":now,"items":result,"next_offset":offset+limit if len(values)>limit else None}


def timeline(db,ident,*,now,limit=25,offset=0):
    timestamp(now)
    checked_id(ident)
    checked_limit(limit,offset)
    values=db.execute("SELECT census,kind,captured_at,payload FROM events WHERE id=? ORDER BY captured_at DESC,census DESC LIMIT ? OFFSET ?",(ident,limit+1,offset)).fetchall()
    result=[]
    for census,kind,at,raw in values[:limit]:
        if kind not in KINDS or not 0<at<=now:
            raise ValueError("Invalid history event")
        event=_json(raw)
        if any(x is not None and (not isinstance(x,dict) or x.get("external_id")!=ident) for x in (event.get("before"),event.get("after"))):
            raise ValueError("Conflicting event identity")
        result.append({"census":census,"kind":kind,"captured_at":at,"detail":event})
    return {"schema":"bakata-fixture-research-timeline-v1","source":"local-synthetic-history",
            "id":ident,"as_of":now,"complete_observation_history":False,
            "items":result,"next_offset":offset+limit if len(values)>limit else None}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--db",required=True,type=Path)
    sub=p.add_subparsers(dest="command",required=True)
    sub.add_parser("overview")
    listing=sub.add_parser("products")
    listing.add_argument("--query",default="")
    listing.add_argument("--presence",choices=("all","observed","not-observed"),default="all")
    detail=sub.add_parser("timeline")
    detail.add_argument("--id",required=True)
    for cmd in (listing,detail):
        cmd.add_argument("--limit",type=int,default=25)
        cmd.add_argument("--offset",type=int,default=0)
    a=p.parse_args()
    now=int(time.time())
    with read_snapshot(a.db) as db:
        if a.command=="overview": report=overview(db,now=now)
        elif a.command=="products": report=products(db,now=now,query=a.query,presence=a.presence,limit=a.limit,offset=a.offset)
        else: report=timeline(db,a.id,now=now,limit=a.limit,offset=a.offset)
    raw=json.dumps(report,ensure_ascii=False,sort_keys=True,separators=(",",":"))
    if len(raw.encode())>MAX_OUTPUT:
        raise ValueError("Report exceeds bounded output")
    print(raw)


if __name__=="__main__": main()
