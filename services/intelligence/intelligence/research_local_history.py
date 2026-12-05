"""Offline incremental history from verified synthetic census receipts only."""
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import stat

from .dropify_capture import MAX_PAGES_PER_RUN
from .dropify_bridge import MAX_CATALOG_PAGE
from .research_local_census import LocalCensus
from .research_local_receipts import LocalReceipts
from .research_receipts import plan_checked,timestamp
from .storage import encode

APP_ID=0x424B5234
MAX_ROUNDS=100
MAX_BYTES=512*1024*1024
PRICE_FIELDS={"base_price","suggested_price"}
SCHEMA=(
    "CREATE TABLE rounds (census TEXT PRIMARY KEY, digest TEXT NOT NULL, state TEXT NOT NULL, first_at INTEGER NOT NULL, last_at INTEGER NOT NULL, summary TEXT NOT NULL)",
    "CREATE TABLE products (id TEXT PRIMARY KEY, payload TEXT NOT NULL, first_at INTEGER NOT NULL, last_at INTEGER NOT NULL, last_census TEXT NOT NULL, presence TEXT NOT NULL)",
    "CREATE TABLE events (census TEXT NOT NULL, id TEXT NOT NULL, kind TEXT NOT NULL, captured_at INTEGER NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(census,id))",
    "CREATE INDEX events_product ON events(id,captured_at)",
)

def verified_round(census,*,now):
    """Read a consistent ledger snapshot, revalidate every archived page."""
    timestamp(now)
    if type(census) is not LocalCensus:
        raise ValueError("Local synthetic census required")
    r=census.r
    rows=[]
    hashes=[]
    with r._transaction():
        state=census.status()
        if state["active"] is not None or state["state"] not in ("terminal-page-observed","page-ceiling-reached"):
            raise ValueError("Closed census required")
        if not 1<=state["windows"]<=MAX_CATALOG_PAGE or not 1<=state["next_page"]-1<=state["max_page"]<=MAX_CATALOG_PAGE:
            raise ValueError("Invalid census bounds")
        first=1
        last_id,last_at="0",0
        first_at=None
        for n in range(1,state["windows"]+1):
            run_id=f"{census.census}-w{n:04d}"
            run=r._read(r._key(census.store,"RUN#"+run_id))
            if run is None:
                raise ValueError("Missing window")
            plan=plan_checked(run["plan"])
            if (plan["run"],plan["store"],plan["first"])!=(run_id,census.store,first) or plan["last"]-first>=MAX_PAGES_PER_RUN:
                raise ValueError("Window scope mismatch")
            end=run["next_page"]-1
            terminal=n==state["windows"] and state["state"]=="terminal-page-observed"
            if (not first<=end<=plan["last"]<=state["max_page"] or
                run["state"]!=("terminal-page-observed" if terminal else "window-complete") or
                (not terminal and end!=plan["last"])):
                raise ValueError("Window completion mismatch")
            for page in range(first,end+1):
                _,_,key=r._keys(plan,page)
                receipt=r._read(key)
                if (receipt is None or receipt.get("state")!="archived" or receipt.get("plan")!=plan or
                    receipt.get("page")!=page or receipt.get("object_key")!=r._object_key(plan,page)):
                    raise ValueError("Missing archived receipt")
                raw,sha,version=r._read_evidence(receipt["object_key"],receipt["attempt"],receipt["version_id"])
                if (sha,version)!=(receipt["sha256"],receipt["version_id"]):
                    raise ValueError("Evidence mismatch")
                data,at,new_id=r._validate(raw,plan,page,{"last_id":last_id,"last_at":last_at},receipt,now)
                if (receipt["captured_at"],receipt["rows"])!=(at,len(data["rows"])) or (not data["possible_next"])!=(terminal and page==end):
                    raise ValueError("Page metadata mismatch")
                if first_at is None: first_at=at
                rows.extend((row,at,sha) for row in data["rows"])
                hashes.append([run_id,page,sha,version])
                last_id,last_at=new_id,at
            if (last_id,last_at)!=(run["last_id"],run["last_at"]):
                raise ValueError("Window checkpoint mismatch")
            first=end+1
        if (first,last_id,last_at,len(rows))!=(state["next_page"],state["last_id"],state["last_at"],state["rows"]):
            raise ValueError("Global checkpoint mismatch")
        if state["state"]=="page-ceiling-reached" and first!=state["max_page"]+1:
            raise ValueError("Invalid page ceiling")
        digest=hashlib.sha256(encode([state,hashes]).encode()).hexdigest()
    return state,digest,first_at,last_at,rows


def changed(before,after):
    fields=[]
    for field in sorted(after):
        a,b=before[field],after[field]
        if field in PRICE_FIELDS and a is not None and b is not None:
            equal=Decimal(a)==Decimal(b)
        else:
            equal=a==b
        if not equal: fields.append(field)
    return fields


