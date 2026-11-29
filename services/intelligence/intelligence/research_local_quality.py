"""Bounded data-quality diagnostics for local synthetic history only."""
import argparse
from collections import Counter
from decimal import Decimal
import json
from pathlib import Path
import time

from .dropify_bridge import FIELDS,text,decimal
from .research_local_report import read_snapshot,overview,checked_id,_json,FRESH_SECONDS,MAX_OUTPUT
from .research_receipts import timestamp

MAX_PRODUCTS=2000000
MAX_EXAMPLES=10
RULES=("missing_sku","missing_warehouse","missing_categories","missing_base_price",
       "missing_suggested_price","zero_base_price","zero_suggested_price",
       "suggested_below_base","unknown_stock","unresolved_type","stale_observation",
       "last_presence_not_observed","duplicate_sku_exact")


def quality(db,*,now,summary=None):
    timestamp(now)
    report=overview(db,now=now) if summary is None else summary
    known=report["products"]["known_ids"]
    if known>MAX_PRODUCTS:
        raise ValueError("Quality product limit exceeded")
    counts=dict.fromkeys(RULES,0)
    examples={k:[] for k in RULES}
    sku_counts=Counter()
    def flag(rule,ident):
        counts[rule]+=1
        if len(examples[rule])<MAX_EXAMPLES:
            examples[rule].append(ident)
    # Duplicate nonblank SKU is advisory; exact match only, no normalization
    # or assumption that the provider requires globally unique SKUs.
    for sku,n in db.execute("""SELECT json_extract(payload,'$.sku'),COUNT(*) FROM products
        WHERE json_type(payload,'$.sku')='text' AND trim(json_extract(payload,'$.sku'))<>''
        GROUP BY json_extract(payload,'$.sku') HAVING COUNT(*)>1"""):
        sku_counts[sku]=n
    scanned=0
    affected=0
    for ident,raw,last,presence in db.execute("SELECT id,payload,last_at,presence FROM products ORDER BY length(id),id"):
        row=_json(raw)
        if set(row)!=FIELDS or row["external_id"]!=checked_id(ident) or not 0<last<=now or presence not in ("observed","not-observed"):
            raise ValueError("Invalid product record")
        sku=text(row["sku"],128)
        warehouse=text(row["warehouse"],150)
        text(row["title"],300,True)
        categories=row["categories"]
        if not isinstance(categories,list) or len(categories)>20:
            raise ValueError("Invalid categories")
        for category in categories: text(category,100,True)
        base=decimal(row["base_price"])
        suggested=decimal(row["suggested_price"])
        kind=row["type"]
        stock=row["simple_stock"]
        if kind not in ("simple","unresolved") or (stock is not None and (kind!="simple" or type(stock) is not int or not 0<=stock<=1000000)):
            raise ValueError("Invalid stock/type")
        checks={
            "missing_sku":not sku.strip(),"missing_warehouse":not warehouse.strip(),
            "missing_categories":not categories,"missing_base_price":base is None,
            "missing_suggested_price":suggested is None,
            "zero_base_price":base is not None and Decimal(base)==0,
            "zero_suggested_price":suggested is not None and Decimal(suggested)==0,
            "suggested_below_base":base is not None and suggested is not None and Decimal(suggested)<Decimal(base),
            "unknown_stock":stock is None,"unresolved_type":kind=="unresolved",
            "stale_observation":now-last>FRESH_SECONDS,
            "last_presence_not_observed":presence=="not-observed",
            "duplicate_sku_exact":sku in sku_counts,
        }
        for rule,matched in checks.items():
            if matched: flag(rule,ident)
        affected+=int(any(checks.values()))
        scanned+=1
    if scanned!=known:
        raise ValueError("Inconsistent quality population")
    return {"schema":"bakata-fixture-research-quality-v1","as_of":now,
            "source":"local-synthetic-history","coverage_verified":False,"provider_queries":0,
            "population":"all_known_ids_last_observation","products_scanned":scanned,
            "products_with_flags":affected,"products_without_flags":scanned-affected,
            "rules":[{"rule":k,"count":counts[k],"percent":round(100*counts[k]/scanned,2) if scanned else None,
                      "example_ids":examples[k]} for k in RULES],
            "duplicate_sku_groups":len(sku_counts),
            "latest_round_state":report["latest_round"]["state"] if report["latest_round"] else None,
            "unretained_unchanged":report["history"]["unretained_unchanged"],
            "quality_score":None,"note":"Flags overlap; missing values and absence do not establish supplier availability, deletion or profitability."}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--db",required=True,type=Path)
    a=p.parse_args()
    with read_snapshot(a.db) as db:
        report=quality(db,now=int(time.time()))
    raw=json.dumps(report,ensure_ascii=False,sort_keys=True,separators=(",",":"))
    if len(raw.encode())>MAX_OUTPUT: raise ValueError("Report exceeds bounded output")
    print(raw)


if __name__=="__main__": main()
