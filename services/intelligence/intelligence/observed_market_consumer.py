"""Explicit two-phase fixture consumer; no live transport or automatic retry.

The journal owns search allocation. The isolated receiver owns idempotency.
Callbacks are trusted test seams, not an authorization or a distributed lock.
"""
import json

from .observed_market import HEX
from .observed_market_batch import prepare
from .observed_market_journal import ObservedMarketJournal
from .observed_market_return import BINDING, sign
from .research_receipts import timestamp

FLAGS = ("persistence_authorized","commercial_authorized","dispatch_authorized","spend_authorized")


def collect_fixture(journal, snapshots, sources, *, now, search_budget, searcher):
    """Allocate and collect once; never deliver or retry as a side effect."""
    if type(journal) is not ObservedMarketJournal:
        raise ValueError("fixture journal")
    return journal.run_fixture(snapshots,sources,now=now,search_budget=search_budget,searcher=searcher)


def _same(a,b):
    # JSON type-sensitive comparison, independent of PHP/Python object order.
    return json.dumps(a,sort_keys=True,ensure_ascii=True,allow_nan=False,separators=(",",":")) == json.dumps(b,sort_keys=True,ensure_ascii=True,allow_nan=False,separators=(",",":"))


def _expected(env):
    v=json.loads(env["payload"])
    return {"schema":"bakata-fixture-market-return-verification-v1",
            **{k:v[k] for k in ("batch_id","closed_at","binding","slots","fixture_only",*FLAGS)}}


def _confirmed(read, expected, now):
    if type(read) is not dict or read.get("schema")!="bakata-fixture-market-receipt-v1":
        return False
    if (read.get("state")!="current-fixture" or read.get("fixture_only") is not True
            or any(read.get(k) is not False for k in FLAGS)
            or type(read.get("accepted_at")) is not int
            or not expected["closed_at"] <= read["accepted_at"] <= now):
        return False
    if any(type(read.get(k)) is not str or not HEX.fullmatch(read[k])
           for k in ("payload_sha256","first_envelope_payload_sha256")):
        return False
    return _same(read.get("evidence"),expected)


def deliver_fixture(journal, batch_id, snapshots, *, now, key, inspect, accept):
    """Explicit delivery of a whole closed batch in original candidate order.

    The callbacks accept request_id -> verified receipt or None, and envelope
    -> saved/replay. A timeout is unknown; stop, never auto-retry. A subsequent
    *explicit* delivery checks readback first. Missing is not proof of no write.
    """
    timestamp(now)
    if (type(journal) is not ObservedMarketJournal or type(key) is not bytes or len(key)!=32
            or not callable(inspect) or not callable(accept)):
        raise ValueError("fixture delivery inputs")
    report=journal.inspect(batch_id)
    if report["fixture_only"] is not True or report["state"] not in ("complete","stopped"):
        raise ValueError("closed batch required")
    bindings=[]
    for slot in report["slots"]:
        if not bindings or bindings[-1]!=slot["binding"]:
            bindings.append(slot["binding"])
    sources=[s["source"] for s in report["slots"] if s["binding"]==bindings[0]]
    prepare(snapshots,sources,now=now,search_budget=len(report["slots"]))
    frozen=[dict(s) for s in snapshots]
    if [{k:s[k] for k in BINDING} for s in frozen]!=bindings:
        raise ValueError("whole exact batch required")
    # Validate/sign every package before any receiving callback.
    envelopes=[sign(journal,batch_id,s,now=now,key=key) for s in frozen]
    expected=[_expected(e) for e in envelopes]
    rows=[{"request_id":s["request_id"],"state":"not-attempted"} for s in frozen]
    for row, env, exp in zip(rows,envelopes,expected):
        try:
            prior=inspect(row["request_id"])
            if prior is not None:
                row["state"]="already-received" if _confirmed(prior,exp,now) else "receipt-conflict"
                if row["state"]!="already-received":
                    break
                continue
        except Exception:
            row["state"]="read-unconfirmed"
            break
        try:
            status=accept(env)
            if type(status) is not str or status not in ("saved","replay"):
                raise ValueError("receiver acknowledgement")
            read=inspect(row["request_id"])
            if not _confirmed(read,exp,now):
                raise ValueError("receipt readback")
        except Exception:
            row["state"]="write-unconfirmed"
            break
        row["state"]="received" if status=="saved" else "already-received"
    return {"schema":"bakata-fixture-market-consumer-v1","batch_id":batch_id,
            "collection_state":report["state"],"delivery_state":"complete" if all(
                r["state"] in ("received","already-received") for r in rows) else "stopped",
            "results":rows,"fixture_only":True,"transport_verified":False,"coverage_verified":False,
            **{k:False for k in FLAGS}}
