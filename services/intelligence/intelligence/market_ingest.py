"""Bridge market runs into the existing CommercialStore (provenance) and review flow.

* Candidates enter as an AUTHORIZED_CSV capture of the archived research list.
* Matched public listings enter as PUBLIC_LISTINGS captures (one per search
  response), so every observation keeps CommercialStore provenance; the raw
  response hash stays in the market archive's ``searches`` table.
* Probable/confirmed pairs are queued; approval only happens through
  ``CommercialStore.record_equivalence`` (``matching.compare`` + ``approve_pair``).
"""
from __future__ import annotations

import csv
from datetime import datetime, timedelta, timezone
import io
import json
from urllib.parse import urlsplit

from .commercial import Capture
from .market_sources import MarketSource
from .sources import SourceKind, SourceRegistry, SourceSpec

CANDIDATE_SOURCE = "bakata-candidates"
CANDIDATE_URL = "https://github.com/donardi-1997/bakata/blob/main/research/catalog/product-candidates.json"
# Authorization given by the owner on 2026-12-01 for low-volume public queries; reviewed quarterly.
PUBLIC_APPROVAL = "owner-public-low-volume-2026-12-01"
APPROVAL_DAYS = 90


def registry(sources: list[MarketSource], verified: datetime) -> SourceRegistry:
    until = verified + timedelta(days=APPROVAL_DAYS)
    specs = [SourceSpec(CANDIDATE_SOURCE, "github.com", SourceKind.AUTHORIZED_CSV, "research-catalog-pr117", until)]
    specs += [SourceSpec(s.source, s.host, SourceKind.PUBLIC_LISTINGS, PUBLIC_APPROVAL, until) for s in sources]
    return SourceRegistry(tuple(specs))


def ingest_candidates(store, reg, candidates: list[dict], now: datetime) -> dict[str, tuple[str, str, str]]:
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(["external_id", "title", "url", "currency", "price_minor"])
    for c in candidates:
        writer.writerow([c["id"], c["name"], CANDIDATE_URL, "COP", ""])
    at = now.replace(microsecond=0)
    store.ingest(reg, Capture(CANDIDATE_SOURCE, CANDIDATE_URL, at, buffer.getvalue().encode("utf-8")), now=now)
    return {c["id"]: (CANDIDATE_SOURCE, c["id"], at.isoformat()) for c in candidates}


MAX_PER_CAPTURE = 100  # commercial.MAX_ROWS


def ingest_listings(store, reg, source: str, endpoint_url: str, listings, observed_at: datetime,
                    now: datetime) -> dict:
    """One capture per source and run (observed_at = first response of that source in the run).

    Returns listing external_id -> CommercialStore observation key. Listings beyond the
    per-capture bound are not stored and therefore cannot be queued for review.
    """
    parts = urlsplit(endpoint_url)
    endpoint = f"https://{parts.hostname}{parts.path}"
    rows, keys = [], {}
    for listing in listings:
        if listing.external_id in keys or len(rows) >= MAX_PER_CAPTURE:
            continue
        rows.append({"external_id": listing.external_id, "title": listing.title[:300], "url": listing.url,
                     "currency": listing.currency or "COP", "price_minor": listing.price_minor})
        keys[listing.external_id] = (source, listing.external_id, observed_at.isoformat())
    if rows:
        body = json.dumps(rows, ensure_ascii=False, sort_keys=True).encode("utf-8")
        store.ingest(reg, Capture(source, endpoint, observed_at, body), now=now)
    return keys


def evidence_ref(result) -> str:
    return f"{result.source}-{(result.body_sha256 or 'none')[:24]}"


def utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)
