"""Private fixture-only durable journal for observed market batch preparation.

No live transport, scheduler, AWS or automatic recovery/retry. A reserved
slot is not proof that its callback was entered. Local operator is trusted.
"""
from contextlib import contextmanager
import fcntl
import json
import os
import sqlite3
import stat

from .observed_market import canonical, digest, unique, collect, HEX
from .observed_market_batch import prepare
from .research_local_receipts import LocalReceipts
from .research_receipts import timestamp

APP_ID = 0x424B4D52
MAX_BUDGET = 600
MAX_DB_BYTES = 128 * 1024 * 1024
MAX_RECEIPT_BYTES = 128 * 1024
SCHEMA_V1 = (
    "CREATE TABLE scope (budget INTEGER NOT NULL CHECK(budget BETWEEN 1 AND 600))",
    "CREATE TABLE batches (id TEXT PRIMARY KEY, plan TEXT NOT NULL, slots INTEGER NOT NULL, created INTEGER NOT NULL)",
    "CREATE TABLE slots (request_id TEXT NOT NULL, source TEXT NOT NULL, batch_id TEXT NOT NULL REFERENCES batches(id), ordinal INTEGER NOT NULL, PRIMARY KEY(request_id,source), UNIQUE(batch_id,ordinal))",
    "CREATE TABLE starts (batch_id TEXT NOT NULL, ordinal INTEGER NOT NULL, started INTEGER NOT NULL, PRIMARY KEY(batch_id,ordinal), FOREIGN KEY(batch_id,ordinal) REFERENCES slots(batch_id,ordinal))",
    "CREATE TABLE receipts (batch_id TEXT NOT NULL, ordinal INTEGER NOT NULL, payload TEXT NOT NULL, sha256 TEXT NOT NULL, PRIMARY KEY(batch_id,ordinal), FOREIGN KEY(batch_id,ordinal) REFERENCES starts(batch_id,ordinal))",
    "CREATE TABLE closures (batch_id TEXT PRIMARY KEY REFERENCES batches(id), closed INTEGER NOT NULL)",
    "CREATE TRIGGER scope_single BEFORE INSERT ON scope WHEN EXISTS (SELECT 1 FROM scope) BEGIN SELECT RAISE(ABORT,'immutable scope'); END",
) + tuple(
    "CREATE TRIGGER " + table + "_" + operation.lower() + " BEFORE " + operation
    + " ON " + table + " BEGIN SELECT RAISE(ABORT,'append only'); END"
    for table in ("scope", "batches", "slots", "starts", "receipts", "closures")
    for operation in ("UPDATE", "DELETE")
)
SCHEMA = SCHEMA_V1 + (
    "CREATE TABLE reconciliations (batch_id TEXT PRIMARY KEY REFERENCES closures(batch_id), inspected_sha256 TEXT NOT NULL, reconciled INTEGER NOT NULL, operator_ref TEXT NOT NULL, reason TEXT NOT NULL)",
    "CREATE TRIGGER reconciliations_update BEFORE UPDATE ON reconciliations BEGIN SELECT RAISE(ABORT,'append only'); END",
    "CREATE TRIGGER reconciliations_delete BEFORE DELETE ON reconciliations BEGIN SELECT RAISE(ABORT,'append only'); END",
)


