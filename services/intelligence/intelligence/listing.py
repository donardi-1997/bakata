"""Rich, conservative extraction of public competitor product listings.

Separate from ``extraction.extract_products`` (which backs existing contracts).
Only facts present in the page are returned; missing values stay ``None``.
Supports JSON-LD Product with Offer, AggregateOffer or a list of offers.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
import json
import re

from .extraction import JsonLdParser

MAX_HTML = 4_194_304
CURRENCIES = ("COP", "USD", "EUR")
AVAILABILITY = {
    "instock": "in_stock", "onlineonly": "in_stock", "limitedavailability": "in_stock",
    "outofstock": "out_of_stock", "soldout": "out_of_stock", "discontinued": "out_of_stock",
    "preorder": "preorder", "backorder": "preorder",
}


@dataclass(frozen=True)
class Listing:
    title: str
    url: str | None
    sku: str | None
    gtin: str | None
    brand: str | None
    model: str | None
    currency: str | None
    price_minor: int | None
    low_price_minor: int | None
    high_price_minor: int | None
    offer_count: int | None
    availability: str | None
    rating: str | None
    review_count: int | None


def _text(value, limit=300):
    if isinstance(value, (int,)) and not isinstance(value, bool):
        value = str(value)
    if not isinstance(value, str):
        return None
    value = " ".join(value.split())
    return value if value and len(value) <= limit else None


def _money(raw):
    if isinstance(raw, bool) or not isinstance(raw, (str, int, Decimal)):
        return None
    text = str(raw).strip()
    if not re.fullmatch(r"\d{1,13}(?:\.\d{1,2})?", text):
        return None
    try:
        minor = Decimal(text) * 100
    except InvalidOperation:
        return None
    return int(minor) if minor == minor.to_integral_value() and minor > 0 else None


def gtin(value) -> str | None:
    """Return a GS1 GTIN-8/12/13/14 only when its check digit is valid."""
    digits = _text(value, 32)
    if digits is None or not re.fullmatch(r"\d{8}|\d{12,14}", digits):
        return None
    body, check = digits[:-1], int(digits[-1])
    total = sum(int(d) * (3 if i % 2 == 0 else 1) for i, d in enumerate(reversed(body)))
    return digits.zfill(14) if (10 - total % 10) % 10 == check else None


def _brand(node):
    brand = node.get("brand")
    if isinstance(brand, list) and brand:
        brand = brand[0]
    if isinstance(brand, dict):
        brand = brand.get("name")
    return _text(brand, 120)


def _availability(value):
    text = _text(value, 200)
    if text is None:
        return None
    return AVAILABILITY.get(text.rstrip("/").rsplit("/", 1)[-1].lower())


def _offers(offers):
    """Return currency, single price, low, high, count and availability; never mix currencies."""
    items = offers if isinstance(offers, list) else [offers]
    items = [o for o in items[:50] if isinstance(o, dict)]
    currencies = {o.get("priceCurrency") for o in items if o.get("priceCurrency") is not None}
    if len(currencies) != 1 or next(iter(currencies)) not in CURRENCIES:
        return None, None, None, None, None, None
    currency = next(iter(currencies))
    prices, low, high, count, states = [], None, None, None, set()
    for offer in items:
        kind = offer.get("@type")
        if kind == "AggregateOffer":
            low = _money(offer.get("lowPrice"))
            high = _money(offer.get("highPrice"))
            raw = offer.get("offerCount")
            count = int(raw) if isinstance(raw, int) and not isinstance(raw, bool) and 0 < raw < 10**6 else (
                int(raw) if isinstance(raw, str) and raw.isdigit() and 0 < int(raw) < 10**6 else None)
            nested = offer.get("offers")
            if nested is not None:
                _, single, *_rest = _offers(nested)
                if single is not None:
                    prices.append(single)
        elif kind == "Offer":
            value = _money(offer.get("price"))
            if value is not None:
                prices.append(value)
        state = _availability(offer.get("availability"))
        if state:
            states.add(state)
    if prices:
        low = min(prices) if low is None else low
        high = max(prices) if high is None else high
        if count is None and len(items) > 1:
            count = len(items)
    single = prices[0] if len(set(prices)) == 1 else None
    if single is None and low is not None and low == high:
        single = low
    availability = states.pop() if len(states) == 1 else None
    return currency, single, low, high, count, availability


def _nodes(document):
    data = json.loads(document, parse_float=Decimal)
    nodes = data if isinstance(data, list) else [data]
    if isinstance(data, dict) and isinstance(data.get("@graph"), list):
        nodes = [data] + data["@graph"]
    return [n for n in nodes[:200] if isinstance(n, dict)]


def extract_listings(body: bytes) -> tuple[Listing, ...]:
    if len(body) > MAX_HTML:
        raise ValueError("HTML exceeds limit")
    parser = JsonLdParser()
    parser.feed(body.decode("utf-8-sig", errors="replace"))
    result: list[Listing] = []
    for document in parser.documents:
        try:
            nodes = _nodes(document)
        except (ValueError, RecursionError):
            continue
        for node in nodes:
            kind = node.get("@type")
            if kind != "Product" and not (isinstance(kind, list) and "Product" in kind):
                continue
            title = _text(node.get("name"))
            if title is None:
                continue
            code = None
            for key in ("gtin13", "gtin", "gtin12", "gtin14", "gtin8", "ean"):
                code = gtin(node.get(key))
                if code:
                    break
            currency, single, low, high, count, availability = _offers(node.get("offers"))
            rating = review = None
            aggregate = node.get("aggregateRating")
            if isinstance(aggregate, dict):
                value = aggregate.get("ratingValue")
                rating = str(value) if isinstance(value, (int, Decimal, str)) and re.fullmatch(r"\d(?:\.\d{1,2})?", str(value)) else None
                raw = aggregate.get("reviewCount", aggregate.get("ratingCount"))
                review = int(raw) if isinstance(raw, (int, str)) and str(raw).isdigit() and int(raw) < 10**7 else None
            listing = Listing(title, _text(node.get("url"), 2048), _text(node.get("sku"), 128), code,
                              _brand(node), _text(node.get("mpn") or node.get("model"), 128),
                              currency, single, low, high, count, availability, rating, review)
            if listing not in result:
                result.append(listing)
            if len(result) >= 100:
                return tuple(result)
    return tuple(result)
