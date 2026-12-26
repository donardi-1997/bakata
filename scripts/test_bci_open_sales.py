"""Open sales: nginx sales vhost, guard, showcase.sh and the amount check stay what docs/open-sales.md says."""
import difflib
import json
import os
import re
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NGINX = ROOT / "infra/nginx"
SIGNAL = "bakata-sales=open-v1"


def read(path):
    return Path(path).read_text(encoding="utf-8")


def strip_sales(text):
    """The showcase as the sales vhost would be without its marked additions and its one changed header line."""
    kept, inside = [], False
    for line in text.splitlines():
        marker = line.strip()
        if marker.startswith("# SALES+"):
            inside = True
        if not inside:
            kept.append(line)
        if marker.startswith("# SALES-"):
            inside = False
    return kept


def meaningful(lines):
    return [l.replace(f'"{SIGNAL}"', '""') for l in lines if l.strip() and not l.strip().startswith("#")]


def tls_lines(text):
    return [l for l in text.splitlines() if re.match(r"\s*(?:ssl_\w+\s|listen\s)", l)]


def without_tls(text):
    """What the lab does to a copy so Caddy can terminate TLS in front: directives removed by name, nothing else."""
    out = []
    for line in text.splitlines(keepends=True):
        if re.match(r"\s*ssl_[a-z_]+\s", line):
            continue
        out.append(re.sub(r"^(\s*listen\s+[^;]*[0-9])\s+ssl(\s+default_server)?;", r"\1\2;", line))
    return "".join(out)


