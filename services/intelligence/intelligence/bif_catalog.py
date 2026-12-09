"""BIF-03A: synthetic candidate index over the existing INT-18 history.

Use a dedicated LocalHistory database for BIF. No network, commercial writes,
currency inference, or observed-mode ingestion. The receipt ledger is canonical.
"""
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
import json
from pathlib import Path
import re
import sqlite3

from .bif_capture import prepare_fixture
from .research_local_history import LocalHistory
from .research_receipts import timestamp

MAX_AGE_SECONDS = 86400


@dataclass(frozen=True, slots=True)
class Candidate:
    candidate_id: str
    external_id: str
    title: str
    sku: str
    product_type: str
    categories: tuple[str, ...]
    warehouse: str
    base_price_reported: str | None
    suggested_price_reported: str | None
    stock_reported: int | None
    last_seen: int
    first_seen: int
    census: str
    source_digest: str
    page_sha256: str
    quality_flags: tuple[str, ...]

    @property
    def mode(self):
        return "synthetic"

    @property
    def commercial_authorized(self):
        return False

    @property
    def currency(self):
        return None

    @property
    def acquisition_cost_minor(self):
        return None


def _require_history(history):
    if type(history) is not LocalHistory:
        raise ValueError("Dedicated synthetic LocalHistory required")


def ingest_fixture(history, census, *, now):
    """Reverify the bounded BIF handoff and bind the atomic history import.

    An altered source between reads is rejected before history writes.
    The existing history manages deduplication, ordering and price/stock events.
    """
    _require_history(history)
    batch = prepare_fixture(census, now=now)
    return history.import_census(census, now=now, expected_digest=batch.digest)


def candidates(history, *, now, limit=100, offset=0):
    """Read a consistent bounded page of normalized product observations.

    Unknown/old/not-seen facts remain explicitly flagged. Even a terminal
    census cannot certify availability or deletion. No ranking in this stage.
    """
    _require_history(history)
    timestamp(now)
    if (type(limit) is not int or not 1 <= limit <= 100 or
            type(offset) is not int or not 0 <= offset <= 100000):
        raise ValueError("Invalid candidate pagination")
    db = history.db
    if db.in_transaction:
        raise ValueError("Independent history read required")
    db.execute("BEGIN")
    try:
        history._schema()
        return _read_page(db, now, limit, offset)
    finally:
        db.rollback()



