"""Synthetic-only 100k-row scale rehearsal for the local Dropify catalog archive."""
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import time

from intelligence.dropify_catalog import DropifyCatalog, MAX_ROWS


ROWS=100_000
PAGE_SIZE=100


def run():
    if ROWS>MAX_ROWS or ROWS%PAGE_SIZE:
        raise RuntimeError("Benchmark must fit the reviewed catalog bounds")
    started=time.monotonic()
    with tempfile.TemporaryDirectory(prefix="bakata-dropify-synthetic-") as tmp:
        db_path=Path(tmp)/"catalog.sqlite"
        now=datetime.now(timezone.utc)
        with sqlite3.connect(db_path,timeout=30) as db:
            catalog=DropifyCatalog(db)
            evidence=hashlib.sha256(b"bakata-dropify-catalog-scale-v1\0")
            for page in range(ROWS//PAGE_SIZE):
                captured=(now-timedelta(seconds=(ROWS//PAGE_SIZE)-page)).isoformat(timespec="milliseconds").replace("+00:00","Z")
                products=[]
                for index in range(page*PAGE_SIZE,(page+1)*PAGE_SIZE):
                    products.append({
                        "external_id":str(10_000_000+index),
                        "sku":f"SYN-{index:06d}",
                        "title":f"Synthetic fixture product {index:06d}",
                        "display_price":str(10_000+index),
                        "suggested_price":str(12_000+index),
                        "display_stock":str(index%25),
                        "category":f"fixture-category-{index%20:02d}",
                        "warehouse":"synthetic-only",
                        "store":"synthetic-store",
                    })
                raw=json.dumps({
                    "schema":"bakata-dropify-visible-v1",
                    "captured_at":captured,
                    "rows":products,
                },separators=(",",":")).encode()
                result=catalog.ingest(raw,f"synthetic-page-{page:04d}",now)
                if result["inserted"]!=PAGE_SIZE or result["replay"]:
                    raise AssertionError("Synthetic page was not imported exactly once")
                evidence.update(bytes.fromhex(result["page_sha256"]))
            # Idempotent page replay must not duplicate rows.
            replay=catalog.ingest(raw,f"synthetic-page-{page:04d}",now)
            if replay["inserted"]!=0 or replay["replay"] is not True:
                raise AssertionError("Synthetic page replay was not idempotent")
            if db.execute("SELECT COUNT(*) FROM catalog").fetchone()[0]!=ROWS:
                raise AssertionError("Catalog row count mismatch")
            if db.execute("SELECT COUNT(*) FROM pages").fetchone()[0]!=ROWS//PAGE_SIZE:
                raise AssertionError("Catalog page count mismatch")
            if db.execute("PRAGMA foreign_key_check").fetchall():
                raise AssertionError("Synthetic catalog foreign-key check failed")
            if db.execute("PRAGMA integrity_check").fetchone()[0]!="ok":
                raise AssertionError("Synthetic catalog SQLite integrity check failed")
            sample=catalog.candidates(store="synthetic-store",limit=100,offset=ROWS-100)
            if len(sample)!=100:
                raise AssertionError("Bounded catalog pagination failed")
        result={
            "schema":"bakata-dropify-catalog-scale-v1",
            "synthetic_products":ROWS,
            "synthetic_pages":ROWS//PAGE_SIZE,
            "duplicate_page_replay":"idempotent",
            "foreign_key_check":"clean",
            "bounded_pagination":"passed",
            "synthetic_input_sha256":evidence.hexdigest(),
            "sqlite_bytes":db_path.stat().st_size,
            "elapsed_seconds":round(time.monotonic()-started,3),
            "provider_queries":0,
            "capture_verified":False,
        }
        print(json.dumps(result,sort_keys=True,separators=(",",":")))


if __name__=="__main__":
    run()