class SalesVhostTests(unittest.TestCase):
    def setUp(self):
        self.showcase = read(NGINX / "bakata-prod-showcase.conf")
        self.sales = read(NGINX / "bakata-prod-sales.conf")

    def test_sales_is_the_showcase_plus_marked_additions(self):
        base = meaningful(strip_sales(self.showcase))
        added = meaningful(strip_sales(self.sales))
        self.assertEqual(added, base)
        self.assertEqual(self.sales.count("# SALES+"), self.sales.count("# SALES-"))

    def test_the_only_changed_line_is_the_header_that_tells_the_guard(self):
        self.assertIn('proxy_set_header Forwarded "";', self.showcase)
        self.assertEqual(self.sales.count(f'proxy_set_header Forwarded "{SIGNAL}";'), 1)
        self.assertNotIn('proxy_set_header Forwarded "";', self.sales)
        # The closed and showcase vhosts drop Forwarded, so a visitor can never send the signal.
        self.assertIn('proxy_set_header Forwarded "";', read(NGINX / "bakata-prod-mvp-admin-https.conf"))

    def test_tls_lines_are_byte_identical_to_the_showcase(self):
        self.assertEqual(tls_lines(self.sales), tls_lines(self.showcase))

    def test_lab_copy_differs_only_in_tls_lines(self):
        # The replica runs these copies behind a TLS front; what that changes must be TLS and nothing else.
        for name in ("bakata-prod-sales.conf", "bakata-prod-showcase.conf", "bakata-prod-mvp-admin-https.conf"):
            text = read(NGINX / name)
            removed, added = [], []
            for line in difflib.unified_diff(text.splitlines(), without_tls(text).splitlines(), lineterm="", n=0):
                if line.startswith("-") and not line.startswith("---"):
                    removed.append(line[1:])
                elif line.startswith("+") and not line.startswith("+++"):
                    added.append(line[1:])
            self.assertTrue(removed, name)
            for line in removed:
                self.assertRegex(line, r"^\s*(?:ssl_[a-z_]+\s|listen\s+[^;]*\sssl)", name)
            for line in added:
                self.assertRegex(line, r"^\s*listen\s+\d+(?: default_server)?;$", name)
                self.assertNotIn("ssl", line)
            self.assertEqual(len([l for l in removed if l.lstrip().startswith("listen")]), len(added), name)

    def test_no_access_log_and_nothing_logged_for_order_keys(self):
        self.assertEqual(re.findall(r"^\s*access_log\s.*$", self.sales, re.M), ["    access_log off;"])
        self.assertIn("limit_req_log_level warn;", self.sales)
        self.assertIn('add_header Referrer-Policy "same-origin" always;', self.sales)
        for path in (r'location = /cart/ \{', r'location ~ "\^/checkout/order-received/'):
            block = re.search(path + r".*?\n    }\n", self.sales, re.S).group(0)
            self.assertIn("error_log /dev/null crit;", block)

    def test_every_new_path_is_exact_and_its_post_is_small(self):
        added = "\n".join(re.findall(r"# SALES\+\n(.*?)# SALES-", self.sales, re.S))
        locations = re.findall(r"^    location (.*?) \{$", added, re.M)
        self.assertCountEqual(locations, [
            "= /__bakata_notify", "= /wc-api/WC_WooMercadoPago_Basic_Gateway/", "^~ /wp-json/wc/store/v1/",
            "= /cart/", "= /checkout/", '~ "^/checkout/order-received/[0-9]{1,12}/$"', '~ "^/product/[a-z0-9_-]+/$"'])
        for block in re.findall(r"^    location .*?\n    }\n", added, re.M | re.S):
            if "GET" not in block.split("limit_except", 1)[1].split("{")[0] or "POST" in block.split("limit_except", 1)[1].split("{")[0]:
                size = re.search(r"client_max_body_size (\d+)k;", block)
                self.assertIsNotNone(size, block[:60])
                self.assertLessEqual(int(size.group(1)), 32)
            self.assertNotIn("access_log", block)
            self.assertEqual(block.count("proxy_pass"), 1)

    def test_separate_rate_limits(self):
        for zone in ("bakata_store", "bakata_order", "bakata_notify"):
            self.assertEqual(len(re.findall(r"limit_req_zone .*zone=%s:" % zone, self.sales)), 1)
            self.assertIn("limit_req zone=%s " % zone, self.sales)
        self.assertEqual(len(re.findall(r"limit_req_zone .*zone=bakata_pages:", self.sales)), 1)
        # Placing an order is counted apart: only the POST of the checkout route has a key.
        self.assertIn('"~*^POST:/wp-json/wc/store/v1/checkout/?:(?!put$)" $binary_remote_addr;', self.sales)

    def test_what_stays_closed(self):
        # Accounts, paying an existing order and every other path of cart/checkout still go to the shop.
        self.assertIn("location ~* ^/(?:cart|checkout|my-account)(?:/|$) { return 302 https://bakata.store/shop/; }", self.sales)
        self.assertNotIn("order-pay", re.sub(r"#.*", "", self.sales))
        self.assertNotIn("/my-account", re.sub(r"#.*|location ~\* \^/\(\?:cart\|checkout\|my-account\).*", "", self.sales))
        # The query names the showcase refuses are still refused in the location that serves product pages.
        for name in ("wc-ajax", "wc-api", "rest_route", "add-to-cart", "remove_item", "undo_item", "author", "preview"):
            self.assertIn(name, self.sales)
        # Store API: only this spelling and version reach WordPress; everything else under wc/store is refused.
        self.assertIn('if ($uri ~ "^/wp-json/(?!wc/store/v1/)(?i:wc/store)") { return 404; }', self.sales)
        self.assertEqual(self.sales.count("limit_except POST { deny all; }"), 1)
        # Notification: one gateway name, exact query names, nothing else of wc-api.
        self.assertEqual(len(re.findall(r"WC_WooMercadoPago_Basic_Gateway", self.sales)), 2)  # query form and path form
        self.assertNotRegex(self.sales, r"wc-api=\(")
        # Every other path under /wc-api/ is closed, in any case, by a regex location that only the exact one beats.
        self.assertIn("location ~* ^/wc-api(?:/|$) { return 404; }", self.sales)
        # Everything the guard needs to see it: the sales vhost is the only one that proxies the signal.
        self.assertEqual(self.sales.count("proxy_set_header Forwarded"), 1)

    def test_notification_query_whitelist(self):
        rule = re.search(r'if \(\$args ~ "(\^wc-api=WC_WooMercadoPago_Basic_Gateway.*?\$)"\)', self.sales).group(1).replace("\\\\", "\\")
        regex = re.compile(rule)
        good = ["wc-api=WC_WooMercadoPago_Basic_Gateway", "wc-api=WC_WooMercadoPago_Basic_Gateway&source_news=ipn",
                "wc-api=WC_WooMercadoPago_Basic_Gateway&source_news=webhooks&type=payment&data.id=123",
                "wc-api=WC_WooMercadoPago_Basic_Gateway&topic=merchant_order&id=55&source_news=ipn"]
        bad = ["wc-api=WC_Gateway_Paypal", "wc-api=wc_woomercadopago_basic_gateway", "wc-api=WC_WooMercadoPago_Basic_GatewayX",
               "wc-api=WC_WooMercadoPago_Basic_Gateway&wc-ajax=1", "wc-api=WC_WooMercadoPago_Basic_Gateway&Type=payment",
               "wc-api=WC_WooMercadoPago_Basic_Gateway&type=pay%6Dent", "x=1&wc-api=WC_WooMercadoPago_Basic_Gateway",
               "wc-api=WC_WooMercadoPago_Basic_Gateway&type=", "wc-api[]=WC_WooMercadoPago_Basic_Gateway",
               "wc-api=WC_WooMercadoPago_Basic_Gateway&add-to-cart=1", "wc-api=WC_WooMercadoPago_Basic_Gateway&type=a&type=b&" + "id=1" * 20 + "&"]
        for q in good:
            self.assertRegex(q, regex, q)
        for q in bad:
            self.assertNotRegex(q, regex, q)

    def test_return_pages_query_whitelist(self):
        rule = re.search(r'location ~ "\^/checkout/order-received/.*?if \(\$args !~ "(.*?)"\)', self.sales, re.S).group(1)
        regex = re.compile(rule)
        for q in ["", "key=wc_order_abc123", "key=wc_order_abc123&collection_id=123&collection_status=approved&payment_id=123&status=approved"
                  "&external_reference=WC-12&payment_type=credit_card&merchant_order_id=9&preference_id=1-abc&site_id=MCO"
                  "&processing_mode=aggregator&merchant_account_id=null"]:
            self.assertRegex(q, regex, q)
        for q in ["key", "KEY=x", "key=%77c", "key[]=x", "wc-ajax=1", "key=x&add-to-cart=1", "key=a b", "pay_for_order=true&key=x", "key=<script>"]:
            self.assertNotRegex(q, regex, q)

    def test_cart_map_accepts_only_what_woocommerce_and_mercado_pago_build(self):
        body = re.search(r'map "\$request_method:\$args" \$bakata_cart_ok \{(.*?)\n\}', self.sales, re.S).group(1)
        rules = re.findall(r'"~(.*?)" 1;', body)
        self.assertEqual(len(rules), 3)
        regexes = [re.compile(r) for r in rules]
        failure = ("GET:cancel_order=true&order=wc_order_u0TWdXOTD7P9o&order_id=19&redirect&_wpnonce=1b0f506ad3")
        late = failure + "&collection_id=null&collection_status=null&payment_id=null&status=null&external_reference=WC-19&site_id=MCO"
        # WooCommerce 11.2+ redirects a cancelled order to the same address minus its own names (rehearsed on the replica).
        after = "GET:collection_id=1&collection_status=rejected&payment_id=2&status=rejected&external_reference=19&site_id=MCO"
        for good in ("POST:", failure, late, "GET:", after, "GET:status=null"):
            self.assertTrue(any(r.search(good) for r in regexes), good)
        for bad in ("POST:add-to-cart=1", "GET:add-to-cart=1", "GET:cancel_order=true", "GET:wc-ajax=get_refreshed_fragments",
                    failure + "&add-to-cart=1", failure + "&order_id=1", "GET:cancel_order=true&order=wc_order_x&order_id=1&redirect=https%3A%2F%2Fevil.test&_wpnonce=1b0f506ad3",
                    "HEAD:", "PUT:", "GET:remove_item=abc", "GET:status=null&add-to-cart=1", "GET:status=%41", "GET:status", "POST:status=null",
                    "GET:status=null&order_id=1"):
            self.assertFalse(any(r.search(bad) for r in regexes), bad)

    def test_order_limit_counts_each_order_attempt_once_in_any_spelling(self):
        body = re.search(r'map "\$request_method:\$uri:\$http_x_http_method_override" \$bakata_order_key \{(.*?)\n\}', self.sales, re.S).group(1)
        rule = re.search(r'"~\*(.*?)" \$binary_remote_addr;', body).group(1)
        regex = re.compile(rule, re.I)
        for counted in ("POST:/wp-json/wc/store/v1/checkout:", "POST:/wp-json/wc/store/v1/Checkout/:", "POST:/wp-json/wc/store/v1/checkout:DELETE",
                        "POST:/wp-json/wc/store/v1/checkout:POST"):
            self.assertTrue(regex.search(counted), counted)
        # The update of the draft that the browser sends after a failed attempt is not an attempt to place an order.
        for free in ("POST:/wp-json/wc/store/v1/checkout:PUT", "POST:/wp-json/wc/store/v1/checkout:put", "GET:/wp-json/wc/store/v1/checkout:",
                     "POST:/wp-json/wc/store/v1/cart/update-item:"):
            self.assertFalse(regex.search(free), free)


