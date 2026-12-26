# /// script
# requires-python = ">=3.10"
# dependencies = ["scrapling[fetchers]==0.5.4", "protego>=0.4"]
# ///
"""Read public product pages with Scrapling: name, price, stock and data, each with its source.

  uv run products.py read URL [URL...]
  uv run products.py search amazon|aliexpress|mercadolibre|STORE-DOMAIN "words"

It says who it is, obeys robots.txt, waits between requests and stops at the first refusal.
It never signs in, solves a challenge or uses a proxy.
Only public Mercado Libre Colombia pages (mercadolibre.com.co) are read with Scrapling's stealth
browser, because they do not answer a plain request. Its own automatic check, which clears by
itself in seconds, is waited out; a captcha is a refusal. It can stop working at any time. Its
terms restrict automated reading: keep it small and occasional. Install the browser once:
  uv run --with "scrapling[fetchers]==0.5.4" scrapling install
"""
import argparse
import csv
import datetime as dt
import html
import json
import os
from pathlib import Path
import re
import statistics
import sys
import time
from urllib.parse import quote, quote_plus, urlsplit

AGENT = "BakataResearch/1.0 (+https://bakata.store)"
FIELDS = ["name", "price", "price_high", "currency", "stock", "brand", "seller", "url", "source", "seen_at"]
WALL = re.compile(r"account-verification|/captcha|/challenge|/punish|validateCaptcha|cf-chl-|/_____tmd_____/", re.I)


ML_PAUSE = 15  # seconds between Mercado Libre pages: quick successions get walled
ML_WAIT = 40_000  # ms the browser waits for the page to show its results
ML_RESULTS = "li.ui-search-layout__item"
ML_PRODUCT = 'h1.ui-pdp-title, script[type="application/ld+json"]'
ML_INSTALL = 'uv run --with "scrapling[fetchers]==0.5.4" scrapling install'


class Refused(Exception):
    """The site does not want this request. Never retried another way."""


def is_mercadolibre(host):
    host = host.lower().split(":")[0]
    return host == "mercadolibre.com.co" or host.endswith(".mercadolibre.com.co")


