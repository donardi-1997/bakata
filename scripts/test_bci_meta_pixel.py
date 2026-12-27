import os
from pathlib import Path
import re
import shutil
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "wp-content" / "plugins" / "bakata-core"
JS = PLUGIN / "assets" / "js"
NGINX = (ROOT / "infra" / "nginx" / "bakata-prod-sales.conf").read_text(encoding="utf-8")
FRAME_PATH, FRAME_ARGS = "/", "bakata_meta_frame=1"


def location_block(header):
    start = NGINX.index(header)
    return NGINX[start:NGINX.index("\n    }\n", start)]


class MetaPixelContracts(unittest.TestCase):
    def test_php_contract(self):
        php = os.environ.get("BAKATA_PHP") or shutil.which("php")
        if not php:
            self.skipTest("php is not installed")
        run = subprocess.run([php, str(ROOT / "scripts" / "test-analytics-meta-pixel.php")],
                             capture_output=True, text=True, timeout=120)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertIn("Meta pixel: OK", run.stdout)

    def test_frame_address_passes_the_open_sales_nginx(self):
        # The frame is a front-page address with one query name; the shop nginx has no route of its own for it.
        front = location_block("    location / {")
        blocked = re.search(r'\$args ~\* "([^"]+)"', front).group(1)
        percent = re.search(r'\$args ~ "(\(\?:\^\|&\)\[\^=&\]\*%[^"]+)"', front).group(1)
        self.assertIsNone(re.search(blocked, FRAME_ARGS, re.IGNORECASE))
        self.assertIsNone(re.search(percent, FRAME_ARGS))
        self.assertNotRegex(FRAME_PATH, r"^/(?:cart|checkout|my-account)(?:/|$)")

    def test_scripts_are_served_by_the_plugin_static_rule(self):
        static = re.search(r"location ~\* (\^/\(\?:wp-admin/[^\n]+) \{", NGINX).group(1)
        for name in ("meta-pixel.js", "meta-pixel-bridge.js", "meta-pixel-frame.js"):
            self.assertTrue((JS / name).is_file(), name)
            self.assertRegex("/wp-content/plugins/bakata-core/assets/js/" + name, static)

    def test_frame_reads_no_address_and_trusts_only_its_parent(self):
        frame = (JS / "meta-pixel-frame.js").read_text(encoding="utf-8")
        code = re.sub(r"//[^\n]*", "", re.sub(r"/\*.*?\*/", "", frame, flags=re.DOTALL))
        # Its own origin and ancestor origins are read for the embedding check; never the address of the page around it.
        code = re.sub(r"window\.location\.(?:ancestorOrigins|origin)", "", code)
        self.assertNotRegex(code, r"location|referrer|document\.cookie|localStorage")
        self.assertIn("e.source !== parent", frame)
        self.assertIn("autoConfig", frame)
        self.assertLess(frame.index("'autoConfig'"), frame.index("fbq('init'"))

    def test_only_the_two_conversion_events_cross_the_frame(self):
        frame = (JS / "meta-pixel-frame.js").read_text(encoding="utf-8")
        # One explicit shape per event name; fbevents never runs in the storefront document.
        self.assertIn("var SHAPE = { PageView: 0, ViewContent: 1, AddToCart: 1, InitiateCheckout: 2, Purchase: 2 }", frame)
        self.assertNotIn("fbq(", (JS / "meta-pixel.js").read_text(encoding="utf-8"))
        self.assertNotIn("connect.facebook.net", (JS / "meta-pixel.js").read_text(encoding="utf-8") + (JS / "meta-pixel-bridge.js").read_text(encoding="utf-8"))

    def test_meta_identifiers_cross_only_validated_and_only_into_a_memory_jar(self):
        bridge = (JS / "meta-pixel-bridge.js").read_text(encoding="utf-8")
        frame = (JS / "meta-pixel-frame.js").read_text(encoding="utf-8")
        for code in (bridge, frame):
            self.assertIn("_fbp", code)
            self.assertIn("_fbc", code)
            self.assertRegex(code, r"FBP = /\^fb")
            self.assertRegex(code, r"FBC = /\^fb")
        # The jar is defined before fbevents is loaded, and nothing from the frame touches the real cookie store.
        self.assertIn("Object.defineProperty(document, 'cookie'", frame)
        self.assertLess(frame.index("Object.defineProperty(document, 'cookie'"), frame.index("load(function"))
        # The bridge reads the two Meta cookies by name only: never the whole cookie string into the message.
        self.assertNotRegex(bridge, r"ids\s*[:=]\s*document\.cookie")

    def test_frame_refuses_foreign_ancestors_and_delivery_is_confirmed(self):
        frame = (JS / "meta-pixel-frame.js").read_text(encoding="utf-8")
        bridge = (JS / "meta-pixel-bridge.js").read_text(encoding="utf-8")
        self.assertIn("ancestorOrigins", frame)
        self.assertIn("bakata: 'meta-sent'", frame)
        self.assertNotIn("ack", bridge.replace("backend", ""))  # no acknowledgement endpoint or token
        self.assertNotRegex(bridge, r"fetch\(|XMLHttpRequest|sendBeacon")  # the page makes no request for Meta
        self.assertNotRegex(bridge, r"events: data\.events")
        self.assertNotRegex(bridge, r"location\.|document\.referrer")  # no address or referrer in what it sends

    def test_syntax(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed")
        for name in ("meta-pixel.js", "meta-pixel-bridge.js", "meta-pixel-frame.js"):
            run = subprocess.run([node, "--check", str(JS / name)], capture_output=True, text=True, timeout=60)
            self.assertEqual(run.returncode, 0, name + run.stderr)


if __name__ == "__main__":
    unittest.main()
