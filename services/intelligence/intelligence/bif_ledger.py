"""BIF-07B: private SQLite coordination for bounded synthetic runs only."""
from contextlib import contextmanager
from dataclasses import asdict, dataclass
import json
import os
import re
import sqlite3
import stat
import uuid

from .bif_catalog import Candidate
from .bif_filter import FilterPolicy
from .bif_market import FixtureListing, FixtureSearch, _digest
from .bif_economics import FixtureCosts
from .bif_orchestrator import _allocate, _check, _index, research_plan, execute
from .research_local_receipts import LocalReceipts
from .research_receipts import timestamp
from .dropify_catalog import unique
from .storage import encode

APP_ID = 0x424B4637
MAX_RUNS = 64
MAX_BYTES = 256 * 1024 * 1024
MAX_INPUT_BYTES = 4 * 1024 * 1024
MAX_REPORT_BYTES = 1024 * 1024
MAX_ATTEMPTS = 3
MAX_LEASE = 900
SCHEMA = (
    "CREATE TABLE runs (id TEXT PRIMARY KEY, payload TEXT NOT NULL, state TEXT NOT NULL, stage TEXT NOT NULL, generation INTEGER NOT NULL, token TEXT, lease_until INTEGER, updated INTEGER NOT NULL, checkpoint TEXT, report TEXT, error TEXT)",
    "CREATE TRIGGER immutable_input BEFORE UPDATE OF id,payload ON runs BEGIN SELECT RAISE(ABORT,'immutable run input'); END",
    "CREATE TRIGGER immutable_terminal BEFORE UPDATE ON runs WHEN OLD.state IN ('completed','exhausted') BEGIN SELECT RAISE(ABORT,'terminal run'); END",
    "CREATE TRIGGER no_delete BEFORE DELETE ON runs BEGIN SELECT RAISE(ABORT,'immutable run history'); END",
)


def _pack(value, cap):
    raw = encode(value)
    if len(raw.encode("utf-8")) > cap:
        raise ValueError("Ledger payload budget exceeded")
    return raw


def _unpack(raw, cap):
    if type(raw) is not str or len(raw.encode("utf-8")) > cap:
        raise ValueError("Invalid ledger payload")
    value = json.loads(raw, object_pairs_hook=unique)
    if encode(value) != raw:
        raise ValueError("Noncanonical ledger payload")
    return value


def _run_id(value):
    if type(value) is not str or not re.fullmatch(r"[0-9a-f]{64}", value):
        raise ValueError("Invalid run ID")
    return value


@dataclass(frozen=True, slots=True)
class Lease:
    run_id: str
    generation: int
    token: str
    until: int


def _inputs(frozen, searches, costs):
    _check(frozen)
    s = _index(searches, FixtureSearch, frozen.shortlist)
    c = _index(costs, FixtureCosts, frozen.shortlist)
    searches = tuple(s[i] for i in frozen.shortlist if i in s)
    costs = tuple(c[i] for i in frozen.shortlist if i in c)
    # Bind costs before queueing, not after a worker has acquired a lease.
    reports = research_plan(frozen, searches)
    refs = {row["candidate_id"]: report["report_digest"]
            for report in reports for row in report["results"]}
    if any(item.market_digest != refs[item.candidate_id] or
           item.as_of != frozen.as_of for item in costs):
        raise ValueError("Costs belong to a different market snapshot")
    return dict(schema="bakata-bif-run-input-v1", plan_digest=frozen.digest,
                plan=asdict(frozen), searches=[asdict(x) for x in searches],
                costs=[asdict(x) for x in costs])


