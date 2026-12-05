"""BIF-11A: append-only synthetic proposal reviews, never commercial approval."""
from contextlib import contextmanager
import os
import re
import sqlite3
import stat

from .bif_experiments import prepare
from .bif_ledger import _pack, _unpack, _run_id
from .bif_market import _digest
from .research_local_receipts import LocalReceipts
from .research_receipts import timestamp

APP_ID = 0x424B4638
MAX_BYTES = 32 * 1024 * 1024
MAX_EVENTS = 2048
MAX_HISTORY = 64
MAX_EVENT = 8192
ZERO = "0" * 64
ACTIONS = ("accept-for-fixture-review", "reject", "defer", "revoke")
SCHEMA = (
    "CREATE TABLE reviews (seq INTEGER PRIMARY KEY, id TEXT NOT NULL UNIQUE, candidate TEXT NOT NULL, digest TEXT NOT NULL UNIQUE, payload TEXT NOT NULL)",
    "CREATE INDEX review_candidate ON reviews(candidate,seq)",
    "CREATE TRIGGER no_update BEFORE UPDATE ON reviews BEGIN SELECT RAISE(ABORT,'append-only review'); END",
    "CREATE TRIGGER no_delete BEFORE DELETE ON reviews BEGIN SELECT RAISE(ABORT,'append-only review'); END",
    "CREATE TRIGGER no_replace BEFORE INSERT ON reviews WHEN EXISTS(SELECT 1 FROM reviews WHERE id=NEW.id OR digest=NEW.digest OR seq=NEW.seq) BEGIN SELECT RAISE(ABORT,'duplicate review'); END",
)


def _candidate(value):
    if type(value) is not str or not re.fullmatch(r"synthetic:dropify:7:[1-9][0-9]{0,29}", value):
        raise ValueError("Synthetic candidate required")
    return value


def _ref(value):
    if type(value) is not str or not re.fullmatch(r"fixture-[A-Za-z0-9_-]{1,96}", value):
        raise ValueError("Opaque fixture reference required")
    return value


def _eligible(preview, row):
    return (preview["hypothetical_budget_respected"] is True
            and row["draft"] is not None and row["campaign"] is not None
            and row["campaign"]["status"] == "scenario-review-ready")


def _review_input(funnel, run_id, candidate, assumptions, budget, now):
    preview = prepare(funnel, run_id, assumptions, budget=budget, now=now)
    matches = [row for row in preview["rows"] if row["candidate_id"] == _candidate(candidate)]
    if len(matches) != 1:
        raise ValueError("Candidate outside proposal")
    return preview, matches[0]


