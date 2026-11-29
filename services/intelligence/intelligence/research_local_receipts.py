"""Disk-backed synthetic research receipts, independent of AWS/Moto.

Trusted private local filesystem only. Shares the fixture protocol, not an AWS
API emulator. No connector, network, live credentials or automatic retry.
"""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import stat
import uuid

from .research_receipts import ResearchReceipts
from .dropify_catalog import MAX_BYTES, unique
from .storage import encode

APP_ID=0x424B5233
SCHEMA=(
    "CREATE TABLE ledger (pk TEXT NOT NULL, sk TEXT NOT NULL, payload TEXT NOT NULL CHECK(length(payload)<=16384), PRIMARY KEY(pk,sk))",
    "CREATE TABLE evidence (key TEXT PRIMARY KEY NOT NULL, attempt TEXT NOT NULL, version TEXT NOT NULL UNIQUE, sha TEXT NOT NULL, raw BLOB NOT NULL)",
    "CREATE TRIGGER evidence_no_update BEFORE UPDATE ON evidence BEGIN SELECT RAISE(ABORT,'immutable evidence'); END",
    "CREATE TRIGGER evidence_no_delete BEFORE DELETE ON evidence BEGIN SELECT RAISE(ABORT,'immutable evidence'); END",
    "CREATE TRIGGER evidence_no_replace BEFORE INSERT ON evidence WHEN EXISTS(SELECT 1 FROM evidence WHERE key=NEW.key OR version=NEW.version) BEGIN SELECT RAISE(ABORT,'immutable evidence'); END",
)


class LocalReceipts(ResearchReceipts):
    """Explicit initialization; reopening never creates or repairs a ledger."""

    @staticmethod
    def _path(path):
        path=Path(path)
        if not path.is_absolute() or path.is_symlink() or path.parent.is_symlink():
            raise ValueError("Absolute private local ledger required")
        parent=path.parent.stat()
        if parent.st_uid!=os.getuid() or not stat.S_ISDIR(parent.st_mode) or parent.st_mode & 0o077:
            raise ValueError("Private ledger directory required")
        return path

    @classmethod
    def initialize(cls,path):
        path=cls._path(path)
        fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
        os.close(fd)
        db=sqlite3.connect(path)
        try:
            db.execute("PRAGMA synchronous=FULL")
            with db:
                db.execute("BEGIN IMMEDIATE")
                for statement in SCHEMA:
                    db.execute(statement)
                db.execute(f"PRAGMA application_id={APP_ID}")
                db.execute("PRAGMA user_version=1")
            fd=os.open(path.parent,os.O_RDONLY|os.O_DIRECTORY)
            try: os.fsync(fd)
            finally: os.close(fd)
        finally:
            db.close()
        return cls(path)

    def __init__(self,path):
        path=self._path(path)
        info=path.stat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid!=os.getuid() or info.st_mode & 0o077 or info.st_nlink!=1:
            raise ValueError("Private regular ledger required")
        self.db=sqlite3.connect(path.as_uri()+"?mode=rw",uri=True,isolation_level=None,timeout=5)
        try:
            self.db.execute("PRAGMA synchronous=FULL")
            self.db.execute("PRAGMA busy_timeout=5000")
            self.db.execute("PRAGMA recursive_triggers=ON")
            if self.db.execute("PRAGMA journal_mode").fetchone()[0]!="delete":
                raise ValueError("Unexpected journal mode")
            self._schema()
        except BaseException:
            self.db.close()
            raise

    def close(self):
        self.db.close()

    def _schema(self):
        if (self.db.execute("PRAGMA application_id").fetchone()[0],self.db.execute("PRAGMA user_version").fetchone()[0])!=(APP_ID,1):
            raise ValueError("Unknown local receipt schema")
        actual={row[0] for row in self.db.execute("SELECT sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'")}
        if actual!=set(SCHEMA):
            raise ValueError("Unexpected local receipt schema")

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

    @staticmethod
    def _parts(key):
        return key["pk"]["S"],key["sk"]["S"]

    def _read(self,key):
        row=self.db.execute("SELECT payload FROM ledger WHERE pk=? AND sk=?",self._parts(key)).fetchone()
        if row is None:
            return None
        raw=row[0]
        if not isinstance(raw,str) or len(raw)>16384:
            raise ValueError("Invalid local receipt")
        value=json.loads(raw,object_pairs_hook=unique)
        if not isinstance(value,dict) or encode(value)!=raw:
            raise ValueError("Invalid local receipt")
        return value

    def _put(self,key,old,new):
        return ("put",key,old,new)

    def _check(self,key,old):
        return ("check",key,old,None)

    def _txn(self,*items):
        with self._transaction():
            for kind,key,old,new in items:
                if self._read(key)!=old:
                    raise ValueError("Local receipt conflict")
                if kind=="check":
                    continue
                if kind!="put":
                    raise ValueError("Unexpected local operation")
                pk,sk=self._parts(key)
                raw=encode(new)
                if old is None:
                    self.db.execute("INSERT INTO ledger VALUES (?,?,?)",(pk,sk,raw))
                else:
                    self.db.execute("UPDATE ledger SET payload=? WHERE pk=? AND sk=?",(raw,pk,sk))

    def _read_evidence(self,key,attempt,version=None):
        row=self.db.execute("SELECT attempt,version,sha,length(raw) FROM evidence WHERE key=?",(key,)).fetchone()
        if row is None:
            raise ValueError("No saved evidence; reservation remains blocked")
        owner,vid,digest,size=row
        if owner!=attempt or (version is not None and version!=vid) or not 0<size<=MAX_BYTES:
            raise ValueError("Local evidence identity mismatch")
        raw=self.db.execute("SELECT raw FROM evidence WHERE key=?",(key,)).fetchone()[0]
        if not isinstance(raw,bytes) or len(raw)!=size or hashlib.sha256(raw).hexdigest()!=digest:
            raise ValueError("Local evidence digest mismatch")
        return raw,digest,vid

    def persist(self,plan,page,attempt,raw,*,now):
        reservation=self._reserved(plan,page,attempt)
        self._validate(raw,plan,page,reservation[2],reservation[3],now)
        digest=hashlib.sha256(raw).hexdigest()
        key=self._object_key(plan,page)
        version=uuid.uuid4().hex
        # Commit evidence separately so that interruption before final CAS can
        # be reconciled without repeating the original capture.
        with self._transaction():
            self._reserved(plan,page,attempt)
            self.db.execute("INSERT INTO evidence VALUES (?,?,?,?,?)",(key,attempt,version,digest,raw))
        verified,actual,vid=self._read_evidence(key,attempt,version)
        if verified!=raw or actual!=digest:
            raise ValueError("Local evidence readback mismatch")
        return self._finish(plan,page,attempt,now,reservation,verified,actual,vid)
