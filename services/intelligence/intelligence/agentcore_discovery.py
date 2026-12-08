"""One-request AgentCore web discovery for a validated observed candidate.

Not a queue consumer or an evidence writer. Search output is transient and
unverified. No credentials, SDK creation, retries, scraping or price extraction.
"""
from __future__ import annotations

import re
from urllib.parse import urlsplit
from .observed_market import validate
from .market_matching import normalize, tokens, match, PROBABLE, same_measure_dimensions
from .market_sources import SOURCES, BLOCKED

REGION = "us-east-1"
TOOL = "web-search.v1"
MAX_RESULTS = 3
# Include related blocked domains as well as the exact registered hosts.
EXCLUDED = tuple(sorted({s.host.removeprefix("www.") for s in SOURCES if s.status == BLOCKED}
                        | {"mercadolibre.com.co", "olimpica.com", "exito.com", "apify.com"}))


def _excluded(host):
    return any(host == h or host.endswith("." + h) for h in EXCLUDED)


# Exact alias for the pilot's ambiguous label, based on the operator-entered
# comparable title. Search hypothesis only, not a supplier attribute or match.
ALIASES = {"limpia vaso": "cepillo limpia vasos con ventosa"}
PRODUCT_PATH = re.compile(r"/(?:product|products|producto|productos|p|item)/[^/]+|/p/?$", re.I)
CATEGORY_PATH = re.compile(r"/(?:category|categories|categoria|categorias|collections|retail|search|busca|scraper|scrapers)(?:/|$)", re.I)
LOCAL_HOSTS = frozenset(s.host for s in SOURCES if s.status != BLOCKED)

def plan_query(title):
    name = normalize(title)
    candidate = ALIASES.get(name, name)
    # Unlike matching tokens, retain measurements (e.g. 500 ml) for retrieval.
    words = candidate.split()[:16]
    if not words or not tokens(candidate):
        raise ValueError("empty product query")
    return (" ".join(words) + " precio Colombia COP")[:200], candidate, name in ALIASES

def relevant(title, host, path, candidate, alias):
    if not (host.endswith(".co") or host in LOCAL_HOSTS):
        return False
    if CATEGORY_PATH.search(path) or not PRODUCT_PATH.search(path):
        return False
    if not same_measure_dimensions(candidate, title):
        return False
    if alias:
        # Defining characteristics must all appear in the result title.
        words = set(tokens(title))
        return ("cepillo" in words and "ventosa" in words
                and bool(words & {"vaso","vasos","copa","copas"}))
    return match(candidate, title).state == PROBABLE

def discover(snapshot, *, now, invoke, enabled=False, planner=None, planner_strategy="grounded-choice-v1"):
    """Perform at most one search with an injected, authorized SDK operation.

    Caller must enforce single-use invocation, quota and no SDK retries.
    The flag is an explicit pilot gate, not an IAM or commercial authorization.
    Never persist or log raw search content. Returned citations accompany any
    transient review. No search snippet is accepted as a supplier quotation.
    """
    if enabled is not True:
        raise ValueError("pilot disabled")
    row = validate(snapshot, now)
    if planner_strategy not in ("grounded-choice-v1", "grounded-deterministic-v1") or (planner is None and planner_strategy != "grounded-choice-v1"):
        raise ValueError("invalid planner strategy")
    if planner is None:
        query, candidate, alias = plan_query(row["title"])
        strategy = "deterministic-v2"
    else:
        from .grounded_query import verify_plan
        plan = verify_plan(snapshot, planner(snapshot, now), now=now)
        candidate = plan["candidate"]
        query = candidate + " precio Colombia COP"
        # Grounded search may change the phrase, never the product identity or relevance gate.
        _, _, alias = plan_query(row["title"])
        strategy = planner_strategy
    result = invoke(webSearchId=TOOL, searchQuery=query, maxResults=MAX_RESULTS,
                    filters={"domainFilter": {"exclude": list(EXCLUDED)}})
    if type(result) is not dict or type(result.get("results")) is not list or len(result["results"]) > MAX_RESULTS:
        raise ValueError("invalid search response")
    refs, seen = [], set()
    for item in result["results"]:
        if type(item) is not dict or not isinstance(item.get("url"), str):
            continue
        url = item["url"]
        if len(url) > 2048 or any(ord(c) < 33 or ord(c) == 127 for c in url):
            continue
        try:
            p = urlsplit(url)
            if (p.scheme != "https" or not p.hostname or p.username or p.password or p.port is not None
                    or p.query or p.fragment or _excluded(p.hostname)
                    or not re.fullmatch(r"(?:[a-z0-9-]+\.)+[a-z]{2,63}", p.hostname)):
                continue
        except ValueError:
            continue
        if url in seen:
            continue
        seen.add(url)
        title = item.get("title")
        if not isinstance(title, str) or len(title) > 600:
            continue
        title = " ".join(title.split())
        if not title or not relevant(title, p.hostname, p.path, row["title"], alias):
            continue
        # Do not copy snippets, prices or raw responses to the projection.
        refs.append({"title": title, "url": url, "equivalence": "unreviewed",
                     "price_cop": None, "availability": None})
    return {"schema": "bakata-agentcore-discovery-review-v1",
            "request_id": snapshot["request_id"],
            "observation_digest": snapshot["observation_digest"],
            "searched_at": now, "provider": "aws-agentcore-web-search",
            "quality_gate": "product-reference-v2", "query_strategy": strategy,
            "references": refs, "returned_count": len(result["results"]),
            "coverage_verified": False, "commercial_authorized": False,
            "persistence_authorized": False, "demand": None}
