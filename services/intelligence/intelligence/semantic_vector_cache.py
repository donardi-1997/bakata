"""Private, bounded, transactional passage-vector cache; never an evidence ledger."""
from contextlib import contextmanager
import hashlib
import math
import os
from pathlib import Path
import sqlite3
import stat
import struct

from .international_semantic_match import DIM, unit_vector
from .references import ref

APP=0x424B4535
CAP=64*1024*1024
MAX_ROWS=10000
SCHEMA=(
    "CREATE TABLE config (namespace TEXT NOT NULL)",
    "CREATE TABLE vectors (key TEXT PRIMARY KEY, vector BLOB NOT NULL, digest TEXT NOT NULL)",
)
FORMAT="<"+str(DIM)+"f"


def checked_path(path):
    p=Path(path).absolute()
    if p.parent.resolve()!=p.parent:
        raise ValueError("Private non-symlink directory required")
    st=p.parent.stat()
    if not stat.S_ISDIR(st.st_mode) or st.st_uid!=os.getuid() or st.st_mode&0o077:
        raise ValueError("Private directory required")
    return p


def digest(key,raw):
    return hashlib.sha256(key.encode("ascii")+raw).hexdigest()


class CachedPassages:
    """One complete snapshot per transaction. Query vectors are never cached."""
    def __init__(self,path,encoder):
        self.encoder=encoder
        self.model_ref=ref(encoder.model_ref)
        self.namespace=ref(encoder.cache_namespace)
        self.path=checked_path(path)
        self.db=None
        self.hits=0
        self.misses=0
        self.seen=set()

    def __enter__(self):
        try:
            fd=os.open(self.path,os.O_CREAT|os.O_EXCL|os.O_WRONLY|os.O_NOFOLLOW,0o600)
        except FileExistsError:
            fd=None
        if fd is not None:
            os.close(fd)
        st=self.path.lstat()
        if not stat.S_ISREG(st.st_mode) or st.st_uid!=os.getuid() or st.st_mode&0o077 or st.st_nlink!=1 or st.st_size>CAP:
            raise ValueError("Unsafe cache file")
        self.db=sqlite3.connect(self.path.as_uri()+"?mode=rw",uri=True,isolation_level=None,timeout=5)
        try:
            self.db.execute("PRAGMA trusted_schema=OFF")
            self.db.execute("PRAGMA synchronous=FULL")
            if self.db.execute("PRAGMA journal_mode").fetchone()[0]!="delete":
                raise ValueError("Unsupported cache journal")
            cap=CAP//self.db.execute("PRAGMA page_size").fetchone()[0]
            if self.db.execute("PRAGMA max_page_count="+str(cap)).fetchone()[0]>cap:
                raise ValueError("Cache size")
            self.db.execute("BEGIN IMMEDIATE")
            if fd is not None:
                for sql in SCHEMA: self.db.execute(sql)
                self.db.execute("INSERT INTO config VALUES(?)",(self.namespace,))
                self.db.execute(f"PRAGMA application_id={APP}")
                self.db.execute("PRAGMA user_version=1")
                self.db.commit()
                self.db.execute("BEGIN IMMEDIATE")
            if (self.db.execute("PRAGMA application_id").fetchone()[0],self.db.execute("PRAGMA user_version").fetchone()[0])!=(APP,1):
                raise ValueError("Cache schema")
            if {r[0] for r in self.db.execute("SELECT sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'")}!=set(SCHEMA):
                raise ValueError("Cache schema")
            if self.db.execute("SELECT namespace FROM config").fetchall()!=[(self.namespace,)]:
                raise ValueError("Model/config changed; use a new cache")
            if self.db.execute("SELECT COUNT(*) FROM vectors").fetchone()[0]>MAX_ROWS:
                raise ValueError("Cache capacity")
            self.seen.clear();self.hits=0;self.misses=0
            return self
        except BaseException:
            self.db.close();self.db=None
            # A failed first initialization must not masquerade as a valid cache.
            if fd is not None:
                self.path.unlink(missing_ok=True)
            raise

    def __exit__(self,typ,value,tb):
        try:
            if typ is None:
                keys=self.db.execute("SELECT key FROM vectors").fetchall()
                self.db.executemany("DELETE FROM vectors WHERE key=?",((k,) for (k,) in keys if k not in self.seen))
                self.db.commit()
            else:
                self.db.rollback()
        finally:
            self.db.close();self.db=None
        return False

    def encode(self,texts):
        if not isinstance(texts,list) or len(texts)>32:
            raise ValueError("Batch")
        if all(isinstance(t,str) and t.startswith("query: ") for t in texts):
            return self.encoder.encode(texts)
        if self.db is None or not all(isinstance(t,str) and t.startswith("passage: ") and len(t)<=1024 for t in texts):
            raise ValueError("Active cache transaction required")
        out=[];missing={}
        for t in texts:
            key=hashlib.sha256(t.encode("utf-8")).hexdigest()
            self.seen.add(key)
            if len(self.seen)>MAX_ROWS:
                raise ValueError("Cache capacity")
            row=self.db.execute("SELECT vector,digest FROM vectors WHERE key=?",(key,)).fetchone()
            if row is not None:
                raw,sha=row
                if not isinstance(raw,bytes) or len(raw)!=DIM*4 or sha!=digest(key,raw):
                    raise ValueError("Cached vector integrity")
                vals=struct.unpack(FORMAT,raw)
                if any(not math.isfinite(x) for x in vals) or abs(math.fsum(x*x for x in vals)-1)>1e-4:
                    raise ValueError("Cached vector norm")
                self.hits+=1
                out.append(vals)
            else:
                missing.setdefault(key,(t,[]))[1].append(len(out))
                out.append(None)
        if missing:
            vectors=self.encoder.encode([v[0] for v in missing.values()])
            if len(vectors)!=len(missing):
                raise ValueError("Embedding count")
            for (key,(_,positions)),vec in zip(missing.items(),vectors):
                norm=unit_vector(vec)
                raw=struct.pack(FORMAT,*norm)
                self.db.execute("INSERT INTO vectors VALUES(?,?,?)",(key,raw,digest(key,raw)))
                vals=struct.unpack(FORMAT,raw)
                for pos in positions: out[pos]=vals
                self.misses+=1
                self.hits+=len(positions)-1
        return out