class ShowcaseScriptTests(unittest.TestCase):
    def setUp(self):
        self.script = read(NGINX / "showcase.sh")

    def test_three_commands_and_usage(self):
        self.assertIn("showcase.sh abrir|vender|cerrar", self.script)
        for word in ("abrir) WANT=showcase", "vender) WANT=sales", "cerrar) WANT=closed"):
            self.assertIn(word, self.script)
        self.assertIn('stop "usar abrir, vender o cerrar"', self.script)

    def test_reads_the_real_file_and_pins_versions_first(self):
        for text in ("nginx -T", 'mode_of "$SITE"', "EARLIER=", "sha256sum", "stop \"hay que revisar esas diferencias\"",
                     "flock -n 9", "trap 'restore"):
            self.assertIn(text, self.script)
        self.assertLess(self.script.index('HAVE=$(mode_of "$SITE")'), self.script.index('install -m 644 -o root -g root "$TO" "$SITE"'))

    def test_sales_needs_the_guard_that_understands_it(self):
        self.assertIn("bakata_sales_route_closed", self.script)
        self.assertLess(self.script.index("bakata_sales_route_closed"), self.script.index('install -m 644 -o root -g root "$TO" "$SITE"'))

    def test_closing_never_restores_and_never_opens(self):
        branch = self.script[self.script.index("if [ $WANT = closed ]; then  # Never opens"):self.script.index("showing_home || restore")]
        self.assertNotIn("restore", branch)
        self.assertIn("[ $WANT = closed ] && trap '' HUP INT TERM", self.script)
        # Going back never lands on a mode more open than the one asked for.
        self.assertIn('[ "$(rank $HAVE)" -gt "$(rank $WANT)" ]; then BEFORE=$CLOSED', self.script)

    def test_closing_exits_non_zero_when_a_postcheck_fails_and_keeps_the_closed_file(self):
        bash = shutil.which("bash")
        if not bash:
            self.skipTest("bash unavailable")
        branch = self.script[self.script.index("if [ $WANT = closed ]; then  # Never opens"):self.script.index("showing_home || restore")]
        self.assertNotIn("install ", branch)
        for home, bad, front, want in ((1, "", "200", 0), (1, " /cart/", "200", 1), (0, "", "200", 1), (1, "", "500", 1)):
            code = (f"WANT=closed\nshowing_home() {{ return {home}; }}\nproblems() {{ echo '{bad}'; }}\n"
                    f"code() {{ echo {front}; }}\nSHARED=\n{branch}\necho FELL_THROUGH")
            run = subprocess.run([bash, "-c", code], capture_output=True, text=True)
            self.assertEqual(run.returncode, want, f"{home!r} {bad!r} {front}: {run.stdout}")
            self.assertNotIn("FELL_THROUGH", run.stdout)
            if bad:
                self.assertIn("Revisar:" + bad, run.stdout)
                self.assertNotIn("vuelve a decir Proximamente", run.stdout)

    def test_failed_postcheck_goes_back_to_the_mode_it_found(self):
        bash = shutil.which("bash")
        if not bash:
            self.skipTest("bash unavailable")
        helpers = "".join(l + "\n" for l in self.script.splitlines() if l.startswith(("rank()", "file_of()")))
        start, end = self.script.index("BEFORE=$CLOSED\n"), self.script.index("# Before changing anything")
        for have, want, back in (("sales", "sales", "sales"), ("showcase", "showcase", "showcase"), ("closed", "closed", "closed"),
                                 ("sales", "showcase", "closed"), ("showcase", "sales", "showcase"), ("closed", "sales", "closed"), ("sales", "closed", "closed")):
            code = f"OPEN=o SALES=s CLOSED=c HAVE={have} WANT={want}\n{helpers}TO=$(file_of $WANT)\n{self.script[start:end]}echo $BEFORE_MODE"
            out = subprocess.run([bash, "-c", code], capture_output=True, text=True, check=True).stdout.split()[-1]
            self.assertEqual(out, back, f"{have} -> {want}: a failed check must leave {back}")

    def test_runs_under_bash(self):
        bash = shutil.which("bash")
        if not bash:
            self.skipTest("bash unavailable")
        subprocess.run([bash, "-n", str(NGINX / "showcase.sh")], check=True)


