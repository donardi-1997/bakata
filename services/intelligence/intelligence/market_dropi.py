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

from .dropify_bridge import APP_ID

MAX_AGE = timedelta(days=1)


def _minor(value) -> int | None:
    if not isinstance(value, str) or not re.fullmatch(r"\d{1,13}(?:\.\d{1,2})?", value):
        return None
    try:
        minor = Decimal(value) * 100
    except InvalidOperation:
        return None
    return int(minor) if minor > 0 and minor == minor.to_integral_value() else None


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
