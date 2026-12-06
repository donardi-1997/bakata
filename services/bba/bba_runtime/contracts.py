"""Strict BIF/IC contracts and deterministic candidate-to-experiment chain."""
from __future__ import annotations

from dataclasses import asdict
from datetime import datetime, timedelta, timezone
import hashlib
import json
import re

from intelligence.campaign_economics import report as campaign_report
from intelligence.experiment_portfolio import report as portfolio_report
from intelligence.bif_screening import validate_screening

MAX_RUN_BYTES = 128 * 1024
MAX_CANDIDATES = 20
REF_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._:-]{0,127}\Z")
SHA256_RE = re.compile(r"\A[0-9a-f]{64}\Z")
OBSERVED_PAGE_SCHEMA = "bakata-bif-observed-page-v1"
OBSERVED_ROW_KEYS = {
    "candidate_id", "external_id", "title", "sku", "type", "categories",
    "warehouse", "base_price_reported", "suggested_price_reported",
    "price_currency", "stock_reported", "captured_at", "first_seen",
    "last_seen", "observation_count", "source_digest", "page_sha256",
    "receipt_ref", "quality_flags", "screening",
}
OBSERVED_SCREENING_KEYS = {
    "status", "score_bps", "coverage_pct", "missing_fields", "blockers",
    "eligible_for_test", "commercial_authorized",
}
BIF_FILTER_KEYS = {
    "schema", "mode", "as_of", "policy_version", "policy_digest", "input_digest",
    "offset", "limit", "evaluated", "counts", "shortlist", "coverage_verified",
    "scope", "commercial_authorized", "provider_queries",
}
CANDIDATE_KEYS_V1 = {
    "candidate_id", "portfolio_ref", "title", "source_digest", "page_sha256",
    "quality_flags", "stock_reported", "score_bps", "score_ref",
    "supplier_ref", "category_ref", "campaign", "evidence_domains",
}
CANDIDATE_KEYS_V2 = CANDIDATE_KEYS_V1 | {"screening"}
DOMAIN_NAMES = ("market", "supplier", "fulfillment", "customer_policy")
DOMAIN_KEYS = {"status", "refs", "facts"}
DOMAIN_STATES = {"missing", "synthetic"}
OUTPUT_KEYS = {
    "run_id", "agent_id", "status", "summary", "facts", "hypotheses",
    "evidence_refs", "missing_data", "recommendation",
    "human_approval_required", "actions_taken",
}


def canonical(value) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def _exact_object(value, keys, reason):
    if not isinstance(value, dict) or set(value) != set(keys):
        raise ValueError(reason)


def _reference(value, reason="invalid-reference"):
    if not isinstance(value, str) or not REF_RE.fullmatch(value):
        raise ValueError(reason)
    return value


def _digest(value, reason="invalid-evidence-digest"):
    if not isinstance(value, str) or not SHA256_RE.fullmatch(value):
        raise ValueError(reason)
    return value


def _economics(campaign):
    if campaign is None:
        return {
            "status": "blocked-by-assumptions",
            "reasons": ["missing-explicit-campaign-inputs"],
            "max_cac_minor": None,
            "scenarios": {},
            "currency": "COP",
            "assumption_ref": None,
            "spend_authorized": False,
            "woo_mutation": False,
        }
    result = campaign_report(campaign)
    amounts = [
        result["scenarios"][name]["max_target_cpa_minor"]
        for name in ("base", "stress")
    ]
    max_cac = min(amounts) if all(type(value) is int for value in amounts) else None
    return {
        "status": result["status"],
        "reasons": sorted({
            reason
            for name in ("base", "stress")
            for reason in result["scenarios"][name]["reasons"]
        }),
        "max_cac_minor": max_cac,
        "currency": result["currency"],
        "assumption_ref": result["assumption_ref"],
        "scenarios": {
            name: {
                "max_break_even_cpa_minor": result["scenarios"][name]["max_break_even_cpa_minor"],
                "max_target_cpa_minor": result["scenarios"][name]["max_target_cpa_minor"],
                "expected_net_test_floor_minor": result["scenarios"][name]["expected_net_test_floor_minor"],
                "planned_ad_spend_minor": result["scenarios"][name]["planned_ad_spend_minor"],
                "worst_case_test_loss_minor": result["scenarios"][name]["worst_case_test_loss_minor"],
                "status": result["scenarios"][name]["status"],
            }
            for name in ("base", "stress")
        },
        "spend_authorized": False,
        "woo_mutation": False,
    }


