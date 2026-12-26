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
        self.assertEqual(source.count("StealthyFetcher"), 2)  # import and use, only inside the Mercado Libre browser path
        for name in ("solve_cloudflare", "proxy=", "proxy_rotator", "stealthy_headers=True"):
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


CARDS = """<ul>
<li class="ui-search-layout__item"><a class="poly-component__title" href="https://www.mercadolibre.com.co/fuente-gatos/p/MCO78798897?searchVariation=1#polycard_client=search">Fuente de agua <b>1,5 L</b></a>
 <span class="poly-component__seller">Por PETSHOP</span>
 <s><span class="andes-money-amount__fraction">80.000</span></s>
 <div class="poly-price__current"><span class="andes-money-amount__fraction">61.000</span></div>
 <div class="poly-price__installments">en 12 cuotas de <span class="andes-money-amount__fraction">5.083</span></div>
 <div class="poly-component__shipping">Llega gratis mañana</div></li>
<li class="ui-search-layout__item"><a class="poly-component__title" href="https://click1.mercadolibre.com.co/mclics/clicks/external/MCO/count?a=x&pdp_filters=item_id%3AMCO1444807227&x=1">Bebedero</a>
 <div class="poly-price__current"><span class="andes-money-amount__fraction">45.900</span></div></li>
<li class="ui-search-layout__item"><a class="poly-component__title" href="https://www.mercadolibre.com.co/sin-precio/p/MCO1">Solo cuotas</a>
 <div class="poly-price__installments"><span class="andes-money-amount__fraction">5.083</span></div></li>
</ul>"""


def scrapling_page(html_text):
    from scrapling.parser import Selector
    return Selector(html_text)


class Browser:
    """Stands for Scrapling's stealth browser: records what it was asked and answers in turn."""

    def __init__(self, *pages):
        self.pages, self.calls = list(pages), []

    def fetch(self, url, **options):
        self.calls.append((url, options))
        return self.pages.pop(0)


def results_page(url, status=200, found=True):
    return types.SimpleNamespace(url=url, status=status, body=b"", headers={}, css=lambda selector: [1] if found else [])


