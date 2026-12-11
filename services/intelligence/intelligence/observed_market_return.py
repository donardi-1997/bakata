"""Authenticated fixture market evidence handoff; no live import or authority."""
import hashlib
import hmac
import json
from urllib.parse import urlsplit

from .observed_market import validate, HEX
from .observed_market_journal import ObservedMarketJournal
from .market_sources import by_name
from .research_receipts import timestamp

DOMAIN = b"bakata-fixture-market-return-v1\x00"
SCHEMA = "bakata-fixture-market-return-v1"
MAX_PAYLOAD = 128 * 1024
BINDING = ("identity", "request_id", "observed_at", "observation_digest", "requested_at")
STATES = ("ok", "blocked", "http_error", "unparseable", "unconfirmed", "not-attempted")
SOURCES = ("pepeganga", "easy", "flamingo", "josvim")


def _text(value, cap):
    if (type(value) is not str or not value.strip() or len(value.encode("utf-8")) > cap
            or any(ord(c) < 32 or ord(c) == 127 for c in value)):
        raise ValueError("reference text")
    return value


def _reference(match, source):
    if match["match"] != "probable" or match["equivalence_confirmed"] is not False:
        raise ValueError("unreviewed reference required")
    listing = match["listing"]
    if listing["source"] != source:
        raise ValueError("source binding")
    url = _text(listing["url"], 2048)
    parts = urlsplit(url)
    if (parts.scheme != "https" or parts.netloc != by_name(source).host
            or parts.query or parts.fragment or not parts.path or any(c.isspace() for c in url)):
        raise ValueError("reference url")
    price, currency, available = listing["price_minor"], listing["currency"], listing["available"]
    if price is not None and (type(price) is not int or not 0 < price <= 10**15):
        raise ValueError("price")
    if currency not in (None, "COP") or (available is not None and type(available) is not bool):
        raise ValueError("reference amounts")
    return {"external_id": _text(listing["external_id"],256),
            "title": _text(listing["title"],1200), "url": url,
            "price_minor": price, "currency": currency, "available": available,
            "equivalence": "unreviewed"}


def project_fixture(journal, batch_id, snapshot, *, now):
    """Read and validate a closed fixture projection without signing or delivery."""
    timestamp(now)
    if type(journal) is not ObservedMarketJournal:
        raise ValueError("fixture journal required")
    validate(snapshot, now)
    binding = {k: snapshot[k] for k in BINDING}
    report = journal.inspect(batch_id)
    if (report["fixture_only"] is not True or report["state"] not in ("complete", "stopped")
            or type(report["closed"]) is not int or not snapshot["requested_at"] <= report["created"] <= report["closed"] <= now):
        raise ValueError("closed fixture batch required")
    slots = []
    for slot in report["slots"]:
        if slot["binding"]["request_id"] != binding["request_id"]:
            continue
        if slot["binding"] != binding or slot["source"] not in SOURCES or slot["state"] not in STATES:
            raise ValueError("slot binding")
        source, state, receipt, sha = (slot[k] for k in ("source","state","receipt","receipt_sha256"))
        refs, returned, response_sha = [], None, None
        if state == "not-attempted":
            if sha is not None or receipt is not None:
                raise ValueError("unstarted slot")
        elif type(sha) is not str or not HEX.fullmatch(sha):
            raise ValueError("receipt digest")
        if state in ("not-attempted", "unconfirmed"):
            if receipt is not None:
                raise ValueError("uncertain slot")
        else:
            returned, response_sha = receipt["returned"], receipt["response_sha256"]
            if type(returned) is not int or not 0 <= returned <= 10:
                raise ValueError("returned")
            if response_sha is not None and (type(response_sha) is not str or not HEX.fullmatch(response_sha)):
                raise ValueError("response digest")
            if state == "ok":
                if response_sha is None:
                    raise ValueError("missing response digest")
                refs = [_reference(m,source) for m in receipt["matches"]]
                if len(refs) > returned or len({r["external_id"] for r in refs}) != len(refs):
                    raise ValueError("reference count")
            elif returned != 0 or receipt["matches"]:
                raise ValueError("error with references")
        slots.append({"source":source,"state":state,"journal_receipt_sha256":sha,
                      "response_sha256":response_sha,"returned":returned,"references":refs})
    if not 1 <= len(slots) <= 3 or len({s["source"] for s in slots}) != len(slots):
        raise ValueError("request not present")
    payload = {"schema":SCHEMA,"batch_id":batch_id,"binding":binding,"closed_at":report["closed"],
               "issued_at":now,"slots":slots,"fixture_only":True,
               "transport_verified":False,"coverage_verified":False,"commercial_authorized":False,
               "dispatch_authorized":False,"spend_authorized":False,"persistence_authorized":False}
    return payload


def sign(journal, batch_id, snapshot, *, now, key):
    """Authenticate a closed fixture projection; no commercial authority."""
    if type(key) is not bytes or len(key) != 32:
        raise ValueError("dedicated key required")
    payload = project_fixture(journal,batch_id,snapshot,now=now)
    raw = json.dumps(payload,sort_keys=True,separators=(",",":"),ensure_ascii=True,allow_nan=False)
    if len(raw.encode("utf-8")) > MAX_PAYLOAD:
        raise ValueError("payload cap")
    return {"payload":raw,"mac":hmac.new(key,DOMAIN+raw.encode("utf-8"),hashlib.sha256).hexdigest()}
