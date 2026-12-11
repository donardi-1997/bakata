"""Low-volume search adapters for public market sources.

Each adapter builds one search URL, fetches it through ``PoliteFetcher`` (robots,
pacing, size cap) and normalizes the response into ``MarketListing`` rows.
Missing facts stay ``None``. Bodies are not stored; only a SHA-256 receipt.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
import hashlib
import json
from urllib.parse import quote, urlsplit, urlunsplit
from types import MappingProxyType
from typing import Callable

from .listing import gtin
from .market_sources import MarketSource, USABLE
from .store_probe import Blocked, PoliteFetcher

MAX_RESULTS = 10


@dataclass(frozen=True)
class MarketListing:
    source: str
    external_id: str
    title: str
    url: str
    brand: str | None
    gtin: str | None
    seller: str | None
    currency: str | None
    price_minor: int | None
    list_price_minor: int | None
    available: bool | None
    stock_reported: int | None


@dataclass(frozen=True)
class SearchResult:
    source: str
    query: str
    url: str
    status: str            # ok | blocked | http_error | unparseable
    detail: str
    body_sha256: str | None
    listings: tuple[MarketListing, ...]


def _minor(value) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        amount = Decimal(str(value).strip())
    except InvalidOperation:
        return None
    minor = amount * 100
    if amount <= 0 or minor != minor.to_integral_value() or minor > 10**15:
        return None
    return int(minor)


def _text(value, limit=300):
    if not isinstance(value, str):
        return None
    value = " ".join(value.split())
    return value[:limit] if value else None


def _clean_url(url: str, host: str) -> str | None:
    if not isinstance(url, str):
        return None
    parts = urlsplit(url if url.startswith("http") else f"https://{host}{url}")
    if parts.scheme != "https" or parts.hostname != host:
        return None
    # Percent-encode non-ASCII path characters (e.g. "caramañola") without double-encoding.
    path = quote(parts.path, safe="/%-._~!$&'()*+,;=:@")
    return urlunsplit(("https", host, path, "", ""))[:2048]


def search_url(source: MarketSource, query: str) -> str:
    spec = adapter_for(source, "search")
    return f"https://{source.host}" + spec.endpoint.format(query=quote(query, safe=""), limit=spec.limit,
                                                            last=spec.limit - 1)


def parse_vtex(source: MarketSource, data) -> list[MarketListing]:
    rows = []
    for product in (data if isinstance(data, list) else [])[:MAX_RESULTS]:
        if not isinstance(product, dict):
            continue
        pid, title = _text(str(product.get("productId", "")), 64), _text(product.get("productName"))
        url = _clean_url(product.get("link"), source.host)
        if not pid or not title or not url:
            continue
        best = None
        codes = set()
        for item in (product.get("items") or [])[:20]:
            if not isinstance(item, dict):
                continue
            code = gtin(item.get("ean"))
            if code:
                codes.add(code)
            for seller in (item.get("sellers") or [])[:10]:
                offer = seller.get("commertialOffer") if isinstance(seller, dict) else None
                if not isinstance(offer, dict):
                    continue
                price = _minor(offer.get("Price"))
                if price is None:
                    continue
                stock = offer.get("AvailableQuantity")
                stock = stock if isinstance(stock, int) and not isinstance(stock, bool) and stock >= 0 else None
                candidate = (offer.get("IsAvailable") is True, -price, price, _minor(offer.get("ListPrice")), stock,
                             _text(seller.get("sellerName"), 120))
                if best is None or candidate[:2] > best[:2]:
                    best = candidate
        available, _, price, list_price, stock, seller = best if best else (None, None, None, None, None, None)
        rows.append(MarketListing(source.source, pid, title, url, _text(product.get("brand"), 120),
                                  next(iter(codes)) if len(codes) == 1 else None, seller, source.currency,
                                  price, list_price if list_price and price and list_price >= price else None,
                                  available, stock))
    return rows


def parse_shopify(source: MarketSource, data) -> list[MarketListing]:
    products = (((data or {}).get("resources") or {}).get("results") or {}).get("products") if isinstance(data, dict) else None
    rows = []
    for product in (products if isinstance(products, list) else [])[:MAX_RESULTS]:
        if not isinstance(product, dict):
            continue
        pid, title = product.get("id"), _text(product.get("title"))
        url = _clean_url(product.get("url"), source.host)
        if not isinstance(pid, int) or isinstance(pid, bool) or not title or not url:
            continue
        low, high = _minor(product.get("price_min")), _minor(product.get("price_max"))
        price = low if low is not None and low == high else (None if low != high else _minor(product.get("price")))
        compare = _minor(product.get("compare_at_price_max"))
        rows.append(MarketListing(source.source, str(pid), title, url, None, None,
                                  _text(product.get("vendor"), 120), source.currency, price,
                                  compare if compare and price and compare > price else None,
                                  product.get("available") if isinstance(product.get("available"), bool) else None, None))
    return rows


def parse_woocommerce(source: MarketSource, data) -> list[MarketListing]:
    rows = []
    for item in (data if isinstance(data, list) else [])[:MAX_RESULTS]:
        if not isinstance(item, dict) or type(item.get("id")) is not int:
            continue
        prices = item.get("prices") if isinstance(item.get("prices"), dict) else {}
        title, url = _text(item.get("name")), _clean_url(item.get("permalink"), source.host)
        if not title or not url or prices.get("currency_minor_unit") != 2:
            continue
        simple = item.get("type") == "simple" and prices.get("price_range") is None
        price = int(prices["price"]) if simple and str(prices.get("price", "")).isdigit() and int(prices["price"]) > 0 else None
        regular = int(prices["regular_price"]) if str(prices.get("regular_price", "")).isdigit() else None
        rows.append(MarketListing(source.source, str(item["id"]), title, url, None, None, None,
                                  _text(prices.get("currency_code"), 3), price,
                                  regular if regular and price and regular > price else None,
                                  item.get("is_in_stock") if isinstance(item.get("is_in_stock"), bool) else None, None))
    return rows


def parse_shopify_catalog(source: MarketSource, data) -> list[MarketListing]:
    """Public /products.json page: per-variant price, availability and barcode."""
    rows = []
    for product in ((data or {}).get("products") if isinstance(data, dict) else None) or []:
        if not isinstance(product, dict) or not isinstance(product.get("id"), int):
            continue
        title, handle = _text(product.get("title")), product.get("handle")
        if not title or not isinstance(handle, str) or not handle:
            continue
        variants = [v for v in (product.get("variants") or [])[:100] if isinstance(v, dict)]
        prices = {_minor(v.get("price")) for v in variants} - {None}
        codes = {gtin(v.get("barcode")) for v in variants} - {None}
        compare = {_minor(v.get("compare_at_price")) for v in variants} - {None}
        available = [v.get("available") for v in variants if isinstance(v.get("available"), bool)]
        price = next(iter(prices)) if len(prices) == 1 else None
        rows.append(MarketListing(source.source, str(product["id"]), title,
                                  f"https://{source.host}/products/{quote(handle, safe='-_')}"[:2048],
                                  None, next(iter(codes)) if len(codes) == 1 else None,
                                  _text(product.get("vendor"), 120), source.currency, price,
                                  max(compare) if price and compare and max(compare) > price else None,
                                  any(available) if available else None, None))
    return rows


def enrich_from_json_ld(listing: MarketListing, fetcher: PoliteFetcher) -> tuple[SearchResult, MarketListing]:
    """Read the listing's own product page and add GTIN/brand only from a single JSON-LD Product.

    Prices are never taken from the page (the search/catalog response stays the price source),
    and an existing GTIN is never replaced.
    """
    from dataclasses import replace
    from .listing import extract_listings
    try:
        response = fetcher.get(listing.url)
    except Blocked as error:
        return SearchResult(listing.source, f"jsonld:{listing.external_id}", listing.url, "blocked", str(error), None, ()), listing
    digest = hashlib.sha256(response.body).hexdigest()
    if response.status != 200:
        return SearchResult(listing.source, f"jsonld:{listing.external_id}", listing.url, "http_error",
                            f"http {response.status}", digest, ()), listing
    try:
        found = extract_listings(response.body)
    except ValueError as error:
        return SearchResult(listing.source, f"jsonld:{listing.external_id}", listing.url, "unparseable", str(error), digest, ()), listing
    if len(found) != 1:
        return SearchResult(listing.source, f"jsonld:{listing.external_id}", listing.url, "ok",
                            f"{len(found)} JSON-LD products; not used", digest, ()), listing
    page = found[0]
    enriched = replace(listing, gtin=listing.gtin or page.gtin, brand=listing.brand or page.brand)
    detail = f"gtin={'yes' if page.gtin else 'no'} brand={'yes' if page.brand else 'no'}"
    return SearchResult(listing.source, f"jsonld:{listing.external_id}", listing.url, "ok", detail, digest, ()), enriched


@dataclass(frozen=True)
class StructuredAdapter:
    operation: str
    endpoint: str
    collection_path: tuple[str, ...]
    limit: int
    parser: Callable


# Single executable registry for existing structured market sources.
# HTML enrichment remains separate; no browser/model fallback is registered.
ADAPTERS = MappingProxyType({
    "vtex-search": StructuredAdapter("search", "/api/catalog_system/pub/products/search?ft={query}&_from=0&_to={last}", (), MAX_RESULTS, parse_vtex),
    "shopify-suggest": StructuredAdapter("search", "/search/suggest.json?q={query}&resources%5Btype%5D=product&resources%5Blimit%5D={limit}",
                                        ("resources", "results", "products"), MAX_RESULTS, parse_shopify),
    "woocommerce-store-api": StructuredAdapter("search", "/wp-json/wc/store/v1/products?search={query}&per_page={limit}",
                                               (), MAX_RESULTS, parse_woocommerce),
    "shopify-catalog": StructuredAdapter("catalog", "/products.json?limit={limit}&page={page}", ("products",), 250, parse_shopify_catalog),
})
PARSERS = MappingProxyType({kind: spec.parser for kind, spec in ADAPTERS.items()})
CATALOG_PAGES = 4


def adapter_for(source, operation):
    if source.status != USABLE:
        raise ValueError("Source is not usable")
    spec = ADAPTERS.get(source.kind)
    if spec is None or spec.operation != operation:
        raise ValueError("No admitted structured adapter for operation")
    return spec


def _unique_json(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON field")
        result[key] = value
    return result


def _reject_constant(value):
    raise ValueError("Non-finite JSON value")


def decode_structured(source, spec, response):
    """Validate the envelope before interpreting records; no network or fallback."""
    mime = response.content_type.split(";", 1)[0].strip().lower()
    if mime != "application/json" and not (mime.startswith("application/") and mime.endswith("+json")):
        raise ValueError("Unexpected JSON media type")
    data = json.loads(response.body.decode("utf-8-sig"), object_pairs_hook=_unique_json,
                      parse_constant=_reject_constant)
    records = data
    for key in spec.collection_path:
        if not isinstance(records, dict) or key not in records:
            raise ValueError("Unexpected collection envelope")
        records = records[key]
    if not isinstance(records, list) or len(records) > spec.limit:
        raise ValueError("Unexpected collection cardinality")
    rows = spec.parser(source, data)
    unique = {}
    for row in rows:
        previous = unique.setdefault(row.external_id, row)
        if previous != row:
            raise ValueError("Conflicting product identity")
    return len(records), tuple(unique.values())


def _collection_outcome(raw_count, rows):
    if raw_count and not rows:
        return "unparseable", f"0 valid listings from {raw_count} records"
    return "ok", f"{len(rows)} listings from {raw_count} records"


def _http_outcome(status):
    return "blocked" if status in (401, 403, 429) else "http_error"



def fetch_catalog(source: MarketSource, fetcher: PoliteFetcher) -> list[SearchResult]:
    """Whole small public catalogue (≤ CATALOG_PAGES × 250 products), stopping at the first short page."""
    spec = adapter_for(source, "catalog")
    results = []
    for page in range(1, min(CATALOG_PAGES, source.max_queries_per_run) + 1):
        url = f"https://{source.host}" + spec.endpoint.format(limit=spec.limit, page=page)
        try:
            response = fetcher.get(url)
        except Blocked as error:
            results.append(SearchResult(source.source, f"catalog:{page}", url, "blocked", str(error), None, ()))
            break
        digest = hashlib.sha256(response.body).hexdigest()
        if response.status != 200:
            results.append(SearchResult(source.source, f"catalog:{page}", url, _http_outcome(response.status), f"http {response.status}", digest, ()))
            break
        try:
            raw_count, listings = decode_structured(source, spec, response)
        except (ValueError, TypeError, AttributeError, KeyError, ArithmeticError, RecursionError) as error:
            results.append(SearchResult(source.source, f"catalog:{page}", url, "unparseable", type(error).__name__, digest, ()))
            break
        status, detail = _collection_outcome(raw_count, listings)
        results.append(SearchResult(source.source, f"catalog:{page}", url, status, detail, digest, listings))
        # Filtered rows are not evidence of a terminal supplier page.
        if raw_count < spec.limit:
            break
    return results


def search(source: MarketSource, query: str, fetcher: PoliteFetcher) -> SearchResult:
    spec = adapter_for(source, "search")
    query = " ".join(str(query).split())[:100]
    if not query:
        raise ValueError("Empty query")
    url = search_url(source, query)
    try:
        response = fetcher.get(url)
    except Blocked as error:
        return SearchResult(source.source, query, url, "blocked", str(error), None, ())
    digest = hashlib.sha256(response.body).hexdigest()
    if response.status not in (200, 206):
        return SearchResult(source.source, query, url, _http_outcome(response.status), f"http {response.status}", digest, ())
    try:
        raw_count, listings = decode_structured(source, spec, response)
    except (ValueError, TypeError, AttributeError, KeyError, ArithmeticError, RecursionError) as error:
        return SearchResult(source.source, query, url, "unparseable", type(error).__name__, digest, ())
    status, detail = _collection_outcome(raw_count, listings)
    return SearchResult(source.source, query, url, status, detail, digest, listings)
