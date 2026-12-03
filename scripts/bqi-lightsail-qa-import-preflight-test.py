#!/usr/bin/env python3
import copy
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

root = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("qa_preflight", root / "scripts/bqi-lightsail-qa-import-preflight.py")
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
plan = json.loads((root / "infra/bqi-lightsail/catalog/extended.json").read_text(encoding="utf-8"))
inventory = {"origin": module.ORIGIN, "environment": "staging", "orders": 0, "products": []}
for product in plan["products"][:3]:
    inventory["products"].append({
        "sku": product["sku"], "id": module.BASELINE[product["sku"]], "type": "simple",
        "name": product["name"], "regular_price_cop": product["regular_price_cop"], "stock": product["stock"],
    })
first = module.preflight(plan, inventory)
assert first["existing"] == 3 and len(first["would_create"]) == 11
assert first["baseline_ids"] == module.BASELINE and not first["live_import_authorized"]

complete = copy.deepcopy(inventory)
next_id = 100
for product in plan["products"][3:]:
    complete["products"].append({
        "sku": product["sku"], "id": next_id, "type": "variable" if product["variants"] else "simple",
        "owner": module.MARKER, "fingerprint": module.fingerprint(product),
    })
    next_id += 1
    for variant in product["variants"]:
        complete["products"].append({
            "sku": variant["sku"], "id": next_id, "type": "variation", "owner": module.MARKER,
            "fingerprint": module.fingerprint({"parent": product["sku"], **variant}),
        })
        next_id += 1
second = module.preflight(plan, complete)
assert second["existing"] == 14 and not second["would_create"]
assert second["baseline_ids"] == first["baseline_ids"]

def rejects(value):
    try:
        module.preflight(plan, value)
    except (KeyError, TypeError, ValueError):
        return
    raise AssertionError("unsafe inventory accepted")

for mutate in (
    lambda x: x.update(origin="https://bakata.store"),
    lambda x: x.update(orders=1),
    lambda x: x["products"][0].update(id=99),
    lambda x: x["products"][0].update(stock=9),
    lambda x: x["products"][0].update(stock=True),
    lambda x: x["products"][3].update(owner="other"),
    lambda x: x["products"][3].update(fingerprint="bad"),
    lambda x: x["products"][3].update(id=10),
    lambda x: x["products"].append(copy.deepcopy(x["products"][0])),
    lambda x: x["products"].pop(0),
    lambda x: x["products"].append({"sku": "OTHER", "id": 999, "type": "simple"}),
):
    bad = copy.deepcopy(complete)
    mutate(bad)
    rejects(bad)
bad_plan = copy.deepcopy(plan)
bad_plan["products"][3]["regular_price_cop"] = 1
try:
    module.preflight(bad_plan, inventory)
except ValueError:
    pass
else:
    raise AssertionError("changed fixture plan accepted")
result = subprocess.run([sys.executable, module.__file__], capture_output=True, text=True, check=False)
assert result.returncode != 0 and "BLOCKED" in result.stderr
print("QA preflight simulation: baseline IDs retained; repeat has no creates; collisions and drift rejected. No WordPress access.")