def deterministic_decision_summary(context: dict) -> dict:
    """Project deterministic BIF/IC gates and source-reported facts for review."""
    screening_contract = context.get("schema") == "bakata-bba-context-v2"
    candidates = []
    for candidate in context["candidates"]:
        economics = context["economics"][candidate["candidate_id"]]
        evidence_refs = set(candidate["evidence_refs"])
        for domain in candidate["evidence_domains"].values():
            evidence_refs.update("sha256:" + digest for digest in domain["refs"])
        projected = {
            "candidate_id": candidate["candidate_id"],
            "title": candidate["title"],
            "evidence_refs": sorted(evidence_refs),
            "quality_flags": candidate["quality_flags"],
            "stock_reported": candidate["stock_reported"],
            "economics": {
                **economics,
                "spend_authorized": False,
                "woo_mutation": False,
            },
        }
        observation = context.get("observed_records", {}).get(
            candidate["candidate_id"]
        )
        if observation is not None:
            projected["reported_observation"] = {
                key: observation[key] for key in (
                    "sku", "type", "categories", "warehouse",
                    "base_price_reported", "suggested_price_reported",
                    "price_currency", "stock_reported", "captured_at",
                    "first_seen", "last_seen", "observation_count",
                    "receipt_ref", "screening",
                )
            }
        if "screening" in candidate:
            projected["screening"] = candidate["screening"]
        candidates.append(projected)
    portfolio = context["portfolio"]
    return {
        "schema": (
            "bakata-bba-deterministic-decision-v2"
            if screening_contract else "bakata-bba-deterministic-decision-v1"
        ),
        "mode": context["mode"],
        "input_digest": context["input_digest"],
        "coverage_verified": False,
        "commercial_authorized": False,
        "provider_queries": 0,
        "candidates": candidates,
        "portfolio": {
            "status": portfolio["status"],
            "selected_product_refs": portfolio.get("selected_product_refs", []),
            "direct_spend_minor": portfolio.get("direct_spend_minor", 0),
            "worst_case_loss_minor": portfolio.get("worst_case_loss_minor", 0),
            "spend_authorized": False,
            "woo_mutation": False,
            "evidence_validated": False,
        },
    }


