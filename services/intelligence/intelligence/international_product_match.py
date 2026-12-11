"""Local multilingual candidate retrieval, never equivalence approval.

Translations/aliases are explicit untrusted search hints, not reviewed attributes.
Consumes latest visible catalog observations supplied by an authorized operator.
"""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import re
import sys
import unicodedata

from .demand_trends import fields, unique_object
from .international_ad_packet import HEX, STAMP
from .market_matching import match, measures, PROBABLE
from .references import ref

MAX_ROWS=10000
MAX_BYTES=32*1024*1024
MAX_RESULTS=20
BASE_FIELDS={"external_id","sku","title","store","category","warehouse","display_price","suggested_price","display_stock"}


def text(value,limit):
    if (not isinstance(value,str) or not value.strip() or len(value)>limit
            or any(unicodedata.category(c).startswith("C") for c in value)):
        raise ValueError("Invalid search text")
    return value


def observation(row):
    fields(row,("identity","observed_at","digest","payload"))
    for key in ("identity","digest"):
        if not isinstance(row[key],str) or not HEX.fullmatch(row[key]):
            raise ValueError("Digest")
    at=row["observed_at"]
    if not isinstance(at,str) or not STAMP.fullmatch(at):
        raise ValueError("Timestamp")
    observed=datetime.fromisoformat(at.replace("Z","+00:00"))
    payload=row["payload"]
    if not isinstance(payload,str) or len(payload.encode("utf-8"))>16384 or hashlib.sha256(payload.encode()).hexdigest()!=row["digest"]:
        raise ValueError("Payload digest")
    v=json.loads(payload,object_pairs_hook=unique_object)
    if not isinstance(v,dict) or set(v) not in (BASE_FIELDS,BASE_FIELDS|{"supplier_store_id"}):
        raise ValueError("Catalog schema")
    title=text(v["title"],512)
    store=text(v["store"],512)
    external=v["external_id"]
    if not isinstance(external,str) or not re.fullmatch(r"[1-9][0-9]{0,29}",external):
        raise ValueError("External id")
    ident=json.dumps([store,external],ensure_ascii=True,separators=(",",":")).replace("/",r"\/")
    if hashlib.sha256(ident.encode()).hexdigest()!=row["identity"]:
        raise ValueError("Identity")
    for key,cap in (("display_price",10**10),("suggested_price",10**10),("display_stock",10**7)):
        value=v[key]
        if value is not None and (type(value) is not int or not 0<=value<=cap):
            raise ValueError("Amount")
    return v,observed


def prepare(query):
    fields(query,("query_ref","title","aliases"))
    ref(query["query_ref"])
    original=text(query["title"],300)
    aliases=query["aliases"]
    if not isinstance(aliases,list) or len(aliases)>8:
        raise ValueError("Alias scope")
    hints=[("original",original)]
    for a in aliases:
        fields(a,("title","language","evidence_ref"))
        if a["language"] not in ("es","en","pt","de"):
            raise ValueError("Language")
        ref(a["evidence_ref"])
        hints.append((a["evidence_ref"],text(a["title"],300)))
    if len({t.casefold() for _,t in hints})!=len(hints):
        raise ValueError("Duplicate hint")
    return original,hints


def search(query,rows,*,now,limit=MAX_RESULTS):
    if type(now) is not int or not 946684800<=now<4102444800 or type(limit) is not int or not 1<=limit<=MAX_RESULTS:
        raise ValueError("Search scope")
    original,hints=prepare(query)
    raw_measures=measures(original)
    seen=set()
    shortlist=[]
    scanned=0
    matched=0
    variant_conflicts=0
    stale=0
    for row in rows:
        scanned+=1
        if scanned>MAX_ROWS:
            raise ValueError("Catalog scope exceeds 10000")
        v,observed=observation(row)
        ident=row["identity"]
        if ident in seen:
            raise ValueError("Duplicate latest identity")
        seen.add(ident)
        age=now-observed.timestamp()
        if not 0<=age<=86400:
            stale+=1
            continue
        candidate=v["title"]
        cm=measures(candidate)
        # Translation must not erase a known conflicting measured variant.
        common=raw_measures.keys()&cm.keys()
        if ("invalid_count" in raw_measures or "invalid_count" in cm
                or any(raw_measures[k]!=cm[k] for k in common)):
            variant_conflicts+=1
            continue
        best=None
        for hint_ref,hint in hints:
            m=match(hint,candidate)
            if m.state!=PROBABLE:
                continue
            # A translated hint can only produce an advisory proposal.
            rank=(m.score,hint_ref=="original")
            if best is None or rank>best[0]:
                best=(rank,hint_ref,m)
        if best is None:
            continue
        matched+=1
        _,hint_ref,m=best
        item={"identity":ident,"observed_at":row["observed_at"],"digest":row["digest"],
              "external_id":v["external_id"],"title":candidate,"store":v["store"],
              "stock":v["display_stock"],"display_price":v["display_price"],
              "similarity":m.score,"hint_ref":hint_ref,
              "variant_review_required":True,"missing_measure_dimensions":sorted(raw_measures.keys()^cm.keys()),
              "state":"review-candidate","equivalence_confirmed":False}
        # Keep deterministic top results; never rank by hypothetical profitability.
        shortlist.append(item)
        if len(shortlist)>limit:
            shortlist.sort(key=lambda x:(-x["similarity"],x["identity"]))
            shortlist.pop()
    shortlist.sort(key=lambda x:(-x["similarity"],x["identity"]))
    return {"schema":"bakata-international-product-match-v1","query_ref":query["query_ref"],
            "scanned":scanned,"stale_or_future":stale,"variant_conflicts":variant_conflicts,
            "matched":matched,"truncated":matched>limit,"candidates":shortlist,
            "catalog_coverage_verified":False,"equivalence_confirmed":False,
            "model_calls":0,"commercial_authorized":False,"dispatch_authorized":False}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    try:
        raw=sys.stdin.buffer.read(MAX_BYTES+1)
        if not 0<len(raw)<=MAX_BYTES:
            raise ValueError("Input size")
        data=json.loads(raw,object_pairs_hook=unique_object)
        fields(data,("query","rows"))
        if not isinstance(data["rows"],list) or len(data["rows"])>MAX_ROWS:
            raise ValueError("Rows")
        result=search(data["query"],data["rows"],now=int(datetime.now(timezone.utc).timestamp()))
        print(json.dumps(result,ensure_ascii=False,allow_nan=False,sort_keys=True))
    except (ValueError,TypeError,KeyError,OverflowError,RecursionError):
        parser.exit(1,"Product matching: revisar entrada local; no se confirmó equivalencia.\n")


if __name__=="__main__":
    main()
