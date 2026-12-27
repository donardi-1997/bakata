import os
from pathlib import Path
import re
import shutil
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "wp-content" / "plugins" / "bakata-core"
RUNTIME = (PLUGIN / "src" / "Analytics" / "Runtime.php").read_text(encoding="utf-8")
JS = PLUGIN / "assets" / "js" / "consent-notice.js"
CSS = PLUGIN / "assets" / "css" / "consent-notice.css"


class ConsentNoticeContracts(unittest.TestCase):
    def test_php_contract(self):
        php = os.environ.get("BAKATA_PHP") or shutil.which("php")
        if not php:
            self.skipTest("php is not installed")
        run = subprocess.run([php, str(ROOT / "scripts" / "test-analytics-consent-notice.php")],
                             capture_output=True, text=True, timeout=120)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertIn("Consent notice: OK", run.stdout)

    def test_assets_are_hooked_and_the_script_source_stays_in_its_file(self):
        self.assertRegex(RUNTIME, r"add_action\('wp_enqueue_scripts', \[self::class, 'assets'\]\)")
        self.assertNotIn("document.cookie", RUNTIME)
        self.assertNotIn("<style", RUNTIME)

    def test_script_keeps_the_cookie_format_and_reload(self):
        js = JS.read_text(encoding="utf-8")
        self.assertIn('"bakata_consent="+encodeURIComponent(JSON.stringify(v))+";path=/;max-age=31536000;SameSite=Lax"', js.replace("'", '"').replace(" ", ""))
        self.assertIn("location.reload()", js)
        self.assertIn("{analytics: true, advertising: true, clarity: true}", js)
        self.assertIn("{analytics: false, advertising: false, clarity: false}", js)
        # Escape never saves a choice.
        escape = js[js.index("Escape"):]
        self.assertNotIn("save(", escape.split("});")[0])

    def test_script_syntax(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed")
        run = subprocess.run([node, "--check", str(JS)], capture_output=True, text=True, timeout=60)
        self.assertEqual(run.returncode, 0, run.stderr)

    def test_stylesheet_rules(self):
        css = CSS.read_text(encoding="utf-8")
        self.assertIn("position: fixed", css)
        self.assertIn("prefers-reduced-motion: reduce", css)
        self.assertIn("focus-visible", css)
        self.assertIn("min-height: 44px", css)
        self.assertIn("scroll-padding-bottom", css)
        self.assertIn("--bakata-consent-h", css)
        self.assertNotRegex(css, r"!important\s*;?\s*\n[^}]*outline:\s*none")
        self.assertNotRegex(css, r"outline:\s*none")

    def test_desktop_card_sits_bottom_right_clear_of_the_hero_copy(self):
        # The theme hero text and buttons are on the left; the card must not cover them at 768-1440 px.
        css = CSS.read_text(encoding="utf-8")
        desktop = css[css.index("@media (min-width: 48rem)"):].split("@keyframes")[0]
        self.assertRegex(desktop, r"\.bakata-consent\s*\{[^}]*\bright:\s*1\.5rem")
        self.assertRegex(desktop, r"\.bakata-consent\s*\{[^}]*\bleft:\s*auto")
        self.assertNotRegex(desktop, r"\bleft:\s*1\.5rem")


if __name__ == "__main__":
    unittest.main()