def _restore(raw, run_id):
    value = _unpack(raw, MAX_INPUT_BYTES)
    if _digest(value) != run_id or value.get("schema") != "bakata-bif-run-input-v1":
        raise ValueError("Run input digest mismatch")
    p = value["plan"]
    policy = dict(p["policy"])
    for key in ("review_categories", "excluded_categories"):
        policy[key] = tuple(policy[key])
    pages = tuple(tuple(Candidate(**dict(row, categories=tuple(row["categories"]),
                                         quality_flags=tuple(row["quality_flags"])))
                        for row in page) for page in p["pages"])
    frozen = _allocate(now=p["as_of"], policy=FilterPolicy(**policy),
                       page_size=p["page_size"], max_pages=p["max_pages"],
                       history_head=tuple(p["history_head"]) if p["history_head"] is not None else None,
                       pages=pages, truncated=p["truncated"])
    if frozen.digest != value["plan_digest"] or encode(asdict(frozen)) != encode(p):
        raise ValueError("Stored plan mismatch")
    searches = tuple(FixtureSearch(s["candidate_id"], s["status"],
                                   tuple(FixtureListing(**x) for x in s["listings"]))
                     for s in value["searches"])
    costs = tuple(FixtureCosts(**item) for item in value["costs"])
    if encode(_inputs(frozen, searches, costs)) != raw:
        raise ValueError("Stored inputs mismatch")
    return frozen, searches, costs


