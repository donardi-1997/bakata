"""BIF-07A: bounded multi-page synthetic funnel, no scheduler or writes."""
from dataclasses import asdict, dataclass, replace

from .bif_catalog import Candidate, snapshot_pages
from .bif_filter import FilterPolicy, FilterResult, screen_rows
from .bif_market import FixtureSearch, research, _digest
from .bif_economics import FixtureCosts, evaluate_page
from .research_receipts import timestamp


@dataclass(frozen=True, slots=True)
class FunnelPlan:
    as_of: int
    policy: FilterPolicy
    page_size: int
    max_pages: int
    history_head: tuple | None
    pages: tuple[tuple[Candidate, ...], ...]
    truncated: bool
    filters: tuple[FilterResult, ...]
    shortlist: tuple[str, ...]

    @property
    def digest(self):
        return _digest(asdict(self))


def _allocate(*, now, policy, page_size, max_pages, history_head, pages, truncated):
    timestamp(now)
    if type(policy) is not FilterPolicy:
        raise ValueError("Versioned filter policy required")
    if (type(page_size) is not int or not 1 <= page_size <= 100
            or type(max_pages) is not int or not 1 <= max_pages <= 10
            or type(truncated) is not bool or type(pages) is not tuple
            or len(pages) > max_pages):
        raise ValueError("Invalid plan bounds")
    for index, page in enumerate(pages):
        if (type(page) is not tuple or not 1 <= len(page) <= page_size
                or (index < len(pages)-1 and len(page) != page_size)
                or any(type(row) is not Candidate for row in page)):
            raise ValueError("Invalid candidate page")
    if truncated and (len(pages) != max_pages or len(pages[-1]) != page_size):
        raise ValueError("Invalid truncation boundary")
    by_id = {row.candidate_id: row for page in pages for row in page}
    if len(by_id) != sum(map(len, pages)):
        raise ValueError("Duplicate candidate across pages")
    local = tuple(screen_rows(page, now=now, policy=policy,
                             limit=page_size, offset=index*page_size)
                  for index, page in enumerate(pages))
    # Top K of each page suffices to compute top K of the scanned union.
    pool = [by_id[ident] for result in local for ident in result.shortlist]
    ordered = sorted(pool, key=lambda row: (-row.stock_reported, -row.last_seen,
                                           int(row.external_id)))
    shortlist = tuple(row.candidate_id for row in ordered[:policy.shortlist_limit])
    selected = set(shortlist)
    filters = []
    for result in local:
        decisions = tuple(
            replace(d, state="watch", reasons=("global-research-budget-deferred",))
            if d.state == "shortlisted" and d.candidate_id not in selected else d
            for d in result.decisions)
        filters.append(replace(result, decisions=decisions,
                               shortlist=tuple(i for i in result.shortlist if i in selected)))
    return FunnelPlan(now, policy, page_size, max_pages, history_head, pages,
                      truncated, tuple(filters), shortlist)


def plan(history, *, now, policy=None, page_size=100, max_pages=10):
    """Freeze a bounded local history read, then release the database."""
    policy = FilterPolicy() if policy is None else policy
    if type(policy) is not FilterPolicy:
        raise ValueError("Versioned filter policy required")
    head, pages, truncated = snapshot_pages(history, now=now, page_size=page_size,
                                            max_pages=max_pages)
    return _allocate(now=now, policy=policy, page_size=page_size,
                     max_pages=max_pages, history_head=head, pages=pages, truncated=truncated)


def _check(plan):
    if type(plan) is not FunnelPlan:
        raise ValueError("Funnel plan required")
    if plan != _allocate(now=plan.as_of, policy=plan.policy, page_size=plan.page_size,
                         max_pages=plan.max_pages, history_head=plan.history_head,
                         pages=plan.pages, truncated=plan.truncated):
        raise ValueError("Plan allocation mismatch")


def _index(items, cls, shortlist):
    if (type(items) is not tuple or len(items) > len(shortlist)
            or any(type(item) is not cls for item in items)):
        raise ValueError("Bounded typed inputs required")
    result = {item.candidate_id: item for item in items}
    if len(result) != len(items) or set(result) - set(shortlist):
        raise ValueError("Duplicate or out-of-scope input")
    return result


def research_plan(frozen, searches=()):
    """Return per-page reports in memory for binding explicit fixture costs."""
    _check(frozen)
    inputs = _index(searches, FixtureSearch, frozen.shortlist)
    return tuple(research(result, page, tuple(inputs[i] for i in result.shortlist
                                              if i in inputs))
                 for page, result in zip(frozen.pages, frozen.filters))


def execute(frozen, searches=(), costs=()):
    """Evaluate only the globally allocated candidates; replay is deterministic.

    Frozen local snapshot is intentionally historical, not live evidence.
    Costs are validated against each page report by BIF-06A.
    """
    _check(frozen)
    searches_by_id = _index(searches, FixtureSearch, frozen.shortlist)
    costs_by_id = _index(costs, FixtureCosts, frozen.shortlist)
    economics = []
    page_refs = []
    counts = {key: 0 for key in ("blocked", "review", "excluded", "watch", "shortlisted")}
    for page, result in zip(frozen.pages, frozen.filters):
        s = tuple(searches_by_id[i] for i in result.shortlist if i in searches_by_id)
        c = tuple(costs_by_id[i] for i in result.shortlist if i in costs_by_id)
        report = evaluate_page(result, page, s, c)
        economics.extend(report["results"])
        for key, number in result.summary()["counts"].items():
            counts[key] += number
        page_refs.append(dict(offset=result.offset, input_digest=result.input_digest,
                              filter_digest=_digest(asdict(result)),
                              market_digest=report["market_digest"],
                              economics_digest=report["report_digest"]))
    by_id = {row["candidate_id"]: row for row in economics}
    report = dict(schema="bakata-bif-funnel-v1", mode="synthetic",
                  as_of=frozen.as_of, plan_digest=frozen.digest,
                  policy_digest=frozen.policy.digest,
                  pages=page_refs, scanned=sum(counts.values()), counts=counts,
                  shortlist=list(frozen.shortlist),
                  research_budget=frozen.policy.shortlist_limit,
                  results=[by_id[i] for i in frozen.shortlist],
                  truncated=frozen.truncated, scope="bounded-local-snapshot",
                  coverage_verified=False, commercial_authorized=False,
                  provider_queries=0)
    return dict(report, report_digest=_digest(report))
