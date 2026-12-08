import gzip
import json
import unittest

from intelligence.listing import MAX_HTML, extract_listings, gtin
from intelligence.store_probe import PoliteFetcher, Response, product_page_check, sitemap_locs


def page(*nodes):
    scripts = "".join(f'<script type="application/ld+json">{json.dumps(n)}</script>' for n in nodes)
    return f"<html><head>{scripts}</head></html>".encode()


class ListingTests(unittest.TestCase):
    def test_full_product_with_offer(self):
        body = page({"@context": "https://schema.org", "@type": "Product", "name": "  Termo   500 ml ",
                     "gtin13": "7702004003508", "brand": {"@type": "Brand", "name": "Imusa"}, "mpn": "TM-500",
                     "offers": {"@type": "Offer", "price": "59900", "priceCurrency": "COP",
                                "availability": "https://schema.org/InStock"},
                     "aggregateRating": {"ratingValue": "4.6", "reviewCount": "128"}})
        item = extract_listings(body)[0]
        self.assertEqual(item.title, "Termo 500 ml")
        self.assertEqual(item.gtin, "07702004003508")
        self.assertEqual((item.brand, item.model), ("Imusa", "TM-500"))
        self.assertEqual((item.currency, item.price_minor, item.availability), ("COP", 5990000, "in_stock"))
        self.assertEqual((item.rating, item.review_count), ("4.6", 128))

    def test_aggregate_offer_keeps_range_not_single_price(self):
        item = extract_listings(page({"@type": "Product", "name": "Lámpara",
            "offers": {"@type": "AggregateOffer", "lowPrice": "70000", "highPrice": "90000",
                       "offerCount": 3, "priceCurrency": "COP"}}))[0]
        self.assertIsNone(item.price_minor)
        self.assertEqual((item.low_price_minor, item.high_price_minor, item.offer_count), (7000000, 9000000, 3))

    def test_mixed_currency_and_invalid_values_stay_unknown(self):
        item = extract_listings(page({"@type": "Product", "name": "X", "gtin13": "7702004003509",
            "offers": [{"@type": "Offer", "price": "10", "priceCurrency": "USD"},
                       {"@type": "Offer", "price": "40000", "priceCurrency": "COP"}]}))[0]
        self.assertIsNone(item.gtin)  # wrong check digit
        self.assertEqual((item.currency, item.price_minor), (None, None))
        item = extract_listings(page({"@type": "Product", "name": "Y",
            "offers": {"@type": "Offer", "price": "1.234,50", "priceCurrency": "COP"}}))[0]
        self.assertIsNone(item.price_minor)

    def test_graph_and_limits(self):
        body = page({"@graph": [{"@type": "WebPage"}, {"@type": ["Product"], "name": "Z",
                     "offers": {"@type": "Offer", "price": 1000, "priceCurrency": "COP"}}]})
        self.assertEqual(extract_listings(body)[0].price_minor, 100000)
        with self.assertRaises(ValueError):
            extract_listings(b"x" * (MAX_HTML + 1))
        self.assertEqual(extract_listings(b"<script type='application/ld+json'>{bad</script>"), ())


    def test_shared_jsonld_traversal_retains_output_contracts(self):
        from intelligence.extraction import extract_products
        body = page({"@graph": [{"@type": "WebPage"},
                    {"@type": "Product", "name": "Termo", "sku": "T1",
                     "offers": {"@type": "Offer", "price": "129900", "priceCurrency": "COP"}}]})
        legacy, rich = extract_products(body)[0], extract_listings(body)[0]
        self.assertEqual((legacy.title, legacy.sku, legacy.currency, legacy.price_minor),
                         (rich.title, rich.sku, rich.currency, rich.price_minor))
        self.assertEqual(extract_products(b'<script type="application/ld+json">{bad}</script>'), ())
        with self.assertRaises(ValueError):
            extract_products(b"x" * 524289)
        # Keep legacy strict decoding and rich replacement decoding distinct.
        with self.assertRaises(UnicodeDecodeError):
            extract_products(b"\xff")
        self.assertEqual(extract_listings(b"\xff"), ())

    def test_gtin_check_digit(self):
        self.assertEqual(gtin("4006381333931"), "04006381333931")
        self.assertIsNone(gtin("4006381333932"))
        self.assertIsNone(gtin("12345"))


class SitemapTests(unittest.TestCase):
    def test_gzip_index_to_product_page(self):
        index = b"<sitemapindex><sitemap><loc>https://s.example.co/sitemap-products-1.xml.gz</loc></sitemap></sitemapindex>"
        child = gzip.compress(b"<urlset><url><loc>https://s.example.co/termo-500/p</loc></url></urlset>")
        product = page({"@type": "Product", "name": "Termo", "offers": {"@type": "Offer", "price": "59900", "priceCurrency": "COP"}})
        routes = {"https://s.example.co/robots.txt": Response(404, "text/plain", b""),
                  "https://s.example.co/sitemap.xml": Response(200, "application/xml", index),
                  "https://s.example.co/sitemap-products-1.xml.gz": Response(200, "application/gzip", child),
                  "https://s.example.co/termo-500/p": Response(200, "text/html", product)}
        f = PoliteFetcher(open=lambda url, timeout: routes.get(url, Response(404, "", b"")), min_interval=5,
                          clock=lambda: 0.0, sleep=lambda s: None)
        result = product_page_check("s.example.co", f, ["https://s.example.co/sitemap.xml"])
        self.assertTrue(result["usable"])
        self.assertEqual(result["price_minor"], 5990000)

    def test_oversized_sitemap_prefix_is_used_but_pages_are_not_truncated(self):
        from intelligence.store_probe import MAX_BYTES, Blocked
        big = b"<urlset><url><loc>https://s.example.co/a/p</loc></url>" + b" " * (MAX_BYTES + 10)
        routes = {"https://s.example.co/sitemap.xml": Response(200, "application/xml", big),
                  "https://s.example.co/a/p": Response(200, "text/html", b"x" * (MAX_BYTES + 1))}
        f = PoliteFetcher(open=lambda url, timeout: routes.get(url, Response(404, "", b"")),
                          clock=lambda: 0.0, sleep=lambda s: None)
        self.assertEqual(sitemap_locs(f.get("https://s.example.co/sitemap.xml", truncate=True).body),
                         ["https://s.example.co/a/p"])
        with self.assertRaises(Blocked):
            f.get("https://s.example.co/a/p")

    def test_foreign_sitemap_and_entities_are_not_followed(self):
        self.assertEqual(sitemap_locs(b"<loc>http://a/</loc><loc>https://b.example.co/x?a=1&amp;b=2</loc>"),
                         ["https://b.example.co/x?a=1&b=2"])
        f = PoliteFetcher(open=lambda url, timeout: Response(404, "", b""), clock=lambda: 0.0, sleep=lambda s: None)
        self.assertFalse(product_page_check("s.example.co", f, ["https://evil.example.com/sitemap.xml"])["usable"])


if __name__ == "__main__":
    unittest.main()