def normalize_input(raw):
    """Validate historical run-v1 or synthetic-gated run-v2 input."""
    if len(canonical(raw)) > MAX_RUN_BYTES:
        raise ValueError("run-input-too-large")
    _exact_object(raw, {
        "schema", "run_id", "bif_filter", "candidates", "policy_ref", "portfolio_policy",
    }, "invalid-run-input")
    if raw["schema"] not in {"bakata-bba-run-v1", "bakata-bba-run-v2"}:
        raise ValueError("unsupported-run-schema")
    screening_contract = raw["schema"] == "bakata-bba-run-v2"
    run_id = _reference(raw["run_id"], "invalid-run-id")

    bif = raw["bif_filter"]
    _exact_object(bif, BIF_FILTER_KEYS, "invalid-bif-filter")
    if (bif["schema"] != "bakata-bif-filter-v1" or bif["mode"] != "synthetic"
            or bif["scope"] != "candidate-page" or bif["coverage_verified"] is not False
            or bif["commercial_authorized"] is not False or bif["provider_queries"] != 0):
        raise ValueError("bif-scope-not-authorized")
    for key in ("policy_digest", "input_digest"):
        _digest(bif[key])
    if (type(bif["as_of"]) is not int or bif["as_of"] < 0
            or type(bif["offset"]) is not int or not 0 <= bif["offset"] <= 100000
            or type(bif["limit"]) is not int or not 1 <= bif["limit"] <= 100
            or type(bif["evaluated"]) is not int or not 0 <= bif["evaluated"] <= bif["limit"]
            or type(bif["provider_queries"]) is not int or bif["provider_queries"] != 0):
        raise ValueError("invalid-bif-pagination")
    shortlist = bif["shortlist"]
    if (not isinstance(shortlist, list) or len(shortlist) > MAX_CANDIDATES
            or len(shortlist) != len(set(shortlist))):
        raise ValueError("invalid-bif-shortlist")
    shortlist = [_reference(value, "invalid-candidate-id") for value in shortlist]

    candidates = raw["candidates"]
    if not isinstance(candidates, list) or len(candidates) > MAX_CANDIDATES:
        raise ValueError("invalid-candidates")
    by_id = {}
    for candidate in candidates:
        _exact_object(
            candidate,
            CANDIDATE_KEYS_V2 if screening_contract else CANDIDATE_KEYS_V1,
            "invalid-candidate",
        )
        ident = _reference(candidate["candidate_id"], "invalid-candidate-id")
        if ident in by_id:
            raise ValueError("duplicate-candidate-id")
        _reference(candidate["portfolio_ref"], "invalid-portfolio-ref")
        if (not isinstance(candidate["title"], str) or not candidate["title"]
                or len(candidate["title"]) > 200
                or any(ord(char) < 32 for char in candidate["title"])):
            raise ValueError("invalid-candidate-title")
        _digest(candidate["source_digest"])
        _digest(candidate["page_sha256"])
        flags = candidate["quality_flags"]
        if (not isinstance(flags, list) or len(flags) > 32
                or any(not isinstance(flag, str) or not re.fullmatch(r"[a-z0-9-]{1,64}", flag) for flag in flags)):
            raise ValueError("invalid-quality-flags")
        stock = candidate["stock_reported"]
        if stock is not None and (type(stock) is not int or not 0 <= stock <= 1_000_000):
            raise ValueError("invalid-stock")
        score = candidate["score_bps"]
        score_ref = candidate["score_ref"]
        if score is None:
            if score_ref is not None:
                raise ValueError("missing-score-reference")
        elif type(score) is not int or not 0 <= score <= 10000:
            raise ValueError("invalid-score")
        else:
            _reference(score_ref, "invalid-score-reference")
        screening = None
        if screening_contract:
            screening = validate_screening(
                candidate["screening"], candidate_id=ident
            )
            if (screening["product_ref"] != candidate["portfolio_ref"]
                    or score is not None
                    or candidate["campaign"] is not None):
                raise ValueError("bif-screening-conflicts-with-candidate-input")
        _reference(candidate["supplier_ref"], "invalid-supplier-reference")
        _reference(candidate["category_ref"], "invalid-category-reference")

        domains = candidate["evidence_domains"]
        _exact_object(domains, DOMAIN_NAMES, "invalid-evidence-domains")
        normalized_domains = {}
        for name in DOMAIN_NAMES:
            domain = domains[name]
            _exact_object(domain, DOMAIN_KEYS, "invalid-evidence-domain")
            if domain["status"] not in DOMAIN_STATES:
                raise ValueError("unsupported-evidence-source")
            refs = domain["refs"]
            if not isinstance(refs, list) or len(refs) > 16:
                raise ValueError("invalid-domain-references")
            for ref in refs:
                _digest(ref)
            facts = domain["facts"]
            if not isinstance(facts, dict) or len(canonical(facts)) > 4096:
                raise ValueError("invalid-domain-facts")
            if domain["status"] == "missing" and (refs or facts):
                raise ValueError("missing-evidence-has-facts")
            if screening_contract and (
                    domain["status"] != "missing" or refs or facts):
                raise ValueError("bif-screening-conflicts-with-domain-evidence")
            normalized_domains[name] = domain
        by_id[ident] = {
            **candidate,
            **({"screening": screening} if screening is not None else {}),
            "evidence_domains": normalized_domains,
        }

    if set(shortlist) != set(by_id):
        raise ValueError("candidate-page-does-not-match-shortlist")
    if len({row["portfolio_ref"] for row in by_id.values()}) != len(by_id):
        raise ValueError("duplicate-portfolio-identity")

    policy_ref = _reference(raw["policy_ref"], "invalid-policy-reference")
    portfolio_policy = raw["portfolio_policy"]
    _exact_object(portfolio_policy, {
        "available_direct_spend_minor", "available_loss_minor", "max_supplier_loss_minor",
        "max_products", "max_per_supplier", "max_per_category", "min_score_bps",
    }, "invalid-portfolio-policy")
    if screening_contract and (
        type(portfolio_policy["available_direct_spend_minor"]) is not int
        or portfolio_policy["available_direct_spend_minor"] != 0
        or type(portfolio_policy["available_loss_minor"]) is not int
        or portfolio_policy["available_loss_minor"] != 0
    ):
        raise ValueError("bif-screening-conflicts-with-portfolio-policy")

    economics = {}
    portfolio_candidates = []
    evidence_refs = set()
    for ident in shortlist:
        candidate = by_id[ident]
        economics[ident] = _economics(candidate["campaign"])
        evidence_refs.add("sha256:" + candidate["source_digest"])
        evidence_refs.add("sha256:" + candidate["page_sha256"])
        for domain in candidate["evidence_domains"].values():
            evidence_refs.update("sha256:" + ref for ref in domain["refs"])
        if candidate["campaign"] is not None:
            portfolio_candidates.append({
                "product_ref": candidate["portfolio_ref"],
                "supplier_ref": candidate["supplier_ref"],
                "category_ref": candidate["category_ref"],
                "score_bps": candidate["score_bps"],
                "score_ref": candidate["score_ref"],
                "campaign": candidate["campaign"],
            })

    portfolio = {
        "status": "blocked-by-assumptions",
        "selected_product_refs": [],
        "candidates": [],
        "spend_authorized": False,
        "woo_mutation": False,
        "reason": "no-explicit-campaign-inputs",
    }
    if portfolio_candidates:
        result = portfolio_report({
            "currency": "COP",
            "policy_ref": policy_ref,
            "policy": portfolio_policy,
            "candidates": portfolio_candidates,
        })
        portfolio = {
            "version": result["version"],
            "status": result["status"],
            "selected_product_refs": result["selected_product_refs"],
            "candidates": [{
                "product_ref": row["product_ref"],
                "status": row["status"],
                "reasons": row["reasons"],
                "direct_spend_minor": row["direct_spend_minor"],
                "loss_minor": row["loss_minor"],
                "stress_net_numerator": row["stress_net_numerator"],
            } for row in result["candidates"]],
            "direct_spend_minor": result["direct_spend_minor"],
            "worst_case_loss_minor": result["worst_case_loss_minor"],
            "spend_authorized": result["spend_authorized"],
            "woo_mutation": result["woo_mutation"],
            "evidence_validated": result["evidence_validated"],
        }

    candidates_for_agents = []
    for row in (by_id[ident] for ident in shortlist):
        agent_candidate = {
            "candidate_id": row["candidate_id"],
            "portfolio_ref": row["portfolio_ref"],
            "title": row["title"],
            "quality_flags": row["quality_flags"],
            "stock_reported": row["stock_reported"],
            "score_bps": row["score_bps"],
            "evidence_refs": [
                "sha256:" + row["source_digest"],
                "sha256:" + row["page_sha256"],
            ],
            "evidence_domains": row["evidence_domains"],
        }
        if "screening" in row:
            agent_candidate["screening"] = row["screening"]
        candidates_for_agents.append(agent_candidate)
    return {
        "schema": (
            "bakata-bba-context-v2"
            if screening_contract else "bakata-bba-context-v1"
        ),
        "run_id": run_id,
        "mode": "synthetic",
        "bif_filter": bif,
        "input_digest": hashlib.sha256(canonical(raw)).hexdigest(),
        "candidates": candidates_for_agents,
        "economics": economics,
        "portfolio": portfolio,
        "portfolio_policy": portfolio_policy,
        "policy_ref": policy_ref,
        "known_evidence_refs": sorted(evidence_refs),
        "human_approval_required": True,
        "execution_enabled": False,
        "actions_taken": [],
    }


