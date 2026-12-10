"""Bounded completeness and freshness report for observed Dropi catalog rows.

Descriptive metrics only: no score, no coverage certification and no
commercial authorization. Missing values are counted, never imputed.
"""
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
import re

SCHEMA = "bakata-catalog-quality-v1"
MAX_ROWS = 1000
MAX_CATEGORIES = 200
MAX_AGE_SECONDS = 86400
REF = re.compile(r"[A-Za-z0-9._:-]{1,128}")


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def _captured(row):
    if not isinstance(row, dict):
        raise ValueError("Bridge candidate row required")
    required = ("id", "name", "category", "supplier_captured_at", "supplier_page_sha256",
                "supplier_stock_reported", "supplier_base_price_reported",
                "supplier_suggested_price_reported", "supplier_categories", "supplier_sku",
                "supplier_warehouse", "supplier_type")
    if any(key not in row for key in required):
        raise ValueError("Incomplete bridge candidate row")
    if (not isinstance(row["id"], str) or not REF.fullmatch(row["id"])
            or not isinstance(row["supplier_page_sha256"], str)
            or not re.fullmatch(r"[0-9a-f]{64}", row["supplier_page_sha256"])
            or not isinstance(row["supplier_type"], str)
            or not isinstance(row["supplier_categories"], list)
            or any(not isinstance(label, str) for label in row["supplier_categories"])
            or not isinstance(row["name"], str) or not row["name"].strip()):
        raise ValueError("Invalid bridge candidate row")
    stock = row["supplier_stock_reported"]
    if stock is not None and (type(stock) is not int or not 0 <= stock <= 1000000):
        raise ValueError("Invalid reported stock")
    try:
        captured = datetime.fromisoformat(row["supplier_captured_at"])
    except (TypeError, ValueError):
        raise ValueError("Invalid observation time") from None
    if captured.utcoffset() is None:
        raise ValueError("Timezone-aware observation time required")
    return captured


def report(rows, *, now):
    """Aggregate one bounded set of latest candidates; no ranking."""
    if type(now) is not int or not 0 < now < 4102444800:
        raise ValueError("Explicit UTC epoch required")
    if not isinstance(rows, (list, tuple)) or len(rows) > MAX_ROWS:
        raise ValueError("Bounded candidate rows required")
    times = [_captured(row) for row in rows]
    if len({row["id"] for row in rows}) != len(rows):
        raise ValueError("Duplicate candidate identity")
    stock = Counter("unknown" if row["supplier_stock_reported"] is None
                    else "zero" if row["supplier_stock_reported"] == 0 else "positive"
                    for row in rows)
    categories = Counter(label for row in rows for label in row["supplier_categories"])
    if len(categories) > MAX_CATEGORIES:
        raise ValueError("Unbounded category inventory")
    stamps = [at.timestamp() for at in times]
    latest = max(stamps) if stamps else None
    oldest = min(stamps) if stamps else None
    flags = Counter(flag for row in rows for flag in row.get("quality_flags", ())
                    if isinstance(flag, str))
    digest = hashlib.sha256(canonical(sorted(
        [row["id"], row["supplier_captured_at"], row["supplier_page_sha256"]] for row in rows
    ))).hexdigest()
    return {
        "schema": SCHEMA, "as_of": now, "identities": len(rows),
        "stock": {"known": len(rows) - stock["unknown"], "unknown": stock["unknown"],
                  "zero": stock["zero"], "positive": stock["positive"]},
        "missing": {"title": sum(1 for row in rows if not row["name"].strip()),
                    "sku": sum(1 for row in rows if row["supplier_sku"] == ""),
                    "base_price": sum(1 for row in rows
                                      if row["supplier_base_price_reported"] is None),
                    "suggested_price": sum(1 for row in rows
                                           if row["supplier_suggested_price_reported"] is None),
                    "category": sum(1 for row in rows if row["category"] in (None, "")),
                    "warehouse": sum(1 for row in rows if row["supplier_warehouse"] == "")},
        "unresolved_type": sum(1 for row in rows if row["supplier_type"] != "simple"),
        "stale": sum(1 for stamp in stamps if now - stamp > MAX_AGE_SECONDS),
        "future": sum(1 for stamp in stamps if stamp > now),
        "oldest_at": (datetime.fromtimestamp(oldest, timezone.utc).isoformat()
                      if oldest is not None else None),
        "latest_at": (datetime.fromtimestamp(latest, timezone.utc).isoformat()
                      if latest is not None else None),
        "distinct_categories": len(categories),
        "top_categories": [{"label": label, "count": count}
                           for label, count in categories.most_common(10)],
        "quality_flags": dict(sorted(flags.items())),
        "source_digest": digest,
        "coverage_verified": False, "provider_total_verified": False,
        "commercial_authorized": False,
    }
