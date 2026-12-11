"""Private offline history of reviewed Trend Radar packets, not a Meta collector."""
import argparse
from contextlib import closing, contextmanager
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import stat
import sys
from datetime import datetime, timezone

from .demand_trends import day
from .international_ad_packet import evaluate, MAX_INPUT, HEX

APP_ID = 0x424B4137
MAX_BYTES = 256 * 1024 * 1024
MAX_REVISIONS = 5000
MAX_PRODUCT_REVISIONS = 100
SCHEMA = (
    "CREATE TABLE revisions (identity TEXT NOT NULL, as_of TEXT NOT NULL, sha TEXT NOT NULL UNIQUE, raw BLOB NOT NULL, PRIMARY KEY(identity,as_of))",
)


def _checked(raw):
    result = evaluate(raw)
    return json.loads(raw), result


def _fresh(sample, as_of, policy):
    return (sample is not None and sample["status"] == "reviewed"
            and 0 <= (day(as_of)-day(sample["observed_on"])).days <= policy["max_evidence_age_days"])


def _active(sample):
    return {a["ad_ref"]: a["advertiser_group_ref"] for a in sample["ads"]
            if a["active"] and a["match_reviewed"]}


def compare(before, after):
    """Compare repeated reviewed samples, never infer market-wide ad removal."""
    p, a = _checked(before)
    q, b = _checked(after)
    if a["observation"]["identity"] != b["observation"]["identity"]:
        raise ValueError("Product mismatch")
    old, new = p["evidence"], q["evidence"]
    if day(new["as_of"]) <= day(old["as_of"]):
        raise ValueError("Increasing review dates required")
    policy = b["result"]["policy"]
    out = {}
    old_markets = {m["country"]: m for m in old["markets"]}
    new_markets = {m["country"]: m for m in new["markets"]}
    for country in sorted(set(old_markets) | set(new_markets)):
        x, y = old_markets.get(country), new_markets.get(country)
        if (not _fresh(x, old["as_of"], policy) or not _fresh(y, new["as_of"], policy)
                or day(y["observed_on"]) <= day(x["observed_on"])
                or set(x["query_refs"]) != set(y["query_refs"])
                or (country == "CO" and len(y["query_refs"]) < policy["min_local_queries"])):
            out[country] = {"state":"not-comparable"}
            continue
        prev, curr = _active(x), _active(y)
        xall = {ad["ad_ref"]: (ad["advertiser_group_ref"], ad["started_on"]) for ad in x["ads"]}
        yall = {ad["ad_ref"]: (ad["advertiser_group_ref"], ad["started_on"]) for ad in y["ads"]}
        if any(xall[k] != yall[k] for k in xall.keys() & yall.keys()):
            out[country] = {"state":"not-comparable","reason":"ad-identity-or-start-changed"}
            continue
        pg, cg = set(prev.values()), set(curr.values())
        out[country] = {
            "state":"sample-comparison",
            "active_ads_before":len(prev), "active_ads_after":len(curr),
            "seen_active_both":sorted(prev.keys() & curr.keys()),
            "newly_observed_active":sorted(curr.keys()-prev.keys()),
            "not_observed_active_again":sorted(prev.keys()-curr.keys()),
            "advertiser_groups_before":len(pg), "advertiser_groups_after":len(cg),
            "newly_observed_groups":sorted(cg-pg),
            "groups_not_observed_again":sorted(pg-cg),
        }
    x, y = old["local_sellers"], new["local_sellers"]
    sellers = {"state":"not-comparable"}
    if (_fresh(x,old["as_of"],policy) and _fresh(y,new["as_of"],policy)
            and day(y["observed_on"]) > day(x["observed_on"])
            and len(y["source_refs"]) >= 2 and set(x["source_refs"]) == set(y["source_refs"])):
        prev, curr = set(x["seller_refs"]), set(y["seller_refs"])
        sellers = {"state":"sample-comparison","before":len(prev),"after":len(curr),
                   "newly_observed":sorted(curr-prev),"not_observed_again":sorted(prev-curr)}
    return {"before":old["as_of"],"after":new["as_of"],"markets":out,"local_sellers":sellers,
            "continuous_delivery_verified":False,"market_coverage_verified":False,
            "ad_removal_verified":False,"sales_verified":False,"commercial_authorized":False}


def _path(path):
    path = Path(path).absolute()
    # Require an operator-owned private directory; no symlink traversal.
    if path.parent.resolve() != path.parent:
        raise ValueError("Symlinked directory")
    parent = path.parent.stat()
    if not stat.S_ISDIR(parent.st_mode) or parent.st_uid != os.getuid() or parent.st_mode & 0o077:
        raise ValueError("Private directory required")
    return path


