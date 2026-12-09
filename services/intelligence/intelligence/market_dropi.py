"""Read Dropi supplier data from the existing Dropify bridge archive (read-only).

Source: ``dropify_bridge.BridgeArchive`` captures produced by the authorized
Dropify/WooCommerce connector export. Only candidates with a Dropi product id
are looked up; observations older than ``MAX_AGE`` are reported as stale and
not used. Per the bridge's own rule, the reported ``base_price`` is *not* an
acquisition cost: it is shown as reported data and used only for a factual
market-to-base price ratio. Margins still require reviewed costs (``--costs``).
"""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path
import re
import sqlite3

from .dropify_bridge import APP_ID, FIELDS, decimal, text
from .dropify_catalog import MAX_ROWS
from .references import ref

MAX_AGE = timedelta(days=1)
MAX_MARKET_CANDIDATES = 60


def _minor(value) -> int | None:
    if not isinstance(value, str) or not re.fullmatch(r"\d{1,13}(?:\.\d{1,2})?", value):
        return None
    try:
        minor = Decimal(value) * 100
    except InvalidOperation:
        return None
    return int(minor) if minor > 0 and minor == minor.to_integral_value() else None


def catalog_candidates(path: Path, store: str, *, limit: int = 40, offset: int = 0) -> list[dict]:
    """Read a bounded latest-candidate page directly from the persistent bridge.

    This replaces the intermediate candidate JSON file. It is deliberately
    read-only: the authorized connector owns capture, and reported supplier
    prices remain observations, never reviewed acquisition costs.
    """
    if not isinstance(store, str) or not re.fullmatch(r"[1-9][0-9]{0,9}", store):
        raise ValueError("Invalid Dropi store id")
    if (type(limit) is not int or not 1 <= limit <= MAX_MARKET_CANDIDATES
            or type(offset) is not int or not 0 <= offset <= MAX_ROWS):
        raise ValueError("Invalid bridge candidate pagination")
    uri = Path(path).resolve(strict=True).as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=5)) as db:
        db.execute("PRAGMA query_only=ON")
        if (db.execute("PRAGMA application_id").fetchone()[0],
                db.execute("PRAGMA user_version").fetchone()[0]) != (APP_ID, 1):
            raise ValueError("Not a Dropify bridge archive")
        rows = db.execute("""
            WITH latest AS (
                SELECT store,id,MAX(at) AS at FROM observations
                WHERE store=? GROUP BY store,id
            )
            SELECT o.at,o.id,o.payload,pr.sha,pg.approval_ref
            FROM latest l
            JOIN observations o ON o.store=l.store AND o.id=l.id AND o.at=l.at
            LEFT JOIN page_rows pr
              ON pr.store=o.store AND pr.id=o.id AND pr.at=o.at
             AND pr.sha=(
                 SELECT MIN(pr2.sha) FROM page_rows pr2
                 WHERE pr2.store=o.store AND pr2.id=o.id AND pr2.at=o.at
             )
            LEFT JOIN pages pg ON pg.sha=pr.sha
            ORDER BY length(o.id),o.id LIMIT ? OFFSET ?
        """, (store, limit, offset)).fetchall()

    candidates = []
    for captured_at, external_id, payload_raw, page_sha, approval_ref in rows:
        payload = json.loads(payload_raw)
        if (not isinstance(payload, dict) or set(payload) != FIELDS
                or payload.get("external_id") != external_id
                or not re.fullmatch(r"[1-9][0-9]{0,29}", external_id)
                or type(payload.get("type")) is not str
                or payload["type"] not in ("simple", "unresolved")):
            raise ValueError("Invalid bridge candidate identity")
        text(payload.get("title"), 300, True)
        text(payload.get("sku"), 128)
        text(payload.get("warehouse"), 150)
        decimal(payload.get("base_price"))
        decimal(payload.get("suggested_price"))
        categories = payload.get("categories")
        if not isinstance(categories, list) or len(categories) > 20:
            raise ValueError("Invalid bridge candidate categories")
        for category in categories:
            text(category, 100, True)
        stock = payload.get("simple_stock")
        if stock is not None and (payload["type"] != "simple" or type(stock) is not int
                                  or not 0 <= stock <= 1_000_000):
            raise ValueError("Invalid bridge candidate stock")
        if not isinstance(page_sha, str) or not re.fullmatch(r"[0-9a-f]{64}", page_sha):
            raise ValueError("Missing bridge page provenance")
        # Match the bridge writer's opaque reference contract; preserve exact bytes.
        ref(approval_ref)
        # Fail closed on malformed or materially future timestamps.
        captured = datetime.fromisoformat(captured_at)
        if (captured.utcoffset() is None
                or captured > datetime.now(timezone.utc) + timedelta(minutes=5)):
            raise ValueError("Invalid bridge observation time")
        name = payload["title"].strip()
        if not name:
            raise ValueError("Missing bridge candidate title")
        candidates.append({
            "id": f"dropi-{store}-{external_id}",
            "name": name,
            "category": categories[0] if categories else None,
            "priority": None,
            "dropi_id": external_id,
            "bakata_price_minor": None,
            "candidate_source": "dropify-bridge",
            "supplier_store_id": store,
            "supplier_captured_at": captured_at,
            "supplier_page_sha256": page_sha,
            "supplier_approval_ref": approval_ref,
            "supplier_sku": payload["sku"],
            "supplier_type": payload["type"],
            "supplier_stock_reported": stock,
            "supplier_base_price_reported": payload["base_price"],
            "supplier_suggested_price_reported": payload["suggested_price"],
            "supplier_categories": categories,
            "supplier_warehouse": payload["warehouse"],
        })
    return candidates