def amount(value):
    """A price as a number: 64900.00, "64,900.97", "64.900" or "$ 64.900,50"; None when there is none."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return round(float(value), 2)
    text = re.sub(r"[^\d.,]", "", str(value or "")).strip(".,")
    if not text:
        return None
    last = max(text.rfind("."), text.rfind(","))
    if last >= 0 and len(text) - last - 1 != 3:
        text = re.sub(r"[.,]", "", text[:last]) + "." + text[last + 1:]
    else:
        text = re.sub(r"[.,]", "", text)
    return round(float(text), 2)


def plain(value, size=1500):
    text = html.unescape(re.sub(r"<[^>]+>", " ", html.unescape(str(value or ""))))
    return re.sub(r"\s+", " ", text).strip()[:size]


def stock(value):
    text = str(value or "").lower()
    return "no" if "outofstock" in text or "soldout" in text else "yes" if "instock" in text or "limited" in text else None


def nodes(value):
    if isinstance(value, list):
        for item in value:
            yield from nodes(item)
    elif isinstance(value, dict):
        yield value
        yield from nodes(value.get("@graph", []))


def from_json_ld(blocks):
    """The product a page declares for search engines."""
    for block in blocks:
        try:
            data = json.loads(block, strict=False)
        except ValueError:
            continue
        for node in nodes(data):
            kind = node.get("@type")
            kind = kind if isinstance(kind, list) else [kind]
            if not {"Product", "ProductGroup"} & set(kind):
                continue
            offers = list(nodes(node.get("offers") or [v.get("offers") for v in nodes(node.get("hasVariant", []))]))
            offers += [inner for offer in offers for inner in nodes(offer.get("offers", []))]
            prices, currency = [], None
            for offer in offers:
                spec = next(iter(nodes(offer.get("priceSpecification", []))), {})
                for source in (offer, spec):
                    prices += [amount(source.get(key)) for key in ("price", "lowPrice", "highPrice")]
                    currency = currency or source.get("priceCurrency")
            prices = [p for p in prices if p]
            brand = node.get("brand")
            brand = next(iter(nodes(brand)), {}).get("name") if isinstance(brand, (dict, list)) else brand
            return {"name": plain(node.get("name"), 200), "price": min(prices, default=None),
                    "price_high": max(prices, default=None), "currency": currency,
                    "stock": next((s for s in (stock(o.get("availability")) for o in offers) if s), None),
                    "brand": plain(brand, 80) or None, "description": plain(node.get("description")),
                    "data": {plain(p.get("name"), 80): plain(p.get("value"), 200)
                             for p in nodes(node.get("additionalProperty", [])) if p.get("name")},
                    "source": "json-ld"}
    return None


def from_meta(meta):
    price = amount(meta.get("product:price:amount") or meta.get("og:price:amount"))
    if not price:
        return None
    return {"name": plain(meta.get("og:title"), 200), "price": price, "price_high": price,
            "currency": meta.get("product:price:currency") or meta.get("og:price:currency"),
            "stock": stock(re.sub(r"\W", "", meta.get("product:availability") or meta.get("og:availability") or "")),
            "brand": meta.get("product:brand"), "description": plain(meta.get("og:description")), "data": {}, "source": "meta"}


def from_shopify(data, base, words):
    """The public catalogue of the store, only names with every word. It does not say the currency."""
    found = []
    for p in data.get("products", []):
        if not all(word in str(p.get("title")).lower() for word in words.lower().split()):
            continue
        prices = [x for x in (amount(v.get("price")) for v in p.get("variants", [])) if x]
        found.append({"name": plain(p.get("title"), 200), "price": min(prices, default=None),
                      "price_high": max(prices, default=None), "currency": None,
                      "stock": "yes" if any(v.get("available") for v in p.get("variants", [])) else "no",
                      "brand": p.get("vendor"), "description": plain(p.get("body_html")),
                      "url": "%s/products/%s" % (base, p.get("handle")), "source": "shopify"})
    return found


def from_woocommerce(rows):
    """Answer of the public Store API; it counts in minor units."""
    found = []
    for p in rows if isinstance(rows, list) else []:
        prices = p.get("prices", {})
        price = amount(int(prices.get("price") or 0) / 10 ** int(prices.get("currency_minor_unit", 0)))
        found.append({"name": plain(p.get("name"), 200), "price": price or None, "price_high": price or None,
                      "currency": prices.get("currency_code"), "stock": "yes" if p.get("is_in_stock") else "no",
                      "brand": None, "description": plain(p.get("short_description") or p.get("description")),
                      "url": p.get("permalink"), "source": "woocommerce"})
    return found


def from_aliexpress(body):
    """The list the search page carries for its own script."""
    start = body.find('"itemList":{"content":')
    if start < 0:
        return []
    try:
        rows, _ = json.JSONDecoder().raw_decode(body[start + len('"itemList":{"content":'):])
    except ValueError:
        return []
    found = []
    for p in rows:
        sale = p.get("prices", {}).get("salePrice", {})
        price = amount(sale.get("minPrice") or sale.get("formattedPrice"))
        found.append({"name": plain(p.get("title", {}).get("displayTitle"), 200), "price": price, "price_high": price,
                      "currency": sale.get("currencyCode"), "stock": None, "brand": None,
                      "url": "https://es.aliexpress.com/item/%s.html" % p.get("productId"), "source": "aliexpress"})
    return found


def from_amazon(page):
    found = []
    for card in page.css('div[data-asin][data-component-type="s-search-result"]'):
        text = card.css(".a-price .a-offscreen::text").get() or ""
        currency = re.search(r"[A-Z]{3}", text)
        found.append({"name": plain(" ".join(card.css("h2 ::text").getall()), 200), "price": amount(text),
                      "price_high": amount(text), "stock": None, "brand": None,
                      "currency": currency.group() if currency else "USD" if text.startswith("$") else None,
                      "url": "https://www.amazon.com/dp/" + card.attrib["data-asin"], "source": "amazon"})
    return found


def from_amazon_product(page):
    """An Amazon product page: its data table and its points."""
    name = plain(page.css("#productTitle::text").get(), 200)
    if not name:
        return None
    text = page.css("#corePrice_feature_div .a-offscreen::text, #corePriceDisplay_desktop_feature_div .a-offscreen::text").get() or ""
    currency = re.search(r"[A-Z]{3}", text)
    data = {}
    for row in page.css("#productOverview_feature_div tr, #prodDetails tr"):
        cells = [plain(" ".join(cell.css("::text").getall()), 200) for cell in row.css("th, td")]
        if len(cells) == 2 and all(cells):
            data.setdefault(cells[0], cells[1])
    return {"name": name, "price": amount(text), "price_high": amount(text), "stock": None, "brand": data.get("Marca") or data.get("Brand"),
            "currency": currency.group() if currency else "USD" if text.startswith("$") else None, "data": data,
            "description": plain(" ".join(page.css("#feature-bullets li ::text").getall())), "source": "amazon"}


def ml_link(href):
    """(clean product address, is an ad). Ads go through click1 and carry the item in pdp_filters."""
    parts = urlsplit(href or "")
    if parts.netloc.startswith("click1."):
        item = re.search(r"item_id(?:%3A|:)(MCO\d+)", parts.query, re.I)
        return ("https://articulo.mercadolibre.com.co/MCO-" + item.group(1)[3:] if item else None), True
    return (parts._replace(query="", fragment="").geturl() or None), False


def from_mercadolibre(page):
    """Result cards of a Mercado Libre Colombia search. Installments are never the price."""
    found = []
    for card in page.css(ML_RESULTS):
        link = card.css("a.poly-component__title")
        url, ad = ml_link(link[0].attrib.get("href")) if link else (None, False)
        if not url:
            continue
        fraction = lambda sel: amount(card.css(sel + " .andes-money-amount__fraction::text").get())
        price = fraction(".poly-price__current")
        before = fraction("s")
        shipping = plain(" ".join(card.css(".poly-component__shipping ::text, .poly-component__shipping-v2 ::text").getall()), 100)
        data = {k: v for k, v in (("Precio anterior", before and "%.0f" % before), ("Envío", shipping)) if v}
        row = {"name": plain(" ".join(link[0].css("::text").getall()), 200), "price": price, "price_high": price,
               "currency": "COP", "stock": None, "brand": None, "url": url, "source": "mercadolibre", "data": data,
               "seller": plain(" ".join(card.css(".poly-component__seller ::text").getall()), 80) or None}
        if ad:
            row["ad"] = True
        found.append(row)
    return found


class Web:
    def __init__(self, pause):
        os.environ.setdefault("SCRAPLING_INTERNAL_REQUESTS", "0")
        import logging
        from protego import Protego
        from scrapling.fetchers import Fetcher
        logging.getLogger("scrapling").setLevel(logging.ERROR)
        self.fetcher, self.parse, self.pause, self.robots, self.last, self.closed = Fetcher, Protego.parse, pause, {}, {}, set()
        self.browser = None  # Scrapling's stealth browser, loaded only for Mercado Libre

    def browse(self, url, wait, selector):
        """One Mercado Libre page in the stealth browser, waiting out its automatic check."""
        host = "browser:" + urlsplit(url).netloc
        time.sleep(max(0, self.last.get(host, 0) + wait - time.monotonic()))
        try:
            if self.browser is None:
                from scrapling.fetchers import StealthyFetcher
                self.browser = StealthyFetcher
            return self.browser.fetch(url, headless=True, wait_selector=selector, timeout=ML_WAIT, locale="es-CO")
        except Exception as error:
            if "Executable doesn't exist" in str(error) or "playwright install" in str(error):
                raise Refused("the browser is not installed; run once: " + ML_INSTALL) from None
            raise
        finally:
            self.last[host] = time.monotonic()

    def raw(self, url, wait):
        host = urlsplit(url).netloc
        time.sleep(max(0, self.last.get(host, 0) + wait - time.monotonic()))
        try:
            return self.fetcher.get(url, headers={"User-Agent": AGENT, "Accept-Language": "es-CO,es;q=0.9"},
                                    stealthy_headers=False, impersonate=None, timeout=25, retries=1)
        finally:
            self.last[host] = time.monotonic()

    def get(self, url, selector=None):
        parts = urlsplit(url)
        if parts.scheme != "https" or not parts.netloc:
            raise Refused("only https addresses")
        host = parts.netloc
        if host in self.closed:
            raise Refused("this site already refused; not asked again")
        if host not in self.robots:
            answer = self.raw("https://%s/robots.txt" % host, 0)
            if answer.status >= 500 or answer.status in (401, 403, 429):
                self.closed.add(host)
                raise Refused("robots.txt answered %d" % answer.status)
            self.robots[host] = self.parse(answer.body.decode("utf-8", "replace") if answer.status == 200 else "")
        rules = self.robots[host]
        if not rules.can_fetch(url, AGENT):
            raise Refused("robots.txt does not allow it")
        wait = max(self.pause, float(rules.crawl_delay(AGENT) or 0))
        if is_mercadolibre(host):
            page = self.browse(url, max(wait, ML_PAUSE), selector)
            if page.status in (401, 403, 429, 503) or WALL.search(str(page.url)) or (
                    page.status == 200 and selector and not page.css(selector)):
                self.closed.add(host)
                raise Refused("the site asked for a check that did not clear by itself (%d); open it in your browser" % page.status)
            return page
        page = self.raw(url, wait)
        if page.status == 429:  # "Slower": wait what it asks, once.
            asked = str(page.headers.get("retry-after", ""))
            page = self.raw(url, max(wait, min(int(asked), 60) if asked.isdigit() else 20))
        if page.status in (401, 403, 429, 503) or WALL.search(str(page.url)) or WALL.search(page.body[:4000].decode("utf-8", "replace")):
            self.closed.add(host)
            raise Refused("the site asked for a check or refused (%d)" % page.status)
        return page


def read(web, url):
    page = web.get(url, ML_PRODUCT)
    if page.status != 200:
        raise Refused("answered %d" % page.status)
    meta = {tag.attrib.get("property") or tag.attrib.get("name"): tag.attrib.get("content", "") for tag in page.css("meta[content]")}
    return (from_json_ld(page.css('script[type="application/ld+json"]::text').getall()) or from_meta(meta)
            or from_amazon_product(page))


def search(web, site, words):
    if site == "amazon":
        return from_amazon(web.get("https://www.amazon.com/s?k=" + quote_plus(words)))
    if site == "mercadolibre":
        page = web.get("https://listado.mercadolibre.com.co/" + quote("-".join(words.split())), ML_RESULTS)
        return from_mercadolibre(page)
    if site == "aliexpress":
        page = web.get("https://es.aliexpress.com/w/wholesale-%s.html" % quote("-".join(words.split())))
        return from_aliexpress(page.body.decode("utf-8", "replace"))
    base = "https://" + re.sub(r"^https?://|/.*$", "", site)
    for path, reader in (("/products.json?limit=250", lambda d: from_shopify(d, base, words)),
                         ("/wp-json/wc/store/v1/products?per_page=20&search=" + quote_plus(words), from_woocommerce)):
        page = web.get(base + path)
        if page.status == 200:
            try:
                return reader(json.loads(page.body))
            except ValueError:
                continue
    raise Refused("it is not a Shopify or WooCommerce store with a public catalogue; use read with product pages")


def show(rows):
    for row in rows:
        price = "-" if row["price"] is None else f"{row['price']:,.0f}".replace(",", ".")
        print("%12s %-3s %-3s %s%s\n%s%s" % (price, row["currency"] or "?", row["stock"] or "?", "[ad] " if row.get("ad") else "",
                                              row["name"][:80], " " * 21, row["url"]))
        for name, value in list(row.get("data", {}).items())[:12]:
            print("%s%s: %s" % (" " * 21, name, value[:90]))
    for currency in sorted({r["currency"] or "?" for r in rows if r["price"]}):
        prices = [r["price"] for r in rows if r["price"] and (r["currency"] or "?") == currency]
        print("%s: %d prices, lowest %s, middle %s, highest %s" % (
            (currency, len(prices)) + tuple(f"{p:,.0f}".replace(",", ".") for p in (min(prices), statistics.median(prices), max(prices)))))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    one = commands.add_parser("read", help="product pages, one row each")
    one.add_argument("urls", nargs="+")
    two = commands.add_parser("search", help="products of a site by words")
    two.add_argument("site", help="amazon, aliexpress, mercadolibre or the domain of a store")
    two.add_argument("words")
    for each in (one, two):
        each.add_argument("--limit", type=int, default=20, help="most products (at most 40)")
        each.add_argument("--pause", type=float, default=3, help="seconds between requests to one site (at least 2)")
        each.add_argument("--out", type=Path, help="also save to .json (all data) or .csv")
    args = parser.parse_args(argv)
    if args.out and args.out.suffix not in (".json", ".csv"):
        parser.error("--out must end in .json or .csv")
    limit, web, rows, failed = max(1, min(args.limit, 40)), Web(max(2, args.pause)), [], 0
    for target in (args.urls[:limit] if args.command == "read" else [args.site]):
        try:
            found = [read(web, target)] if args.command == "read" else search(web, target, args.words)
            if found == [None]:
                raise Refused("the page does not declare a product")
            if not found:
                raise Refused("nothing found with those words")
            rows += [dict({"url": target}, **row) for row in found]
        except Refused as reason:
            failed += 1
            print("SKIPPED %s: %s" % (target, reason), file=sys.stderr)
        except Exception as error:  # one broken page must not lose the others
            failed += 1
            print("SKIPPED %s: %s" % (target, type(error).__name__), file=sys.stderr)
    now = dt.datetime.now().astimezone().isoformat(timespec="minutes")
    rows = [dict(row, seller=row.get("seller") or urlsplit(row["url"]).netloc, seen_at=now) for row in rows[:limit]]
    show(rows)
    if args.out:
        with open(args.out, "w", encoding="utf-8", newline="") as output:
            if args.out.suffix == ".json":
                json.dump(rows, output, ensure_ascii=False, indent=1)
            else:
                writer = csv.DictWriter(output, FIELDS, extrasaction="ignore")
                writer.writeheader()
                # A cell that starts like a formula would run in a spreadsheet.
                writer.writerows({k: "'" + v if isinstance(v, str) and v[:1] in "=+-@" else v for k, v in row.items()} for row in rows)
        print("saved %s" % args.out)
    return 1 if failed or not rows else 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
