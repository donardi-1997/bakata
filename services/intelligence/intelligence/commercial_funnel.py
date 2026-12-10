"""One bounded commercial-funnel evaluation over the persistent Dropi bridge.

Orchestrates existing deterministic stages: catalog quality, BIF screening,
the versioned recommendation policy and an explainable merged ranking. It
never authorizes a sale, publishes a product or contacts the provider.
"""
import argparse
import fcntl
import json
import os
from pathlib import Path
import secrets
import time

from . import catalog_quality
from .bif_filter import FilterPolicy, screen_bridge
from .market_dropi import catalog_candidates
from .recommendation_policy import (DEFAULT_POLICY, digest, from_bridge,
                                    policy as check_policy)

SCHEMA = "bakata-commercial-funnel-v1"
NAME = "commercial-funnel.json"
MAX_BYTES = 256*1024
MAX_CANDIDATES = 20
STATE_ORDER = {"ranked": 0, "uncertain": 1, "blocked": 2}
VIEW_FIELDS = ("schema", "as_of", "store_id", "quality", "screening", "policy",
               "candidates", "selection_ready", "coverage_verified",
               "commercial_authorized", "provider_queries")


def evaluate(path, store, *, now, inputs=None, limit=60, offset=0):
    """Merge stages by stable product reference; mismatched inventories fail."""
    if type(now) is not int or not 0 < now < 4102444800:
        raise ValueError("Explicit UTC epoch required")
    reviewed = check_policy(DEFAULT_POLICY)
    market = catalog_candidates(Path(path), store, limit=limit, offset=offset)
    quality = catalog_quality.report(market, now=now)
    screening = screen_bridge(path, store, now=now, policy=FilterPolicy(),
                              limit=limit, offset=offset)
    decisions = {decision.candidate_id: decision for decision in screening.decisions}
    results = from_bridge(path, store, now=now, inputs=inputs, limit=limit, offset=offset)
    by_ref = {result["product_ref"]: result for result in results}
    if len(decisions) != len(market) or len(by_ref) != len(market):
        raise ValueError("Stage inventory mismatch")
    candidates = []
    for row in market:
        reference = row["id"]
        decision, result = decisions.get(reference), by_ref.get(reference)
        if decision is None or result is None:
            raise ValueError("Stage inventory mismatch")
        candidates.append({
            "product_ref": reference, "title": row["name"], "category": row["category"],
            "stock_reported": row["supplier_stock_reported"],
            "base_price_reported": row["supplier_base_price_reported"],
            "screening_state": decision.state,
            "screening_reasons": list(decision.reasons),
            "policy_state": result["state"], "policy_band": result["band"],
            "policy_total": result["total"],
            "margin_bps": result["economics"].get("margin_bps"),
            "max_cpa_minor": result["economics"].get("max_cpa_minor"),
            "break_even_price_minor": result["economics"].get("break_even_price_minor"),
            "blockers": result["blockers"], "missing": result["missing"],
        })
    candidates.sort(key=lambda item: (STATE_ORDER[item["policy_state"]],
                                      -(item["policy_total"] or 0), item["product_ref"]))
    states = {name: sum(1 for item in candidates if item["policy_state"] == name)
              for name in STATE_ORDER}
    bands = {band["label"]: sum(1 for item in candidates if item["policy_band"] == band["label"])
             for band in reviewed["bands"]}
    bands["unclassified"] = sum(1 for item in candidates if item["policy_band"] is None)
    return {
        "schema": SCHEMA, "as_of": now, "store_id": store,
        "quality": {key: quality[key] for key in
                    ("identities", "stock", "missing", "unresolved_type",
                     "distinct_categories", "stale", "future", "source_digest")},
        "screening": screening.summary(),
        "policy": {"version": results[0]["policy_version"] if results else reviewed["version"],
                   "sha256": results[0]["policy_sha256"] if results else digest(reviewed),
                   "counts": {"states": states, "bands": bands}},
        "candidates": candidates[:MAX_CANDIDATES],
        "selection_ready": sum(1 for item in candidates if item["policy_band"] in
                               ("priority-candidate", "validation-candidate")),
        "coverage_verified": False, "commercial_authorized": False,
        "provider_queries": 0,
    }


SHORTLIST_SCHEMA = "bakata-commercial-shortlist-v1"
QUEUE_SCHEMA = "bakata-commercial-evaluation-queue-v1"
QUEUE_MAX = 30


def evaluation_queue(path, store, *, now, inputs=None, limit=60, offset=0):
    """Objective enrichment order; not a recommendation or profitability rank."""
    if type(now) is not int or not 0 < now < 4102444800:
        raise ValueError("Explicit UTC epoch required")
    market = catalog_candidates(Path(path), store, limit=limit, offset=offset)
    results = {result["product_ref"]: result for result in
               from_bridge(path, store, now=now, inputs=inputs, limit=limit, offset=offset)}
    items = []
    for row in market:
        fields = {"stock": row["supplier_stock_reported"] is not None,
                  "category": row["category"] not in (None, ""),
                  "base_price": row["supplier_base_price_reported"] is not None,
                  "suggested_price": row["supplier_suggested_price_reported"] is not None,
                  "sku": row["supplier_sku"] != "",
                  "warehouse": row["supplier_warehouse"] != "",
                  "simple_type": row["supplier_type"] == "simple"}
        result = results.get(row["id"])
        if result is None:
            raise ValueError("Stage inventory mismatch")
        items.append({"product_ref": row["id"], "title": row["name"],
                      "category": row["category"],
                      "completeness": sum(fields.values()),
                      "missing_catalog_fields": sorted(name for name, ok in fields.items() if not ok),
                      "policy_state": result["state"], "blockers": result["blockers"]})
    items.sort(key=lambda item: (-item["completeness"], item["product_ref"]))
    return {"schema": QUEUE_SCHEMA, "as_of": now, "store_id": store,
            "evaluated": len(items), "returned": min(len(items), QUEUE_MAX),
            "items": items[:QUEUE_MAX],
            "with_sufficient_evidence": sum(1 for item in items
                                           if item["policy_state"] == "ranked"),
            "ordered_by": "catalog-completeness-then-reference",
            "coverage_verified": False, "commercial_authorized": False,
            "provider_queries": 0}


