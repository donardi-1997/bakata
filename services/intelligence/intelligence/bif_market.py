"""BIF-05A: bounded, synthetic market research over one BIF-04A page.

No network, filesystem exchange, commercial archive writes or equivalence
approval. Use the existing conservative market matching engine.
"""
from dataclasses import asdict, dataclass
import hashlib
import re

from .bif_catalog import Candidate
from .bif_filter import FilterResult
from .market_matching import match, PROBABLE
from .market_economics import quantiles
from .storage import encode

MAX_LISTINGS = 10


def _digest(value):
    return hashlib.sha256(encode(value).encode()).hexdigest()


def _text(value, limit):
    if (type(value) is not str or not value.strip() or len(value) > limit
            or any(ord(c) < 32 or ord(c) == 127 for c in value)):
        raise ValueError("Invalid fixture text")


@dataclass(frozen=True, slots=True)
class FixtureListing:
    listing_id: str
    title: str
    currency: str | None = None
    price_minor: int | None = None
    available: bool | None = None

    def __post_init__(self):
        if type(self.listing_id) is not str or not re.fullmatch(
                r"fixture:[a-zA-Z0-9_-]{1,64}", self.listing_id):
            raise ValueError("Synthetic listing identity required")
        _text(self.title, 300)
        if self.currency not in (None, "COP"):
            raise ValueError("Unsupported fixture currency")
        if self.price_minor is not None and (type(self.price_minor) is not int
                or not 0 < self.price_minor <= 10**15):
            raise ValueError("Invalid fixture price")
        if self.available is not None and type(self.available) is not bool:
            raise ValueError("Invalid fixture availability")


@dataclass(frozen=True, slots=True)
class FixtureSearch:
    candidate_id: str
    status: str
    listings: tuple[FixtureListing, ...] = ()

    def __post_init__(self):
        _text(self.candidate_id, 100)
        if self.status not in ("ok", "blocked", "error"):
            raise ValueError("Invalid fixture search status")
        if type(self.listings) is not tuple or len(self.listings) > MAX_LISTINGS:
            raise ValueError("Bounded listing tuple required")
        if any(type(row) is not FixtureListing for row in self.listings):
            raise ValueError("Synthetic listings required")
        if len({row.listing_id for row in self.listings}) != len(self.listings):
            raise ValueError("Duplicate listing identity")
        if self.status != "ok" and self.listings:
            raise ValueError("Failed search cannot carry listings")


def research(filter_result, page, searches):
    """Bind a complete candidate page and fixture responses to the shortlist.

    Returns a deterministic, in-memory synthetic report. Missing, failed and
    empty searches are distinct; probable matches never establish equivalence.
    """
    if type(filter_result) is not FilterResult:
        raise ValueError("BIF filter result required")
    if (type(page) is not tuple or len(page) > 100
            or any(type(row) is not Candidate for row in page)):
        raise ValueError("Bounded BIF candidate page required")
    if _digest([asdict(row) for row in page]) != filter_result.input_digest:
        raise ValueError("Candidate page digest mismatch")
    by_id = {row.candidate_id: row for row in page}
    if len(by_id) != len(page):
        raise ValueError("Duplicate candidate")
    decisions = filter_result.decisions
    if tuple(d.candidate_id for d in decisions) != tuple(by_id):
        raise ValueError("Decision page mismatch")
    shortlist = filter_result.shortlist
    if (len(shortlist) > 20 or len(set(shortlist)) != len(shortlist)
            or set(shortlist) != {d.candidate_id for d in decisions
                                  if d.state == "shortlisted"}):
        raise ValueError("Invalid research shortlist")
    for decision in decisions:
        row = by_id[decision.candidate_id]
        if (decision.source_digest != row.source_digest
                or decision.page_sha256 != row.page_sha256
                or decision.stock_reported != row.stock_reported
                or decision.evidence_flags != row.quality_flags):
            raise ValueError("Decision evidence mismatch")
    if (type(searches) is not tuple or len(searches) > len(shortlist)
            or any(type(s) is not FixtureSearch for s in searches)):
        raise ValueError("Bounded fixture search tuple required")
    fixtures = {s.candidate_id: s for s in searches}
    if len(fixtures) != len(searches) or set(fixtures) - set(shortlist):
        raise ValueError("Duplicate or out-of-scope fixture search")

    results = []
    for ident in shortlist:
        row = by_id[ident]
        response = fixtures.get(ident)
        matches, prices = [], []
        status = response.status if response else "missing"
        if response and status == "ok":
            for listing in sorted(response.listings, key=lambda item: item.listing_id):
                decision = match(row.title, listing.title)
                matches.append(dict(listing=asdict(listing), state=decision.state,
                                    reasons=list(decision.reasons)))
                if (decision.state == PROBABLE and listing.available is True
                        and listing.currency == "COP" and listing.price_minor is not None):
                    prices.append(listing.price_minor)
            if not matches:
                status = "empty"
        results.append(dict(candidate_id=ident, source_digest=row.source_digest,
                            page_sha256=row.page_sha256, status=status,
                            fixture_digest=_digest(asdict(response)) if response else None,
                            matches=matches, exploratory_price_minor=quantiles(prices),
                            confirmed_equivalences=0, demand=None,
                            acquisition_cost_minor=None, commercial_authorized=False))
    report = dict(schema="bakata-bif-market-v1", mode="synthetic",
                  as_of=filter_result.as_of, policy_digest=filter_result.policy_digest,
                  input_digest=filter_result.input_digest,
                  filter_digest=_digest(asdict(filter_result)),
                  coverage_verified=False, commercial_authorized=False,
                  provider_queries=0, scope="candidate-page", results=results)
    return dict(report, report_digest=_digest(report))