class MercadoLibreTests(unittest.TestCase):
    def web(self, plain_answers, browser, allowed=True):
        web = MannersTests().web(plain_answers, allowed)
        web.browser = browser
        return web

    def test_links_ads_and_organic(self):
        self.assertEqual(products.ml_link("https://click1.mercadolibre.com.co/mclics/x?a=1&pdp_filters=item_id%3AMCO1444807227"),
                         ("https://articulo.mercadolibre.com.co/MCO-1444807227", True))
        self.assertEqual(products.ml_link("https://www.mercadolibre.com.co/slug/p/MCO78798897?a=1#tracking"),
                         ("https://www.mercadolibre.com.co/slug/p/MCO78798897", False))
        self.assertEqual(products.ml_link("https://click1.mercadolibre.com.co/x?no=item"), (None, True))

    def test_hosts(self):
        for host, yes in (("listado.mercadolibre.com.co", True), ("mercadolibre.com.co", True), ("www.mercadolibre.com.co:443", True),
                          ("mercadolibre.com.co.evil.com", False), ("evilmercadolibre.com.co", False), ("www.amazon.com", False)):
            self.assertEqual(products.is_mercadolibre(host), yes, host)

    def test_cards(self):
        try:
            rows = products.from_mercadolibre(scrapling_page(CARDS))
        except ImportError:
            self.skipTest("scrapling is not installed here; run with: uv run --with scrapling[fetchers]==0.5.4")
        self.assertEqual([(r["name"], r["price"], r["url"], r.get("ad", False), r["seller"]) for r in rows], [
            ("Fuente de agua 1,5 L", 61000, "https://www.mercadolibre.com.co/fuente-gatos/p/MCO78798897", False, "Por PETSHOP"),
            ("Bebedero", 45900, "https://articulo.mercadolibre.com.co/MCO-1444807227", True, None),
            ("Solo cuotas", None, "https://www.mercadolibre.com.co/sin-precio/p/MCO1", False, None)])
        self.assertEqual((rows[0]["currency"], rows[0]["source"], rows[0]["data"]), ("COP", "mercadolibre", {"Precio anterior": "80000", "Envío": "Llega gratis mañana"}))
        self.assertEqual(set(rows[0]) - {"data", "ad"}, set(products.FIELDS) - {"seen_at"})

    def test_search_uses_the_browser_after_robots(self):
        browser = Browser(results_page("https://listado.mercadolibre.com.co/fuente-de-agua"))
        web = self.web([answer("https://listado.mercadolibre.com.co/robots.txt")], browser)
        with mock.patch.object(products, "from_mercadolibre", return_value=["row"]), mock.patch.object(products.time, "sleep"):
            self.assertEqual(products.search(web, "mercadolibre", "fuente de agua"), ["row"])
        self.assertEqual(web.asked, [("https://listado.mercadolibre.com.co/robots.txt", 0)])
        url, options = browser.calls[0]
        self.assertEqual(url, "https://listado.mercadolibre.com.co/fuente-de-agua")
        self.assertEqual((options["wait_selector"], 30_000 <= options["timeout"] <= 45_000), ("li.ui-search-layout__item", True))
        for forbidden in ("solve_cloudflare", "proxy", "cookies", "user_data_dir"):
            self.assertNotIn(forbidden, options)

    def test_read_uses_the_browser_and_minimum_pause(self):
        browser = Browser(results_page("https://articulo.mercadolibre.com.co/MCO-1"))
        web = self.web([answer("https://articulo.mercadolibre.com.co/robots.txt")], browser)
        web.pause = 3
        with mock.patch.object(products.time, "sleep") as sleep:
            web.get("https://articulo.mercadolibre.com.co/MCO-1")
            web.browser.pages.append(results_page("https://articulo.mercadolibre.com.co/MCO-2"))
            web.get("https://articulo.mercadolibre.com.co/MCO-2")
        self.assertEqual(len(browser.calls), 2)
        self.assertGreaterEqual(sleep.call_args.args[0], 14)  # the second page waits the generous pause

    def test_search_words_are_quoted(self):
        browser = Browser(results_page("https://listado.mercadolibre.com.co/x"))
        web = self.web([answer("https://listado.mercadolibre.com.co/robots.txt")], browser)
        with mock.patch.object(products, "from_mercadolibre", return_value=[]), mock.patch.object(products.time, "sleep"):
            products.search(web, "mercadolibre", "ñandú  gato&co")
        self.assertEqual(browser.calls[0][0], "https://listado.mercadolibre.com.co/%C3%B1and%C3%BA-gato%26co")

    def test_a_captcha_is_refused_once_and_never_retried(self):
        for page in (results_page("https://www.mercadolibre.com.co/captcha/wall/web-risk-verification"),
                     results_page("https://listado.mercadolibre.com.co/x", found=False), results_page("https://listado.mercadolibre.com.co/x", 403)):
            browser = Browser(page)
            web = self.web([answer("https://listado.mercadolibre.com.co/robots.txt")], browser)
            with mock.patch.object(products.time, "sleep"):
                for _ in range(2):
                    self.assertRaises(products.Refused, web.get, "https://listado.mercadolibre.com.co/x", "li.ui-search-layout__item")
            self.assertEqual(len(browser.calls), 1)

    def test_robots_disallow_never_launches_the_browser(self):
        browser = Browser()
        web = self.web([answer("https://listado.mercadolibre.com.co/robots.txt")], browser, allowed=False)
        with self.assertRaisesRegex(products.Refused, "robots.txt"):
            products.search(web, "mercadolibre", "fuente")
        self.assertEqual(browser.calls, [])

    def test_a_missing_browser_names_the_install_command(self):
        class Missing:
            def fetch(self, url, **options):
                raise RuntimeError("BrowserType.launch: Executable doesn't exist at C:/x. Please run playwright install")
        web = self.web([answer("https://listado.mercadolibre.com.co/robots.txt")], Missing())
        with mock.patch.object(products.time, "sleep"), self.assertRaisesRegex(products.Refused, "scrapling install"):
            web.get("https://listado.mercadolibre.com.co/x", "li")
        errors = io.StringIO()
        with mock.patch.object(products, "Web", return_value=web), mock.patch.object(products, "search", side_effect=products.Refused("run: scrapling install")), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(errors):
            self.assertEqual(products.main(["search", "mercadolibre", "x"]), 1)
        self.assertEqual(errors.getvalue(), "SKIPPED mercadolibre: run: scrapling install\n")

    def test_other_sites_never_use_the_stealth_browser(self):
        browser = Browser()
        web = self.web([answer("https://s.co/robots.txt"), answer("https://s.co/p")], browser)
        web.get("https://s.co/p", "li.ui-search-layout__item")
        web = self.web([answer("https://www.mercadolibre.com.co.evil.com/robots.txt"), answer("https://www.mercadolibre.com.co.evil.com/p")], browser)
        web.get("https://www.mercadolibre.com.co.evil.com/p")
        self.assertEqual(browser.calls, [])
        self.assertEqual(len(web.asked), 2)

    def test_a_seller_from_the_page_is_kept_and_others_get_the_host(self):
        rows = [{"name": "A", "price": 1.0, "currency": "COP", "stock": None, "brand": None, "seller": "Por PETSHOP", "url": "https://x.co/a", "source": "m"},
                {"name": "B", "price": 2.0, "currency": "COP", "stock": None, "brand": None, "seller": None, "url": "https://x.co/b", "source": "m"}]
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(products, "Web", return_value=None), \
                mock.patch.object(products, "search", return_value=rows), contextlib.redirect_stdout(io.StringIO()):
            out = Path(folder) / "a.json"
            products.main(["search", "mercadolibre", "x", "--out", str(out)])
            saved = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual([r["seller"] for r in saved], ["Por PETSHOP", "x.co"])


if __name__ == "__main__":
    unittest.main()