def _observed_utc(value, reason):
    if (not isinstance(value, str)
            or not re.fullmatch(
                r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?Z",
                value,
            )):
        raise ValueError(reason)
    try:
        return datetime.fromisoformat(value[:-1] + "+00:00")
    except ValueError as exc:
        raise ValueError(reason) from exc


def _observed_text(value, *, maximum, reason, nullable=False):
    if nullable and value is None:
        return None
    if (not isinstance(value, str) or not value or len(value) > maximum
            or any(ord(char) < 32 or ord(char) == 127 for char in value)):
        raise ValueError(reason)
    return value


def _observed_string_list(value, *, maximum_items, maximum_length, reason):
    if (not isinstance(value, list) or len(value) > maximum_items
            or any(
                not isinstance(item, str) or not item
                or len(item) > maximum_length
                or re.search(r"[\x00-\x1f\x7f]", item)
                for item in value
            )
            or len(value) != len(set(value))):
        raise ValueError(reason)
    return value


def normalize_observed_page(raw, *, now=None, source_snapshot=None):
    """Validate and adapt one immutable observed BIF page to the read-only BBA context.

    Reported prices remain strings with no currency and never enter deterministic
    economics. Screening is always non-eligible; this adapter does not promote
    observations into a commercial decision.
    """
    if len(canonical(raw)) > MAX_RUN_BYTES:
        raise ValueError("run-input-too-large")
    _exact_object(raw, {
        "schema", "mode", "producer", "source_contract", "store_id",
        "batch_id", "batch_digest", "captured_at", "state",
        "pages_archived", "row_count", "page_size", "offset", "next_offset",
        "coverage_verified", "provider_total_verified", "global_snapshot",
        "provider_queries", "commercial_authorized", "rows",
    }, "invalid-observed-page")
    if (raw["schema"] != OBSERVED_PAGE_SCHEMA or raw["mode"] != "observed"
            or raw["producer"] != "BIF"
            or raw["source_contract"] != "bakata-dropify-bridge-v1"):
        raise ValueError("unsupported-observed-page")
    store_id = _observed_text(
        raw["store_id"], maximum=32, reason="invalid-observed-store-id"
    )
    batch_id = _observed_text(
        raw["batch_id"], maximum=128, reason="invalid-observed-batch-id"
    )
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", store_id):
        raise ValueError("invalid-observed-store-id")
    if not re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", batch_id):
        raise ValueError("invalid-observed-batch-id")
    batch_digest = _digest(raw["batch_digest"], "invalid-observed-batch-digest")
    if (not isinstance(raw["state"], str)
            or raw["state"] not in {
                "terminal-page-observed", "page-ceiling-reached",
            }):
        raise ValueError("invalid-observed-state")
    for key in (
        "coverage_verified", "provider_total_verified", "global_snapshot",
        "commercial_authorized",
    ):
        if raw[key] is not False:
            raise ValueError("observed-page-authorization-failed")
    if type(raw["provider_queries"]) is not int or raw["provider_queries"] != 0:
        raise ValueError("observed-page-provider-query-not-authorized")
    if (type(raw["pages_archived"]) is not int
            or not 1 <= raw["pages_archived"] <= 10):
        raise ValueError("invalid-observed-page-count")
    rows = raw["rows"]
    if (not isinstance(rows, list) or not 1 <= len(rows) <= MAX_CANDIDATES
            or type(raw["row_count"]) is not int or raw["row_count"] != len(rows)
            or type(raw["page_size"]) is not int
            or not 1 <= raw["page_size"] <= MAX_CANDIDATES
            or len(rows) > raw["page_size"]):
        raise ValueError("invalid-observed-page-size")
    offset = raw["offset"]
    if (type(offset) is not int or not 0 <= offset < 100
            or offset % raw["page_size"] != 0):
        raise ValueError("invalid-observed-pagination")
    next_offset = raw["next_offset"]
    if (next_offset is not None
            and (type(next_offset) is not int
                 or next_offset != offset + len(rows)
                 or len(rows) != raw["page_size"]
                 or next_offset >= 100)):
        raise ValueError("invalid-observed-pagination")
    page_captured_at = _observed_utc(
        raw["captured_at"], "invalid-observed-captured-at"
    )
    if now is None:
        now_utc = datetime.now(timezone.utc)
    elif isinstance(now, datetime) and now.tzinfo is not None:
        now_utc = now.astimezone(timezone.utc)
    else:
        raise ValueError("invalid-observed-clock")
    if page_captured_at > now_utc or now_utc - page_captured_at > timedelta(hours=24):
        raise ValueError("stale-or-future-observed-page")

    normalized_rows = []
    candidate_ids = set()
    external_ids = set()
    for row in rows:
        _exact_object(row, OBSERVED_ROW_KEYS, "invalid-observed-row")
        external_id = _observed_text(
            row["external_id"], maximum=64, reason="invalid-observed-external-id"
        )
        if not re.fullmatch(r"[A-Za-z0-9._:-]{1,64}", external_id):
            raise ValueError("invalid-observed-external-id")
        expected_id = f"observed:dropify:{store_id}:{external_id}"
        if row["candidate_id"] != expected_id:
            raise ValueError("observed-candidate-identity-mismatch")
        if expected_id in candidate_ids or external_id in external_ids:
            raise ValueError("duplicate-observed-candidate-id")
        candidate_ids.add(expected_id)
        external_ids.add(external_id)

        title = _observed_text(
            row["title"], maximum=200, reason="invalid-observed-title"
        )
        sku = _observed_text(
            row["sku"], maximum=100, reason="invalid-observed-sku", nullable=True
        )
        product_type = _observed_text(
            row["type"], maximum=32, reason="invalid-observed-type"
        )
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", product_type):
            raise ValueError("invalid-observed-type")
        categories = _observed_string_list(
            row["categories"], maximum_items=10, maximum_length=80,
            reason="invalid-observed-categories",
        )
        warehouse = _observed_text(
            row["warehouse"], maximum=100, reason="invalid-observed-warehouse",
            nullable=True,
        )
        for key in ("base_price_reported", "suggested_price_reported"):
            value = row[key]
            if (value is not None and (
                    not isinstance(value, str)
                    or not re.fullmatch(r"\d{1,12}(?:\.\d{1,4})?", value))):
                raise ValueError("invalid-observed-reported-price")
        if row["price_currency"] is not None:
            raise ValueError("observed-price-currency-not-verified")
        stock = row["stock_reported"]
        if stock is not None and (type(stock) is not int or not 0 <= stock <= 1_000_000):
            raise ValueError("invalid-observed-stock")
        row_captured_at = _observed_utc(
            row["captured_at"], "invalid-observed-row-timestamp"
        )
        first_seen = _observed_utc(
            row["first_seen"], "invalid-observed-row-timestamp"
        )
        last_seen = _observed_utc(
            row["last_seen"], "invalid-observed-row-timestamp"
        )
        if (first_seen > last_seen or last_seen > row_captured_at
                or row_captured_at > page_captured_at
                or now_utc - last_seen > timedelta(hours=24)):
            raise ValueError("invalid-or-stale-observed-row-timestamp")
        if (type(row["observation_count"]) is not int
                or not 1 <= row["observation_count"] <= 1_000_000):
            raise ValueError("invalid-observation-count")
        for key in ("source_digest", "page_sha256", "receipt_ref"):
            _digest(row[key], "invalid-observed-provenance-digest")
        flags = _observed_string_list(
            row["quality_flags"], maximum_items=16, maximum_length=64,
            reason="invalid-observed-quality-flags",
        )
        if any(not re.fullmatch(r"[a-z0-9-]{1,64}", flag) for flag in flags):
            raise ValueError("invalid-observed-quality-flags")

        screening = row["screening"]
        _exact_object(screening, OBSERVED_SCREENING_KEYS, "invalid-observed-screening")
        if (not isinstance(screening["status"], str)
                or screening["status"] not in {
                    "insufficient-evidence", "ineligible",
                }
                or screening["score_bps"] is not None
                or type(screening["coverage_pct"]) is not int
                or screening["coverage_pct"] != 0
                or screening["eligible_for_test"] is not False
                or screening["commercial_authorized"] is not False):
            raise ValueError("observed-screening-authorized")
        missing_fields = _observed_string_list(
            screening["missing_fields"], maximum_items=16, maximum_length=64,
            reason="invalid-observed-screening-fields",
        )
        blockers = _observed_string_list(
            screening["blockers"], maximum_items=16, maximum_length=64,
            reason="invalid-observed-screening-fields",
        )
        if any(not re.fullmatch(r"[a-z0-9-]{1,64}", value)
               for value in missing_fields + blockers):
            raise ValueError("invalid-observed-screening-fields")

        portfolio_ref = "bif-" + hashlib.sha256(expected_id.encode("utf-8")).hexdigest()[:32]
        normalized_rows.append({
            "candidate_id": expected_id,
            "portfolio_ref": portfolio_ref,
            "title": title,
            "source_digest": row["source_digest"],
            "page_sha256": row["page_sha256"],
            "quality_flags": sorted(set(flags) | {"observed-bif"}),
            "stock_reported": stock,
            "score_bps": None,
            "score_ref": None,
            "supplier_ref": "unknown-supplier",
            "category_ref": "category-" + hashlib.sha256(
                "\n".join(sorted(categories)).encode("utf-8")
            ).hexdigest()[:32],
            "campaign": None,
            "evidence_domains": {
                name: {"status": "missing", "refs": [], "facts": {}}
                for name in DOMAIN_NAMES
            },
        })

    internal_filter = {
        "schema": "bakata-bif-filter-v1",
        "mode": "synthetic",
        "as_of": int(page_captured_at.timestamp()),
        "policy_version": "observed-page-v1",
        "policy_digest": batch_digest,
        "input_digest": hashlib.sha256(canonical(raw)).hexdigest(),
        "offset": offset,
        "limit": raw["page_size"],
        "evaluated": len(rows),
        "counts": {
            "blocked": 0, "review": len(rows), "excluded": 0,
            "watch": 0, "shortlisted": len(rows),
        },
        "shortlist": sorted(candidate_ids),
        "coverage_verified": False,
        "scope": "candidate-page",
        "commercial_authorized": False,
        "provider_queries": 0,
    }
    adapted = {
        "schema": "bakata-bba-run-v1",
        "run_id": f"bif-observed-{batch_digest}-p{offset}",
        "bif_filter": internal_filter,
        "candidates": normalized_rows,
        "policy_ref": "bif-observed-" + batch_digest[:32],
        "portfolio_policy": {
            "available_direct_spend_minor": 0,
            "available_loss_minor": 0,
            "max_supplier_loss_minor": 1,
            "max_products": 1,
            "max_per_supplier": 1,
            "max_per_category": 1,
            "min_score_bps": 1,
        },
    }
    context = normalize_input(adapted)
    observed_records = {}
    for row in rows:
        candidate_id = row["candidate_id"]
        observed_records[candidate_id] = {
            key: row[key] for key in (
                "external_id", "sku", "type", "categories", "warehouse",
                "base_price_reported", "suggested_price_reported",
                "price_currency", "stock_reported", "captured_at", "first_seen", "last_seen",
                "observation_count", "receipt_ref", "screening",
            )
        }
        citation = "sha256:" + row["receipt_ref"]
        candidate = next(
            item for item in context["candidates"]
            if item["candidate_id"] == candidate_id
        )
        candidate["evidence_refs"] = sorted(set(candidate["evidence_refs"]) | {citation})
    context.update({
        "mode": "observed",
        "input_digest": hashlib.sha256(canonical(raw)).hexdigest(),
        "bif_filter": {
            key: raw[key] for key in (
                "schema", "mode", "store_id", "batch_id", "batch_digest",
                "captured_at", "state", "pages_archived", "row_count",
                "page_size", "offset", "next_offset", "coverage_verified",
                "provider_total_verified", "global_snapshot",
                "provider_queries", "commercial_authorized",
            )
        },
        "observed_records": observed_records,
        "known_evidence_refs": sorted(
            set(context["known_evidence_refs"])
            | {
                "sha256:" + row["receipt_ref"] for row in rows
            }
        ),
    })
    if source_snapshot is not None:
        _exact_object(
            source_snapshot,
            {"kind", "key", "version_id", "sha256", "pinned"},
            "observed-input-provenance-required",
        )
        if (
            not isinstance(source_snapshot, dict)
            or source_snapshot.get("kind") != "s3-versioned"
            or source_snapshot.get("pinned") is not True
            or not isinstance(source_snapshot.get("key"), str)
            or not re.fullmatch(
                r"inputs/qa/bif-observed/[A-Za-z0-9._/-]{1,150}\.json",
                source_snapshot["key"],
            )
            or ".." in source_snapshot["key"].split("/")
            or not isinstance(source_snapshot.get("version_id"), str)
            or not source_snapshot["version_id"]
            or source_snapshot["version_id"] == "null"
            or len(source_snapshot["version_id"]) > 1024
            or any(
                ord(char) < 33 or ord(char) == 127
                for char in source_snapshot["version_id"]
            )
            or not isinstance(source_snapshot.get("sha256"), str)
            or not SHA256_RE.fullmatch(source_snapshot["sha256"])
        ):
            raise ValueError("observed-input-provenance-required")
        context["input_digest"] = hashlib.sha256(canonical({
            "normalized_input_digest": context["input_digest"],
            "source_snapshot": source_snapshot,
        })).hexdigest()
    return context


