"""Meta Insights fixture adapter. Deliberately no live HTTP transport or secrets."""
import copy
from datetime import timedelta
import json
import re

from .marketing_attribution import report as manifest_report, _record, _utc
from .marketing_metrics import report as metrics_report, MAX_VALUE
from .experiment_sales import digest
from .references import ref

VERSION = "meta-insights-fixture-v1"
MAX_PAGES = 20
MAX_PAGE_BYTES = 262144
FIELDS = {"version","manifest","manifest_sha256","api_version","account_id",
          "account_currency","account_timezone","account_review_ref","source_ref",
          "review_ref","reviewed_at_utc","mappings"}
ROW_FIELDS = {"account_id","campaign_id","ad_id","account_currency","date_start",
              "date_stop","impressions","inline_link_clicks","spend"}


class AdapterBlocked(ValueError):
    """Bounded non-sensitive diagnostic; never include provider error text."""


class FixtureTransport:
    """In-memory responses only. No authentication, sockets or arbitrary URLs."""
    def __init__(self,pages):
        self.pages=copy.deepcopy(pages)
        self.requests=[]

    def get(self,path,params):
        self.requests.append({"method":"GET","path":path,"params":copy.deepcopy(params)})
        cursor=params.get("after","")
        if cursor not in self.pages:
            raise AdapterBlocked("missing-fixture-page")
        return copy.deepcopy(self.pages[cursor])


def _id(v):
    if type(v) is not str or not re.fullmatch(r"[1-9][0-9]{0,19}",v):
        raise ValueError("Invalid identifier")
    return v


def _count(v):
    if type(v) is not str or not re.fullmatch(r"(?:0|[1-9][0-9]{0,12})",v):
        raise ValueError("Invalid count")
    n=int(v)
    if n>MAX_VALUE:
        raise ValueError("Count exceeds bound")
    return n


def _money(v):
    if type(v) is not str or not re.fullmatch(r"(?:0|[1-9][0-9]{0,12})(?:\.[0-9]{1,2})?",v):
        raise ValueError("Noncanonical COP decimal")
    whole,_,fraction=v.partition(".")
    n=int(whole)*100+int(fraction.ljust(2,"0"))
    if n>MAX_VALUE:
        raise ValueError("Spend exceeds bound")
    return n


def _prepare(c):
    _record(c,FIELDS)
    if (c["version"]!=VERSION or c["api_version"]!="v27.0" or
            c["account_currency"]!="COP" or c["account_timezone"]!="UTC"):
        raise ValueError("Unsupported reviewed account scope")
    account=_id(c["account_id"])
    for k in ("account_review_ref","source_ref","review_ref"):
        ref(c[k])
    m=manifest_report(c["manifest"])
    if m["manifest_sha256"]!=c["manifest_sha256"] or m["manifest"]["platform"]!="meta":
        raise ValueError("Manifest scope mismatch")
    manifest=m["manifest"]
    start,end=(_utc(manifest[k]) for k in ("start_utc","end_utc"))
    if (start.hour or start.minute or start.second or end.hour or end.minute or end.second
            or not 2000<=start.year<=2099 or not 2000<=end.year<=2099
            or _utc(c["reviewed_at_utc"])<end):
        raise ValueError("Closed UTC day window required")
    expected={(x["campaign_ref"],x["variant_ref"]) for x in m["links"]}
    mapping=c["mappings"]
    if type(mapping) is not list or len(mapping)!=len(expected):
        raise ValueError("Complete one-to-one mapping required")
    by_ad,seen,local_campaigns,provider_campaigns={},set(),{},{}
    for r in mapping:
        _record(r,{"campaign_ref","variant_ref","campaign_id","ad_id"})
        pair=(ref(r["campaign_ref"]),ref(r["variant_ref"]))
        ad,campaign=_id(r["ad_id"]),_id(r["campaign_id"])
        if pair not in expected or pair in seen or ad in by_ad:
            raise ValueError("Duplicate or unknown mapping")
        if (local_campaigns.setdefault(pair[0],campaign)!=campaign or
                provider_campaigns.setdefault(campaign,pair[0])!=pair[0]):
            raise ValueError("Conflicting campaign mapping")
        seen.add(pair)
        by_ad[ad]=(campaign,pair)
    since=start.date().isoformat()
    until=(end-timedelta(days=1)).date().isoformat()
    path="/"+c["api_version"]+"/act_"+account+"/insights"
    # Candidate API query shape. Actual provider compatibility must be reviewed
    # before enabling any future live transport.
    params={"level":"ad","fields":",".join(sorted(ROW_FIELDS)),
            "time_range":json.dumps({"since":since,"until":until},separators=(",",":")),
            "time_increment":"all_days","limit":"100",
            "filtering":json.dumps([{"field":"ad.id","operator":"IN","value":sorted(by_ad)}],
                                    separators=(",",":"))}
    return m,by_ad,since,until,path,params