class FunnelLedger:
    """Trusted private local storage; no external jobs, credentials or timers."""

    @classmethod
    def initialize(cls, path):
        path = LocalReceipts._path(path)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        os.close(fd)
        db = sqlite3.connect(path)
        try:
            db.execute("PRAGMA synchronous=FULL")
            with db:
                db.execute("BEGIN IMMEDIATE")
                for statement in SCHEMA:
                    db.execute(statement)
                db.execute(f"PRAGMA application_id={APP_ID}")
                db.execute("PRAGMA user_version=1")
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
            raise ValueError("Private regular ledger required")
        self.db = sqlite3.connect(path.as_uri() + "?mode=rw", uri=True,
                                  isolation_level=None, timeout=5)
        self.db.row_factory = sqlite3.Row
        try:
            self.db.execute("PRAGMA synchronous=FULL")
            self.db.execute("PRAGMA recursive_triggers=ON")
            cap = MAX_BYTES // self.db.execute("PRAGMA page_size").fetchone()[0]
            if (self.db.execute("PRAGMA journal_mode").fetchone()[0] != "delete"
                    or self.db.execute(f"PRAGMA max_page_count={cap}").fetchone()[0] > cap):
                raise ValueError("Ledger storage policy mismatch")
            self._schema()
        except BaseException:
            self.db.close()
            raise

    def close(self):
        self.db.close()

    def _schema(self):
        if (self.db.execute("PRAGMA application_id").fetchone()[0],
                self.db.execute("PRAGMA user_version").fetchone()[0]) != (APP_ID, 1):
            raise ValueError("Unknown funnel ledger schema")
        actual = {row[0] for row in self.db.execute(
            "SELECT sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'")}
        if actual != set(SCHEMA):
            raise ValueError("Unexpected funnel ledger schema")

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

    def _get(self, run_id):
        row = self.db.execute("SELECT * FROM runs WHERE id=?", (_run_id(run_id),)).fetchone()
        if row is None:
            raise ValueError("Unknown funnel run")
        return row

    def register(self, frozen, searches=(), costs=(), *, now):
        timestamp(now)
        value = _inputs(frozen, searches, costs)
        if now < frozen.as_of:
            raise ValueError("Run cannot precede snapshot")
        raw, run_id = _pack(value, MAX_INPUT_BYTES), _digest(value)
        with self._transaction():
            old = self.db.execute("SELECT payload FROM runs WHERE id=?", (run_id,)).fetchone()
            if old is not None:
                if old[0] != raw:
                    raise ValueError("Run identity conflict")
                return run_id
            if self.db.execute("SELECT COUNT(*) FROM runs").fetchone()[0] >= MAX_RUNS:
                raise ValueError("Ledger run capacity exceeded")
            self.db.execute("INSERT INTO runs VALUES (?,?,'queued','planned',0,NULL,NULL,?,NULL,NULL,NULL)",
                            (run_id, raw, now))
        return run_id

    def claim(self, run_id, *, now, lease_seconds=300):
        timestamp(now)
        if type(lease_seconds) is not int or not 1 <= lease_seconds <= MAX_LEASE:
            raise ValueError("Invalid lease duration")
        until = timestamp(now + lease_seconds)
        with self._transaction():
            row = self._get(run_id)
            if now < row["updated"]:
                raise ValueError("Nonmonotonic run time")
            if row["state"] in ("completed", "exhausted"):
                return None
            if row["state"] == "running" and now < row["lease_until"]:
                return None
            if row["generation"] >= MAX_ATTEMPTS:
                self.db.execute("UPDATE runs SET state='exhausted',token=NULL,lease_until=NULL,updated=?,error='attempt-limit' WHERE id=?",
                                (now, run_id))
                return None
            generation, token = row["generation"] + 1, uuid.uuid4().hex
            self.db.execute("UPDATE runs SET state='running',generation=?,token=?,lease_until=?,updated=?,error=NULL WHERE id=?",
                            (generation, token, until, now, run_id))
            return Lease(run_id, generation, token, until)

    def _owned(self, lease, now):
        timestamp(now)
        if type(lease) is not Lease:
            raise ValueError("Lease required")
        row = self._get(lease.run_id)
        if (row["state"] != "running" or row["generation"] != lease.generation
                or row["token"] != lease.token or row["lease_until"] != lease.until
                or not row["updated"] <= now < lease.until):
            raise ValueError("Expired or superseded lease")
        return row

    def step(self, lease, *, now):
        """Commit one checkpoint or final report; pure work outside the lock.

        Caller supplies trusted UTC time. This local fixture runner never
        retries external effects. CAS fences a worker replaced during work.
        """
        with self._transaction():
            row = self._owned(lease, now)
            stage, raw, checkpoint = row["stage"], row["payload"], row["checkpoint"]
        frozen, searches, costs = _restore(raw, lease.run_id)
        refs = _digest([r["report_digest"] for r in research_plan(frozen, searches)])
        if stage == "planned":
            if checkpoint is not None:
                raise ValueError("Unexpected checkpoint")
            target, result = "researched", None
        elif stage == "researched":
            if checkpoint != refs:
                raise ValueError("Research checkpoint mismatch")
            target = "completed"
            result = _pack(execute(frozen, searches, costs), MAX_REPORT_BYTES)
        else:
            raise ValueError("Unknown checkpoint stage")
        with self._transaction():
            current = self._owned(lease, now)
            if current["stage"] != stage or current["checkpoint"] != checkpoint:
                raise ValueError("Checkpoint CAS conflict")
            if target == "researched":
                self.db.execute("UPDATE runs SET stage=?,checkpoint=?,updated=? WHERE id=?",
                                (target, refs, now, lease.run_id))
            else:
                self.db.execute("UPDATE runs SET stage=?,state='completed',report=?,token=NULL,lease_until=NULL,updated=? WHERE id=?",
                                (target, result, now, lease.run_id))
        return target

    def fail(self, lease, *, now):
        """Explicit local failure; preserve checkpoint and bounded retry count."""
        with self._transaction():
            row = self._owned(lease, now)
            state = "exhausted" if row["generation"] >= MAX_ATTEMPTS else "queued"
            self.db.execute("UPDATE runs SET state=?,token=NULL,lease_until=NULL,updated=?,error='local-step-failed' WHERE id=?",
                            (state, now, lease.run_id))
            return state

    def status(self, run_id):
        self._schema()
        row = self._get(run_id)
        return dict(run_id=run_id, state=row["state"], stage=row["stage"],
                    attempts=row["generation"], lease_until=row["lease_until"],
                    checkpoint=row["checkpoint"], updated=row["updated"],
                    error=row["error"], mode="synthetic", commercial_authorized=False)

    def _completed_inputs(self, run_id):
        """Private terminal read, recomputed against frozen fixture inputs."""
        self._schema()
        row = self._get(run_id)
        if row["state"] != "completed":
            return None
        if row["stage"] != "completed":
            raise ValueError("Invalid terminal stage")
        report = _unpack(row["report"], MAX_REPORT_BYTES)
        frozen, searches, costs = _restore(row["payload"], run_id)
        refs = _digest([r["report_digest"] for r in research_plan(frozen, searches)])
        if row["checkpoint"] != refs:
            raise ValueError("Stored checkpoint mismatch")
        if report != execute(frozen, searches, costs):
            raise ValueError("Stored report mismatch")
        return frozen, costs, report

    def completed_plan(self, run_id):
        """Read verified terminal plan and report; no raw fixture inputs exposed."""
        result = self._completed_inputs(run_id)
        return None if result is None else (result[0], result[2])

    def result(self, run_id):
        result = self.completed_plan(run_id)
        return None if result is None else result[1]
