"""Offline, non-destructive history retention rehearsal.

Creates a complete snapshot and a compact copy in a fresh private directory.
Never replaces the source, deletes capture evidence, or resets round identities.
"""
import argparse
from contextlib import closing
import hashlib
import os
from pathlib import Path
import sqlite3
import stat
import time

from .dropify_capture import durable
from .research_local_history import LocalHistory, MAX_BYTES
from .research_local_receipts import LocalReceipts
from .research_receipts import timestamp
from .storage import encode

MIN_AGE=30*86400
KEEP_ROUNDS=2
MAX_EVENTS=10000000

# Preserve first/latest events and the latest actual observation even when
# subsequent absence events exist. Semantic equality alone is insufficient:
# retain raw formatting changes (for example "7000" versus "7000.00").
CANDIDATES="""WITH ranked AS (
 SELECT e.census,e.id,e.kind,e.captured_at,e.payload,
 ROW_NUMBER() OVER(PARTITION BY e.id ORDER BY e.captured_at,e.census) AS first_rank,
 ROW_NUMBER() OVER(PARTITION BY e.id ORDER BY e.captured_at DESC,e.census DESC) AS last_rank
 FROM events e
)
SELECT r.census,r.id FROM ranked r JOIN products p ON p.id=r.id
WHERE r.kind='unchanged' AND r.captured_at<? AND r.first_rank>1 AND r.last_rank>1
 AND r.captured_at<p.last_at
 AND json_type(r.payload,'$.before')='object'
 AND json_type(r.payload,'$.after')='object'
 AND json_extract(r.payload,'$.before')=json_extract(r.payload,'$.after')
 AND json_array_length(r.payload,'$.changed_fields')=0
 AND r.census NOT IN (SELECT census FROM rounds ORDER BY last_at DESC LIMIT ?)
"""


def file_hash(path):
    h=hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda:f.read(1024*1024),b""):
            h.update(block)
    return h.hexdigest()


def rows_hash(rows):
    h=hashlib.sha256()
    count=0
    for row in rows:
        h.update(encode(list(row)).encode()+b"\n")
        count+=1
    return count,h.hexdigest()


def file_check(path):
    path=LocalReceipts._path(path)
    info=path.stat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid!=os.getuid() or info.st_mode&0o077 or info.st_nlink!=1:
        raise ValueError("Private regular history file required")
    if info.st_size>MAX_BYTES:
        raise ValueError("Source exceeds history capacity")
    return path


