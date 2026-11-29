"""Pinned fixture-only secret delivery contract; no AWS client or network.

The injected reader is a trusted offline test double. The registry persists
only identifiers and descriptor digests, never the secret envelope.
"""
import hashlib
import re

from .research_mtls_package import descriptor,parse,MAX_RAW
from .research_mtls_pair import pair_descriptors
from .storage import encode

ROLES=("proxy","worker")


def binding(value,*,now):
    if not isinstance(value,dict) or set(value)!={"descriptor","secret_id","version"}:
        raise ValueError("Exact fixture secret binding required")
    d=descriptor(value["descriptor"],now=now)
    if (value["secret_id"]!="fixture-secret/"+d["run"]+"/"+d["role"]
        or not isinstance(value["version"],str) or not re.fullmatch(r"[0-9a-f]{32}",value["version"])):
        raise ValueError("Invalid fixture secret identity")
    return {"descriptor":d,"secret_id":value["secret_id"],"version":value["version"]}


def pair_bindings(proxy,worker,*,now):
    p,w=binding(proxy,now=now),binding(worker,now=now)
    pair_descriptors(p["descriptor"],w["descriptor"],now=now)
    if p["version"]==w["version"]:
        raise ValueError("Separate fixture versions required")
    return {"proxy":p,"worker":w}


def digest(value):
    return hashlib.sha256(encode(value).encode()).hexdigest()


def load_version(reader,expected,*,now):
    """One exact read; generic error, no fallback, no retry or logging."""
    b=binding(expected,now=now)
    try:
        response=reader(secret_id=b["secret_id"],version=b["version"],stage="AWSCURRENT")
        if (not isinstance(response,dict)
            or set(response)!={"secret_id","version","stages","envelope"}
            or response["secret_id"]!=b["secret_id"] or response["version"]!=b["version"]
            or response["stages"]!=["AWSCURRENT"]
            or not isinstance(response["envelope"],bytes)
            or not 0<len(response["envelope"])<=MAX_RAW):
            raise ValueError()
        raw=response["envelope"]
        parse(raw,b["descriptor"],now=now)
        return raw
    except Exception:
        raise ValueError("Pinned fixture secret unavailable; no retry") from None
