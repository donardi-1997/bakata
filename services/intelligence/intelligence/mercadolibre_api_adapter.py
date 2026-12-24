"""Offline normalizer for authorized Mercado Libre (site MCO) API captures.

No network: the Host Agent captures an authorized response and this module
validates and normalizes the captured JSON into evidence records. Public
fields only; `available_quantity`/`sold_quantity` are REFERENTIAL ranges in
public resources and are flagged as such, never treated as real stock or
sales. Missing fields stay unknown, never zero.
"""
import hashlib
import json
import re
from datetime import datetime

from . import evidence_connector as connectors

SCHEMA = "bakata-mercadolibre-evidence-v1"
SOURCE = "mercado_libre_api"
SITE = "MCO"
ENDPOINT_REF = "sites/MCO/search"
TTL_SECONDS = 86400
MAX_ITEMS = 100
_ITEM_ID = re.compile(r"MCO[0-9]+")
_UTC = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")
_PAGE_LIMIT = 100

DECLARATION = {
    "schema": connectors.SCHEMA,
    "source_kind": "mercado_libre_api",
    "access_mode": "official_api",
    "authorization_state": "requires_approval",
    "authorization_ref": None,
    "ttl_seconds": TTL_SECONDS,
    "dedupe_fields": ["item_id", "seller_id"],
    "provenance_fields": ["source_url", "captured_at", "api_version", "payload_sha256"],
    "rate_limit_note": "429 per client id; backoff with jitter",
    "last_verified_on": "2026-12-16",
    "doc_ref": "research-2026-12-16",
}


def _captured(value):
    if not isinstance(value, str) or _UTC.fullmatch(value) is None:
        raise ValueError("captured_at must be an explicit UTC timestamp")
    try:
        parsed = datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        raise ValueError("captured_at must be an explicit UTC timestamp") from None
    if parsed.strftime("%Y-%m-%dT%H:%M:%SZ") != value:
        raise ValueError("captured_at must be an explicit UTC timestamp")
    return value


def _title(value):
    if not isinstance(value, str):
        raise ValueError("Invalid item title")
    title = value.strip()
    if not 1 <= len(title) <= 300 or any(ord(char) < 32 for char in title):
        raise ValueError("Invalid item title")
    return title


def _count(value):
    if value is None:
        return None
    if type(value) is not int or value < 0:
        raise ValueError("Invalid item quantity")
    return value


def normalize_search(payload, *, query_ref, captured_at, api_version, today):
    """Normalize one captured `/sites/MCO/search` response.

    ``payload`` is the decoded JSON (dict) captured under an authorized
    operation, ``query_ref`` an opaque reference to the exact query,
    ``api_version`` the documented API version and ``today`` the caller's
    UTC reference date (never a frozen literal, so historical captures can
    still be replayed). Returns ``{"schema", "source", "endpoint_ref",
    "query_ref", "captured_at", "api_version", "source_url",
    "payload_sha256", "status", "paging", "records"}``.
    """
    captured = _captured(captured_at)
    if not isinstance(query_ref, str) or re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", query_ref) is None:
        raise ValueError("Invalid query reference")
    if not isinstance(api_version, str) or re.fullmatch(r"[A-Za-z0-9._:-]{1,32}", api_version) is None:
        raise ValueError("Invalid API version")
    if not isinstance(payload, dict):
        raise ValueError("Captured payload must be a JSON object")
    if payload.get("site_id") != SITE:
        raise ValueError("Unexpected Mercado Libre site")
    results = payload.get("results")
    paging = payload.get("paging")
    if not isinstance(results, list) or len(results) > MAX_ITEMS:
        raise ValueError("Invalid results list")
    if not isinstance(paging, dict) or set(paging) != {"total", "offset", "limit"}:
        raise ValueError("Invalid paging block")
    for key in ("total", "offset", "limit"):
        if type(paging[key]) is not int or paging[key] < 0:
            raise ValueError("Invalid paging block")
    if paging["limit"] > _PAGE_LIMIT:
        raise ValueError("Paging limit exceeds the documented maximum")

    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    payload_sha = hashlib.sha256(raw.encode("ascii")).hexdigest()
    # Freshness of the declaration is judged against the caller's reference
    # date, never a frozen literal.
    declared = connectors.declare(DECLARATION, today=today)
    source_url = "https://api.mercadolibre.com/sites/MCO/search"

    records = []
    seen = set()
    for item in results:
        if not isinstance(item, dict):
            raise ValueError("Invalid result item")
        item_id = item.get("id")
        seller = item.get("seller")
        if not isinstance(item_id, str) or _ITEM_ID.fullmatch(item_id) is None:
            raise ValueError("Invalid item id")
        if not isinstance(seller, dict):
            raise ValueError("Invalid seller")
        seller_id = seller.get("id")
        if type(seller_id) is not int or seller_id < 1:
            raise ValueError("Invalid seller id")
        price = item.get("price")
        if type(price) is not int or price < 1:
            raise ValueError("Invalid price")
        currency = item.get("currency_id")
        if not isinstance(currency, str) or re.fullmatch(r"[A-Z]{3}", currency) is None:
            raise ValueError("Invalid currency")
        title = _title(item.get("title"))
        permalink = item.get("permalink")
        if not isinstance(permalink, str) or not permalink.startswith("https://"):
            raise ValueError("Invalid permalink")
        category_id = item.get("category_id")
        if not isinstance(category_id, str) or re.fullmatch(r"MCO[0-9]+", category_id) is None:
            raise ValueError("Invalid category id")
        available = _count(item.get("available_quantity"))
        sold = _count(item.get("sold_quantity"))
        key = connectors.dedupe_key(declared, {"item_id": item_id, "seller_id": str(seller_id)})
        if key in seen:
            continue
        seen.add(key)
        records.append({
            "schema": SCHEMA,
            "source": SOURCE,
            "access_method": "official_api",
            "site_id": SITE,
            "item_id": item_id,
            "seller_id": seller_id,
            "seller_nickname": seller.get("nickname") if isinstance(seller.get("nickname"), str) else None,
            "title": title,
            "category_id": category_id,
            "price_cop": price if currency == "COP" else None,
            "price_reported": price,
            "currency_id": currency,
            "currency_verified": currency == "COP",
            "permalink": permalink,
            "source_url": source_url,
            # Public quantities are ranges: reference only, never real stock.
            "available_quantity_reference": available,
            "sold_quantity_reference": sold,
            "quantity_is_reference": True,
            "captured_at": captured,
            "payload_sha256": payload_sha,
            "dedupe_key": key,
            "ttl_seconds": TTL_SECONDS,
        })
    return {
        "schema": SCHEMA,
        "source": SOURCE,
        "endpoint_ref": ENDPOINT_REF,
        "query_ref": query_ref,
        "captured_at": captured,
        "api_version": api_version,
        "source_url": source_url,
        "payload_sha256": payload_sha,
        "status": "ok" if records else "empty",
        "paging": {"total": paging["total"], "offset": paging["offset"], "limit": paging["limit"]},
        "records": records,
    }
