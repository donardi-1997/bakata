"""Registry of public market sources and their observed access policy.

Every entry records what was *observed* on ``verified_at`` by ``store_probe``
(robots.txt, HTTP status, response shape). ``usable`` sources may be queried
at low volume; ``blocked`` ones must not be queried until the reason changes.
An entry is evidence for a decision, not a licence: terms of service still
need human review. Ratings are 1-3 (low/medium/high) and qualitative.
"""
from __future__ import annotations

from dataclasses import dataclass

USABLE, BLOCKED, PENDING = "usable", "blocked", "pending"
KINDS = ("vtex-search", "shopify-suggest", "shopify-catalog", "woocommerce-store-api", "json-ld-page")


@dataclass(frozen=True)
class MarketSource:
    source: str
    host: str
    kind: str | None
    status: str
    reason: str
    verified_at: str
    currency: str = "COP"
    min_interval_s: float = 5.0
    max_queries_per_run: int = 60
    coverage: int | None = None
    quality: int | None = None
    stability: int | None = None
    access: int | None = None
    usefulness: int | None = None

    def __post_init__(self):
        if self.status not in (USABLE, BLOCKED, PENDING):
            raise ValueError("Unknown source status")
        if self.status == USABLE and self.kind not in KINDS:
            raise ValueError("Usable source needs a supported adapter kind")
        if self.min_interval_s < 2 or not 0 < self.max_queries_per_run <= 200:
            raise ValueError("Source pacing outside policy")


SOURCES: tuple[MarketSource, ...] = (
    MarketSource("mercadolibre", "api.mercadolibre.com", None, BLOCKED,
                 "api.mercadolibre.com/robots.txt disallows search for bots; requires an official developer app (OAuth) registered by the account owner",
                 "2026-12-01", coverage=3, quality=3, stability=3, access=1, usefulness=3),
    MarketSource("falabella", "www.falabella.com.co", "json-ld-page", PENDING,
                 "Product pages expose JSON-LD with brand but empty offers and gtin13 'null'; price is client-rendered. No verifiable price via allowed public data",
                 "2026-12-01", coverage=3, quality=1, stability=2, access=2, usefulness=2),
    MarketSource("exito", "www.exito.com", None, BLOCKED,
                 "Public catalogue endpoints return HTTP 403 (bot protection); not circumvented",
                 "2026-12-01", coverage=3, access=1),
    MarketSource("homecenter", "www.homecenter.com.co", None, PENDING,
                 "Sitemap reachable; served product HTML has no JSON-LD Product",
                 "2026-12-01", coverage=3, quality=1, access=2),
    MarketSource("alkosto", "www.alkosto.com", None, PENDING,
                 "Sitemap reachable; product URLs end in the EAN (useful for GTIN matching) but pages expose no JSON-LD price",
                 "2026-12-01", coverage=2, quality=1, access=2),
    MarketSource("ktronix", "www.ktronix.com", None, PENDING,
                 "Same platform as Alkosto: EAN in product URL, no JSON-LD price",
                 "2026-12-01", coverage=2, quality=1, access=2),
    MarketSource("olimpica", "www.olimpica.com", "vtex-search", BLOCKED,
                 "Terms section 2.4.1 prohibits automated access and extraction; previous technical robots observation is not permission",
                 "2026-12-05", max_queries_per_run=60, coverage=2, quality=3, stability=2, access=1, usefulness=3),
    MarketSource("pepeganga", "www.pepeganga.com", "vtex-search", USABLE,
                 "Public VTEX catalog search allowed by robots.txt",
                 "2026-12-01", coverage=2, quality=3, stability=2, access=3, usefulness=2),
    MarketSource("easy", "www.easy.com.co", "vtex-search", USABLE,
                 "Public VTEX catalog search allowed by robots.txt",
                 "2026-12-01", coverage=2, quality=3, stability=2, access=3, usefulness=2),
    MarketSource("flamingo", "www.flamingo.com.co", "shopify-suggest", USABLE,
                 "Public Shopify predictive search; includes third-party vendors (direct dropshipping competition). Currency not in response: shop currency COP declared here",
                 "2026-12-01", coverage=2, quality=2, stability=2, access=3, usefulness=3),
    # Colombian cash-on-delivery stores: same business model as Bakatá (direct competitors).
    MarketSource("hogarizado", "hogarizado.com.co", "shopify-catalog", USABLE,
                 "Public Shopify /products.json allowed by robots.txt; home organisation store",
                 "2026-12-01", max_queries_per_run=4, coverage=1, quality=2, stability=2, access=3, usefulness=3),
    MarketSource("josvim", "josvim.com", "woocommerce-store-api", USABLE,
                 "Public WooCommerce Store API allowed by robots.txt; home/office gadgets",
                 "2026-12-01", coverage=1, quality=3, stability=2, access=3, usefulness=3),
    MarketSource("novashop", "novashoptienda.com", "shopify-catalog", USABLE,
                 "Public Shopify /products.json allowed by robots.txt; tech/tools/wellness, cash on delivery",
                 "2026-12-01", max_queries_per_run=4, coverage=1, quality=2, stability=2, access=3, usefulness=3),
    MarketSource("minavirtual", "minavirtual.com", "shopify-catalog", USABLE,
                 "Public Shopify /products.json allowed by robots.txt; gadgets, cash on delivery",
                 "2026-12-01", max_queries_per_run=4, coverage=1, quality=2, stability=2, access=3, usefulness=3),
    MarketSource("hitcolombia", "hitcolombia.co", "shopify-catalog", USABLE,
                 "Public Shopify /products.json allowed by robots.txt; electronics accessories",
                 "2026-12-01", max_queries_per_run=4, coverage=1, quality=2, stability=2, access=3, usefulness=2),
    MarketSource("theclickshop", "theclickshop.com.co", "shopify-catalog", USABLE,
                 "Public Shopify /products.json allowed by robots.txt; cash on delivery",
                 "2026-12-01", max_queries_per_run=4, coverage=1, quality=2, stability=2, access=3, usefulness=3),
    MarketSource("nuvitecno", "nuvitecno.com", None, BLOCKED,
                 "HTTP 429 (rate limited) on catalogue endpoint; not retried",
                 "2026-12-01", access=1),
    MarketSource("mercador", "mercador.store", None, BLOCKED,
                 "HTTP 429 (rate limited) on catalogue endpoint; not retried",
                 "2026-12-01", access=1),
    MarketSource("smartjoys", "smartjoys.co", None, BLOCKED,
                 "HTTP 202 challenge responses on every endpoint (bot protection); not circumvented",
                 "2026-12-01", access=1),
    MarketSource("panamericana", "www.panamericana.com.co", None, BLOCKED,
                 "VTEX search disallowed by robots.txt; product pages without JSON-LD",
                 "2026-12-01", access=1),
    MarketSource("jumbo", "www.tiendasjumbo.co", None, BLOCKED,
                 "robots.txt unavailable (server error); RFC 9309 requires assuming full disallow",
                 "2026-12-01", access=1),
    MarketSource("metro", "www.tiendasmetro.co", None, BLOCKED,
                 "robots.txt unavailable (server error); RFC 9309 requires assuming full disallow",
                 "2026-12-01", access=1),
)


def usable(sources=SOURCES) -> tuple[MarketSource, ...]:
    return tuple(s for s in sources if s.status == USABLE)


def by_name(name: str, sources=SOURCES) -> MarketSource:
    for s in sources:
        if s.source == name:
            return s
    raise KeyError(name)