def _response(envelope):
    _record(envelope,{"status","body"})
    status,body=envelope["status"],envelope["body"]
    if type(status) is not int or type(body) is not dict:
        raise ValueError("Invalid response")
    if len(json.dumps(body,ensure_ascii=True,allow_nan=False).encode("ascii"))>MAX_PAGE_BYTES:
        raise ValueError("Oversized page")
    error=body.get("error")
    code=error.get("code") if type(error) is dict else None
    if status in (401,403) or code in (10,190,200):
        raise AdapterBlocked("access-revoked")
    if status==429 or code in (4,17,32,613,80000,80001,80002,80003,80004):
        raise AdapterBlocked("rate-limited")
    if status>=500:
        raise AdapterBlocked("provider-unavailable")
    if status!=200 or "error" in body or not set(body)<= {"data","paging"}:
        raise AdapterBlocked("provider-response-blocked")
    data=body.get("data")
    if type(data) is not list or len(data)>100:
        raise ValueError("Invalid page rows")
    paging=body.get("paging",{})
    if type(paging) is not dict:
        raise ValueError("Invalid paging")
    cursor=None
    if "next" in paging:
        # Presence of next is only a continuation signal. Never use its URL.
        if type(paging["next"]) is not str or not paging["next"] or not data:
            raise ValueError("Invalid continuation")
        cursors=paging.get("cursors")
        cursor=cursors.get("after") if type(cursors) is dict else None
        if type(cursor) is not str or not re.fullmatch(r"[A-Za-z0-9._~-]{1,512}",cursor):
            raise ValueError("Unsafe cursor")
    return data,cursor


def collect(config,transport):
    """Return complete MKT-02 input + validation, or no report on any failure."""
    if type(transport) is not FixtureTransport:
        raise AdapterBlocked("live-transport-disabled")
    try:
        m,mapping,since,until,path,params=_prepare(config)
        manifest=m["manifest"]
        rows=[]
        seen_ads=set()
        cursors=set()
        cursor=None
        for page_count in range(1,MAX_PAGES+1):
            request=dict(params)
            if cursor is not None:
                request["after"]=cursor
            data,nxt=_response(transport.get(path,request))
            for row in data:
                _record(row,ROW_FIELDS)
                ad=_id(row["ad_id"])
                if ad not in mapping or ad in seen_ads:
                    raise ValueError("Unexpected or duplicate ad")
                campaign,pair=mapping[ad]
                if (row["account_id"]!=config["account_id"] or row["campaign_id"]!=campaign
                        or row["account_currency"]!="COP" or row["date_start"]!=since
                        or row["date_stop"]!=until):
                    raise ValueError("Provider scope mismatch")
                seen_ads.add(ad)
                # Output only local opaque refs and digest; no provider IDs or URLs.
                rows.append(dict(campaign_ref=pair[0],variant_ref=pair[1],
                    evidence_ref=digest({"source_ref":config["source_ref"],"row":row}),
                    start_utc=manifest["start_utc"],end_utc=manifest["end_utc"],
                    impressions=_count(row["impressions"]),link_clicks=_count(row["inline_link_clicks"]),
                    spend_minor=_money(row["spend"]),reported_conversions=None))
            if nxt is None:
                break
            if nxt in cursors:
                raise ValueError("Pagination loop")
            cursors.add(nxt)
            cursor=nxt
        else:
            raise ValueError("Page limit exceeded")
        if seen_ads!=set(mapping):
            raise ValueError("Incomplete provider coverage")
        rows.sort(key=lambda r:(r["campaign_ref"],r["variant_ref"]))
        batch=dict(version="marketing-metrics-v1",manifest=copy.deepcopy(manifest),
            manifest_sha256=m["manifest_sha256"],platform="meta",
            attribution=copy.deepcopy(manifest["attribution"]),currency="COP",
            review_ref=config["review_ref"],source_ref=config["source_ref"],
            reviewed_at_utc=config["reviewed_at_utc"],start_utc=manifest["start_utc"],
            end_utc=manifest["end_utc"],rows=rows)
        return dict(version=VERSION,mode="fixture-only",page_count=page_count,
                    account_review_ref=config["account_review_ref"],config_sha256=digest(config),
                    batch=batch,metrics=metrics_report(batch),live_access=False,
                    source_authenticated=False,spend_authorized=False,campaign_activated=False)
    except AdapterBlocked:
        raise
    except (ValueError,TypeError,KeyError,OverflowError,RecursionError):
        raise AdapterBlocked("invalid-or-incomplete-provider-evidence") from None
