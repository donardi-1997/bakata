"""Reviewed international ad persistence + Colombian competition, offline only."""
from dataclasses import dataclass
from .demand_trends import day, fields, integer
from .references import ref

MARKETS = ("US", "ES", "MX", "BR", "GB", "DE", "CL", "CO")
SCHEMA = "bakata-international-ad-signal-v1"


@dataclass(frozen=True)
class Policy:
    min_age_days: int = 90
    min_foreign_markets: int = 2
    min_foreign_advertisers: int = 2
    max_local_advertisers: int = 3
    max_local_sellers: int = 5
    max_evidence_age_days: int = 7
    min_local_queries: int = 3

    def __post_init__(self):
        for key, lo, hi in (
            ("min_age_days", 30, 365), ("min_foreign_markets", 1, 7),
            ("min_foreign_advertisers", 1, 100), ("max_local_advertisers", 0, 100),
            ("max_local_sellers", 0, 100), ("max_evidence_age_days", 1, 30),
            ("min_local_queries", 2, 10),
        ):
            integer(getattr(self, key), lo, hi)


def reviewed_refs(items, cap):
    if not isinstance(items, list) or len(items) > cap:
        raise ValueError("Bounded reviewed references required")
    values = [ref(x) for x in items]
    if len(set(values)) != len(values):
        raise ValueError("Duplicate reviewed reference")
    return values


def report(data, policy=Policy()):
    fields(data, ("product_ref", "as_of", "markets", "local_sellers"))
    if type(policy) is not Policy:
        raise ValueError("Versioned policy required")
    product = ref(data["product_ref"])
    now = day(data["as_of"])
    raw = data["markets"]
    if not isinstance(raw, list) or len(raw) > len(MARKETS):
        raise ValueError("Bounded markets required")
    markets = {}
    ads_seen = {}
    foreign_groups = set()
    persistent_markets = []
    for sample in raw:
        fields(sample, ("country", "observed_on", "status", "query_refs", "evidence_ref", "ads"))
        country = sample["country"]
        if country not in MARKETS or country in markets:
            raise ValueError("Unknown or repeated market")
        age = (now - day(sample["observed_on"])).days
        if age < 0:
            raise ValueError("Future sample")
        queries = reviewed_refs(sample["query_refs"], 10)
        ref(sample["evidence_ref"])
        status = sample["status"]
        if status not in ("reviewed", "partial", "unavailable"):
            raise ValueError("Sample status")
        ads = sample["ads"]
        if not isinstance(ads, list) or len(ads) > 100 or (status == "unavailable" and ads):
            raise ValueError("Ad sample")
        if status == "reviewed" and not queries:
            raise ValueError("Reviewed sample requires queries")
        seen = set()
        active = set()
        persistent = set()
        oldest = None
        for ad in ads:
            fields(ad, ("ad_ref", "advertiser_group_ref", "started_on", "active", "match_reviewed", "evidence_ref"))
            ad_id = ref(ad["ad_ref"])
            group = ref(ad["advertiser_group_ref"])
            ref(ad["evidence_ref"])
            if ad_id in seen or (ad_id in ads_seen and ads_seen[ad_id] != group):
                raise ValueError("Duplicate or conflicting ad")
            seen.add(ad_id)
            ads_seen[ad_id] = group
            if type(ad["active"]) is not bool or type(ad["match_reviewed"]) is not bool:
                raise ValueError("Explicit review required")
            # Date since first reported start, not proof of uninterrupted delivery.
            duration = (day(sample["observed_on"]) - day(ad["started_on"])).days
            if duration < 0:
                raise ValueError("Future ad start")
            if ad["active"] and ad["match_reviewed"]:
                active.add(group)
                oldest = duration if oldest is None else max(oldest, duration)
                if duration >= policy.min_age_days:
                    persistent.add(group)
        fresh = age <= policy.max_evidence_age_days
        usable = fresh and status == "reviewed"
        markets[country] = {
            "sample_status": status, "fresh": fresh, "reviewed_queries": len(queries),
            "active_advertisers_observed": len(active) if status != "unavailable" else None,
            "persistent_advertisers_observed": len(persistent) if status != "unavailable" else None,
            "oldest_active_start_days": oldest, "evidence_ref": sample["evidence_ref"],
        }
        if country != "CO" and usable and persistent:
            persistent_markets.append(country)
            foreign_groups.update(persistent)
    local = markets.get("CO")
    local_ads = None
    if local and local["fresh"] and local["sample_status"] == "reviewed" and local["reviewed_queries"] >= policy.min_local_queries:
        local_ads = local["active_advertisers_observed"]

    seller_count = None
    seller_sample = data["local_sellers"]
    if seller_sample is not None:
        fields(seller_sample, ("observed_on", "status", "source_refs", "seller_refs", "evidence_ref"))
        age = (now - day(seller_sample["observed_on"])).days
        if age < 0:
            raise ValueError("Future seller sample")
        sources = reviewed_refs(seller_sample["source_refs"], 10)
        sellers = reviewed_refs(seller_sample["seller_refs"], 100)
        ref(seller_sample["evidence_ref"])
        if seller_sample["status"] not in ("reviewed", "partial", "unavailable") or (seller_sample["status"] == "unavailable" and sellers):
            raise ValueError("Seller sample status")
        if age <= policy.max_evidence_age_days and seller_sample["status"] == "reviewed" and len(sources) >= 2:
            seller_count = len(sellers)

    persistence = len(persistent_markets) >= policy.min_foreign_markets and len(foreign_groups) >= policy.min_foreign_advertisers
    local_signal = "insufficient-evidence"
    if (local_ads is not None and local_ads > policy.max_local_advertisers) or (seller_count is not None and seller_count > policy.max_local_sellers):
        local_signal = "above-sample-threshold"
    elif local_ads is not None and seller_count is not None:
        local_signal = "low-observed-competition"
    state = "needs-evidence"
    if local_signal == "above-sample-threshold":
        state = "review-local-competition"
    elif persistence and local_signal == "low-observed-competition":
        state = "priority-for-research"
    return {
        "schema": SCHEMA, "product_ref": product, "as_of": data["as_of"], "state": state,
        "markets": markets, "persistent_foreign_markets": sorted(persistent_markets),
        "persistent_foreign_advertiser_groups": len(foreign_groups),
        "foreign_persistence_signal": persistence, "local_signal": local_signal,
        "local_active_advertisers_observed": local_ads, "local_sellers_observed": seller_count,
        "policy": vars(policy), "sales_verified": False, "profit_verified": False,
        "continuous_delivery_verified": False, "coverage_verified": False,
        "advertiser_independence_verified": False, "saturation_verified": False,
        "commercial_authorized": False, "dispatch_authorized": False,
    }
