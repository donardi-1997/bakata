"""Polite, bounded discovery of how a public store can be read, if at all.

Per host it makes at most ``MAX_REQUESTS`` HTTPS requests: robots.txt plus a few
well-known public catalogue endpoints. It honours robots.txt (and a larger
Crawl-delay), refuses redirects and stops blocked hosts for the fetcher lifetime,
caps response size and never
stores page bodies. The output is a recommendation, not an authorization:
terms of service still need human review before recurring collection.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
import re
import sys
import time
import urllib.error
import urllib.request
import urllib.robotparser
from urllib.parse import urlsplit

import zlib

from .listing import extract_listings

USER_AGENT = "BakataResearchBot/0.1 (price research; low volume; honours robots.txt)"
AGENT_TOKEN = "BakataResearchBot"
MAX_BYTES = 4_194_304
MAX_REQUESTS = 10
PRODUCT_URL = re.compile(r"/(?:p|product|producto|productos|products)/|/p/?$", re.I)
LOC = re.compile(rb"<loc>\s*(https://[^<\s]{1,2048})\s*</loc>")
HOST_RE = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}")


class Blocked(Exception):
    """The request was not made (robots, budget or policy)."""


@dataclass
class Response:
    status: int
    content_type: str
    body: bytes


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # A redirect is another request: it must not bypass robots, pacing or budget.
        return None


def _default_open(url: str, timeout: float) -> Response:
    opener = urllib.request.build_opener(_NoRedirect())
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT,
                                                   "Accept": "application/json, text/html;q=0.9, */*;q=0.5"})
    try:
        with opener.open(request, timeout=timeout) as response:
            body = response.read(MAX_BYTES + 1)
            return Response(response.status, response.headers.get("Content-Type", ""), body)
    except urllib.error.HTTPError as error:
        return Response(error.code, error.headers.get("Content-Type", "") if error.headers else "", b"")


@dataclass
class PoliteFetcher:
    open: callable = _default_open
    min_interval: float = 5.0
    timeout: float = 10.0
    clock: callable = time.monotonic
    sleep: callable = time.sleep
    max_requests: int = MAX_REQUESTS
    _robots: dict = field(default_factory=dict)
    _last: dict = field(default_factory=dict)
    _count: dict = field(default_factory=dict)
    _stopped: dict = field(default_factory=dict)

    def request_counts(self) -> dict[str, int]:
        """Snapshot of budgeted opener attempts (including robots; redirects are refused by the default opener)."""
        return dict(self._count)

    def _wait(self, host: str, delay: float) -> None:
        if self._count.get(host, 0) >= self.max_requests:
            raise Blocked("request budget exhausted")
        last = self._last.get(host)
        if last is not None:
            remaining = delay - (self.clock() - last)
            if remaining > 0:
                self.sleep(remaining)
        self._last[host] = self.clock()
        self._count[host] = self._count.get(host, 0) + 1

    def _raw(self, url: str, delay: float, truncate: bool = False) -> Response:
        host = urlsplit(url).hostname
        if host in self._stopped:
            raise Blocked(f"host stopped for this fetcher: {self._stopped[host]}")
        self._wait(host, delay)
        try:
            response = self.open(url, self.timeout)
        except (OSError, ValueError) as error:
            raise Blocked(f"network error: {type(error).__name__}") from None
        # Return the first response for a receipt, but never send another request
        # to this host after an access denial, rate limit, challenge-like 202,
        # or redirect. No retries, alternate path or browser fallback.
        if response.status in (202, 401, 403, 429) or 300 <= response.status < 400:
            self._stopped[host] = f"http {response.status}"
        if len(response.body) > MAX_BYTES:
            if not truncate:
                raise Blocked("response exceeds size cap")
            # Sitemaps: the prefix is enough to find URLs; never parse it as a whole document.
            response = Response(response.status, response.content_type, response.body[:MAX_BYTES])
        return response

    def robots(self, host: str) -> dict:
        """Conservative pilot policy: only 404/410 indicate missing rules.
        Authentication, throttling, redirects, and other failures deny access.
        """
        if host in self._robots:
            return self._robots[host]
        parser = urllib.robotparser.RobotFileParser()
        try:
            response = self._raw(f"https://{host}/robots.txt", self.min_interval)
        except Blocked as error:
            state = {"status": "error", "detail": str(error), "parser": None, "delay": self.min_interval, "sitemaps": []}
        else:
            if 200 <= response.status < 300 and response.status != 202:
                parser.parse(response.body.decode("utf-8", "replace").splitlines())
                crawl = parser.crawl_delay(AGENT_TOKEN)
                delay = max(self.min_interval, float(crawl) if crawl else 0.0)
                if delay > 60.0:
                    state = {"status": "error", "detail": "crawl delay exceeds run policy",
                             "parser": None, "delay": delay, "sitemaps": []}
                else:
                    state = {"status": "ok", "parser": parser, "delay": delay,
                             "sitemaps": list(parser.site_maps() or [])[:20]}
            elif response.status in (404, 410):
                state = {"status": "missing", "parser": None, "delay": self.min_interval, "sitemaps": []}
            else:
                state = {"status": "error", "detail": f"http {response.status}", "parser": None,
                         "delay": self.min_interval, "sitemaps": []}
        self._robots[host] = state
        return state

    def allowed(self, url: str) -> bool:
        state = self.robots(urlsplit(url).hostname)
        if state["status"] == "missing":
            return True
        if state["status"] != "ok":
            return False
        return state["parser"].can_fetch(AGENT_TOKEN, url)

    def get(self, url: str, truncate: bool = False) -> Response:
        parts = urlsplit(url)
        if parts.scheme != "https" or not parts.hostname or not HOST_RE.fullmatch(parts.hostname):
            raise Blocked("https URL with a public hostname required")
        if parts.hostname in self._stopped:
            raise Blocked(f"host stopped for this fetcher: {self._stopped[parts.hostname]}")
        if not self.allowed(url):
            raise Blocked("disallowed by robots.txt")
        return self._raw(url, self.robots(parts.hostname)["delay"], truncate)


def sitemap_locs(body: bytes) -> list[str]:
    """Extract <loc> URLs with a regex (no XML entity expansion); gunzip with a size cap."""
    if body[:2] == b"\x1f\x8b":
        # Bounded prefix only; a truncated gzip stream still yields its leading URLs.
        body = zlib.decompressobj(16 + zlib.MAX_WBITS).decompress(body, MAX_BYTES)
    return [m.decode("ascii", "replace").replace("&amp;", "&") for m in LOC.findall(body)[:50000]]


def _pick(urls: list[str], pattern: re.Pattern) -> str | None:
    return next((u for u in urls if pattern.search(u)), None)


def _json(response: Response):
    if response.status not in (200, 206) or "json" not in response.content_type.lower():
        return None
    try:
        return json.loads(response.body.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None


def _check(fetcher: PoliteFetcher, url: str, accept) -> dict:
    try:
        response = fetcher.get(url)
    except Blocked as error:
        return {"usable": False, "reason": str(error)}
    if response.status not in (200, 206):
        return {"usable": False, "reason": f"http {response.status}"}
    try:
        return accept(response)
    except (ValueError, zlib.error) as error:
        return {"usable": False, "reason": f"unparseable: {error}"}


def _listing_summary(listings) -> dict:
    first = listings[0] if listings else None
    if first is None:
        return {}
    return {"title": first.title[:80], "price_minor": first.price_minor, "low_price_minor": first.low_price_minor,
            "currency": first.currency, "has_gtin": first.gtin is not None, "has_brand": first.brand is not None,
            "has_model": first.model is not None, "availability": first.availability,
            "offer_count": first.offer_count, "review_count": first.review_count}


def product_page_check(host: str, fetcher: PoliteFetcher, sitemaps: list[str]) -> dict:
    """Follow at most one sitemap index and one product sitemap to one product page."""
    try:
        own = [s for s in sitemaps if urlsplit(s).hostname == host]
        if not own:
            return {"usable": False, "reason": "no same-host sitemap"}
        hint = re.compile(r"product|producto|pdp", re.I)
        start = _pick(own, hint) or own[0]
        locs = sitemap_locs(fetcher.get(start, truncate=True).body)
        child = _pick(locs, hint) if not _pick(locs, PRODUCT_URL) else None
        if child and urlsplit(child).hostname == host and re.search(r"\.xml(\.gz)?$", child):
            locs = sitemap_locs(fetcher.get(child, truncate=True).body)
        page = _pick([u for u in locs if urlsplit(u).hostname == host], PRODUCT_URL)
        if page is None or urlsplit(page).hostname != host:
            return {"usable": False, "reason": "no product URL found in first sitemap"}
        response = fetcher.get(page)
    except Blocked as error:
        return {"usable": False, "reason": str(error)}
    except (ValueError, zlib.error) as error:
        return {"usable": False, "reason": f"unparseable: {error}"}
    if response.status != 200:
        return {"usable": False, "reason": f"product page http {response.status}"}
    try:
        listings = extract_listings(response.body)
    except ValueError as error:
        return {"usable": False, "reason": f"unparseable: {error}"}
    priced = bool(listings) and (listings[0].price_minor is not None or listings[0].low_price_minor is not None)
    return {"usable": priced,
            "reason": f"{len(listings)} JSON-LD products on a product page", "sample_path": urlsplit(page).path[:120],
            **_listing_summary(listings)}


def probe(host: str, fetcher: PoliteFetcher) -> dict:
    if not HOST_RE.fullmatch(host):
        raise ValueError("Expected an exact lowercase public hostname")
    robots = fetcher.robots(host)
    result = {"host": host, "robots": robots["status"], "crawl_delay_s": robots["delay"],
              "sitemaps": len(robots["sitemaps"]), "checks": {}}
    if robots["status"] == "error":
        result["recommended"] = "blocked"
        result["note"] = "robots.txt unavailable or crawl delay outside run policy; access denied"
        return result

    def woo(r):
        data = _json(r)
        ok = isinstance(data, list) and all(isinstance(i, dict) and "prices" in i for i in data[:1])
        return {"usable": ok, "reason": "public Store API" if ok else "not a Store API response"}

    def shopify(r):
        data = _json(r)
        ok = isinstance(data, dict) and isinstance(data.get("products"), list)
        return {"usable": ok, "reason": "public products.json" if ok else "not Shopify products.json"}

    def vtex(r):
        data = _json(r)
        ok = isinstance(data, list) and all(isinstance(i, dict) and "items" in i for i in data[:1])
        return {"usable": ok, "reason": "public VTEX catalog search" if ok else "not a VTEX search response"}

    def home(r):
        found = len(extract_listings(r.body)) if "html" in r.content_type.lower() else 0
        return {"usable": found > 0, "reason": f"{found} JSON-LD products on home page"}

    checks = result["checks"]
    checks["woocommerce_store_api"] = _check(fetcher, f"https://{host}/wp-json/wc/store/v1/products?per_page=1", woo)
    checks["shopify_products_json"] = _check(fetcher, f"https://{host}/products.json?limit=1", shopify)
    checks["vtex_catalog_search"] = _check(fetcher, f"https://{host}/api/catalog_system/pub/products/search?_from=0&_to=0", vtex)
    checks["home_json_ld"] = _check(fetcher, f"https://{host}/", home)
    for name, label in (("woocommerce_store_api", "woocommerce-store-api"),
                        ("shopify_products_json", "shopify-products-json"),
                        ("vtex_catalog_search", "vtex-catalog-search")):
        if checks[name]["usable"]:
            result["recommended"] = label
            break
    else:
        if robots["sitemaps"]:
            checks["product_page_json_ld"] = product_page_check(host, fetcher, robots["sitemaps"])
        if checks.get("product_page_json_ld", {}).get("usable"):
            result["recommended"] = "json-ld-via-sitemap"
        elif robots["sitemaps"]:
            result["recommended"] = "manual-or-official-api"
            result["note"] = "sitemap present but no priced JSON-LD product page verified"
        elif checks["home_json_ld"]["usable"]:
            result["recommended"] = "json-ld"
        else:
            result["recommended"] = "manual-or-official-api"
    return result


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("hosts", nargs="+", help="Exact hostnames, e.g. www.example.com.co")
    parser.add_argument("--min-interval", type=float, default=5.0)
    args = parser.parse_args(argv)
    if args.min_interval < 2:
        parser.error("Minimum interval below 2 s is not allowed")
    fetcher = PoliteFetcher(min_interval=args.min_interval)
    report = {"generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
              "user_agent": USER_AGENT, "stores": []}
    for host in args.hosts:
        try:
            report["stores"].append(probe(host.lower(), fetcher))
        except ValueError as error:
            report["stores"].append({"host": host, "recommended": "invalid", "note": str(error)})
        print(f"probed {host}", file=sys.stderr, flush=True)
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
