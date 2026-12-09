"""SQLite archive of market runs: receipts, listings and match decisions."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import sqlite3

APPLICATION_ID = 0x424B4D4B  # "BKMK"
SCHEMA_VERSION = 2
SCHEMA_V2 = """
CREATE TABLE IF NOT EXISTS review_queue(candidate_id TEXT NOT NULL, source TEXT NOT NULL, external_id TEXT NOT NULL,
  candidate_key TEXT NOT NULL, listing_key TEXT NOT NULL, market_state TEXT NOT NULL, score REAL NOT NULL,
  listing_brand TEXT, listing_gtin TEXT, evidence_ref TEXT NOT NULL, queued_run INTEGER NOT NULL,
  status TEXT NOT NULL CHECK(status IN ('pending','approved')), review_id TEXT,
  PRIMARY KEY(candidate_id, source, external_id));
"""
SCHEMA = """
CREATE TABLE IF NOT EXISTS runs(id INTEGER PRIMARY KEY, started_at TEXT NOT NULL, finished_at TEXT,
  sources TEXT NOT NULL, candidates INTEGER NOT NULL, status TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS searches(run_id INTEGER NOT NULL REFERENCES runs(id), source TEXT NOT NULL,
  query TEXT NOT NULL, url TEXT NOT NULL, status TEXT NOT NULL, detail TEXT NOT NULL, body_sha256 TEXT,
  at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS listings(run_id INTEGER NOT NULL REFERENCES runs(id), source TEXT NOT NULL,
  external_id TEXT NOT NULL, observed_at TEXT NOT NULL, title TEXT NOT NULL, url TEXT NOT NULL, brand TEXT,
  gtin TEXT, seller TEXT, currency TEXT, price_minor INTEGER, list_price_minor INTEGER, available INTEGER,
  stock_reported INTEGER, PRIMARY KEY(run_id, source, external_id));
CREATE TABLE IF NOT EXISTS matches(run_id INTEGER NOT NULL REFERENCES runs(id), candidate_id TEXT NOT NULL,
  source TEXT NOT NULL, external_id TEXT NOT NULL, state TEXT NOT NULL CHECK(state IN ('confirmed','probable','rejected')),
  score REAL NOT NULL, reasons TEXT NOT NULL, PRIMARY KEY(run_id, candidate_id, source, external_id));
CREATE INDEX IF NOT EXISTS listings_identity ON listings(source, external_id, observed_at);
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def open_store(path: str) -> sqlite3.Connection:
    db = sqlite3.connect(path, timeout=5)
    db.execute("PRAGMA foreign_keys=ON")
    app, version = db.execute("PRAGMA application_id").fetchone()[0], db.execute("PRAGMA user_version").fetchone()[0]
    if (app, version) == (0, 0) and not db.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone():
        db.executescript(SCHEMA + SCHEMA_V2)
        db.execute(f"PRAGMA application_id={APPLICATION_ID}")
        db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
        db.commit()
    elif (app, version) == (APPLICATION_ID, 1):
        db.executescript(SCHEMA_V2)          # additive migration: review queue
        db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
        db.commit()
    elif (app, version) != (APPLICATION_ID, SCHEMA_VERSION):
        db.close()
        raise ValueError("Not a Bakatá market archive")
    return db


def queue_review(db, run_id, candidate_id, listing, candidate_key, listing_key, decision, evidence_ref) -> None:
    """Insert or refresh a pending review; approved rows are never reset."""
    with db:
        db.execute("""INSERT INTO review_queue VALUES(?,?,?,?,?,?,?,?,?,?,?,'pending',NULL)
            ON CONFLICT(candidate_id, source, external_id) DO UPDATE SET
              candidate_key=excluded.candidate_key, listing_key=excluded.listing_key,
              market_state=excluded.market_state, score=excluded.score, listing_brand=excluded.listing_brand,
              listing_gtin=excluded.listing_gtin, evidence_ref=excluded.evidence_ref, queued_run=excluded.queued_run
            WHERE review_queue.status='pending'""",
                   (candidate_id, listing.source, listing.external_id, json.dumps(list(candidate_key)),
                    json.dumps(list(listing_key)), decision.state, decision.score, listing.brand, listing.gtin,
                    evidence_ref, run_id))


def approved_pairs(db) -> set[tuple[str, str, str]]:
    return set(db.execute("SELECT candidate_id, source, external_id FROM review_queue WHERE status='approved'").fetchall())


def begin_run(db, sources: list[str], candidates: int) -> int:
    with db:
        cur = db.execute("INSERT INTO runs(started_at, sources, candidates, status) VALUES(?,?,?, 'running')",
                         (now(), json.dumps(sources), candidates))
    return cur.lastrowid


def finish_run(db, run_id: int, status: str) -> None:
    with db:
        db.execute("UPDATE runs SET finished_at=?, status=? WHERE id=?", (now(), status, run_id))


def record_search(db, run_id: int, result) -> None:
    at = now()
    with db:
        db.execute("INSERT INTO searches VALUES(?,?,?,?,?,?,?,?)",
                   (run_id, result.source, result.query, result.url, result.status, result.detail,
                    result.body_sha256, at))
        for row in result.listings:
            # The same listing may answer several queries in one run; keep the first observation.
            db.execute("INSERT OR IGNORE INTO listings VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                       (run_id, row.source, row.external_id, at, row.title, row.url, row.brand, row.gtin,
                        row.seller, row.currency, row.price_minor, row.list_price_minor,
                        None if row.available is None else int(row.available), row.stock_reported))


def record_match(db, run_id: int, candidate_id: str, source: str, external_id: str, decision) -> None:
    with db:
        db.execute("INSERT OR REPLACE INTO matches VALUES(?,?,?,?,?,?,?)",
                   (run_id, candidate_id, source, external_id, decision.state, decision.score,
                    json.dumps(list(decision.reasons))))


def previous_listing(db, run_id: int, source: str, external_id: str):
    """Latest earlier observation belonging to a completed run, never an unfinished run."""
    return db.execute("""SELECT l.price_minor, l.available, l.observed_at, l.currency
        FROM listings l JOIN runs r ON r.id=l.run_id AND r.status='completed'
        WHERE l.source=? AND l.external_id=? AND l.run_id<? ORDER BY l.run_id DESC LIMIT 1""",
                      (source, external_id, run_id)).fetchone()


def previous_observation(db, run_id: int, source: str, external_id: str):
    previous = previous_listing(db, run_id, source, external_id)
    return previous[:3] if previous is not None else None


DELTA_FIELDS = ("title", "url", "brand", "gtin", "seller", "currency", "price_minor",
                "list_price_minor", "available", "stock_reported")
DELTA_COUNTERS = ("observed", "first_observed", "changed", "unchanged",
                  "price_changed", "availability_changed", "stock_changed",
                  "information_gained", "information_lost")


def observation_delta(db, run_id: int) -> dict:
    """Compare archived first observations against earlier completed runs, read-only.

    Counts are per source identity, not candidate match. Absence is not deletion.
    Unknown transitions are counted separately from known-to-known changes.
    """
    if db.execute("SELECT 1 FROM runs WHERE id=?", (run_id,)).fetchone() is None:
        raise ValueError("Unknown market run")
    columns = ", ".join(f"{alias}.{name}" for alias in ("c", "p") for name in DELTA_FIELDS)
    rows = db.execute(f"""SELECT c.source, p.run_id, {columns}
        FROM listings c LEFT JOIN listings p ON p.source=c.source
          AND p.external_id=c.external_id AND p.run_id=(
            SELECT MAX(h.run_id) FROM listings h JOIN runs r ON r.id=h.run_id
            WHERE h.source=c.source AND h.external_id=c.external_id
              AND h.run_id<c.run_id AND r.status='completed')
        WHERE c.run_id=? ORDER BY c.source,c.external_id""", (run_id,))
    total = dict.fromkeys(DELTA_COUNTERS, 0)
    sources = {}
    n = len(DELTA_FIELDS)
    for source, baseline, *values in rows:
        counts = sources.setdefault(source, dict.fromkeys(DELTA_COUNTERS, 0))
        current = dict(zip(DELTA_FIELDS, values[:n]))
        previous = dict(zip(DELTA_FIELDS, values[n:]))
        flags = ["observed"]
        if baseline is None:
            flags.append("first_observed")
        else:
            fields = {k for k in DELTA_FIELDS if current[k] != previous[k]}
            flags.append("changed" if fields else "unchanged")
            if ("price_minor" in fields and current["currency"] is not None
                    and current["currency"] == previous["currency"]
                    and current["price_minor"] is not None and previous["price_minor"] is not None):
                flags.append("price_changed")
            for field, flag in (("available", "availability_changed"), ("stock_reported", "stock_changed")):
                if field in fields and current[field] is not None and previous[field] is not None:
                    flags.append(flag)
            if any(previous[k] is None and current[k] is not None for k in fields):
                flags.append("information_gained")
            if any(previous[k] is not None and current[k] is None for k in fields):
                flags.append("information_lost")
        for flag in flags:
            counts[flag] += 1
            total[flag] += 1
    return {"schema": "bakata-market-observation-delta-v1", "run_id": run_id,
            "basis": "archived-first-observation-vs-earlier-completed-run",
            "coverage_verified": False, "absence_evaluated": False,
            "total": total, "by_source": sources}