def snapshot(source,dest):
    # Read-only source connection. SQLite backup obtains a consistent snapshot;
    # do not copy live database pages with ordinary filesystem copy.
    fd=os.open(dest,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
    os.close(fd)
    with closing(sqlite3.connect(source.as_uri()+"?mode=ro",uri=True,timeout=5)) as src, \
         closing(sqlite3.connect(dest,timeout=5)) as dst:
        src.execute("PRAGMA query_only=ON")
        if src.execute("PRAGMA journal_mode").fetchone()[0]!="delete":
            raise ValueError("Unexpected source journal mode")
        deadline=time.monotonic()+60
        def progress(status,remaining,total):
            if time.monotonic()>=deadline: raise TimeoutError("Snapshot deadline")
        src.backup(dst,pages=256,progress=progress,sleep=.05)
    with dest.open("rb") as f:
        os.fsync(f.fileno())


def invariant(db):
    return {
        "rounds":rows_hash(db.execute("SELECT * FROM rounds ORDER BY census")),
        "products":rows_hash(db.execute("SELECT * FROM products ORDER BY id")),
    }


def verify(db):
    if db.execute("PRAGMA quick_check").fetchall()!=[("ok",)]:
        raise ValueError("Invalid history database")
    count=db.execute("SELECT COUNT(*) FROM events").fetchone()[0]
    if count>MAX_EVENTS:
        raise ValueError("History event limit exceeded")
    if db.execute("""SELECT 1 FROM events e LEFT JOIN rounds r ON r.census=e.census
        LEFT JOIN products p ON p.id=e.id WHERE r.census IS NULL OR p.id IS NULL
        OR e.kind NOT IN ('new','changed','unchanged','reappeared','not-observed')
        OR e.captured_at<r.first_at OR e.captured_at>r.last_at LIMIT 1""").fetchone():
        raise ValueError("Invalid event provenance")
    if db.execute("""SELECT 1 FROM products p WHERE
        NOT EXISTS(SELECT 1 FROM events e WHERE e.id=p.id AND e.kind='new' AND e.captured_at=p.first_at)
        OR NOT EXISTS(SELECT 1 FROM events e WHERE e.id=p.id AND e.census=p.last_census
          AND e.captured_at=p.last_at AND e.kind<>'not-observed') LIMIT 1""").fetchone():
        raise ValueError("Missing first/latest observation")
    return count


def compact(source,output,*,cutoff,now):
    timestamp(now)
    timestamp(cutoff)
    if cutoff>now-MIN_AGE:
        raise ValueError("Keep at least 30 days of observations")
    source=file_check(source)
    output=Path(output)
    LocalReceipts._path(output/"manifest.json")
    if output.resolve()==source.parent.resolve() or any(output.iterdir()):
        raise ValueError("Fresh separate private output directory required")
    backup=output/"full.sqlite"
    reduced=output/"compact.sqlite"
    # If any step fails, retain partial files for review; no manifest means
    # unconfirmed output, and a later invocation must use a new directory.
    snapshot(source,backup)
    with closing(LocalHistory(backup)) as h:
        full_count=verify(h.db)
        original=invariant(h.db)
    snapshot(backup,reduced)
    with closing(LocalHistory(reduced)) as h:
        db=h.db
        with h._transaction():
            if invariant(db)!=original or verify(db)!=full_count:
                raise ValueError("Snapshot copy mismatch")
            db.execute("CREATE TEMP TABLE remove_events(census TEXT,id TEXT,PRIMARY KEY(census,id))")
            db.execute("INSERT INTO remove_events "+CANDIDATES,(cutoff,KEEP_ROUNDS))
            removed=rows_hash(db.execute("""SELECT e.* FROM events e JOIN remove_events m
                ON e.census=m.census AND e.id=m.id ORDER BY e.census,e.id"""))
            retained=rows_hash(db.execute("""SELECT e.* FROM events e WHERE NOT EXISTS(
                SELECT 1 FROM remove_events m WHERE m.census=e.census AND m.id=e.id)
                ORDER BY e.census,e.id"""))
            by_round=[dict(census=c,count=n) for c,n in db.execute(
                "SELECT census,COUNT(*) FROM remove_events GROUP BY census ORDER BY census")]
            db.execute("""DELETE FROM events WHERE EXISTS(SELECT 1 FROM remove_events m
                WHERE m.census=events.census AND m.id=events.id)""")
            if db.execute("SELECT changes()").fetchone()[0]!=removed[0]:
                raise ValueError("Unexpected removal count")
            if invariant(db)!=original or verify(db)!=full_count-removed[0]:
                raise ValueError("Retention invariant failed")
            db.execute("DROP TABLE remove_events")
        # SQLite may retain freed pages until VACUUM. This acts only on the copy.
        db.execute("VACUUM")
    with closing(LocalHistory(reduced)) as h:
        if (verify(h.db)!=retained[0] or invariant(h.db)!=original or
            rows_hash(h.db.execute("SELECT * FROM events ORDER BY census,id"))!=retained):
            raise ValueError("Compact copy failed verification")
    for p in (backup,reduced):
        with p.open("rb") as f: os.fsync(f.fileno())
    manifest={"schema":"bakata-fixture-history-compaction-v1","cutoff":cutoff,"created_at":now,
        "keep_recent_rounds":KEEP_ROUNDS,"events_before":full_count,
        "events_removed":removed[0],"events_retained":retained[0],
        "removed_sha256":removed[1],"retained_sha256":retained[1],
        "removed_by_round":by_round,"rounds":original["rounds"][0],
        "rounds_sha256":original["rounds"][1],"products":original["products"][0],
        "products_sha256":original["products"][1],
        "full":{"file":backup.name,"bytes":backup.stat().st_size,"sha256":file_hash(backup)},
        "compact":{"file":reduced.name,"bytes":reduced.stat().st_size,"sha256":file_hash(reduced)},
        "source_replaced":False,"capture_evidence_deleted":False,"provider_queries":0}
    durable(output/"manifest.json",encode(manifest).encode())
    return manifest


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--source",required=True,type=Path)
    p.add_argument("--output",required=True,type=Path)
    p.add_argument("--cutoff",required=True,type=int)
    a=p.parse_args()
    print(encode(compact(a.source,a.output,cutoff=a.cutoff,now=int(time.time()))))


if __name__=="__main__": main()
