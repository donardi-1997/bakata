"""Run-scoped deterministic market acquisition telemetry; no external writes."""
from __future__ import annotations

from time import monotonic_ns
from urllib.parse import urlsplit

from .store_probe import Blocked, PoliteFetcher


class AcquisitionMetrics:
    """Wrap only existing fetcher.get calls; retain no URLs, bodies or credentials.

    Logical gets differ from budgeted opener attempts: the latter include robots
    but exclude redirects internal to the opener. Neither is a wire-level count.
    """

    def __init__(self, fetcher, *, clock=monotonic_ns):
        self.fetcher = fetcher
        self.clock = clock
        self.started = clock()
        self.hosts = {}
        self.sources = {}
        self.before = fetcher.request_counts() if isinstance(fetcher, PoliteFetcher) else None

    def get(self, url, *args, **kwargs):
        host = urlsplit(url).hostname or "unknown"
        stats = self.hosts.setdefault(host, {
            "logical_gets": 0, "responses": 0, "blocked_exceptions": 0,
            "other_exceptions": 0, "returned_body_bytes": 0, "get_elapsed_ns": 0,
        })
        stats["logical_gets"] += 1
        start = self.clock()
        try:
            response = self.fetcher.get(url, *args, **kwargs)
        except Blocked:
            stats["blocked_exceptions"] += 1
            raise
        except Exception:
            stats["other_exceptions"] += 1
            raise
        else:
            stats["responses"] += 1
            stats["returned_body_bytes"] += len(response.body)
            return response
        finally:
            stats["get_elapsed_ns"] += max(0, self.clock() - start)

    def record_result(self, result):
        stats = self.sources.setdefault(result.source, {
            "operations": 0, "ok": 0, "blocked": 0, "http_error": 0,
            "unparseable": 0, "other": 0, "listing_rows": 0,
            "body_digest_receipts": 0,
        })
        stats["operations"] += 1
        status = result.status if result.status in ("ok", "blocked", "http_error", "unparseable") else "other"
        stats[status] += 1
        stats["listing_rows"] += len(result.listings)
        stats["body_digest_receipts"] += int(result.body_sha256 is not None)

    def summary(self, *, unique_observed):
        attempts = None
        if self.before is not None:
            after = self.fetcher.request_counts()
            if all(after.get(host, 0) >= count for host, count in self.before.items()):
                attempts = {host: count - self.before.get(host, 0) for host, count in sorted(after.items())
                            if count > self.before.get(host, 0)}
        hosts = {host: {**stats, "budgeted_opener_attempts": attempts.get(host, 0) if attempts is not None else None}
                 for host, stats in sorted(self.hosts.items())}
        source_totals = {key: sum(s[key] for s in self.sources.values())
                         for key in ("operations", "ok", "blocked", "http_error", "unparseable",
                                     "other", "listing_rows", "body_digest_receipts")}
        get_totals = {key: sum(h[key] for h in self.hosts.values())
                      for key in ("logical_gets", "responses", "blocked_exceptions",
                                  "other_exceptions", "returned_body_bytes", "get_elapsed_ns")}
        return {
            "schema": "bakata-market-acquisition-metrics-v1",
            "scope": "structured-market-run-and-jsonld-enrichment",
            "elapsed_ns": max(0, self.clock() - self.started),
            "total": {**source_totals, **get_totals, "unique_observed": unique_observed,
                      "budgeted_opener_attempts": sum(attempts.values()) if attempts is not None else None},
            "by_source": {k: dict(v) for k, v in sorted(self.sources.items())},
            "by_host": hosts,
            "model_calls": 0, "model_call_basis": "no-model-in-this-code-path",
            "provider_token_usage": None, "cost": None, "coverage_verified": False,
        }
