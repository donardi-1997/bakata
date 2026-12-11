"""Advisory AI discovery triage over closed deterministic fixtures.

No model or provider invocation, no claim/reservation, no transport, no
commercial recommendation. Caller-supplied quota is a fixture observation,
not an authorization or a reservation. Existing pilot worker is unchanged.
"""
from .observed_market_return import project_fixture, BINDING

POLICY = "deterministic-first-fixture-v1"
MIN_OK_SOURCES = 2
PRICE_RATIO_NUMERATOR = 3
PRICE_RATIO_DENOMINATOR = 2
PILOT_LIMIT = 3


def _quota(quota, attempt_state):
    states = ("reserved", "completed", "uncertain")
    if attempt_state is not None and (type(attempt_state) is not str or attempt_state not in states):
        raise ValueError("unknown attempt state")
    if type(quota) is not dict or set(quota) != {"lifetime_limit","used","remaining","states"}:
        raise ValueError("quota shape")
    if any(type(quota[k]) is not int for k in ("lifetime_limit","used","remaining")):
        raise ValueError("quota type")
    counts = quota["states"]
    if (quota["lifetime_limit"] != PILOT_LIMIT or not 0 <= quota["used"] <= PILOT_LIMIT
            or quota["remaining"] != PILOT_LIMIT-quota["used"]
            or type(counts) is not dict or set(counts) != set(states)
            or any(type(n) is not int or n < 0 for n in counts.values())
            or sum(counts.values()) != quota["used"]):
        raise ValueError("quota inconsistent")
    if attempt_state is not None and counts[attempt_state] == 0:
        raise ValueError("attempt/quota inconsistent")


def assess_fixture(journal, batch_id, snapshot, *, now, quota, attempt_state):
    """Read-only, bound recommendation to consider discovery, never dispatch.

    A probable match does not establish equivalence. Missing price, stock
    or conflicting prices alone cannot be solved by the discovery pilot,
    whose output contains only unreviewed references, not verified prices.
    """
    _quota(quota,attempt_state)
    projection=project_fixture(journal,batch_id,snapshot,now=now)
    slots=projection["slots"]
    sources_ok=sum(s["state"]=="ok" for s in slots)
    source_refs=sum(bool(s["references"]) for s in slots if s["state"]=="ok")
    references=[r for s in slots for r in s["references"]]
    urls={}
    for ref in references:
        urls.setdefault(ref["url"],[]).append(ref)
    prices=[r["price_minor"] for r in references
            if r["currency"]=="COP" and r["price_minor"] is not None]
    # Integer comparison: 50% spread relative to minimum, not an estimate
    # of market value or evidence that listings describe the same product.
    wide=bool(len(prices)>1 and max(prices)*PRICE_RATIO_DENOMINATOR
              >=min(prices)*PRICE_RATIO_NUMERATOR)
    conflicting=any(len({r["price_minor"] for r in refs
                         if r["currency"]=="COP" and r["price_minor"] is not None})>1
                    or len({r["available"] for r in refs if r["available"] is not None})>1
                    for refs in urls.values())
    reasons=[]
    if sources_ok != len(slots):
        reasons.append("source-incomplete")
    if sources_ok < MIN_OK_SOURCES:
        reasons.append("insufficient-successful-sources")
    if source_refs < MIN_OK_SOURCES:
        reasons.append("insufficient-reference-sources")
    if not references:
        reasons.append("no-probable-references")
    if references and any(r["currency"]!="COP" or r["price_minor"] is None for r in references):
        reasons.append("price-information-incomplete")
    if references and any(r["available"] is None for r in references):
        reasons.append("availability-information-incomplete")
    if wide:
        reasons.append("wide-reported-price-spread")
    if conflicting:
        reasons.append("same-url-discrepancy")
    if attempt_state is not None:
        reasons.append("pilot-attempt-exists")
    if quota["remaining"]==0:
        reasons.append("pilot-quota-exhausted")

    # Source failures cannot be bypassed through AI. Additional coverage
    # also needs its own source approval; this state is not a retry command.
    if sources_ok != len(slots):
        decision="hold-source-review"
    elif sources_ok < MIN_OK_SOURCES:
        decision="review-deterministic-coverage"
    elif conflicting or wide:
        decision="review-reference-discrepancy"
    elif source_refs >= MIN_OK_SOURCES:
        decision="review-existing-references"
    elif attempt_state is not None or quota["remaining"]==0:
        decision="hold-pilot-unavailable"
    else:
        decision="consider-discovery-review"
    return {"schema":"bakata-fixture-market-escalation-v1","policy":POLICY,
            "batch_id":batch_id,"binding":{k:projection["binding"][k] for k in BINDING},
            "checked_at":now,"decision":decision,"reasons":reasons,
            "counts":{"planned_sources":len(slots),"successful_sources":sources_ok,
                      "sources_with_probable_references":source_refs,
                      "probable_references":len(references),"distinct_urls":len(urls),
                      "reported_cop_prices":len(prices)},
            "pilot":{"attempt_state":attempt_state,"remaining_observed":quota["remaining"],
                     "reservation_made":False},
            "fixture_only":True,"provider_called":False,"model_called":False,
            "coverage_verified":False,"equivalence_verified":False,"demand_verified":False,
            "commercial_authorized":False,"dispatch_authorized":False,
            "spend_authorized":False,"persistence_authorized":False}
