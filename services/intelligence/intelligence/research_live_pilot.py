"""Bounded live-pilot coordinator; no transport or credential handling.

A trusted launcher supplies the one-page invocation. This module is not a
network boundary and does not enable any fixture runtime. One dedicated,
never-recreated ledger per deployment is the admission authority.
"""
from contextlib import closing, contextmanager
from datetime import datetime, timezone
import hashlib
import os
from pathlib import Path
import re
import sqlite3
import stat
import time
import uuid

from .dropify_bridge import BridgeArchive, decode, MAX_CATALOG_PAGE
from .dropify_capture import approval, policy, MAX_PAGES_PER_RUN
from .research_receipts import timestamp

APP_ID = 0x424B4C50
SCHEMA = (
    "CREATE TABLE pilot (slot INTEGER PRIMARY KEY CHECK(slot=1), run TEXT NOT NULL, store TEXT NOT NULL, last INTEGER NOT NULL, until INTEGER NOT NULL, operator TEXT NOT NULL, source_ref TEXT NOT NULL, state TEXT NOT NULL, next_page INTEGER NOT NULL, last_id TEXT NOT NULL, last_at INTEGER NOT NULL, not_before INTEGER NOT NULL)",
    "CREATE TABLE pages (page INTEGER PRIMARY KEY CHECK(page BETWEEN 1 AND 3), attempt TEXT NOT NULL UNIQUE, reserved_at INTEGER NOT NULL, state TEXT NOT NULL, raw BLOB, sha TEXT, rows INTEGER, captured_at INTEGER)",
    "CREATE TRIGGER pilot_no_delete BEFORE DELETE ON pilot BEGIN SELECT RAISE(ABORT,'pilot immutable identity'); END",
    "CREATE TRIGGER pages_no_delete BEFORE DELETE ON pages BEGIN SELECT RAISE(ABORT,'immutable page'); END",
    "CREATE TRIGGER pages_archived_no_update BEFORE UPDATE ON pages WHEN OLD.state='archived' BEGIN SELECT RAISE(ABORT,'immutable archive'); END",
    "CREATE TRIGGER pages_no_replace BEFORE INSERT ON pages WHEN EXISTS(SELECT 1 FROM pages WHERE page=NEW.page OR attempt=NEW.attempt) BEGIN SELECT RAISE(ABORT,'immutable reservation'); END",
)
WINDOW_SCHEMA = (
    SCHEMA[0].replace("last INTEGER NOT NULL", "first INTEGER NOT NULL, last INTEGER NOT NULL"),
    SCHEMA[1].replace("BETWEEN 1 AND 3", f"BETWEEN 1 AND {MAX_CATALOG_PAGE}"),
    *SCHEMA[2:],
)


def _path(path):
    path = Path(path)
    if not path.is_absolute() or path.is_symlink() or path.parent.is_symlink():
        raise ValueError("Private absolute pilot ledger required")
    parent = path.parent.stat()
    if not stat.S_ISDIR(parent.st_mode) or parent.st_uid != os.getuid() or parent.st_mode & 0o077:
        raise ValueError("Private pilot directory required")
    return path


def _plan(plan, now):
    timestamp(now)
    if (not isinstance(plan, dict) or plan != policy(plan["run"], plan["store"],
            plan["first"], plan["last"], plan["until"], plan["operator"], plan["source_ref"])
            or not re.fullmatch(r"pilot-[A-Za-z0-9_-]{1,58}", plan["run"])
            or not 1 <= plan["first"] <= plan["last"] <= MAX_CATALOG_PAGE
            or plan["last"]-plan["first"] >= MAX_PAGES_PER_RUN
            or not re.fullmatch(r"[0-9a-f]{64}", plan["source_ref"])
            or not now < plan["until"] <= now + 1800):
        raise ValueError("Exact current bounded pilot authorization required")
    return plan