class QaScriptTests(unittest.TestCase):
    """qa/open-sales.mjs submits real orders: it must refuse anything that is not explicitly a local replica."""

    def run_qa(self, script=None, **env):
        node = shutil.which("node")
        if not node:
            self.skipTest("node unavailable")
        base = {k: v for k, v in os.environ.items() if not k.startswith(("OPEN_SALES_", "PLAYWRIGHT_"))}
        # A module that cannot be found stops the run right after the target check, so nothing ever opens a browser.
        base["PLAYWRIGHT_MODULE"] = "/nonexistent/playwright"
        return subprocess.run([node, str(script or ROOT / "qa/open-sales.mjs"), "cod"], env={**base, **env}, capture_output=True, text=True, timeout=60)

    def assert_refused(self, result):
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("REFUSED:", result.stderr)
        self.assertIn("No browser was opened and no order was submitted.", result.stderr)
        self.assertEqual(result.stdout, "")

    def test_no_default_target(self):
        self.assert_refused(self.run_qa(OPEN_SALES_OUT="x"))
        self.assertNotIn("|| 'https://bakata.store", read(ROOT / "qa/open-sales.mjs"))

    def test_production_host_is_refused_without_a_loopback_map(self):
        self.assert_refused(self.run_qa(OPEN_SALES_URL="https://bakata.store/", OPEN_SALES_OUT="x"))
        self.assert_refused(self.run_qa(OPEN_SALES_URL="https://bakata.store/", OPEN_SALES_MAP="MAP bakata.store 203.0.113.9:443", OPEN_SALES_OUT="x"))
        self.assert_refused(self.run_qa(OPEN_SALES_URL="https://bakata.store/", OPEN_SALES_MAP="MAP other.test 127.0.0.1:443", OPEN_SALES_OUT="x"))
        self.assert_refused(self.run_qa(OPEN_SALES_URL="https://bakata.store/", OPEN_SALES_MAP="MAP bakata.store 127.0.0.1:443, MAP bakata.store 203.0.113.9:443", OPEN_SALES_OUT="x"))
        self.assert_refused(self.run_qa(OPEN_SALES_URL="not a url", OPEN_SALES_OUT="x"))

    def test_a_replica_target_gets_past_the_check(self):
        for env in ({"OPEN_SALES_URL": "http://localhost:19866/"},
                    {"OPEN_SALES_URL": "https://bakata.store/", "OPEN_SALES_MAP": "MAP bakata.store 127.0.0.1:18443"}):
            result = self.run_qa(OPEN_SALES_OUT="x", **env)
            self.assertNotIn("REFUSED", result.stderr)
            self.assertIn("/nonexistent/playwright", result.stderr)  # it went on to load the browser library

    def test_the_order_is_guarded_again_and_nothing_leaves_the_replica(self):
        source = read(ROOT / "qa/open-sales.mjs")
        self.assertLess(source.index("assert.ok(replica"), source.index("place-order-button').click()"))
        self.assertIn("blocked: outside the replica", source)

    def judge(self, mode, landed, status, text):
        node = shutil.which("node")
        if not node:
            self.skipTest("node unavailable")
        source = read(ROOT / "qa/open-sales.mjs")
        start, end = source.index("// judge:start"), source.index("// judge:end")
        code = source[start:end] + f"\nprocess.stdout.write(JSON.stringify(judge(...{json.dumps([mode, landed, status, text])})));"
        out = subprocess.run([node, "--input-type=commonjs", "-e", code], capture_output=True, text=True, check=True).stdout
        return json.loads(out)

    def test_the_run_fails_unless_the_expected_landing_was_reached(self):
        order = "/checkout/order-received/12/?key"
        page = "Pedido recibido Gracias. Tu pedido ha sido recibido."
        self.assertIsNone(self.judge("cod", order, 200, page))
        self.assertIsNone(self.judge("mp", "https://mercadopago.test/checkout", 200, "mercadopago"))
        self.assertIsNone(self.judge("mp", "https://sandbox.mercadopago.test/checkout/v1/redirect", 200, ""))
        self.assertIsInstance(self.judge("mp", "https://evilmercadopago.test/x", 200, ""), str)
        for args in (("cod", "stayed at /checkout/", 200, page), ("mp", "stayed at /checkout/", 200, ""),
                     ("mp", order, 200, page), ("cod", "https://mercadopago.test/x", 200, ""),
                     ("cod", order, 500, page), ("cod", order, 404, page),
                     ("cod", order, 200, "Hubo un error crítico en este sitio web."),
                     ("cod", order, 200, "Página no encontrada"), ("cod", order, 200, "")):
            self.assertIsInstance(self.judge(*args), str, args)

    def test_a_failed_judgement_sets_a_non_zero_exit(self):
        source = read(ROOT / "qa/open-sales.mjs")
        self.assertRegex(source, r"process\.exit\(1\)")
        self.assertLess(source.index("judge(mode"), source.index("process.exit(1)"))