class LocalHistory:
    @classmethod
    def initialize(cls,path):
        path=LocalReceipts._path(path)
        fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
        os.close(fd)
        db=sqlite3.connect(path)
        try:
            db.execute("PRAGMA synchronous=FULL")
            with db:
                db.execute("BEGIN IMMEDIATE")
                for sql in SCHEMA: db.execute(sql)
                db.execute(f"PRAGMA application_id={APP_ID}")
                db.execute("PRAGMA user_version=1")
            fd=os.open(path.parent,os.O_RDONLY|os.O_DIRECTORY)
            try: os.fsync(fd)
            finally: os.close(fd)
        finally:
            db.close()
        return cls(path)

    def __init__(self,path):
        path=LocalReceipts._path(path)
        st=path.stat()
        if not stat.S_ISREG(st.st_mode) or st.st_uid!=os.getuid() or st.st_mode&0o077 or st.st_nlink!=1:
            raise ValueError("Private history file required")
        self.db=sqlite3.connect(path.as_uri()+"?mode=rw",uri=True,isolation_level=None,timeout=5)
        try:
            self.db.execute("PRAGMA synchronous=FULL")
            cap=MAX_BYTES//self.db.execute("PRAGMA page_size").fetchone()[0]
            if self.db.execute("PRAGMA journal_mode").fetchone()[0]!="delete" or self.db.execute(f"PRAGMA max_page_count={cap}").fetchone()[0]>cap:
                raise ValueError("History storage budget exceeded")
            self._schema()
        except BaseException:
            self.db.close()
            raise

    def close(self): self.db.close()

    def _schema(self):
        if (self.db.execute("PRAGMA application_id").fetchone()[0],self.db.execute("PRAGMA user_version").fetchone()[0])!=(APP_ID,1):
            raise ValueError("Unknown history schema")
        if {x[0] for x in self.db.execute("SELECT sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'")}!=set(SCHEMA):
            raise ValueError("Unexpected history schema")

    @contextmanager
    def _transaction(self):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            self._schema()
            yield
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise

    def import_census(self,census,*,now,expected_digest=None):
        verified=verified_round(census,now=now)
        if expected_digest is not None and verified[1]!=expected_digest:
            raise ValueError("Census evidence changed before import")
        return self._apply_round(*verified)

    def _apply_round(self,state,digest,first_at,last_at,rows):
        """Private comparison core. Normal callers must use import_census.

        Only the isolated synthetic benchmark invokes this directly, on its
        own disposable database; benchmark rows are not capture evidence.
        """
        name=state["census"]
        with self._transaction():
            old=self.db.execute("SELECT digest,summary FROM rounds WHERE census=?",(name,)).fetchone()
            if old is not None:
                if old[0]!=digest:
                    raise ValueError("Census identity already bound to different evidence")
                return json.loads(old[1])
            count,latest=self.db.execute("SELECT COUNT(*),MAX(last_at) FROM rounds").fetchone()
            if count>=MAX_ROUNDS or (latest is not None and first_at<=latest):
                raise ValueError("History capacity or chronological conflict")
            summary={"census":name,"observed":len(rows),"new":0,"changed":0,"unchanged":0,
                     "reappeared":0,"not_observed":0,"price_changes":0,"stock_changes":0,
                     "coverage_verified":False,"absence_assessed":state["state"]=="terminal-page-observed",
                     "provider_queries":0}
            for row,at,sha in rows:
                ident=row["external_id"]
                previous=self.db.execute("SELECT payload,first_at,presence FROM products WHERE id=?",(ident,)).fetchone()
                before=json.loads(previous[0]) if previous else None
                fields=changed(before,row) if before else []
                kind="new" if previous is None else "reappeared" if previous[2]=="not-observed" else "changed" if fields else "unchanged"
                summary[kind]+=1
                summary["price_changes"]+=int(bool(set(fields)&PRICE_FIELDS))
                summary["stock_changes"]+=int("simple_stock" in fields)
                event={"before":before,"after":row,"changed_fields":fields,"evidence_sha256":sha}
                self.db.execute("INSERT INTO events VALUES (?,?,?,?,?)",(name,ident,kind,at,encode(event)))
                self.db.execute("""INSERT INTO products VALUES (?,?,?,?,?,?)
                    ON CONFLICT(id) DO UPDATE SET payload=excluded.payload,last_at=excluded.last_at,
                    last_census=excluded.last_census,presence=excluded.presence""",
                    (ident,encode(row),previous[1] if previous else at,at,name,"observed"))
            if summary["absence_assessed"]:
                # Never infer zero stock, deletion or delisting from absence.
                # Keep last observed payload and timestamp unchanged.
                missing=self.db.execute("SELECT id,payload FROM products WHERE last_census<>?",(name,))
                for ident,payload in missing:
                    self.db.execute("INSERT INTO events VALUES (?,?,?,?,?)",(name,ident,"not-observed",last_at,
                        encode({"before":json.loads(payload),"after":None,"changed_fields":[],"census_digest":digest})))
                    summary["not_observed"]+=1
                self.db.execute("UPDATE products SET presence='not-observed' WHERE last_census<>?",(name,))
            self.db.execute("INSERT INTO rounds VALUES (?,?,?,?,?,?)",
                            (name,digest,state["state"],first_at,last_at,encode(summary)))
        return summary

    def history(self,ident):
        if not isinstance(ident,str) or not ident.isascii() or not ident.isdecimal() or ident.startswith("0") or len(ident)>30:
            raise ValueError("Invalid product ID")
        return [dict(census=c,kind=k,at=at,**json.loads(payload)) for c,k,at,payload in
                self.db.execute("SELECT census,kind,captured_at,payload FROM events WHERE id=? ORDER BY captured_at",(ident,))]