class ObservedMarketJournal:
    """One private SQLite file, one writer protocol, no live authority."""
    @classmethod
    def initialize(cls, path, *, budget):
        if type(budget) is not int or not 1 <= budget <= MAX_BUDGET:
            raise ValueError("lifetime fixture budget")
        path = LocalReceipts._path(path)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        os.close(fd)
        db = sqlite3.connect(path)
        try:
            db.execute("PRAGMA synchronous=FULL")
            with db:
                db.execute("BEGIN IMMEDIATE")
                for sql in SCHEMA:
                    db.execute(sql)
                db.execute("INSERT INTO scope VALUES (?)", (budget,))
                db.execute(f"PRAGMA application_id={APP_ID}")
                db.execute("PRAGMA user_version=2")
            fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        finally:
            db.close()
        return cls(path)

    def __init__(self, path):
        path = LocalReceipts._path(path)
        info = path.stat()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_mode & 0o077 or info.st_nlink != 1):
            raise ValueError("private regular journal required")
        self.path = path
        self.file_identity = (info.st_dev, info.st_ino)
        self.db = sqlite3.connect(path.as_uri()+"?mode=rw", uri=True, isolation_level=None, timeout=5)
        try:
            self.db.execute("PRAGMA synchronous=FULL")
            self.db.execute("PRAGMA foreign_keys=ON")
            self.db.execute("PRAGMA recursive_triggers=ON")
            self.db.execute("PRAGMA trusted_schema=OFF")
            cap = MAX_DB_BYTES // self.db.execute("PRAGMA page_size").fetchone()[0]
            if (self.db.execute("PRAGMA journal_mode").fetchone()[0] != "delete"
                    or self.db.execute(f"PRAGMA max_page_count={cap}").fetchone()[0] > cap):
                raise ValueError("journal storage policy")
            self._schema()
        except BaseException:
            self.db.close()
            raise

    def close(self):
        self.db.close()

    def _schema(self):
        if (self.db.execute("PRAGMA application_id").fetchone()[0],
                self.db.execute("PRAGMA user_version").fetchone()[0]) != (APP_ID, 2):
            raise ValueError("unknown journal schema; v1 fixture file requires offline migration")
        actual = {r[0] for r in self.db.execute(
            "SELECT sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'")}
        if actual != set(SCHEMA):
            raise ValueError("unexpected journal schema")

    @contextmanager
    def _tx(self, write=False):
        self.db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        try:
            self._schema()
            yield
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise

    @contextmanager
    def _execution_guard(self):
        """Exclusive cooperative Linux flock, held across fixture callbacks.

        Reconciliation never acquires a lease by elapsed time. The directory
        and database inode must remain under trusted local operator custody.
        """
        fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW)
        try:
            info = os.fstat(fd)
            if (info.st_dev, info.st_ino) != self.file_identity:
                raise ValueError("journal file replaced")
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise ValueError("fixture execution or reconciliation active") from None
            yield
        finally:
            os.close(fd)

    def _require_open(self, batch_id):
        if self.db.execute("SELECT 1 FROM closures WHERE batch_id=?", (batch_id,)).fetchone():
            raise ValueError("batch already closed")

    def _quota(self):
        limit, = self.db.execute("SELECT budget FROM scope").fetchone()
        allocated, = self.db.execute("SELECT COUNT(*) FROM slots").fetchone()
        if not 0 <= allocated <= limit <= MAX_BUDGET:
            raise ValueError("journal budget mismatch")
        return {"limit": limit, "allocated": allocated, "remaining": limit-allocated}

    def quota(self):
        with self._tx():
            return self._quota()

    def _register(self, snapshots, source_names, *, now, search_budget):
        timestamp(now)
        plan = prepare(snapshots, source_names, now=now, search_budget=search_budget)
        bindings = [{k: s[k] for k in ("identity","request_id","observed_at","observation_digest","requested_at")}
                    for s in snapshots]
        frozen = {"schema": "bakata-fixture-market-journal-plan-v1", "plan": plan,
                  "bindings": bindings}
        raw = canonical(frozen)
        batch_id = digest(raw)
        slots = [(s["request_id"], name) for s in snapshots for name in source_names]
        with self._tx(True):
            previous = self.db.execute("SELECT plan FROM batches WHERE id=?", (batch_id,)).fetchone()
            if previous is not None:
                if previous[0] != raw:
                    raise ValueError("plan digest conflict")
                return batch_id, False
            if self.db.execute("SELECT 1 FROM batches b LEFT JOIN closures c ON c.batch_id=b.id WHERE c.batch_id IS NULL LIMIT 1").fetchone():
                raise ValueError("unclosed batch; reconcile locally")
            if len(slots) > self._quota()["remaining"]:
                raise ValueError("lifetime allocation exhausted")
            if any(self.db.execute("SELECT 1 FROM slots WHERE request_id=? AND source=?", pair).fetchone()
                   for pair in slots):
                raise ValueError("slot already allocated; no replay")
            self.db.execute("INSERT INTO batches VALUES (?,?,?,?)", (batch_id, raw, len(slots), now))
            self.db.executemany("INSERT INTO slots VALUES (?,?,?,?)",
                                [(req, name, batch_id, i) for i,(req,name) in enumerate(slots)])
        return batch_id, True

    def _start(self, batch_id, ordinal, now):
        with self._tx(True):
            # A start is a durable marker, not a lease. It cannot expire.
            self._require_open(batch_id)
            self.db.execute("INSERT INTO starts VALUES (?,?,?)", (batch_id, ordinal, timestamp(now)))

    def _finish(self, batch_id, ordinal, state, receipt):
        raw = canonical({"state":state,"receipt":receipt})
        if len(raw.encode("utf-8")) > MAX_RECEIPT_BYTES:
            raise ValueError("receipt storage limit")
        with self._tx(True):
            self._require_open(batch_id)
            self.db.execute("INSERT INTO receipts VALUES (?,?,?,?)", (batch_id, ordinal, raw, digest(raw)))

    def _close(self, batch_id, now):
        with self._tx(True):
            self.db.execute("INSERT INTO closures VALUES (?,?)", (batch_id, timestamp(now)))

    def run_fixture(self, snapshots, source_names, *, now, search_budget, searcher):
        """Allocate entire selection before callbacks; repeat returns readback only.

        An unhandled crash or failed persistence leaves an open batch. There is
        deliberately no automatic resume, reallocation or closure on reopen.
        """
        if not callable(searcher):
            raise ValueError("fixture searcher required")
        # Validate before copying so malformed selections are rejected by prepare.
        prepare(snapshots, source_names, now=now, search_budget=search_budget)
        snapshots = [dict(s) for s in snapshots]
        source_names = tuple(source_names)
        batch_id, created = self._register(snapshots, source_names, now=now, search_budget=search_budget)
        if not created:
            return self.inspect(batch_id)
        with self._execution_guard():
            # Reconciliation might have fenced a newly registered batch
            # before its worker acquired the execution guard.
            with self._tx():
                self._require_open(batch_id)
            return self._execute_fixture(batch_id, snapshots, source_names, now, searcher)

    def _execute_fixture(self, batch_id, snapshots, source_names, now, searcher):
        ordinal = 0
        for snapshot in snapshots:
            for name in source_names:
                self._start(batch_id, ordinal, now)
                try:
                    receipt = collect(snapshot, [name], now=now, searcher=searcher)["receipts"][0]
                    state = receipt["status"]
                except Exception:
                    receipt, state = None, "unconfirmed"
                # A failed finish is not caught: no later slot may be started.
                self._finish(batch_id, ordinal, state, receipt)
                ordinal += 1
                if state != "ok":
                    self._close(batch_id, now)
                    return self.inspect(batch_id)
        self._close(batch_id, now)
        return self.inspect(batch_id)

    def inspect(self, batch_id):
        """Read back verified bindings/receipts without loading product payloads."""
        if not isinstance(batch_id,str) or not HEX.fullmatch(batch_id):
            raise ValueError("batch identity")
        with self._tx():
            return self._inspect(batch_id)

    def _inspect(self, batch_id):
        row = self.db.execute("SELECT plan,slots,created FROM batches WHERE id=?", (batch_id,)).fetchone()
        if row is None:
            raise ValueError("unknown batch")
        raw, count, created = row
        plan = json.loads(raw, object_pairs_hook=unique)
        if canonical(plan) != raw or digest(raw) != batch_id:
            raise ValueError("plan integrity")
        expected = [(binding, source) for binding in plan["bindings"] for source in plan["plan"]["sources"]]
        rows = self.db.execute("""SELECT s.ordinal,s.request_id,s.source,t.started,r.payload,r.sha256
            FROM slots s LEFT JOIN starts t ON t.batch_id=s.batch_id AND t.ordinal=s.ordinal
            LEFT JOIN receipts r ON r.batch_id=s.batch_id AND r.ordinal=s.ordinal
            WHERE s.batch_id=? ORDER BY s.ordinal""", (batch_id,)).fetchall()
        if count != len(rows) or count != len(expected) or count != plan["plan"]["planned_searches"]:
            raise ValueError("slot integrity")
        closed = self.db.execute("SELECT closed FROM closures WHERE batch_id=?", (batch_id,)).fetchone()
        slots = []
        stopped = False
        for i, (ordinal, req, source, started, payload, sha) in enumerate(rows):
            binding, expected_source = expected[i]
            if ordinal != i or req != binding["request_id"] or source != expected_source:
                raise ValueError("slot binding")
            if stopped and started is not None:
                raise ValueError("slot ordering")
            receipt = None
            if started is None:
                if payload is not None or sha is not None:
                    raise ValueError("receipt without reservation")
                state = "not-attempted"
            elif payload is None:
                if sha is not None:
                    raise ValueError("receipt integrity")
                state = "unconfirmed"
            else:
                if len(payload.encode("utf-8")) > MAX_RECEIPT_BYTES or digest(payload) != sha:
                    raise ValueError("receipt integrity")
                data = json.loads(payload, object_pairs_hook=unique)
                if canonical(data) != payload or set(data) != {"state","receipt"}:
                    raise ValueError("receipt encoding")
                state, receipt = data["state"], data["receipt"]
                if state not in ("ok","blocked","http_error","unparseable","unconfirmed"):
                    raise ValueError("receipt state")
                if state == "unconfirmed":
                    if receipt is not None:
                        raise ValueError("unconfirmed receipt")
                elif not isinstance(receipt,dict) or receipt.get("source") != source or receipt.get("status") != state:
                    raise ValueError("receipt binding")
            if state != "ok":
                stopped = True
            slots.append({"binding":binding,"source":source,"state":state,
                          "started":started,"receipt":receipt,"receipt_sha256":sha})
        reconciliation = self.db.execute(
            "SELECT inspected_sha256,reconciled,operator_ref,reason FROM reconciliations WHERE batch_id=?",
            (batch_id,)).fetchone()
        if reconciliation and (not closed or reconciliation[1] != closed[0]):
            raise ValueError("reconciliation closure mismatch")
        if closed and any(s["started"] is not None and s["receipt_sha256"] is None for s in slots):
            raise ValueError("closed with unresolved reservation")
        return {"schema":"bakata-fixture-market-journal-readback-v1","batch_id":batch_id,
                "created":created,"closed":closed[0] if closed else None,
                "state":("complete" if closed and not stopped else "stopped" if closed else "open-unreconciled"),
                "quota":self._quota(),"slots":slots,"fixture_only":True,
                "reconciliation": (dict(zip(("inspected_sha256","reconciled","operator_ref","reason"), reconciliation))
                                   if reconciliation else None),
                "transport_verified":False,"coverage_verified":False,"dispatch_authorized":False,
                "commercial_authorized":False,"spend_authorized":False}

    def reconciliation_preview(self, batch_id):
        """Exact readback fingerprint, not an approval or proof of worker death."""
        result = self.inspect(batch_id)
        if result["state"] != "open-unreconciled":
            raise ValueError("not an open batch")
        return {"batch_id":batch_id, "inspected_sha256":digest(canonical(result)),
                "states":[s["state"] for s in result["slots"]],
                "quota":result["quota"], "dispatch_authorized":False}

    def reconcile_fixture(self, batch_id, *, expected_sha256, operator_ref, reason, now):
        """Explicitly abandon remaining fixture work without releasing allocation.

        Must use a current preview and an operator's stable local reference.
        An unknown started slot stays unconfirmed; no evidence is invented.
        """
        timestamp(now)
        if (not isinstance(batch_id,str) or not HEX.fullmatch(batch_id)
                or not isinstance(expected_sha256,str) or not HEX.fullmatch(expected_sha256)):
            raise ValueError("reconciliation identity")
        import re
        if (not isinstance(operator_ref,str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,80}",operator_ref)
                or reason not in ("interrupted","write-unconfirmed","abandoned-fixture")):
            raise ValueError("operator and reason required")
        with self._execution_guard(), self._tx(True):
            result = self._inspect(batch_id)
            if result["state"] != "open-unreconciled":
                raise ValueError("not an open batch")
            if digest(canonical(result)) != expected_sha256:
                raise ValueError("readback changed; inspect again")
            if now < max([result["created"]] + [s["started"] for s in result["slots"] if s["started"] is not None]):
                raise ValueError("reconciliation time")
            for ordinal, slot in enumerate(result["slots"]):
                if slot["started"] is not None and slot["receipt_sha256"] is None:
                    raw = canonical({"state":"unconfirmed","receipt":None})
                    self.db.execute("INSERT INTO receipts VALUES (?,?,?,?)",
                                    (batch_id,ordinal,raw,digest(raw)))
            self.db.execute("INSERT INTO closures VALUES (?,?)",(batch_id,now))
            self.db.execute("INSERT INTO reconciliations VALUES (?,?,?,?,?)",
                            (batch_id,expected_sha256,now,operator_ref,reason))
            return self._inspect(batch_id)
