#!/usr/bin/env python3
"""Offline-only QA import preflight model. This module cannot mutate WordPress."""
import hashlib
import json
from pathlib import Path

ORIGIN = "https://qa.bakata.store"
BASELINE = {"QA-SYN-001": 10, "QA-SYN-002": 11, "QA-SYN-003": 12}
MARKER = "bakata-qa-extended-v1"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def fingerprint(value):
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def preflight(plan, inventory):
    """Evaluate synthetic inputs only; this does not establish recovery or permission."""
    source = Path(__file__).resolve().parents[1] / "infra/bqi-lightsail/catalog/extended.json"
    require(plan == json.loads(source.read_text(encoding="utf-8")), "plan differs from committed fixture")
    require(plan["origin"] == ORIGIN and plan["environment"] == "staging", "wrong plan scope")
    require(inventory["origin"] == ORIGIN and inventory["environment"] == "staging", "wrong inventory scope")
    require(type(inventory["orders"]) is int and inventory["orders"] == 0, "orders must be absent")
    products = plan["products"]
    require(len(products) == 12 and {p["sku"] for p in products} == {
        f"QA-SYN-{i:03d}" for i in range(1, 13)
    }, "unexpected plan products")
    expected = {}
    for product in products:
        sku = product["sku"]
        expected[sku] = ("variable" if product["variants"] else "simple", product)
        for variant in product["variants"]:
            require(variant["sku"] not in expected, "duplicate variant SKU")
            expected[variant["sku"]] = ("variation", {"parent": sku, **variant})
    require(len(expected) == 14, "unexpected variation set")
    seen, ids = {}, set()
    for row in inventory["products"]:
        sku = row["sku"]
        ident = row["id"]
        require(sku in expected and sku not in seen, "unknown or duplicate SKU")
        require(type(ident) is int and ident > 0 and ident not in ids, "invalid or duplicate ID")
        require(row["type"] == expected[sku][0], "unexpected product type")
        if sku in BASELINE:
            source = expected[sku][1]
            require(ident == BASELINE[sku] and row["name"] == source["name"]
                    and type(row["regular_price_cop"]) is int and type(row["stock"]) is int
                    and row["regular_price_cop"] == source["regular_price_cop"]
                    and row["stock"] == source["stock"], "baseline drift")
        else:
            require(row["owner"] == MARKER and row["fingerprint"] == fingerprint(expected[sku][1]),
                    "unowned or changed extended fixture")
        seen[sku] = ident
        ids.add(ident)
    require(all(seen.get(sku) == ident for sku, ident in BASELINE.items()), "baseline missing")
    return {
        "baseline_ids": dict(BASELINE),
        "existing": len(seen),
        "would_create": sorted(set(expected) - set(seen)),
        "mutations_performed": False,
        "recovery_verified": False,
        "live_import_authorized": False,
    }


if __name__ == "__main__":
    raise SystemExit("BLOCKED: offline preflight model only; no live importer or recovery authorization.")