class PhpFixtureTests(unittest.TestCase):
    def run_php(self, name, marker):
        php = shutil.which("php")
        if not php:
            self.skipTest("PHP CLI unavailable; run the fixture in the pinned PHP image")
        result = subprocess.run([php, str(ROOT / "scripts" / name)], check=True, capture_output=True, text=True)
        self.assertIn(marker, result.stdout)

    def test_guard_sales_mode(self):
        self.run_php("test-open-sales-guard.php", "OPEN_SALES_GUARD_FIXTURES_PASS")

    def test_guard_closed_mode_is_what_it_was(self):
        self.run_php("test-mvp-admin-guard.php", "MVP_ADMIN_GUARD_FIXTURES_PASS")

    def test_paid_amount_check(self):
        self.run_php("test-paid-amount-check.php", "PAID_AMOUNT_CHECK_PASS")


class GuardAndDocsTests(unittest.TestCase):
    def test_guard_lists_are_documented_and_nothing_else_is_documented_as_open(self):
        guard = read(NGINX / "prelaunch/bakata-mvp-admin-guard.php")
        docs = read(ROOT / "docs/open-sales.md")
        routes = re.findall(r"'((?:GET|POST|PUT) /wc/store/v1/[a-z/-]+)'", guard) + re.findall(r"'(/wc/store/v1/cart/[a-z-]+)',", guard)
        self.assertGreaterEqual(len(routes), 8)
        for route in routes:
            self.assertIn(route, docs)

    def test_signal_matches_between_guard_and_vhost(self):
        self.assertIn(f"const BAKATA_MVP_SALES_SIGNAL = '{SIGNAL}';", read(NGINX / "prelaunch/bakata-mvp-admin-guard.php"))

    def test_core_registers_the_amount_check(self):
        core = read(ROOT / "wp-content/plugins/bakata-core/bakata-core.php")
        self.assertIn("src/Payments/PaidAmountCheck.php", core)
        self.assertIn("\\Bakata\\Core\\Payments\\PaidAmountCheck::register();", core)

    def test_documents_are_indexed(self):
        self.assertIn("open-sales.md", read(ROOT / "docs/README.md"))


if __name__ == "__main__":
    unittest.main()
