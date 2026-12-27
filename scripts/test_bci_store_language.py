#!/usr/bin/env python3
"""Spanish (Colombia) WooCommerce bundle: builder and tests.

The bundle lives in wp-content/plugins/bakata-core/languages/woocommerce/ and is derived
offline from the official WooCommerce es_CO language pack (gaps filled from es_ES and from
bakata-overrides.json). Rebuild after a WooCommerce update with:

    python scripts/test_bci_store_language.py build woo-es_CO.zip woo-es_ES.zip [WOOCOMMERCE_DIR]

WOOCOMMERCE_DIR (an unpacked WooCommerce plugin of the bundled version) is only needed the first
time: it maps the md5 names of the block translation files to their script paths, which are then
recorded in manifest.json.

The tests need no network, no WordPress and no WooCommerce; the pack files are optional.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "wp-content" / "plugins" / "bakata-core"
BUNDLE = PLUGIN / "languages" / "woocommerce"
CORE = PLUGIN / "languages" / "wordpress"
CORE_STRINGS = "bakata-strings.json"
LOCALE = "es_CO"
OVERRIDES = "bakata-overrides.json"
SCHEMA = "bakata-woocommerce-l10n-v1"

# A message is dropped from the PHP/MO files when every place WooCommerce uses it is one of
# these: the admin, REST, importers, CLI, background libraries, or JavaScript (which has its own
# JSON files). The storefront, the Store API, shipping, gateways and every email stay.
ADMIN_PREFIXES = (
    "assets/", "includes/admin/", "includes/rest-api/", "includes/react-admin/", "includes/cli/",
    "includes/export/", "includes/import/", "includes/customizer/", "includes/class-wc-install.php",
    "includes/class-wc-auth.php", "includes/class-wc-privacy-exporters.php",
    "includes/class-wc-privacy-erasers.php", "includes/wc-admin-functions.php",
    "includes/wc-rest-functions.php", "includes/api/", "i18n/currencies.php",
    "packages/", "src/Admin/", "src/Internal/Admin/", "src/Internal/RestApi/",
    "src/Internal/Abilities/", "src/Abilities/", "src/Database/", "src/Internal/EmailEditor/",
    "src/Internal/PushNotifications/", "src/Internal/ProductAttributesLookup/",
    "src/Internal/DataStores/", "src/Internal/Features/",
    "src/Gateways/PayPal/", "src/Internal/ProductDownloads/", "src/Internal/Traits/", "src/Utilities/",
)
# Block translation files (md5 of the script path) shipped: the scripts of the cart, checkout,
# mini-cart, order confirmation and the payment/shipping methods. Editor-only and admin scripts
# are left out.
BLOCK_PREFIX = "assets/client/blocks/"
JSON_EXCLUDE = re.compile(
    r"assets/client/blocks/(?:wc-block-library|all-products|all-reviews|featured-|handpicked-|"
    r"product-(?:best-sellers|category|new|on-sale|query|tag|top-rated|collection|filter|review|"
    r"template|specifications|details|description|gallery|results|summary-|price-|image-|sku-|"
    r"rating|stock|sale)|products-by-attribute|reviews-by-|single-product|legacy-template|"
    r"classic-shortcode|attribute-filter|price-filter|rating-filter|stock-filter|active-filters|"
    r"filter-wrapper|accordion|coming-soon|wishlist|saved-for-later|breadcrumbs|category-|"
    r"catalog-sorting|dropdown|page-content|wc-entities)")


def unquote(text: str) -> str:
    out, i = [], 0
    while i < len(text):
        c = text[i]
        if c == "\\" and i + 1 < len(text):
            n = text[i + 1]
            i += 2
            out.append({"n": "\n", "t": "\t", "r": "\r", '"': '"', "\\": "\\", "0": "\0"}.get(n, "\\" + n))
        else:
            out.append(c)
            i += 1
    return "".join(out)


def parse_po(text: str) -> dict:
    entries = {}
    for block in re.split(r"\n\s*\n", text):
        refs, ctx, mid, plural, strs, cur = [], None, None, None, {}, None
        for line in block.split("\n"):
            if line.startswith("#:"):
                refs += [r.rsplit(":", 1)[0] for r in line[2:].split()]
            elif line.startswith("#"):
                continue
            elif line.startswith("msgctxt "):
                cur, ctx = ("ctx",), unquote(line[9:-1])
            elif line.startswith("msgid_plural "):
                cur, plural = ("plu",), unquote(line[14:-1])
            elif line.startswith("msgid "):
                cur, mid = ("id",), unquote(line[7:-1])
            elif line.startswith("msgstr["):
                m = re.match(r'msgstr\[(\d+)\] "(.*)"$', line)
                cur = ("str", int(m.group(1)))
                strs[cur[1]] = unquote(m.group(2))
            elif line.startswith("msgstr "):
                cur = ("str", 0)
                strs[0] = unquote(line[8:-1])
            elif line.startswith('"') and cur:
                value = unquote(line[1:-1])
                if cur[0] == "ctx":
                    ctx += value
                elif cur[0] == "plu":
                    plural += value
                elif cur[0] == "id":
                    mid += value
                else:
                    strs[cur[1]] += value
        if mid:
            key = (ctx + "\x04" if ctx is not None else "") + mid
            entries[key] = {"plural": plural, "str": [strs[k] for k in sorted(strs)], "refs": refs}
    return entries


def contra_entrega(text: str) -> str:
    """Cash on delivery is "pago contra entrega", never "contra reembolso"."""
    return re.sub(r"(?i)(contra)([\s\u00a0]+)(reembolso)",
                  lambda m: ("C" if m.group(1)[0] == "C" else "c") + "ontra entrega", text)


def clean(values: list, overrides: dict, key: str) -> list:
    if key in overrides:
        given = overrides[key]
        return list(given) if isinstance(given, list) else [given]
    return [contra_entrega(v) for v in values]


def excluded(refs: list) -> bool:
    return bool(refs) and all(r.startswith(ADMIN_PREFIXES) for r in refs)


def merge_po(co: dict, es: dict, overrides: dict) -> tuple[dict, dict]:
    out, stats = {}, {"co": 0, "es_fill": 0, "own": 0, "dropped_admin": 0, "identical": 0}
    for key in sorted(set(co) | set(es)):
        entry_co, entry_es = co.get(key), es.get(key)
        refs = (entry_co or {}).get("refs", []) + (entry_es or {}).get("refs", [])
        if key not in overrides and excluded(refs):
            stats["dropped_admin"] += 1
            continue
        if entry_co and entry_co["str"] and all(entry_co["str"]):
            values, source = entry_co["str"], "co"
        elif entry_es and entry_es["str"] and all(entry_es["str"]):
            values, source = entry_es["str"], "es_fill"
        else:
            values, source = [], "none"
        if key in overrides:
            source = "own"
        values = clean(values, overrides, key) if values or key in overrides else []
        if not values:
            continue
        plural = (entry_co or entry_es or {}).get("plural")
        msgid = key.split("\x04", 1)[-1]
        if all(v == msgid for v in values) or (plural and all(v in (msgid, plural) for v in values)):
            stats["identical"] += 1
            continue
        stats[source] += 1
        out[key] = {"plural": plural, "str": values}
    return out, stats


def write_mo(messages: dict, headers: dict) -> bytes:
    header = "".join(f"{k}: {v}\n" for k, v in headers.items())
    items = [(b"", header.encode())]
    for key, entry in messages.items():
        msgid = key + ("\0" + entry["plural"] if entry["plural"] else "")
        items.append((msgid.encode(), "\0".join(entry["str"]).encode()))
    items.sort(key=lambda item: item[0])
    n = len(items)
    ids = b"".join(i + b"\0" for i, _ in items)
    strs = b"".join(s + b"\0" for _, s in items)
    keystart = 7 * 4 + 16 * n
    valuestart = keystart + len(ids)
    koffsets, voffsets, pos = [], [], 0
    for i, _ in items:
        koffsets += [len(i), keystart + pos]
        pos += len(i) + 1
    pos = 0
    for _, s in items:
        voffsets += [len(s), valuestart + pos]
        pos += len(s) + 1
    head = struct.pack("Iiiiiii", 0x950412DE, 0, n, 7 * 4, 7 * 4 + n * 8, 0, 0)
    return head + struct.pack("%di" % len(koffsets), *koffsets) + struct.pack("%di" % len(voffsets), *voffsets) + ids + strs


def php_string(value: str) -> str:
    parts = re.split("([\0\x04])", value)
    out = []
    for part in parts:
        if part == "\0":
            out.append('"\\0"')
        elif part == "\x04":
            out.append('"\\4"')
        elif part:
            out.append("'" + part.replace("\\", "\\\\").replace("'", "\\'") + "'")
    return ".".join(out) if out else "''"


def write_l10n_php(messages: dict, meta: dict) -> bytes:
    lines = ["<?php", "return ["]
    for k, v in meta.items():
        lines.append(f"{php_string(k)}=>{php_string(v)},")
    lines.append("'messages'=>[")
    for key, entry in messages.items():
        lines.append(f"{php_string(key)}=>{php_string(chr(0).join(entry['str']))},")
    lines += ["]];", ""]
    return "\n".join(lines).encode()


def read_json_pack(archive: zipfile.ZipFile, prefix: str) -> dict:
    found = {}
    for name in archive.namelist():
        match = re.fullmatch(re.escape(prefix) + r"-([0-9a-f]{32})\.json", name)
        if match:
            found[match.group(1)] = json.loads(archive.read(name).decode("utf-8"))["locale_data"]["messages"]
    return found


def script_hashes(woocommerce_dir: Path) -> dict:
    found = {}
    for path in woocommerce_dir.rglob("*.js"):
        relative = path.relative_to(woocommerce_dir).as_posix()
        if relative.endswith(".min.js"):
            relative = relative[:-7] + ".js"
        found[hashlib.md5(relative.encode()).hexdigest()] = relative
    return found


def merge_json(co: dict, es: dict, overrides: dict) -> dict:
    out = {}
    for key in sorted(set(co) | set(es)):
        if key == "":
            continue
        values = co.get(key) or es.get(key)
        if not values or not all(values):
            values = es.get(key) or []
        if key not in overrides and not values:
            continue
        values = clean(values, overrides, key)
        msgid = key.split("\x04", 1)[-1]
        if all(v == msgid for v in values):
            continue
        out[key] = values
    return out


def checked_version(version: str, woocommerce_dir: Path | None) -> str:
    """The loader only uses a bundle stamped with the exact running version, so a wrong stamp turns it off."""
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise ValueError(f"WooCommerce version must look like 11.3.1, not {version!r}")
    if woocommerce_dir is not None:
        main_file = woocommerce_dir / "woocommerce.php"
        header = re.search(r"^[ \t/*#@]*Version:\s*(\S+)", main_file.read_text("utf-8"), re.M) if main_file.is_file() else None
        if header is None or header.group(1) != version:
            raise ValueError(f"{woocommerce_dir} is not WooCommerce {version}")
    return version


def build(co_zip: Path, es_zip: Path, destination: Path, version: str, woocommerce_dir: Path | None = None) -> dict:
    checked_version(version, woocommerce_dir)
    co_archive, es_archive = zipfile.ZipFile(co_zip), zipfile.ZipFile(es_zip)
    overrides_path = destination / OVERRIDES
    overrides_doc = json.loads(overrides_path.read_text("utf-8"))
    overrides = overrides_doc["messages"]
    co_po = parse_po(co_archive.read(f"woocommerce-{LOCALE}.po").decode("utf-8"))
    es_po = parse_po(es_archive.read("woocommerce-es_ES.po").decode("utf-8"))
    messages, stats = merge_po(co_po, es_po, overrides)
    co_head = co_archive.read(f"woocommerce-{LOCALE}.po").decode("utf-8")[:2000]
    revision = re.search(r"PO-Revision-Date: ([^\\]+)", co_head).group(1)
    meta = {"x-generator": "bakata-core/woocommerce-l10n", "translation-revision-date": revision,
            "plural-forms": "nplurals=2; plural=n != 1;", "project-id-version": f"Plugins - WooCommerce {version} (Bakata bundle)",
            "language": LOCALE}
    headers = {"Project-Id-Version": meta["project-id-version"], "PO-Revision-Date": revision,
               "MIME-Version": "1.0", "Content-Type": "text/plain; charset=UTF-8",
               "Content-Transfer-Encoding": "8bit", "Plural-Forms": meta["plural-forms"],
               "X-Generator": meta["x-generator"], "Language": LOCALE}
    manifest_path = destination / "manifest.json"
    previous = json.loads(manifest_path.read_text("utf-8")) if manifest_path.exists() else {}
    paths = previous.get("scripts", {})
    if woocommerce_dir is not None:
        paths = script_hashes(woocommerce_dir)
    co_json, es_json = read_json_pack(co_archive, f"woocommerce-{LOCALE}"), read_json_pack(es_archive, "woocommerce-es_ES")
    chosen = {}
    for digest in sorted(set(co_json) | set(es_json)):
        script = paths.get(digest)
        if script is None:  # not a bundled block script; pass WOOCOMMERCE_DIR to map new ones
            continue
        if script.startswith(BLOCK_PREFIX) and not JSON_EXCLUDE.match(script):
            chosen[digest] = script
    for stale in destination.glob(f"woocommerce-{LOCALE}*"):
        stale.unlink()
    (destination / f"woocommerce-{LOCALE}.mo").write_bytes(write_mo(messages, headers))
    (destination / f"woocommerce-{LOCALE}.l10n.php").write_bytes(write_l10n_php(messages, meta))
    json_count = 0
    for digest, script in chosen.items():
        merged = merge_json(co_json.get(digest, {}), es_json.get(digest, {}), overrides)
        if not merged:
            continue
        document = {"translation-revision-date": revision, "generator": meta["x-generator"], "domain": "messages",
                    "locale_data": {"messages": {"": {"domain": "messages", "plural-forms": meta["plural-forms"], "lang": LOCALE}, **merged}}}
        (destination / f"woocommerce-{LOCALE}-{digest}.json").write_bytes(
            (json.dumps(document, ensure_ascii=False, separators=(",", ":")) + "\n").encode())
        json_count += 1
    manifest = {"schema": SCHEMA, "locale": LOCALE, "woocommerce_version": version,
                "source": "WordPress.org translate: WooCommerce %s es_CO (revision %s), gaps from es_ES, then bakata-overrides.json" % (version, revision),
                "messages": len(messages), "stats": stats, "block_files": json_count,
                "scripts": {d: paths[d] for d in sorted(chosen)}}
    manifest_path.write_text(json.dumps(manifest, indent=1, sort_keys=True, ensure_ascii=False) + "\n", "utf-8", newline="\n")
    return manifest


def build_core(directory: Path) -> dict:
    """WordPress core strings (text domain default) that the storefront shows: dates and the skip link."""
    strings = json.loads((directory / CORE_STRINGS).read_text("utf-8"))["messages"]
    messages = {key: {"plural": None, "str": [value]} for key, value in sorted(strings.items())}
    meta = {"x-generator": "bakata-core/wordpress-l10n", "translation-revision-date": "2026-12-27 00:00:00+0000",
            "plural-forms": "nplurals=2; plural=n != 1;", "project-id-version": "WordPress core strings (Bakata bundle)",
            "language": LOCALE}
    headers = {"Project-Id-Version": meta["project-id-version"], "PO-Revision-Date": meta["translation-revision-date"],
               "MIME-Version": "1.0", "Content-Type": "text/plain; charset=UTF-8",
               "Content-Transfer-Encoding": "8bit", "Plural-Forms": meta["plural-forms"],
               "X-Generator": meta["x-generator"], "Language": LOCALE}
    (directory / f"{LOCALE}.mo").write_bytes(write_mo(messages, headers))
    (directory / f"{LOCALE}.l10n.php").write_bytes(write_l10n_php(messages, meta))
    return {"messages": len(messages)}


# --------------------------------------------------------------------------------------------

def bundle_files() -> list[Path]:
    """Files of the WooCommerce bundle (the core strings are checked on their own)."""
    return sorted(p for p in BUNDLE.iterdir() if p.is_file())


def language_files() -> list[Path]:
    return sorted(p for p in (PLUGIN / "languages").rglob("*") if p.is_file())


class StoreLanguageBundleTests(unittest.TestCase):
    def test_bundle_is_present_with_both_php_formats_and_blocks(self):
        names = {p.name for p in bundle_files()}
        self.assertIn(f"woocommerce-{LOCALE}.mo", names)
        self.assertIn(f"woocommerce-{LOCALE}.l10n.php", names)
        self.assertIn("manifest.json", names)
        self.assertIn(OVERRIDES, names)
        self.assertGreater(sum(n.endswith(".json") and n.startswith("woocommerce-") for n in names), 5)

    def test_manifest_pins_one_woocommerce_version_and_its_block_files(self):
        # A WooCommerce update is not a failure: the filters stop using the bundle for any other
        # version and WordPress falls back to WooCommerce's own translation. Rebuild to use it again.
        manifest = json.loads((BUNDLE / "manifest.json").read_text("utf-8"))
        self.assertEqual(manifest["schema"], SCHEMA)
        self.assertEqual(manifest["locale"], LOCALE)
        self.assertRegex(manifest["woocommerce_version"], r"^\d+\.\d+\.\d+$")
        for digest, script in manifest["scripts"].items():
            self.assertTrue((BUNDLE / f"woocommerce-{LOCALE}-{digest}.json").is_file(), script)
            self.assertEqual(hashlib.md5(script.encode()).hexdigest(), digest)

    def test_release_build_accepts_the_new_directory(self):
        sys.path.insert(0, str(ROOT / "scripts"))
        import bpr_qa_artifact as artifact
        tracked = subprocess.run(["git", "-C", str(ROOT), "ls-files", "-z", "--", *(p.rstrip("/") for p in artifact.PREFIXES)],
                                 capture_output=True, check=True, timeout=30).stdout.decode().split("\0")
        existing = {name for name in tracked if name and (ROOT / name).exists()}
        ours = {p.relative_to(ROOT).as_posix() for p in language_files()}
        names = existing | ours
        for name in sorted(ours):
            self.assertTrue(artifact.allowed(name), name)
            self.assertLessEqual((ROOT / name).stat().st_size, artifact.MAX_FILE, name)
        self.assertLessEqual(len(names), artifact.MAX_FILES, "release file-count limit")
        total = sum((ROOT / name).stat().st_size for name in names)
        self.assertLessEqual(total, artifact.MAX_TOTAL, "release size limit")
        artifact._check_paths(names)

    def test_bundle_stays_small(self):
        total = sum(p.stat().st_size for p in language_files())
        self.assertLessEqual(total, 1_200_000, f"bundle is {total} bytes")

    def test_files_are_lf_utf8_and_never_say_contra_reembolso(self):
        for path in language_files():
            raw = path.read_bytes()
            if path.suffix in (".json", ".php"):
                self.assertNotIn(b"\r\n", raw, path.name)
                raw.decode("utf-8")
            self.assertIsNone(re.search(rb"(?i)contra[\s\xc2\xa0]+reembolso", raw), path.name)
            self.assertIsNone(re.search(rb"(?i)contra\\u00a0reembolso|contra\\u0020reembolso", raw), path.name)

    def test_overrides_name_payment_on_delivery(self):
        messages = json.loads((BUNDLE / OVERRIDES).read_text("utf-8"))["messages"]
        self.assertEqual(messages["Cash on delivery"], "Pago contra entrega")

    def test_contra_entrega_rule(self):
        self.assertEqual(contra_entrega("Contra reembolso"), "Contra entrega")
        self.assertEqual(contra_entrega("Activa el pago contra\u00a0reembolso"), "Activa el pago contra entrega")
        self.assertEqual(contra_entrega("Hola"), "Hola")

    def test_php_mo_round_trip_is_the_same_data(self):
        # Parse our own writers back: a tiny MO reader and the PHP array through PHP when present.
        messages = {"a\x04b": {"plural": None, "str": ["c"]}, "x": {"plural": "xs", "str": ["u", "v"]}}
        blob = write_mo(messages, {"Language": LOCALE})
        n, oo, to = struct.unpack("<iii", blob[8:20])
        read = {}
        for i in range(n):
            ol, oof = struct.unpack("<ii", blob[oo + 8 * i: oo + 8 * i + 8])
            tl, tof = struct.unpack("<ii", blob[to + 8 * i: to + 8 * i + 8])
            read[blob[oof:oof + ol].decode()] = blob[tof:tof + tl].decode()
        self.assertEqual(read["a\x04b"], "c")
        self.assertEqual(read["x\0xs"], "u\0v")
        self.assertIn("Language: es_CO", read[""])
        php = write_l10n_php(messages, {"language": LOCALE}).decode()
        self.assertIn("'a'.\"\\4\".'b'=>'c'", php)
        self.assertIn("'x'=>'u'.\"\\0\".'v'", php)

    def test_core_strings_are_built_from_their_source_and_name_months_in_spanish(self):
        names = {p.name for p in CORE.iterdir()}
        self.assertEqual(names, {CORE_STRINGS, f"{LOCALE}.mo", f"{LOCALE}.l10n.php"})
        strings = json.loads((CORE / CORE_STRINGS).read_text("utf-8"))["messages"]
        self.assertEqual(strings["December"], "diciembre")
        self.assertEqual(strings["Skip to content"], "Saltar al contenido")
        with tempfile.TemporaryDirectory() as scratch:
            shutil.copy(CORE / CORE_STRINGS, scratch)
            build_core(Path(scratch))
            for name in (f"{LOCALE}.mo", f"{LOCALE}.l10n.php"):
                self.assertEqual((Path(scratch) / name).read_bytes(), (CORE / name).read_bytes(), name)

    def test_builder_is_deterministic_when_the_official_packs_are_available(self):
        packs = os.environ.get("BAKATA_WOO_L10N_DIR")
        if not packs or not (Path(packs) / "woo-es_CO.zip").is_file():
            self.skipTest("set BAKATA_WOO_L10N_DIR to the folder with woo-es_CO.zip and woo-es_ES.zip")
        with tempfile.TemporaryDirectory() as scratch:
            target = Path(scratch) / "woocommerce"
            shutil.copytree(BUNDLE, target, ignore=shutil.ignore_patterns(f"woocommerce-{LOCALE}*"))
            build(Path(packs) / "woo-es_CO.zip", Path(packs) / "woo-es_ES.zip", target, "11.3.1")
            for path in bundle_files():
                self.assertEqual((target / path.name).read_bytes(), path.read_bytes(), path.name)

    def test_a_rebuild_is_stamped_with_the_version_it_was_asked_for(self):
        head = 'msgid ""\nmsgstr ""\n"PO-Revision-Date: 2027-01-01 00:00:00+0000\\n"\n\n'
        po = head + '#: templates/cart/cart.php:1\nmsgid "Cart totals"\nmsgstr "Total del carrito"\n'
        with tempfile.TemporaryDirectory() as scratch:
            target = Path(scratch) / "woocommerce"
            shutil.copytree(BUNDLE, target, ignore=shutil.ignore_patterns(f"woocommerce-{LOCALE}*"))
            for locale in (LOCALE, "es_ES"):
                with zipfile.ZipFile(Path(scratch) / f"{locale}.zip", "w") as pack:
                    pack.writestr(f"woocommerce-{locale}.po", po)
            packs = (Path(scratch) / f"{LOCALE}.zip", Path(scratch) / "es_ES.zip")
            before = (target / "manifest.json").read_bytes()
            plugin = Path(scratch) / "plugin"
            plugin.mkdir()
            (plugin / "woocommerce.php").write_text("<?php\n/**\n * Version: 11.4.1\n */\n", "utf-8")
            for version, folder in (("11.4", None), ("", None), ("11.5.0", plugin), ("11.4.1", Path(scratch) / "missing")):
                with self.assertRaises(ValueError):
                    build(*packs, target, version, folder)
                self.assertEqual((target / "manifest.json").read_bytes(), before)
            manifest = build(*packs, target, "11.4.1", plugin)
            self.assertEqual(manifest["woocommerce_version"], "11.4.1")
            self.assertEqual(json.loads((target / "manifest.json").read_text("utf-8"))["woocommerce_version"], "11.4.1")
            self.assertIn(b"WooCommerce 11.4.1", (target / f"woocommerce-{LOCALE}.l10n.php").read_bytes())
            self.assertNotIn("11.3.1", manifest["source"])

    def test_every_catalog_the_loader_reads_is_committed_and_belongs_to_the_manifest(self):
        tracked = set(subprocess.run(["git", "-C", str(ROOT), "ls-files", "-z", "--", (PLUGIN / "languages").relative_to(ROOT).as_posix()],
                                     capture_output=True, check=True, timeout=30).stdout.decode().split("\0"))
        manifest = json.loads((BUNDLE / "manifest.json").read_text("utf-8"))
        blocks = [BUNDLE / f"woocommerce-{LOCALE}-{digest}.json" for digest in manifest["scripts"]]
        self.assertEqual(len(blocks), manifest["block_files"])
        for path in [BUNDLE / f"woocommerce-{LOCALE}.mo", BUNDLE / f"woocommerce-{LOCALE}.l10n.php",
                     CORE / f"{LOCALE}.mo", CORE / f"{LOCALE}.l10n.php", *blocks]:
            self.assertIn(path.relative_to(ROOT).as_posix(), tracked)
            self.assertGreater(path.stat().st_size, 0, path.name)
        self.assertIn(f"WooCommerce {manifest['woocommerce_version']} ".encode(), (BUNDLE / f"woocommerce-{LOCALE}.l10n.php").read_bytes())

    def test_php_filters_and_bundled_strings(self):
        php = shutil.which("php") or os.environ.get("BAKATA_PHP")
        if not php:
            self.skipTest("php is not installed; CI runs scripts/test-store-language.php")
        result = subprocess.run([php, str(ROOT / "scripts" / "test-store-language.php")], capture_output=True, timeout=120)
        self.assertEqual(result.returncode, 0, result.stdout.decode("utf-8", "replace")[-3000:])
        self.assertIn(b"store language: ok", result.stdout)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    b = sub.add_parser("build")
    b.add_argument("co_zip", type=Path)
    b.add_argument("es_zip", type=Path)
    b.add_argument("version", help="exact WooCommerce version the store runs, such as 11.3.1")
    b.add_argument("woocommerce_dir", type=Path, nargs="?", help="its plugin folder; needed to map block files of a new version")
    args = parser.parse_args(argv)
    manifest = build(args.co_zip, args.es_zip, BUNDLE, args.version, args.woocommerce_dir)
    print(json.dumps({k: v for k, v in manifest.items() if k != "scripts"}, indent=1))
    print("core:", build_core(CORE))
    return 0


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "build":
        sys.exit(main())
    unittest.main()