def shortlist(path, store, *, now, inputs=None, limit=60, offset=0):
    """Explainable readiness list; empty means abstention, not coverage."""
    if type(now) is not int or not 0 < now < 4102444800:
        raise ValueError("Explicit UTC epoch required")
    results = from_bridge(path, store, now=now, inputs=inputs, limit=limit, offset=offset)
    ready = [{"product_ref": result["product_ref"], "policy_band": result["band"],
              "policy_total": result["total"],
              "margin_bps": result["economics"].get("margin_bps"),
              "max_cpa_minor": result["economics"].get("max_cpa_minor"),
              "break_even_price_minor": result["economics"].get("break_even_price_minor"),
              "sensitivity": result["sensitivity"], "blockers": result["blockers"]}
             for result in results
             if result["band"] in ("priority-candidate", "validation-candidate")]
    ready.sort(key=lambda item: (-(item["policy_total"] or 0), item["product_ref"]))
    return {"schema": SHORTLIST_SCHEMA, "as_of": now, "store_id": store,
            "evaluated": len(results), "ready_count": len(ready),
            "ready": ready[:MAX_CANDIDATES], "truncated": len(ready) > MAX_CANDIDATES,
            "blocked_reasons": sorted({blocker for result in results
                                       for blocker in result["blockers"]}),
            "coverage_verified": False, "commercial_authorized": False,
            "provider_queries": 0}


def snapshot(view, *, now):
    """Revalidate the bounded published shape without recomputing stages."""
    if (not isinstance(view, dict) or set(view) != set(VIEW_FIELDS)
            or view.get("schema") != SCHEMA or view.get("as_of") != now
            or type(view.get("as_of")) is not int
            or not isinstance(view.get("store_id"), str)
            or not isinstance(view.get("quality"), dict)
            or not isinstance(view.get("quality", {}).get("source_digest"), str)
            or not isinstance(view.get("screening"), dict)
            or not isinstance(view.get("policy"), dict)
            or not isinstance(view.get("candidates"), list)
            or len(view["candidates"]) > MAX_CANDIDATES
            or type(view.get("selection_ready")) is not int or view["selection_ready"] < 0
            or view.get("coverage_verified") is not False
            or view.get("commercial_authorized") is not False
            or view.get("provider_queries") != 0):
        raise ValueError("Invalid commercial funnel view")
    return view


def publish(view, directory, *, now):
    """Atomic private publication; never rolls back or swaps catalog scope."""
    view = snapshot(view, now=now)
    raw = json.dumps(view, sort_keys=True, separators=(",", ":")).encode()
    if not 0 < len(raw) <= MAX_BYTES:
        raise ValueError("Funnel view size exceeded")
    directory = Path(directory)
    if not directory.is_absolute():
        raise ValueError("Absolute private view directory required")
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    lock = tmp = None
    try:
        info = os.fstat(fd)
        if info.st_uid != os.geteuid() or info.st_mode & 0o027:
            raise ValueError("Unsafe funnel view directory")
        lock = os.open(".publish.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK,
                       0o600, dir_fd=fd)
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            prior = os.open(NAME, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        except FileNotFoundError:
            prior = None
        if prior is not None:
            with os.fdopen(prior, "rb") as stream:
                size = os.fstat(stream.fileno()).st_size
                if not 0 < size <= MAX_BYTES:
                    raise ValueError("Invalid previous funnel view")
                old = json.loads(stream.read(MAX_BYTES+1))
            if (old.get("schema") != SCHEMA or old["as_of"] > now
                    or (old["as_of"] == now
                        and old["quality"]["source_digest"] != view["quality"]["source_digest"])):
                raise ValueError("Funnel view would roll back or change scope")
        tmp = ".funnel-" + secrets.token_hex(16)
        out = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
        with os.fdopen(out, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fchmod(stream.fileno(), 0o640)
            os.fsync(stream.fileno())
        os.replace(tmp, NAME, src_dir_fd=fd, dst_dir_fd=fd)
        tmp = None
        os.fsync(fd)
        return {"status": "published", "as_of": now,
                "source_digest": view["quality"]["source_digest"]}
    finally:
        if tmp is not None:
            try:
                os.unlink(tmp, dir_fd=fd)
            except FileNotFoundError:
                pass
        if lock is not None:
            os.close(lock)
        os.close(fd)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bridge", required=True, type=Path)
    parser.add_argument("--store", required=True)
    parser.add_argument("--inputs", type=Path)
    parser.add_argument("--limit", type=int, default=60)
    parser.add_argument("--offset", type=int, default=0)
    args = parser.parse_args()
    os.umask(0o077)
    inputs = None
    if args.inputs is not None:
        inputs = json.loads(args.inputs.read_text(encoding="utf-8"))
    view = evaluate(args.bridge, args.store, now=int(time.time()), inputs=inputs,
                    limit=args.limit, offset=args.offset)
    print(json.dumps({key: view[key] for key in
                      ("schema", "as_of", "store_id", "policy", "selection_ready",
                       "coverage_verified", "commercial_authorized", "provider_queries")},
                     sort_keys=True))


if __name__ == "__main__":
    main()
