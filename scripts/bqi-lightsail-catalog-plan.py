#!/usr/bin/env python3
"""Offline, deterministic QA fixture. Never contacts WordPress or a provider."""
import argparse
import hashlib
import json
import pathlib
import struct
import zlib

ROOT = pathlib.Path(__file__).resolve().parents[1]
SOURCE = ROOT / "infra/bqi-lightsail/catalog/extended.json"

def require(condition, message):
    if not condition:
        raise ValueError(message)

def validate(data):
    require(data["schema"] == "bakata-qa-catalog-v1", "schema")
    require(data["environment"] == "staging" and data["origin"] == "https://qa.bakata.store", "QA scope")
    require(data["currency"] == "COP" and data["profile"] == "extended-separate-from-baseline", "currency/profile")
    categories = {c["slug"] for c in data["categories"]}
    require(categories == {"hogar", "tecnologia", "bienestar", "accesorios"} and len(data["categories"]) == 4, "categories")
    products = data["products"]
    require(len(products) == 12, "parent count")
    require({p["sku"] for p in products} == {f"QA-SYN-{i:03d}" for i in range(1, 13)}, "SKU set")
    baseline = {p["sku"]: (p["regular_price_cop"], p["stock"]) for p in products if p["baseline"]}
    require(baseline == {"QA-SYN-001": (59900, 10), "QA-SYN-002": (79900, 10), "QA-SYN-003": (99900, 10)}, "baseline preservation")
    seen = {p["sku"] for p in products}
    for p in products:
        require(p["name"].startswith("[QA] ") and p["category"] in categories, "synthetic identity")
        require(p["media"] == p["sku"] + ".png", "safe media name")
        require(type(p["regular_price_cop"]) is int and p["regular_price_cop"] > 0, "price")
        require(type(p["stock"]) is int and p["stock"] >= 0, "stock")
        sale = p["sale_price_cop"]
        require(sale is None or (type(sale) is int and 0 < sale < p["regular_price_cop"]), "sale")
        require(not p["baseline"] or not p["variants"], "baseline type")
        for v in p["variants"]:
            require(v["sku"] == p["sku"] + "-" + v["attribute"] and v["attribute"] in {"A", "B"} and v["sku"] not in seen, "variant identity")
            require(type(v["price_cop"]) is int and v["price_cop"] > 0 and type(v["stock"]) is int and v["stock"] >= 0, "variant values")
            seen.add(v["sku"])
    require(any(p["sale_price_cop"] for p in products), "sale coverage")
    require(any(p["stock"] == 0 and not p["variants"] for p in products), "out-of-stock coverage")
    require(any(p["stock"] == 1 for p in products), "low-stock coverage")
    require(any(len(p["variants"]) == 2 and {v["stock"] == 0 for v in p["variants"]} == {True, False} for p in products), "variable coverage")

def png(sku, width=640, height=480):
    # Abstract swatches, not photographs or representations of real products.
    seed = hashlib.sha256(sku.encode("ascii")).digest()
    color = tuple(65 + c % 125 for c in seed[:3])
    bg = (235, 239, 244)
    dark = (28, 37, 49)
    rows = []
    for y in range(height):
        row = bytearray()
        for x in range(width):
            if 90 <= x < width - 90 and 70 <= y < height - 110:
                rgb = color if (x + y) % 70 < 56 else bg
            elif 90 <= x < width - 90 and height - 80 <= y < height - 64:
                rgb = dark
            else:
                rgb = bg
            row.extend(rgb)
        rows.append(b"\0" + row)
    def chunk(kind, payload):
        return struct.pack(">I", len(payload)) + kind + payload + struct.pack(">I", zlib.crc32(kind + payload) & 0xffffffff)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(b"".join(rows), 9)) + chunk(b"IEND", b"")

def build(output):
    data = json.loads(SOURCE.read_text(encoding="utf-8"))
    validate(data)
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    media = output / "media"
    media.mkdir(mode=0o700)
    hashes = {}
    for p in data["products"]:
        raw = png(p["sku"])
        (media / p["media"]).write_bytes(raw)
        hashes[p["media"]] = hashlib.sha256(raw).hexdigest()
    data["media_sha256"] = hashes
    (output / "catalog-plan.json").write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("PASS: 12 synthetic parents, 4 categories, 2 variants, 12 local PNGs. No import performed.")

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", required=True, type=pathlib.Path)
    args = parser.parse_args()
    build(args.output)