def validate_agent_output(data, *, run_id, agent_id, known_refs):
    _exact_object(data, OUTPUT_KEYS, "invalid-agent-output-schema")
    if (data["run_id"] != run_id or data["agent_id"] != agent_id
            or data["status"] not in {"recommendation", "blocked"}
            or data["human_approval_required"] is not True
            or data["actions_taken"] != []):
        raise ValueError("agent-output-authorization-failed")
    for key, limit in (("summary", 180), ("recommendation", 220)):
        if (
            not isinstance(data[key], str)
            or not data[key]
            or len(data[key]) > limit
            or re.search(r"[\x00-\x1f\x7f]", data[key])
        ):
            raise ValueError("invalid-agent-output-text")
    if not isinstance(data["evidence_refs"], list) or len(data["evidence_refs"]) > 3:
        raise ValueError("invalid-agent-output-list")
    if not isinstance(data["missing_data"], list) or len(data["missing_data"]) > 4:
        raise ValueError("invalid-agent-output-list")
    if any(not isinstance(value, str) or not value or len(value) > 160
           for value in data["missing_data"]):
        raise ValueError("invalid-agent-output-list-item")
    if any(not isinstance(ref, str) or len(ref) > 128 for ref in data["evidence_refs"]):
        raise ValueError("invalid-agent-output-list-item")
    cited_refs = set(data["evidence_refs"])
    if len(cited_refs) != len(data["evidence_refs"]):
        raise ValueError("duplicate-agent-evidence")
    for key in ("facts", "hypotheses"):
        if not isinstance(data[key], list) or len(data[key]) > 4:
            raise ValueError("invalid-agent-output-list")
        for claim in data[key]:
            _exact_object(claim, {"statement", "evidence_refs"}, "invalid-agent-claim")
            claim_refs = claim["evidence_refs"]
            if (
                not isinstance(claim["statement"], str)
                or not claim["statement"]
                or len(claim["statement"]) > 160
                or re.search(r"[\x00-\x1f\x7f]", claim["statement"])
                or not isinstance(claim_refs, list)
                or not 1 <= len(claim_refs) <= 3
                or any(not isinstance(ref, str) or len(ref) > 128 for ref in claim_refs)
            ):
                raise ValueError("invalid-agent-claim")
            if (
                len(set(claim_refs)) != len(claim_refs)
                or not set(claim_refs).issubset(cited_refs)
            ):
                raise ValueError("invalid-agent-claim")
    if not cited_refs.issubset(known_refs):
        raise ValueError("agent-cited-unknown-evidence")
    if len(set(data["missing_data"])) != len(data["missing_data"]):
        raise ValueError("duplicate-agent-missing-data")
    return data
