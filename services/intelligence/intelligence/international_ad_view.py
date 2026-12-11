"""Bounded read-only Trend Radar projection for a trusted local publisher."""
import argparse
from contextlib import closing
from datetime import datetime, timezone
import json
import sqlite3
import sys

from .international_ad_history import History, _checked
from .international_ad_packet import HEX
from .international_ad_signal import report
from .demand_trends import day, unique_object

MAX_SELECTION=50
MAX_BYTES=65536
SCHEMA="bakata-trend-radar-view-v1"


def project(history, identities, *, now):
    if not isinstance(history, History) or not history.readonly:
        raise ValueError("Read-only history required")
    if (not isinstance(identities,list) or len(identities)>MAX_SELECTION
            or any(not isinstance(i,str) or not HEX.fullmatch(i) for i in identities)
            or len(set(identities))!=len(identities)):
        raise ValueError("Selection")
    if type(now) is not int or not 946684800<=now<4102444800:
        raise ValueError("Time")
    today=datetime.fromtimestamp(now,timezone.utc).date().isoformat()
    entries=[]
    # One read transaction, same history snapshot for the entire selection.
    with history._tx():
        for identity in sorted(identities):
            row=history.db.execute("SELECT as_of,sha,raw FROM revisions WHERE identity=? ORDER BY as_of DESC LIMIT 1",(identity,)).fetchone()
            if row is None:
                continue
            checked=history._verify(row,identity)
            packet,_=_checked(row[2])
            evidence=packet["evidence"].copy()
            if day(evidence["as_of"])>day(today):
                raise ValueError("Future review")
            review_date=evidence["as_of"]
            evidence["as_of"]=today
            r=report(evidence)
            entries.append({
                "identity":identity,"observed_at":checked["observation"]["observed_at"],
                "digest":checked["observation"]["digest"],"packet_sha256":checked["packet_sha256"],
                "review_date":review_date,"state":r["state"],
                "foreign_markets":r["persistent_foreign_markets"],
                "foreign_groups":r["persistent_foreign_advertiser_groups"],
                "local_ads":r["local_active_advertisers_observed"],
                "local_sellers":r["local_sellers_observed"],
            })
    return {"schema":SCHEMA,"as_of":now,"selected":sorted(identities),"entries":entries,
            "coverage_verified":False,"evidence_authenticated":False,
            "commercial_authorized":False,"dispatch_authorized":False}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--db",required=True)
    args=p.parse_args()
    try:
        raw=sys.stdin.buffer.read(MAX_BYTES+1)
        if not 0<len(raw)<=MAX_BYTES:
            raise ValueError("Selection size")
        ids=json.loads(raw,object_pairs_hook=unique_object)
        with closing(History(args.db,readonly=True)) as h:
            data=project(h,ids,now=int(datetime.now(timezone.utc).timestamp()))
        print(json.dumps(data,sort_keys=True,allow_nan=False,separators=(",",":")))
    except (ValueError,TypeError,KeyError,OverflowError,RecursionError,OSError,sqlite3.Error):
        p.exit(1,"Trend Radar view: revisión local rechazada.\n")


if __name__=="__main__":
    main()
