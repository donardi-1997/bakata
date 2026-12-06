"""One-request AgentCore web discovery for a validated observed candidate.

Not a queue consumer or an evidence writer. Search output is transient and
unverified. No credentials, SDK creation, retries, scraping or price extraction.
"""
from __future__ import annotations

import re
from urllib.parse import urlsplit
from .observed_market import validate
from .market_matching import tokens
from .market_sources import SOURCES, BLOCKED

REGION = "us-east-1"
TOOL = "web-search.v1"
MAX_RESULTS = 3
# Include related blocked domains as well as the exact registered hosts.
EXCLUDED = tuple(sorted({s.host.removeprefix("www.") for s in SOURCES if s.status == BLOCKED}
                        | {"mercadolibre.com.co", "olimpica.com", "exito.com"}))


def _excluded(host):
    return any(host == h or host.endswith("." + h) for h in EXCLUDED)


def discover(snapshot, *, now, invoke, enabled=False):
    """Perform at most one search with an injected, authorized SDK operation.

    Caller must enforce single-use invocation, quota and no SDK retries.
    The flag is an explicit pilot gate, not an IAM or commercial authorization.
    Never persist or log raw search content. Returned citations accompany any
    transient review. No search snippet is accepted as a supplier quotation.
    """
    if enabled is not True:
        raise ValueError("pilot disabled")
    row = validate(snapshot, now)
    words = tokens(row["title"])[:8]
    if not words:
        raise ValueError("empty product query")
    query = (" ".join(words) + " precio Colombia COP")[:200]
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
        if not title:
            continue
        # Do not copy snippets, prices or raw responses to the projection.
        refs.append({"title": title, "url": url, "equivalence": "unreviewed",
                     "price_cop": None, "availability": None})
    return {"schema": "bakata-agentcore-discovery-review-v1",
            "request_id": snapshot["request_id"],
            "observation_digest": snapshot["observation_digest"],
            "searched_at": now, "provider": "aws-agentcore-web-search",
            "references": refs, "returned_count": len(result["results"]),
            "coverage_verified": False, "commercial_authorized": False,
            "persistence_authorized": False, "demand": None}