def _read_page(db, now, limit, offset):
    """Caller owns the read transaction and schema validation."""
    latest = db.execute("SELECT census FROM rounds ORDER BY last_at DESC LIMIT 1").fetchone()
    rows = db.execute("""
        SELECT p.id,p.payload,p.first_at,p.last_at,p.last_census,p.presence,
               r.digest,e.payload,e.captured_at,e.kind
        FROM products p
        LEFT JOIN rounds r ON r.census=p.last_census
        LEFT JOIN events e ON e.census=p.last_census AND e.id=p.id
        ORDER BY length(p.id),p.id LIMIT ? OFFSET ?
    """, (limit, offset)).fetchall()
    result = []
    for ident, payload, first, last, census, presence, digest, event_raw, event_at, kind in rows:
        if (not re.fullmatch(r"[1-9][0-9]{0,29}", ident) or
                not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest) or
                event_raw is None or event_at != last or
                kind not in ("new", "changed", "unchanged", "reappeared") or
                presence not in ("observed", "not-observed") or not 0 <= first <= last):
            raise ValueError("Inconsistent history provenance")
        row, event = json.loads(payload), json.loads(event_raw)
        sha = event.get("evidence_sha256")
        if (row.get("external_id") != ident or event.get("after") != row or
                not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{64}", sha)):
            raise ValueError("Inconsistent observation evidence")
        flags = ["currency-unverified", "acquisition-cost-unknown"]
        if last > now:
            flags.append("future-observation")
        elif now - last > MAX_AGE_SECONDS:
            flags.append("stale-observation")
        if latest is None or census != latest[0]:
            flags.append("not-in-latest-round")
        if presence == "not-observed":
            flags.append("not-observed")
        if row["type"] != "simple":
            flags.append("variant-unresolved")
        if row["simple_stock"] is None:
            flags.append("stock-unknown")
        elif row["simple_stock"] == 0:
            flags.append("stock-reported-zero")
        if row["base_price"] is None:
            flags.append("base-price-unknown")
        if not row["categories"]:
            flags.append("category-missing")
        result.append(Candidate(
            "synthetic:dropify:7:" + ident, ident, row["title"], row["sku"],
            row["type"], tuple(row["categories"]), row["warehouse"],
            row["base_price"], row["suggested_price"], row["simple_stock"],
            last, first, census, digest, sha, tuple(flags)))
    return tuple(result)


@dataclass(frozen=True, slots=True)
class ObservedCandidate(Candidate):
    """Bridge-sourced candidate; never labelled as a synthetic fixture."""

    @property
    def mode(self):
        return "observed-bridge"


def bridge_candidates(path, store, *, now, limit=60, offset=0):
    """Bounded latest rows from the persistent Dropi bridge, without network.

    Reuses the market bridge reader for schema and provenance checks. One page
    is not catalog coverage and reported stock/price remain unverified.
    """
    from .market_dropi import catalog_candidates
    timestamp(now)
    if (type(limit) is not int or not 1 <= limit <= 60
            or type(offset) is not int or not 0 <= offset <= 100000):
        raise ValueError("Invalid bridge candidate pagination")
    rows = catalog_candidates(Path(path), store, limit=limit, offset=offset)
    if not rows:
        return ()
    uri = Path(path).resolve(strict=True).as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=5)) as db:
        db.execute("PRAGMA query_only=ON")
        first = dict(db.execute(
            "SELECT id,MIN(at) FROM observations WHERE store=? GROUP BY id",
            (store,)).fetchall())
    result = []
    for row in rows:
        captured = int(datetime.fromisoformat(row["supplier_captured_at"]).timestamp())
        first_at = int(datetime.fromisoformat(first[row["dropi_id"]]).timestamp())
        if first_at > captured:
            raise ValueError("Inconsistent bridge chronology")
        flags = ["currency-unverified", "acquisition-cost-unknown"]
        if captured > now:
            flags.append("future-observation")
        elif now - captured > MAX_AGE_SECONDS:
            flags.append("stale-observation")
        if row["supplier_type"] != "simple":
            flags.append("variant-unresolved")
        if row["supplier_stock_reported"] is None:
            flags.append("stock-unknown")
        elif row["supplier_stock_reported"] == 0:
            flags.append("stock-reported-zero")
        if row["supplier_base_price_reported"] is None:
            flags.append("base-price-unknown")
        if not row["supplier_categories"]:
            flags.append("category-missing")
        result.append(ObservedCandidate(
            candidate_id=row["id"], external_id=row["dropi_id"], title=row["name"],
            sku=row["supplier_sku"], product_type=row["supplier_type"],
            categories=tuple(row["supplier_categories"]), warehouse=row["supplier_warehouse"],
            base_price_reported=row["supplier_base_price_reported"],
            suggested_price_reported=row["supplier_suggested_price_reported"],
            stock_reported=row["supplier_stock_reported"],
            last_seen=captured, first_seen=first_at, census="bridge-" + store,
            source_digest=row["supplier_page_sha256"],
            page_sha256=row["supplier_page_sha256"], quality_flags=tuple(flags)))
    return tuple(result)


def snapshot_pages(history, *, now, page_size=100, max_pages=10):
    """Bounded multi-page read under one SQLite snapshot.

    A look-ahead row indicates truncation. No global provider coverage claim.
    """
    _require_history(history)
    timestamp(now)
    if (type(page_size) is not int or not 1 <= page_size <= 100
            or type(max_pages) is not int or not 1 <= max_pages <= 10):
        raise ValueError("Invalid snapshot bounds")
    db = history.db
    if db.in_transaction:
        raise ValueError("Independent history read required")
    db.execute("BEGIN")
    try:
        history._schema()
        head = db.execute("SELECT census,digest,last_at FROM rounds "
                          "ORDER BY last_at DESC LIMIT 1").fetchone()
        pages = []
        truncated = False
        for i in range(max_pages):
            rows = _read_page(db, now, page_size, i * page_size)
            if rows:
                pages.append(rows)
            if len(rows) < page_size:
                break
        else:
            truncated = bool(_read_page(db, now, 1, max_pages * page_size))
        return head, tuple(pages), truncated
    finally:
        db.rollback()
