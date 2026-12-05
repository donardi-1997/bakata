#!/usr/bin/env python3
import copy
import hashlib
import importlib.util
import json
import pathlib
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[1]
def load(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod
catalog = load("catalog", "scripts/bqi-lightsail-catalog-plan.py")
recovery = load("recovery", "scripts/bqi-lightsail-recovery-verify.py")
def rejects(func):
    try:
        func()
    except (ValueError, KeyError, TypeError):
        return
    raise AssertionError("Expected rejection")

source = json.loads(catalog.SOURCE.read_text(encoding="utf-8"))
catalog.validate(source)
for field, value in [("environment", "production"), ("origin", "https://bakata.store"), ("currency", "USD")]:
    bad = copy.deepcopy(source)
    bad[field] = value
    rejects(lambda: catalog.validate(bad))
bad = copy.deepcopy(source)
bad["products"][0]["regular_price_cop"] = 1
rejects(lambda: catalog.validate(bad))
bad = copy.deepcopy(source)
bad["products"][3]["media"] = "../escape.png"
rejects(lambda: catalog.validate(bad))
bad = copy.deepcopy(source)
bad["products"][4]["sale_price_cop"] = 999999
rejects(lambda: catalog.validate(bad))
with tempfile.TemporaryDirectory() as tmp:
    root = pathlib.Path(tmp)
    catalog.build(root / "catalog")
    plan = json.loads((root / "catalog/catalog-plan.json").read_text(encoding="utf-8"))
    assert len(plan["media_sha256"]) == 12
    for p in plan["products"]:
        image = (root / "catalog/media" / p["media"]).read_bytes()
        assert image.startswith(b"\x89PNG\r\n\x1a\n")
        assert hashlib.sha256(image).hexdigest() == plan["media_sha256"][p["media"]]
        assert image == catalog.png(p["sku"])
    pack = root / "recovery"
    pack.mkdir()
    # Fake fixture bytes only: these are not backups or restore evidence.
    data = {"schema": "bakata-qa-recovery-v1", "target": "bakata-qa-2gb", "environment": "staging", "base_runtime": "a"*40, "guard_blob": "b"*40, "artifacts": {}}
    for name in recovery.REQUIRED:
        content = ("fixture:" + name).encode()
        (pack / name).write_bytes(content)
        data["artifacts"][name] = {"bytes": len(content), "sha256": hashlib.sha256(content).hexdigest()}
    (pack / "manifest.json").write_text(json.dumps(data))
    assert recovery.verify(pack) == "INTEGRITY_PASS_ONLY"
    (pack / "database.sql.gz").write_bytes(b"corrupt")
    rejects(lambda: recovery.verify(pack))
    data["target"] = "production"
    (pack / "manifest.json").write_text(json.dumps(data))
    rejects(lambda: recovery.verify(pack))
print("PASS offline catalog and recovery package contracts; no live restore or import")
