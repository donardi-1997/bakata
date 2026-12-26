"""The product research tool: how it reads each kind of page, and that it stops where it is not wanted."""
import importlib.util
import io
import contextlib
import json
from pathlib import Path
import tempfile
import types
import unittest
from unittest import mock

PATH = Path(__file__).resolve().parents[1] / ".opencode/skills/bakata-product-research/assets/products.py"
SPEC = importlib.util.spec_from_file_location("products", PATH)
products = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(products)


class ReadingTests(unittest.TestCase):
    def test_prices_in_every_notation(self):
        for text, value in (("64900.00", 64900), ("64,900.97", 64900.97), ("64.900", 64900), ("$ 1.064.900,50", 1064900.5),
                            ("COP 85,040.97", 85040.97), (74900, 74900), ("12.5", 12.5), ("", None), (None, None), ("Agotado", None)):
            self.assertEqual(products.amount(text), value, text)

    def test_json_ld_plain_graph_and_variants(self):
        plain = {"@type": "Product", "name": "Fuente &amp; filtro", "brand": {"name": "NPET"}, "description": "<p>1,5 L</p>",
                 "additionalProperty": [{"name": "Capacidad", "value": "1,5 L"}],
                 "offers": {"price": "99900", "priceCurrency": "COP", "availability": "https://schema.org/InStock"}}
        row = products.from_json_ld(["{broken", json.dumps({"@graph": [{"@type": "WebSite"}, plain]})])
        self.assertEqual((row["name"], row["price"], row["currency"], row["stock"], row["brand"], row["description"], row["data"]),
                         ("Fuente & filtro", 99900, "COP", "yes", "NPET", "1,5 L", {"Capacidad": "1,5 L"}))
        group = {"@type": "ProductGroup", "name": "Cojín", "hasVariant": [
            {"offers": {"price": 50000, "priceCurrency": "COP", "availability": "OutOfStock"}}, {"offers": {"price": 70000}}]}
        row = products.from_json_ld([json.dumps(group)])
        self.assertEqual((row["price"], row["price_high"], row["stock"]), (50000, 70000, "no"))
        self.assertIsNone(products.from_json_ld([json.dumps({"@type": "BreadcrumbList"})]))

    def test_stores_and_aliexpress(self):
        data = {"products": [{"title": "Fuente de Agua", "handle": "fuente", "variants": [{"price": "99900.00", "available": True}]},
                             {"title": "Caja", "body_html": "fuente agua", "handle": "caja", "variants": []}]}
        rows = products.from_shopify(data, "https://s.co", "fuente agua")
        self.assertEqual([(r["url"], r["price"], r["currency"]) for r in rows], [("https://s.co/products/fuente", 99900, None)])
        rows = products.from_woocommerce([{"name": "Fuente", "permalink": "https://w.co/f", "is_in_stock": False,
                                           "prices": {"price": "9990000", "currency_minor_unit": 2, "currency_code": "COP"}}])
        self.assertEqual((rows[0]["price"], rows[0]["stock"]), (99900, "no"))
        body = 'x "itemList":{"content":[{"productId":"7","title":{"displayTitle":"F"},"prices":{"salePrice":{"minPrice":41929,"currencyCode":"COP"}}}]} y'
        self.assertEqual(products.from_aliexpress(body)[0]["price"], 41929)
        self.assertEqual(products.from_aliexpress("nothing"), [])


def answer(url, status=200, body=b"page", headers=None):
    return types.SimpleNamespace(url=url, status=status, body=body, headers=headers or {})


class Rules:
    def __init__(self, allowed):
        self.allowed = allowed

    def can_fetch(self, url, agent):
        return self.allowed

    def crawl_delay(self, agent):
        return None


class MannersTests(unittest.TestCase):
    def web(self, answers, allowed=True):
        web = object.__new__(products.Web)
        web.pause, web.robots, web.last, web.closed, web.asked = 3, {}, {}, set(), []
        web.parse = lambda text: Rules(allowed)

        def raw(url, wait):
            web.asked.append((url, wait))
            return answers.pop(0)
        web.raw = raw
        return web

    def test_robots_is_asked_first_and_obeyed(self):
        web = self.web([answer("https://s.co/robots.txt")], allowed=False)
        with self.assertRaisesRegex(products.Refused, "robots.txt"):
            web.get("https://s.co/p")
        self.assertEqual(web.asked, [("https://s.co/robots.txt", 0)])

    def test_a_refusal_closes_the_site(self):
        for page in (answer("https://s.co/p", 403), answer("https://s.co/gz/account-verification?go=p"), answer("https://s.co/p", body=b"<a href=/captcha>")):
            web = self.web([answer("https://s.co/robots.txt"), page])
            for _ in range(2):
                self.assertRaises(products.Refused, web.get, "https://s.co/p")
            self.assertEqual(len(web.asked), 2)

    def test_slower_is_obeyed_once(self):
        web = self.web([answer("https://s.co/robots.txt"), answer("https://s.co/p", 429, headers={"retry-after": "9"}), answer("https://s.co/p", 429)])
        self.assertRaises(products.Refused, web.get, "https://s.co/p")
        self.assertEqual([wait for _, wait in web.asked], [0, 3, 9])

    def test_only_https(self):
        self.assertRaises(products.Refused, self.web([]).get, "http://127.0.0.1/")

    def test_never_uses_the_ways_around_a_refusal(self):
        source = PATH.read_text(encoding="utf-8")
        for name in ("StealthyFetcher", "solve_cloudflare", "proxy=", "proxy_rotator", "stealthy_headers=True"):
            self.assertNotIn(name, source)

    def test_one_bad_page_keeps_the_others_and_cells_are_not_formulas(self):
        good = {"name": "=1+1", "price": 10.0, "price_high": 10.0, "currency": "COP", "stock": "yes", "brand": None, "data": {}, "source": "meta"}
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(products, "Web", return_value=None) as web, \
                mock.patch.object(products, "read", side_effect=[ValueError(), good]), contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()) as errors:
            out = Path(folder) / "a.csv"
            self.assertEqual(products.main(["read", "https://a.co", "https://b.co", "--pause", "0", "--out", str(out)]), 1)
            self.assertIn("'=1+1", out.read_text(encoding="utf-8"))
        web.assert_called_once_with(2)
        self.assertIn("SKIPPED https://a.co", errors.getvalue())


if __name__ == "__main__":
    unittest.main()