def load(path: Path, store: str, candidates: list[dict], now: datetime | None = None) -> dict[str, dict]:
    """Return candidate_id -> Dropi facts or an explicit status; never writes the archive."""
    now = now or datetime.now(timezone.utc)
    if not re.fullmatch(r"[1-9][0-9]{0,9}", store):
        raise ValueError("Invalid Dropi store id")
    result = {}
    uri = Path(path).resolve(strict=True).as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=5)) as db:
        db.execute("PRAGMA query_only=ON")
        if (db.execute("PRAGMA application_id").fetchone()[0], db.execute("PRAGMA user_version").fetchone()[0]) != (APP_ID, 1):
            raise ValueError("Not a Dropify bridge archive")
        for candidate in candidates:
            dropi_id = candidate.get("dropi_id")
            if not dropi_id or not re.fullmatch(r"[1-9][0-9]{0,29}", str(dropi_id)):
                result[candidate["id"]] = {"status": "no_dropi_id"}
                continue
            row = db.execute("SELECT at, payload FROM observations WHERE store=? AND id=? ORDER BY at DESC LIMIT 1",
                             (store, str(dropi_id))).fetchone()
            if row is None:
                result[candidate["id"]] = {"status": "not_captured", "dropi_id": str(dropi_id)}
                continue
            at = datetime.fromisoformat(row[0])
            payload = json.loads(row[1])
            facts = {"dropi_id": str(dropi_id), "captured_at": row[0], "sku": payload.get("sku"),
                     "base_price_minor": _minor(payload.get("base_price")),
                     "suggested_price_minor": _minor(payload.get("suggested_price")),
                     "simple_stock": payload.get("simple_stock") if payload.get("type") == "simple" else None}
            if at > now:
                facts["status"] = "invalid_future"
            elif now - at > MAX_AGE:
                facts["status"] = "stale"
            else:
                facts["status"] = "fresh"
            result[candidate["id"]] = facts
    return result


def market_to_base_ratio(market_median: int | None, facts: dict) -> str | None:
    """Factual price multiple of the market median over Dropi's reported base price (fresh data only)."""
    base = facts.get("base_price_minor")
    if facts.get("status") != "fresh" or not market_median or not base:
        return None
    return f"{market_median / base:.2f}"
