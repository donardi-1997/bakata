"""Prepare local observed market evidence from bounded, injected search results.

No AWS, filesystem, HTTP client, worker dispatch, or BBA contract is introduced.
The caller must provide a search function. Tests use the existing adapters with
fixture transport; live wiring requires separate source/egress authorization.
"""
from __future__ import annotations

from dataclasses import asdict
from datetime import datetime, timezone
import hashlib
import json
import re

from .market_adapters import SearchResult, search_url
from .market_matching import match, tokens, PROBABLE
from .market_sources import by_name, USABLE

MAX_SOURCES = 3
HEX = re.compile(r"[0-9a-f]{64}")
STAMP = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z")
FIELDS = {"external_id", "sku", "title", "display_price", "suggested_price",
          "display_stock", "category", "warehouse", "store"}
SNAPSHOT_FIELDS = {"schema", "request_id", "identity", "observed_at", "observation_digest",
                   "requested_at", "payload", "commercial_authorized", "dispatch_authorized"}


def digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def canonical(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def validate(snapshot, now):
    if type(now) is not int or type(snapshot) is not dict or set(snapshot) != SNAPSHOT_FIELDS:
        raise ValueError("snapshot")
    if (snapshot["schema"] != "bakata-local-research-snapshot-v1"
            or snapshot["commercial_authorized"] is not False
            or snapshot["dispatch_authorized"] is not False):
        raise ValueError("scope")
    for k in ("request_id", "identity", "observation_digest"):
        if not isinstance(snapshot[k], str) or not HEX.fullmatch(snapshot[k]):
            raise ValueError("digest")
    at = snapshot["observed_at"]
    if not isinstance(at, str) or not STAMP.fullmatch(at):
        raise ValueError("timestamp")
    seconds = int(datetime.fromisoformat(at.replace("Z", "+00:00")).timestamp())
    requested = snapshot["requested_at"]
    if type(requested) is not int or not seconds <= requested <= now or not 0 <= now-seconds <= 86400:
        raise ValueError("stale or future")
    payload = snapshot["payload"]
    if not isinstance(payload, str) or len(payload.encode("utf-8")) > 20000 or digest(payload) != snapshot["observation_digest"]:
        raise ValueError("payload digest")
    key = digest(canonical(["observed-research-intent-v1", snapshot["identity"], at, snapshot["observation_digest"]]))
    if key != snapshot["request_id"]:
        raise ValueError("request binding")
    row = json.loads(payload, object_pairs_hook=unique)
    if type(row) is not dict or set(row) not in (FIELDS, FIELDS | {"supplier_store_id"}):
        raise ValueError("fields")
    # v2 catalog payloads add one supplier store identifier. Preserve exact
    # payload digest and legacy local identity; the field is not proof of
    # supplier authorization, variant equivalence, or a different identity.
    if "supplier_store_id" in row:
        store_id = row["supplier_store_id"]
        if not isinstance(store_id, str) or not re.fullmatch(r"[1-9][0-9]{0,9}", store_id):
            raise ValueError("supplier store identity")
    for k in FIELDS-{"display_price", "suggested_price", "display_stock"}:
        if not isinstance(row[k], str) or len(row[k]) > 512 or any(ord(c)<32 or ord(c)==127 for c in row[k]):
            raise ValueError("text")
    if not re.fullmatch(r"[1-9][0-9]{0,29}", row["external_id"]) or not row["title"].strip() or not row["store"].strip():
        raise ValueError("identity")
    # PHP's identity hash uses json_encode default ASCII and escaped forward slash.
    identity_json = json.dumps([row["store"], row["external_id"]], ensure_ascii=True, separators=(",", ":")).replace("/", r"\/")
    if digest(identity_json) != snapshot["identity"]:
        raise ValueError("candidate identity")
    for k, cap in (("display_price",10**10),("suggested_price",10**10),("display_stock",10**7)):
        val = row[k]
        if val is not None and (type(val) is not int or not 0 <= val <= cap):
            raise ValueError("amount")
    if row["display_stock"] is None or row["display_stock"] <= 0 or row["display_price"] is None:
        raise ValueError("held")
    return row


def collect(snapshot, source_names, *, now, searcher):
    """Bounded projection, not a live entrypoint. No retries, no equivalence approval."""
    row = validate(snapshot, now)
    if (not isinstance(source_names, (tuple, list)) or not 1 <= len(source_names) <= MAX_SOURCES
            or any(not isinstance(s,str) for s in source_names)
            or len(set(source_names)) != len(source_names) or not callable(searcher)):
        raise ValueError("sources")
    sources = [by_name(s) for s in source_names]
    if any(s.status != USABLE or s.kind not in {"vtex-search","shopify-suggest","woocommerce-store-api"} for s in sources):
        raise ValueError("source not supported")
    query = " ".join(tokens(row["title"])[:6])[:100]
    if not query:
        raise ValueError("empty query")
    receipts = []
    for source in sources:
        result = searcher(source, query)
        if (not isinstance(result, SearchResult) or result.source != source.source or result.query != query
                or result.url != search_url(source,query)
                or result.status not in {"ok","blocked","http_error","unparseable"}
                or len(result.listings)>10):
            raise ValueError("search result")
        if result.body_sha256 is not None and (not isinstance(result.body_sha256,str) or not HEX.fullmatch(result.body_sha256)):
            raise ValueError("receipt")
        if result.status == "ok" and result.body_sha256 is None:
            raise ValueError("receipt missing")
        if result.status != "ok" and result.listings:
            raise ValueError("error with listings")
        listings = []
        seen = set()
        for item in result.listings:
            from urllib.parse import urlsplit
            parts = urlsplit(item.url)
            if (item.source != source.source or parts.scheme != "https" or parts.netloc != source.host
                    or parts.query or parts.fragment or item.external_id in seen):
                raise ValueError("listing provenance")
            seen.add(item.external_id)
            comparison = match(row["title"],item.title,listing_gtin=item.gtin,listing_brand=item.brand)
            if comparison.state != PROBABLE:
                continue
            listings.append({"listing":asdict(item),"match":"probable",
                             "score":comparison.score,"reasons":list(comparison.reasons),
                             "equivalence_confirmed":False})
        receipts.append({"source":source.source,"query":query,"status":result.status,
                         "response_sha256":result.body_sha256,"returned":len(result.listings),
                         "matches":listings})
    return {"schema":"bakata-local-market-projection-v1","request_id":snapshot["request_id"],
            "observation_digest":snapshot["observation_digest"],"prepared_at":now,
            "transport_verified":False,"coverage_verified":False,"commercial_authorized":False,
            "acquisition_cost_minor":None,"demand":None,"receipts":receipts}
