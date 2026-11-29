"""Validate independently pinned synthetic role descriptors as a pair."""
import hmac
from .research_mtls_package import descriptor


def pair_descriptors(proxy,worker,*,now):
    p=descriptor(proxy,now=now)
    w=descriptor(worker,now=now)
    if (p["role"]!="proxy" or w["role"]!="worker"
        or p["run"]!=w["run"] or p["until"]!=w["until"]
        or not hmac.compare_digest(p["ca_sha256"],w["ca_sha256"])
        or hmac.compare_digest(p["leaf_sha256"],w["leaf_sha256"])
        or not hmac.compare_digest(p["peer"],w["leaf_sha256"])):
        raise ValueError("Fixture pair binding mismatch")
    return {"run":p["run"],"until":p["until"],"proxy":p,"worker":w}