class FixtureReviewLedger:
    """Separate private database; actor references are not authenticated users."""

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
        st = path.stat()
        if (not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid()
                or st.st_mode & 0o077 or st.st_nlink != 1):
            raise ValueError("Private regular review ledger required")
        self.db = sqlite3.connect(path.as_uri()+"?mode=rw", uri=True,
                                  isolation_level=None, timeout=5)
        try:
            self.db.execute("PRAGMA synchronous=FULL")
            self.db.execute("PRAGMA recursive_triggers=ON")
            cap = MAX_BYTES // self.db.execute("PRAGMA page_size").fetchone()[0]
            if (self.db.execute("PRAGMA journal_mode").fetchone()[0] != "delete"
                    or self.db.execute(f"PRAGMA max_page_count={cap}").fetchone()[0] > cap):
                raise ValueError("Review storage policy mismatch")
            self._schema()
        except BaseException:
            self.db.close()
            raise

    def close(self):
        self.db.close()

    def _schema(self):
        if (self.db.execute("PRAGMA application_id").fetchone()[0],
                self.db.execute("PRAGMA user_version").fetchone()[0]) != (APP_ID, 1):
            raise ValueError("Unknown fixture review schema")
        if {x[0] for x in self.db.execute(
                "SELECT sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'")} != set(SCHEMA):
            raise ValueError("Unexpected fixture review schema")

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

    def history(self, candidate):
        self._schema()
        rows = self.db.execute("SELECT id,digest,payload FROM reviews WHERE candidate=? ORDER BY seq LIMIT ?",
                               (_candidate(candidate), MAX_HISTORY+1)).fetchall()
        if len(rows) > MAX_HISTORY:
            raise ValueError("Review history capacity exceeded")
        previous, last_at = ZERO, 0
        events = []
        for ident, digest, raw in rows:
            event = _unpack(raw, MAX_EVENT)
            if (event["id"] != ident or event["candidate_id"] != candidate
                    or event["previous_sha256"] != previous or _digest(event) != digest
                    or event["schema"] != "bakata-bif-fixture-review-v1"
                    or event["mode"] != "synthetic" or event["action"] not in ACTIONS
                    or any(event[k] is not False for k in ("commercial_authorized",
                        "spend_authorized", "execution_authorized", "woo_mutation",
                        "actor_authenticated"))):
                raise ValueError("Review chain integrity failure")
            _ref(event["id"])
            _ref(event["actor_ref"])
            _ref(event["reason_ref"])
            for k in ("run_id", "report_digest", "preview_digest"):
                _run_id(event[k])
            at = timestamp(event["decided_at"])
            if at < last_at:
                raise ValueError("Review chronology failure")
            events.append(dict(event, sha256=digest))
            previous, last_at = digest, at
        return events

    def preview(self, funnel, run_id, candidate, assumptions=(), *, budget, now):
        proposal, row = _review_input(funnel, run_id, candidate, assumptions, budget, now)
        events = self.history(candidate)
        return dict(schema="bakata-bif-review-preview-v1", mode="synthetic",
                    run_id=run_id, candidate_id=candidate,
                    preview_digest=proposal["preview_digest"],
                    report_digest=proposal["report_digest"],
                    previous_sha256=events[-1]["sha256"] if events else ZERO,
                    fixture_review_possible=_eligible(proposal, row),
                    actor_authenticated=False, commercial_authorized=False)

    def _append(self, candidate, history, *, event_id, actor_ref, reason_ref,
                action, run_id, report_digest, preview_digest, now, expected_previous):
        event_id, actor_ref, reason_ref = map(_ref, (event_id, actor_ref, reason_ref))
        _run_id(expected_previous)
        previous = history[-1]["sha256"] if history else ZERO
        if previous != expected_previous:
            raise ValueError("Review head changed")
        if history and now < history[-1]["decided_at"]:
            raise ValueError("Review time precedes history")
        if (len(history) >= MAX_HISTORY or
                self.db.execute("SELECT COUNT(*) FROM reviews").fetchone()[0] >= MAX_EVENTS):
            raise ValueError("Review capacity reached")
        if self.db.execute("SELECT 1 FROM reviews WHERE id=?", (event_id,)).fetchone():
            raise ValueError("Review event ID already used")
        event = dict(schema="bakata-bif-fixture-review-v1", mode="synthetic",
                     id=event_id, candidate_id=candidate, action=action,
                     run_id=run_id, report_digest=report_digest, preview_digest=preview_digest,
                     previous_sha256=previous, actor_ref=actor_ref, reason_ref=reason_ref,
                     decided_at=now, actor_authenticated=False, commercial_authorized=False,
                     spend_authorized=False, execution_authorized=False, woo_mutation=False)
        digest = _digest(event)
        self.db.execute("INSERT INTO reviews(id,candidate,digest,payload) VALUES (?,?,?,?)",
                        (event_id, candidate, digest, _pack(event, MAX_EVENT)))
        return dict(event, sha256=digest)

    def record(self, funnel, run_id, candidate, assumptions=(), *, budget, now,
               event_id, action, actor_ref, reason_ref, expected_preview, expected_previous):
        timestamp(now)
        _run_id(expected_preview)
        if action not in ACTIONS[:-1]:
            raise ValueError("Only fixture review actions allowed")
        with self._transaction():
            # Completed funnel input is immutable via its own ledger. Never
            # consume a client-provided report or convert to DecisionLedger.
            proposal, row = _review_input(funnel, run_id, candidate, assumptions, budget, now)
            if proposal["preview_digest"] != expected_preview:
                raise ValueError("Proposal changed")
            if action == ACTIONS[0] and not _eligible(proposal, row):
                raise ValueError("Fixture proposal not review-ready")
            return self._append(candidate, self.history(candidate), event_id=event_id,
                                actor_ref=actor_ref, reason_ref=reason_ref, action=action,
                                run_id=run_id, report_digest=proposal["report_digest"],
                                preview_digest=expected_preview, now=now,
                                expected_previous=expected_previous)

    def revoke(self, candidate, *, event_id, actor_ref, reason_ref, expected_previous, now):
        """Withdraw a prior fixture acceptance even after its evidence expires."""
        timestamp(now)
        with self._transaction():
            history = self.history(candidate)
            if not history or history[-1]["action"] != ACTIONS[0]:
                raise ValueError("No current fixture acceptance to revoke")
            prior = history[-1]
            return self._append(candidate, history, event_id=event_id, actor_ref=actor_ref,
                                reason_ref=reason_ref, action="revoke", run_id=prior["run_id"],
                                report_digest=prior["report_digest"],
                                preview_digest=prior["preview_digest"], now=now,
                                expected_previous=expected_previous)

    def status(self, funnel, run_id, candidate, assumptions=(), *, budget, now):
        timestamp(now)
        _run_id(run_id)
        events = self.history(candidate)
        prior = events[-1] if events else None
        state = prior["action"] if prior else "undecided"
        current = False
        if state == ACTIONS[0]:
            try:
                proposal, row = _review_input(funnel, run_id, candidate, assumptions, budget, now)
                current = (prior["decided_at"] <= now and prior["run_id"] == run_id
                           and prior["preview_digest"] == proposal["preview_digest"]
                           and _eligible(proposal, row))
            except (ValueError, TypeError, KeyError, sqlite3.Error):
                current = False
            if not current:
                state = "requires-revalidation"
        return dict(state=state, fixture_review_current=current,
                    latest=prior, actor_authenticated=False, commercial_authorized=False,
                    spend_authorized=False, execution_authorized=False, woo_mutation=False)
