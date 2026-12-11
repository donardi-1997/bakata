import json
import unittest

from intelligence.store_probe import MAX_BYTES, MAX_REQUESTS, Blocked, PoliteFetcher, Response, probe


class FakeWeb:
    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def __call__(self, url, timeout):
        self.calls.append(url)
        value = self.routes.get(url)
        if value is None:
            return Response(404, "text/html", b"")
        if isinstance(value, Exception):
            raise value
        return value


class Clock:
    def __init__(self):
        self.now = 0.0
        self.slept = []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.slept.append(round(seconds, 3))
        self.now += seconds


def fetcher(routes, interval=5.0):
    web, clock = FakeWeb(routes), Clock()
    return PoliteFetcher(open=web, min_interval=interval, clock=clock, sleep=clock.sleep), web, clock


HTML_LD = (b'<html><script type="application/ld+json">{"@context":"https://schema.org","@type":"Product",'
           b'"name":"Termo","offers":{"@type":"Offer","price":"59900","priceCurrency":"COP"}}</script></html>')


class StoreProbeTests(unittest.TestCase):
    def test_woocommerce_store_is_detected_and_paced(self):
        f, web, clock = fetcher({
            "https://shop.example.co/robots.txt": Response(200, "text/plain", b"User-agent: *\nDisallow: /cart/\nCrawl-delay: 8\n"),
            "https://shop.example.co/wp-json/wc/store/v1/products?per_page=1":
                Response(200, "application/json", json.dumps([{"id": 1, "prices": {}}]).encode()),
        })
        result = probe("shop.example.co", f)
        self.assertEqual(result["recommended"], "woocommerce-store-api")
        self.assertEqual(result["crawl_delay_s"], 8.0)
        self.assertLessEqual(len(web.calls), MAX_REQUESTS)
        self.assertTrue(all(s == 8.0 for s in clock.slept))
        self.assertEqual(len(clock.slept), len(web.calls) - 1)

    def test_robots_disallow_prevents_requests(self):
        f, web, _ = fetcher({"https://closed.example.co/robots.txt":
                             Response(200, "text/plain", b"User-agent: *\nDisallow: /\n")})
        result = probe("closed.example.co", f)
        self.assertEqual(web.calls, ["https://closed.example.co/robots.txt"])
        self.assertEqual(result["recommended"], "manual-or-official-api")
        self.assertTrue(all(c["reason"] == "disallowed by robots.txt" for c in result["checks"].values()))

    def test_specific_agent_rules_apply(self):
        f, web, _ = fetcher({"https://s.example.co/robots.txt":
                             Response(200, "text/plain", b"User-agent: BakataResearchBot\nDisallow: /\n\nUser-agent: *\nAllow: /\n")})
        probe("s.example.co", f)
        self.assertEqual(len(web.calls), 1)

    def test_robots_server_error_blocks_everything(self):
        f, web, _ = fetcher({"https://down.example.co/robots.txt": Response(503, "text/plain", b"")})
        result = probe("down.example.co", f)
        self.assertEqual(result["recommended"], "blocked")
        self.assertEqual(len(web.calls), 1)

    def test_missing_robots_allows_and_json_ld_home_is_detected(self):
        f, _, _ = fetcher({"https://ld.example.co/": Response(200, "text/html; charset=utf-8", HTML_LD)})
        result = probe("ld.example.co", f)
        self.assertEqual(result["robots"], "missing")
        self.assertEqual(result["recommended"], "json-ld")

    def test_shopify_and_vtex_detection(self):
        f, _, _ = fetcher({"https://sh.example.co/products.json?limit=1":
                           Response(200, "application/json", b'{"products":[]}')})
        self.assertEqual(probe("sh.example.co", f)["recommended"], "shopify-products-json")
        f, _, _ = fetcher({"https://vt.example.co/api/catalog_system/pub/products/search?_from=0&_to=0":
                           Response(200, "application/json; charset=utf-8", b'[{"items":[]}]')})
        self.assertEqual(probe("vt.example.co", f)["recommended"], "vtex-catalog-search")

    def test_html_error_page_is_not_mistaken_for_api(self):
        f, _, _ = fetcher({"https://x.example.co/wp-json/wc/store/v1/products?per_page=1":
                           Response(200, "text/html", b"<html>[]</html>")})
        self.assertFalse(probe("x.example.co", f)["checks"]["woocommerce_store_api"]["usable"])

    def test_budget_size_scheme_and_network_errors(self):
        f, _, _ = fetcher({"https://b.example.co/": Response(200, "text/html", b"x" * (MAX_BYTES + 1))})
        with self.assertRaisesRegex(Blocked, "size cap"):
            f.get("https://b.example.co/")
        with self.assertRaisesRegex(Blocked, "https"):
            f.get("http://b.example.co/")
        with self.assertRaisesRegex(Blocked, "https"):
            f.get("https://127.0.0.1/")
        for _ in range(MAX_REQUESTS - 2):
            f.get("https://b.example.co/missing")
        with self.assertRaisesRegex(Blocked, "budget"):
            f.get("https://b.example.co/missing")
        f, _, _ = fetcher({"https://n.example.co/robots.txt": OSError("reset")})
        self.assertEqual(f.robots("n.example.co")["status"], "error")

    def test_robots_denial_and_throttling_are_not_missing(self):
        for status in (202, 301, 302, 400, 401, 403, 429, 503):
            with self.subTest(status=status):
                root = "https://s.example.co"
                f, web, _ = fetcher({root+"/robots.txt": Response(status, "text/plain", b"")})
                self.assertEqual(f.robots("s.example.co")["status"], "error")
                for _ in range(2):
                    with self.assertRaises(Blocked):
                        f.get(root+"/product")
                self.assertEqual(web.calls, [root+"/robots.txt"])
                self.assertEqual(f.request_counts(), {"s.example.co": 1})

    def test_robots_delay_is_never_shortened(self):
        root = "https://s.example.co"
        f, web, clock = fetcher({root+"/robots.txt": Response(
            200, "text/plain", b"User-agent: *\nCrawl-delay: 120\n")})
        state = f.robots("s.example.co")
        self.assertEqual(state["status"], "error")
        self.assertEqual(state["delay"], 120)
        with self.assertRaises(Blocked):
            f.get(root+"/product")
        self.assertEqual(web.calls, [root+"/robots.txt"])
        self.assertEqual(clock.slept, [])

    def test_access_stop_is_host_scoped_and_preserves_first_receipt(self):
        root, other = "https://s.example.co", "https://other.example.co"
        for status in (202, 301, 302, 307, 401, 403, 429):
            with self.subTest(status=status):
                f, web, _ = fetcher({root+"/first": Response(status, "text/html", b"stop"),
                                     other+"/product": Response(200, "application/json", b"[]")})
                self.assertEqual(f.get(root+"/first").status, status)
                for path in ("/first", "/another", "/robots.txt"):
                    with self.assertRaisesRegex(Blocked, "host stopped"):
                        f.get(root+path)
                self.assertEqual(f.get(other+"/product").status, 200)
                self.assertEqual(web.calls, [root+"/robots.txt", root+"/first",
                                             other+"/robots.txt", other+"/product"])
                self.assertEqual(f.request_counts(), {"s.example.co": 2, "other.example.co": 2})

    def test_default_redirect_handler_refuses_same_and_cross_host(self):
        from intelligence.store_probe import _NoRedirect
        from urllib.request import Request
        handler = _NoRedirect()
        request = Request("https://s.example.co/a")
        for target in ("https://s.example.co/b", "https://other.example.co/b",
                       "https://s.example.co:8443/b"):
            self.assertIsNone(handler.redirect_request(request, None, 302, "redirect", {}, target))

    def test_invalid_host_rejected(self):
        f, _, _ = fetcher({})
        for host in ("Example.com", "localhost", "a_b.example.co", "example.co/path"):
            with self.assertRaises(ValueError):
                probe(host, f)


if __name__ == "__main__":
    unittest.main()