class PilotLedger:
    @classmethod
    def initialize(cls, path, plan, *, now, predecessor=None):
        path = _path(path)
        _plan(plan, now)
        extended = plan["first"] != 1 or plan["last"] > 3
        last_id, last_at, not_before = "0", 0, 0
        if plan["first"] > 1:
            if type(predecessor) is not cls:
                raise ValueError("Verified closed predecessor required; never skip pages")
            prior = predecessor.status()
            sealed = prior["state"] == "window-sealed"
            if (prior["state"] not in ("pilot-limit","window-sealed") or prior["store"] != plan["store"]
                    or (not sealed and prior["last"]+1 != plan["first"])
                    or (sealed and not prior.get("first",1) < plan["first"] <= plan["last"] <= prior["last"])
                    or prior["next_page"] != plan["first"]
                    or prior["run"] == plan["run"] or prior["source_ref"] != plan["source_ref"]):
                raise ValueError("Predecessor continuity or immutable source mismatch")
            # Revalidate immutable saved evidence, not only the mutable summary.
            prior_first = prior.get("first", 1)
            rows = predecessor.db.execute("SELECT * FROM pages ORDER BY page").fetchall()
            if [p["page"] for p in rows] != list(range(prior_first, prior["next_page"])):
                raise ValueError("Incomplete predecessor")
            boundary_id, boundary_at = None, None
            for p in rows:
                if p["state"] != "archived" or hashlib.sha256(p["raw"]).hexdigest() != p["sha"]:
                    raise ValueError("Unverified predecessor evidence")
                at, data = decode(p["raw"], datetime.fromtimestamp(now, timezone.utc))
                captured = int(datetime.fromisoformat(at).timestamp())
                ids = [int(r["external_id"]) for r in data["rows"]]
                if (data["store_id"] != plan["store"] or data["page"] != p["page"]
                        or data["approval_ref"] != approval(prior["run"], p["page"])
                        or data["query_sha256"] != hashlib.sha256(b"").hexdigest()
                        or data["page_size"] != 10 or not data["possible_next"]
                        or len(data["rows"]) != p["rows"] or captured != p["captured_at"]
                        or not p["reserved_at"] <= captured < prior["until"]
                        or ids != sorted(set(ids))
                        or (boundary_id is not None and ids and ids[0] <= boundary_id)
                        or (boundary_at is not None and captured <= boundary_at)):
                    raise ValueError("Predecessor scope or chronology mismatch")
                boundary_id, boundary_at = ids[-1], captured
            if (str(boundary_id), boundary_at) != (prior["last_id"], prior["last_at"]):
                raise ValueError("Predecessor boundary mismatch")
            last_id, last_at = prior["last_id"], prior["last_at"]
            not_before = max(prior["not_before"], last_at+10)
        elif predecessor is not None:
            raise ValueError("No predecessor for page one")
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        os.close(fd)
        with closing(sqlite3.connect(path)) as db:
            db.execute("PRAGMA synchronous=FULL")
            with db:
                db.execute("BEGIN IMMEDIATE")
                for statement in WINDOW_SCHEMA if extended else SCHEMA:
                    db.execute(statement)
                db.execute(f"PRAGMA application_id={APP_ID}")
                db.execute(f"PRAGMA user_version={2 if extended else 1}")
                keys = ("run","store",*(("first",) if extended else ()),"last","until","operator","source_ref")
                values = tuple(plan[k] for k in keys) + ("ready",plan["first"],last_id,last_at,not_before)
                db.execute("INSERT INTO pilot VALUES(1,"+",".join("?" for _ in values)+")", values)
        fd = os.open(path.parent, os.O_DIRECTORY | os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        return cls(path)

    def __init__(self, path, *, read_only=False):
        path = _path(path)
        if read_only and (path.resolve() != path or any(os.path.lexists(str(path)+suffix)
                for suffix in ('-journal', '-wal', '-shm'))):
            raise ValueError("Closed canonical historical ledger required")
        info = path.stat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o027 or info.st_nlink != 1:
            raise ValueError("Private pilot ledger required")
        self.path = path
        self.db = sqlite3.connect(path.as_uri()+("?mode=ro" if read_only else "?mode=rw"),
                                  uri=True, isolation_level=None, timeout=5)
        self.db.row_factory = sqlite3.Row
        try:
            if read_only:
                self.db.execute("PRAGMA query_only=ON")
                if self.db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                    raise ValueError("Historical ledger integrity failure")
            else:
                self.db.execute("PRAGMA synchronous=FULL")
            if self.db.execute("PRAGMA journal_mode").fetchone()[0] != "delete":
                raise ValueError("Unexpected journal mode")
            version = self.db.execute("PRAGMA user_version").fetchone()[0]
            if (self.db.execute("PRAGMA application_id").fetchone()[0] != APP_ID or version not in (1,2)
                    or {r[0] for r in self.db.execute("SELECT sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'")} != set(SCHEMA if version==1 else WINDOW_SCHEMA)):
                raise ValueError("Unknown pilot ledger")
            self.status()
        except BaseException:
            self.db.close()
            raise

    def close(self):
        self.db.close()

    @contextmanager
    def _txn(self):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise

    def status(self):
        row = self.db.execute("SELECT * FROM pilot WHERE slot=1").fetchone()
        if row is None or row["state"] not in ("ready","reserved","saved","terminal-page-observed","pilot-limit","window-sealed"):
            raise ValueError("Unknown pilot state")
        return dict(row)

    def seal_window(self):
        """Explicit operator handoff after teardown, not retry/resume authority.

        Only v2, ready, nonempty, fully archived windows can close early. A
        reserved/saved page is uncertainty, not a checkpoint that may be skipped.
        The caller must independently confirm egress closure and scoped teardown.
        """
        with self._txn():
            s = self.status()
            if (self.db.execute("PRAGMA user_version").fetchone()[0] != 2
                    or s["state"] not in ("ready","window-sealed")
                    or not s["first"] < s["next_page"] <= s["last"]):
                raise ValueError("Only an explicit archived partial v2 window can seal")
            rows = self.db.execute("SELECT * FROM pages ORDER BY page").fetchall()
            if ([r["page"] for r in rows] != list(range(s["first"],s["next_page"]))
                    or any(r["state"] != "archived" or hashlib.sha256(r["raw"]).hexdigest() != r["sha"] for r in rows)):
                raise ValueError("Unresolved or changed window; never skip a reservation")
            self.db.execute("UPDATE pilot SET state='window-sealed' WHERE slot=1")
            return {"schema":"bakata-live-window-close-v1","run":s["run"],
                    "first":s["first"],"last":s["last"],"next_page":s["next_page"],
                    "page_sha256":[r["sha"] for r in rows]}

    def start_page(self, *, now):
        timestamp(now)
        with self._txn():
            s = self.status()
            if (s["state"] != "ready" or not now < s["until"] <= now+1800
                    or now < s["not_before"]
                    or not s.get("first",1) <= s["next_page"] <= s["last"] <= MAX_CATALOG_PAGE
                    or s["last"]-s.get("first",1) >= MAX_PAGES_PER_RUN):
                raise ValueError("Pilot blocked, expired or complete")
            page = s["next_page"]
            attempt = uuid.uuid4().hex
            self.db.execute("INSERT INTO pages(page,attempt,reserved_at,state) VALUES(?,?,?,'reserved')",
                            (page,attempt,now))
            self.db.execute("UPDATE pilot SET state='reserved' WHERE slot=1")
        return {k:s[k] for k in ("run","store","until")} | {"page":page,"attempt":attempt}

    def _reservation(self, scope, state):
        s = self.status()
        expected = {k:s[k] for k in ("run","store","until")} | {"page":s["next_page"],"attempt":scope["attempt"]}
        p = self.db.execute("SELECT * FROM pages WHERE page=?", (s["next_page"],)).fetchone()
        if scope != expected or s["state"] != state or p is None or p["state"] != state or p["attempt"] != scope["attempt"]:
            raise ValueError("No matching reserved page")
        return s,p

    def _validate(self, scope, raw, s, p, now):
        timestamp(now)
        at, data = decode(raw, datetime.fromtimestamp(now, timezone.utc))
        captured = int(datetime.fromisoformat(at).timestamp())
        if ((data["store_id"],data["page"],data["page_size"],data["approval_ref"],data["query_sha256"])
                != (scope["store"],scope["page"],10,approval(scope["run"],scope["page"]),hashlib.sha256(b"").hexdigest())
                or not p["reserved_at"] <= captured <= now or captured >= s["until"]
                or captured <= s["last_at"]):
            raise ValueError("Projected page scope or chronology mismatch")
        ids = [int(r["external_id"]) for r in data["rows"]]
        if ids != sorted(ids) or (ids and ids[0] <= int(s["last_id"])):
            raise ValueError("Non-increasing or overlapping catalog IDs")
        return data,captured,str(ids[-1]) if ids else s["last_id"]

    def save(self, scope, raw, *, now):
        with self._txn():
            s,p = self._reservation(scope,"reserved")
            data,at,_ = self._validate(scope,raw,s,p,now)
            self.db.execute("UPDATE pages SET state='saved',raw=?,sha=?,rows=?,captured_at=? WHERE page=?",
                            (raw,hashlib.sha256(raw).hexdigest(),len(data["rows"]),at,scope["page"]))
            self.db.execute("UPDATE pilot SET state='saved' WHERE slot=1")

    def archive_saved(self, archive, *, now):
        """Only existing saved evidence; never invoke the launcher."""
        timestamp(now)
        with self._txn():
            s = self.status()
            if s["state"] != "saved":
                raise ValueError("No saved evidence to reconcile")
            p = self.db.execute("SELECT * FROM pages WHERE page=?", (s["next_page"],)).fetchone()
            if p is None:
                raise ValueError("Missing saved page")
            scope = {k:s[k] for k in ("run","store","until")} | {"page":p["page"],"attempt":p["attempt"]}
            s,p = self._reservation(scope,"saved")
            raw = p["raw"]
            data,at,last_id = self._validate(scope,raw,s,p,now)
            if hashlib.sha256(raw).hexdigest() != p["sha"] or len(data["rows"]) != p["rows"] or at != p["captured_at"]:
                raise ValueError("Saved evidence mismatch")
            result = archive.ingest(raw,s["operator"],datetime.fromtimestamp(now,timezone.utc))
            if result["sha256"] != p["sha"]:
                raise ValueError("Archive identity mismatch")
            state = ("terminal-page-observed" if not data["possible_next"] else
                     "pilot-limit" if p["page"]==s["last"] else "ready")
            self.db.execute("UPDATE pages SET state='archived' WHERE page=?", (p["page"],))
            self.db.execute("UPDATE pilot SET state=?,next_page=?,last_id=?,last_at=?,not_before=? WHERE slot=1",
                            (state,p["page"]+1,last_id,at,now+10))
            return {"state":state,"page":p["page"],"rows":p["rows"],"sha256":p["sha"],
                    "coverage_verified":False,"provider_total_verified":False}


def run(ledger, archive, launch_page, *, clock=time.time, sleep=time.sleep):
    """One bounded execution; launch_page is a reviewed external isolated launcher.

    No CLI enables transport here. The launcher must enforce deadline, exact
    container identity, egress and no retries independently. An exception
    retains a reserved page forever until explicit reconciliation.
    """
    if type(ledger) is not PilotLedger or type(archive) is not BridgeArchive:
        raise ValueError("Dedicated pilot ledger and bridge archive required")
    if ledger.status()["state"] != "ready":
        raise ValueError("Review interrupted or closed pilot; never retry")
    summaries = []
    while ledger.status()["state"] == "ready":
        wait = max(0,ledger.status()["not_before"]-int(clock()))
        if wait:
            sleep(wait)
        scope = ledger.start_page(now=int(clock()))
        remaining = scope["until"]-clock()
        if remaining <= 0:
            raise ValueError("Pilot expired after reservation")
        raw = launch_page(scope,timeout=min(35,remaining))
        ledger.save(scope,raw,now=int(clock()))
        summaries.append(ledger.archive_saved(archive,now=int(clock())))
    return {"state":ledger.status()["state"],"pages":summaries,
            "observations":sum(p["rows"] for p in summaries),
            "coverage_verified":False,"provider_total_verified":False}
