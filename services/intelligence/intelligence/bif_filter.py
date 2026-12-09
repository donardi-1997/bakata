"""BIF-04A: deterministic research triage, synthetic only.

A research shortlist is neither commercial scoring nor approval. Scope is
one explicitly bounded candidate page; never claim whole-catalog coverage.
"""
from dataclasses import asdict, dataclass
import hashlib
import re
import unicodedata

from .bif_catalog import bridge_candidates, candidates
from .storage import encode

POLICY_VERSION = "bif-filter-v1"
BLOCK_FLAGS = frozenset(("future-observation", "stale-observation",
                         "not-in-latest-round", "not-observed"))
REVIEW_FLAGS = frozenset(("variant-unresolved", "stock-unknown", "category-missing"))
KNOWN_FLAGS = BLOCK_FLAGS | REVIEW_FLAGS | frozenset((
    "stock-reported-zero", "base-price-unknown", "currency-unverified",
    "acquisition-cost-unknown"))
STATES = frozenset(("shortlisted", "eligible", "watch", "review", "excluded", "blocked"))


def category_key(value):
    if not isinstance(value, str) or not 1 <= len(value) <= 100:
        raise ValueError("Invalid category label")
    key = " ".join(unicodedata.normalize("NFKC", value).casefold().split())
    if not key or len(key) > 100 or any(unicodedata.category(c).startswith("C") for c in key):
        raise ValueError("Invalid category label")
    return key


@dataclass(frozen=True, slots=True)
class FilterPolicy:
    min_stock: int = 5
    shortlist_limit: int = 20
    review_categories: tuple[str, ...] = ()
    excluded_categories: tuple[str, ...] = ()

    def __post_init__(self):
        if type(self.min_stock) is not int or not 1 <= self.min_stock <= 1000000:
            raise ValueError("Invalid minimum reported stock")
        if type(self.shortlist_limit) is not int or not 1 <= self.shortlist_limit <= 20:
            raise ValueError("Invalid research budget")
        for name in ("review_categories", "excluded_categories"):
            values = getattr(self, name)
            if type(values) is not tuple or len(values) > 100:
                raise ValueError("Bounded category policy required")
            keys = tuple(sorted(category_key(v) for v in values))
            if len(set(keys)) != len(keys):
                raise ValueError("Duplicate policy category")
            object.__setattr__(self, name, keys)
        if set(self.review_categories) & set(self.excluded_categories):
            raise ValueError("Conflicting category policy")

    @property
    def digest(self):
        return hashlib.sha256(encode([POLICY_VERSION, asdict(self)]).encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class Decision:
    candidate_id: str
    state: str
    reasons: tuple[str, ...]
    evidence_flags: tuple[str, ...]
    source_digest: str
    page_sha256: str
    stock_reported: int | None


@dataclass(frozen=True, slots=True)
class FilterResult:
    as_of: int
    policy_digest: str
    input_digest: str
    offset: int
    limit: int
    decisions: tuple[Decision, ...]
    shortlist: tuple[str, ...]
    mode: str = "synthetic"

    def ranking(self):
        """Deterministic explainable order; not a profitability score."""
        order = {"shortlisted": 0, "eligible": 1, "watch": 2, "review": 3,
                 "excluded": 4, "blocked": 5}
        return tuple(sorted(self.decisions, key=lambda d: (
            order[d.state], -(d.stock_reported or 0), d.candidate_id)))

    def summary(self):
        counts = {k: 0 for k in ("blocked", "review", "excluded", "watch", "shortlisted")}
        for decision in self.decisions:
            counts[decision.state] += 1
        return dict(schema="bakata-bif-filter-v1", mode=self.mode,
                    as_of=self.as_of, policy_version=POLICY_VERSION,
                    policy_digest=self.policy_digest, input_digest=self.input_digest,
                    offset=self.offset, limit=self.limit,
                    evaluated=len(self.decisions), counts=counts,
                    shortlist=list(self.shortlist), coverage_verified=False,
                    scope="candidate-page", commercial_authorized=False,
                    provider_queries=0)


def screen(history, *, now, policy=None, limit=100, offset=0):
    """Triage a bounded history page at one as_of; no I/O beyond SQLite read.

    Order: bad/obsolete evidence, policy exclusion, data/risk review, stock,
    then deterministic research allocation. Unknown costs/currency remain
    flags; they do not prevent price research but always prevent sale approval.
    """
    policy = FilterPolicy() if policy is None else policy
    if type(policy) is not FilterPolicy:
        raise ValueError("Versioned filter policy required")
    rows = candidates(history, now=now, limit=limit, offset=offset)
    return screen_rows(rows, now=now, policy=policy, limit=limit, offset=offset)


def screen_bridge(path, store, *, now, policy=None, limit=60, offset=0):
    """Triage one bounded page of the persistent Dropi bridge.

    No network, no commercial writes and no AI. A single page never proves
    whole-catalog coverage.
    """
    policy = FilterPolicy() if policy is None else policy
    rows = bridge_candidates(path, store, now=now, limit=limit, offset=offset)
    return screen_rows(rows, now=now, policy=policy, limit=limit, offset=offset,
                       mode="observed-bridge")


def screen_rows(rows, *, now, policy, limit, offset, mode="synthetic"):
    """Pure page triage for a coordinator holding a consistent snapshot."""
    if type(policy) is not FilterPolicy:
        raise ValueError("Versioned filter policy required")
    if type(rows) is not tuple or len(rows) > limit or not 1 <= limit <= 100:
        raise ValueError("Bounded candidate page required")
    digest = hashlib.sha256(encode([asdict(row) for row in rows]).encode()).hexdigest()
    if len({row.candidate_id for row in rows}) != len(rows):
        raise ValueError("Duplicate candidate identity")
    eligible = []
    prelim = []
    for row in rows:
        flags = set(row.quality_flags)
        keys = {category_key(v) for v in row.categories}
        blocked = flags & BLOCK_FLAGS
        unknown = flags - KNOWN_FLAGS
        reasons = []
        if blocked or unknown:
            state = "blocked"
            reasons = sorted(blocked)
            if unknown:
                reasons.append("unrecognized-quality-flag")
        elif keys & set(policy.excluded_categories):
            state, reasons = "excluded", ["category-excluded-by-policy"]
        else:
            reasons = sorted(flags & REVIEW_FLAGS)
            if keys & set(policy.review_categories):
                reasons.append("category-review-required")
            if reasons:
                state = "review"
            elif row.stock_reported is None:
                state, reasons = "review", ["stock-unknown"]
            elif row.stock_reported < policy.min_stock:
                state, reasons = "watch", ["below-minimum-reported-stock"]
            else:
                state = "eligible"
                eligible.append(row)
        prelim.append((row, state, reasons))
    # Operational ordering only, not demand or profit. Stable tie-break by ID.
    ordered = sorted(eligible, key=lambda r: (-r.stock_reported, -r.last_seen,
                                             int(r.external_id)))
    shortlist = tuple(r.candidate_id for r in ordered[:policy.shortlist_limit])
    selected = set(shortlist)
    decisions = []
    for row, state, reasons in prelim:
        if state == "eligible":
            if row.candidate_id in selected:
                state, reasons = "shortlisted", ["research-budget-selected"]
            else:
                state, reasons = "watch", ["research-budget-deferred"]
        decisions.append(Decision(row.candidate_id, state, tuple(reasons),
                                  row.quality_flags, row.source_digest,
                                  row.page_sha256, row.stock_reported))
    return FilterResult(now, policy.digest, digest, offset, limit,
                        tuple(decisions), shortlist, mode)