class History:
    @classmethod
    def initialize(cls,path):
        path = _path(path)
        fd = os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
        os.close(fd)
        with closing(sqlite3.connect(path)) as db:
            db.execute("PRAGMA synchronous=FULL")
            with db:
                db.execute("BEGIN IMMEDIATE")
                for sql in SCHEMA:
                    db.execute(sql)
                db.execute(f"PRAGMA application_id={APP_ID}")
                db.execute("PRAGMA user_version=1")
        fd=os.open(path.parent,os.O_RDONLY|os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def __init__(self,path,*,readonly=False):
        path = _path(path)
        st = path.lstat()
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077 or st.st_nlink != 1 or st.st_size > MAX_BYTES:
            raise ValueError("Private bounded history required")
        self.readonly=readonly
        self.db=sqlite3.connect(path.as_uri()+("?mode=ro" if readonly else "?mode=rw"),uri=True,isolation_level=None,timeout=5)
        try:
            self.db.execute("PRAGMA trusted_schema=OFF")
            if readonly:
                self.db.execute("PRAGMA query_only=ON")
            else:
                self.db.execute("PRAGMA synchronous=FULL")
                cap=MAX_BYTES//self.db.execute("PRAGMA page_size").fetchone()[0]
                if self.db.execute("PRAGMA max_page_count="+str(cap)).fetchone()[0] > cap:
                    raise ValueError("Storage budget")
            if self.db.execute("PRAGMA journal_mode").fetchone()[0] != "delete":
                raise ValueError("Unknown journal mode")
            self._schema()
        except BaseException:
            self.db.close()
            raise

    def close(self):
        self.db.close()

    def _schema(self):
        if (self.db.execute("PRAGMA application_id").fetchone()[0],self.db.execute("PRAGMA user_version").fetchone()[0]) != (APP_ID,1):
            raise ValueError("Unknown history schema")
        if {r[0] for r in self.db.execute("SELECT sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'")} != set(SCHEMA):
            raise ValueError("Unexpected history schema")

    @contextmanager
    def _tx(self,write=False):
        if write and self.readonly:
            raise ValueError("Read-only history")
        self.db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        try:
            self._schema()
            yield
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise

    @staticmethod
    def _verify(row,identity):
        as_of, sha, raw = row
        p, result = _checked(raw)
        if sha != result["packet_sha256"] or identity != result["observation"]["identity"] or as_of != result["result"]["as_of"]:
            raise ValueError("Stored packet integrity")
        return result

    def append(self,raw,*,today):
        _, result = _checked(raw)
        identity=result["observation"]["identity"]
        as_of=result["result"]["as_of"]
        sha=result["packet_sha256"]
        if day(as_of)>day(today):
            raise ValueError("Future review")
        with self._tx(write=True):
            existing=self.db.execute("SELECT as_of,sha,raw FROM revisions WHERE identity=? AND as_of=?",(identity,as_of)).fetchone()
            if existing:
                self._verify(existing,identity)
                if existing[1]!=sha or existing[2]!=raw:
                    raise ValueError("Same day conflict; preserve original review")
                return {"state":"replay","packet_sha256":sha,"commercial_authorized":False}
            count,last=self.db.execute("SELECT COUNT(*),MAX(as_of) FROM revisions WHERE identity=?",(identity,)).fetchone()
            total=self.db.execute("SELECT COUNT(*) FROM revisions").fetchone()[0]
            if count>=MAX_PRODUCT_REVISIONS or total>=MAX_REVISIONS or (last is not None and as_of<=last):
                raise ValueError("Chronology or history capacity")
            self.db.execute("INSERT INTO revisions VALUES(?,?,?,?)",(identity,as_of,sha,raw))
            return {"state":"stored","packet_sha256":sha,"commercial_authorized":False}

    def timeline(self,identity,*,today,limit=20):
        if not isinstance(identity,str) or not HEX.fullmatch(identity) or type(limit) is not int or not 2<=limit<=20:
            raise ValueError("Timeline scope")
        day(today)
        with self._tx():
            rows=self.db.execute("SELECT as_of,sha,raw FROM revisions WHERE identity=? ORDER BY as_of DESC LIMIT ?",(identity,limit+1)).fetchall()
            more=len(rows)>limit
            rows=rows[:limit]
            entries=[]
            for row in reversed(rows):
                r=self._verify(row,identity)
                s=r["result"]
                if day(s["as_of"])>day(today):
                    raise ValueError("Future stored review")
                entries.append({"as_of":s["as_of"],"packet_sha256":r["packet_sha256"],"observation":r["observation"],
                    "state_at_review":s["state"],"foreign_persistent_markets":s["persistent_foreign_markets"],
                    "foreign_persistent_groups":s["persistent_foreign_advertiser_groups"],
                    "local_active_advertisers":s["local_active_advertisers_observed"],"local_sellers":s["local_sellers_observed"]})
            current = None
            if rows:
                p,_ = _checked(rows[0][2])
                from .international_ad_signal import report
                evidence=p["evidence"].copy()
                evidence["as_of"]=today
                current=report(evidence)
            delta=compare(rows[1][2],rows[0][2]) if len(rows)>=2 else None
            return {"schema":"bakata-trend-radar-history-v1","identity":identity,"as_of":today,
                    "revisions":entries,"older_revisions_exist":more,"latest_comparison":delta,
                    "latest_reassessed":current,"live_observation_verified":False,
                    "evidence_authenticated":False,"commercial_authorized":False,"dispatch_authorized":False}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db",type=Path,required=True)
    sub=parser.add_subparsers(dest="action",required=True)
    sub.add_parser("init")
    sub.add_parser("append")
    read=sub.add_parser("timeline")
    read.add_argument("--identity",required=True)
    args=parser.parse_args()
    today=datetime.now(timezone.utc).date().isoformat()
    try:
        if args.action=="init":
            History.initialize(args.db)
            out={"state":"initialized"}
        else:
            with closing(History(args.db,readonly=args.action=="timeline")) as h:
                out=h.append(sys.stdin.buffer.read(MAX_INPUT+1),today=today) if args.action=="append" else h.timeline(args.identity,today=today)
        print(json.dumps(out,ensure_ascii=False,sort_keys=True,allow_nan=False))
    except (ValueError,TypeError,KeyError,OverflowError,RecursionError,OSError,sqlite3.Error):
        parser.exit(1,"Trend Radar history: operación rechazada; revisar archivo y evidencia en privado.\n")


if __name__=="__main__":
    main()
