import json
from dataclasses import replace
from datetime import datetime, timezone
from contextlib import redirect_stdout
import io
import hashlib
from types import SimpleNamespace
import tempfile
import sys
from pathlib import Path
import unittest
from unittest.mock import patch
import zipfile
from decimal import Decimal

ROOT = Path(__file__).resolve().parents[1]
OBSERVED_FIXTURE = ROOT.parent / "contracts" / "fixtures" / "bif-observed-page-v1.json"
INTELLIGENCE = ROOT.parent / "intelligence"
INTELLIGENCE_TESTS = INTELLIGENCE / "tests"
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(INTELLIGENCE))
sys.path.insert(0, str(INTELLIGENCE_TESTS))
sys.path.insert(0, str(ROOT / "scripts"))

from bba_runtime.agent_catalog import (  # noqa: E402
    AGENTS,
    AGENT_BY_ID,
    MODEL_GPT_OSS_120B,
    MODEL_GPT_OSS_20B,
    MODEL_NOVA_2_LITE,
    PIPELINE_ORDER,
    model_assignments,
    model_fallbacks,
    system_prompt,
)
from bba_runtime.bedrock_runtime import AgentRunError, BedrockAgentRunner  # noqa: E402
from bba_runtime.bif_adapter import build_run_input  # noqa: E402
from intelligence.bif_screening import build_screening  # noqa: E402
from bba_runtime.contracts import (  # noqa: E402
    canonical,
    deterministic_decision_summary,
    normalize_input,
    normalize_observed_page,
    validate_agent_output,
)
from bba_runtime.input_loader import resolve_input, resolve_input_with_provenance  # noqa: E402
from bba_runtime import lambda_handler  # noqa: E402
from bba_runtime.memory import DynamoRunMemory, TENANT_PK  # noqa: E402
from bba_runtime.orchestrator import run_agents  # noqa: E402
from bba_runtime.tools import (  # noqa: E402
    ReadOnlyToolbox,
    TOOL_SPECS,
    agent_report_tool_config,
)
from package_lambda import build as build_lambda_package  # noqa: E402
try:
    from intelligence.bif_catalog import candidates as bif_candidates, ingest_fixture  # noqa: E402
    from intelligence.bif_filter import screen  # noqa: E402
    from intelligence.research_local_census import LocalCensus  # noqa: E402
    from intelligence.research_local_history import LocalHistory  # noqa: E402
    from intelligence.research_local_receipts import LocalReceipts  # noqa: E402
    from test_research_local_census import NOW as BIF_NOW, raw as bif_raw  # noqa: E402
    BIF_INTEGRATION_AVAILABLE = True
except ModuleNotFoundError as error:
    if error.name != "fcntl":
        raise
    BIF_INTEGRATION_AVAILABLE = False


DIGEST_A = "a" * 64
DIGEST_B = "b" * 64
DIGEST_C = "c" * 64


def campaign():
    return {
        "currency": "COP",
        "assumption_ref": "fixture-assumptions-v1",
        "costs": {
            "sale_price_minor": 9000000,
            "retained_cost_minor": 5000000,
            "failed_delivery_loss_minor": 1500000,
            "return_loss_minor": 2000000,
        },
        "plan": {
            "placed_orders": 10,
            "ad_cpa_minor": 1500000,
            "fixed_test_cost_minor": 1000000,
            "max_loss_minor": 36000000,
            "target_profit_per_placed_order_minor": 100000,
        },
        "scenarios": {
            "base": {"retained_bps": 8000, "failed_delivery_bps": 1500, "returned_bps": 500},
            "stress": {"retained_bps": 6000, "failed_delivery_bps": 3000, "returned_bps": 1000},
        },
    }


def raw_input():
    candidate_id = "synthetic:dropify:7:1"
    return {
        "schema": "bakata-bba-run-v1",
        "run_id": "bba-fixture-run-001",
        "bif_filter": {
            "schema": "bakata-bif-filter-v1",
            "mode": "synthetic",
            "as_of": 1796500000,
            "policy_version": "bif-filter-v1",
            "policy_digest": DIGEST_A,
            "input_digest": DIGEST_B,
            "offset": 0,
            "limit": 20,
            "evaluated": 1,
            "counts": {
                "blocked": 0, "review": 0, "excluded": 0,
                "watch": 0, "shortlisted": 1,
            },
            "shortlist": [candidate_id],
            "coverage_verified": False,
            "scope": "candidate-page",
            "commercial_authorized": False,
            "provider_queries": 0,
        },
        "candidates": [{
            "candidate_id": candidate_id,
            "portfolio_ref": "fixture-product-1",
            "title": "Producto sintético de prueba",
            "source_digest": DIGEST_A,
            "page_sha256": DIGEST_B,
            "quality_flags": ["acquisition-cost-unknown"],
            "stock_reported": 12,
            "score_bps": 8000,
            "score_ref": "score-fixture-v1",
            "supplier_ref": "fixture-supplier",
            "category_ref": "fixture-home",
            "campaign": campaign(),
            "evidence_domains": {
                "market": {
                    "status": "synthetic", "refs": [DIGEST_C],
                    "facts": {"note": "fixture only; not a real competitor observation"},
                },
                "supplier": {"status": "missing", "refs": [], "facts": {}},
                "fulfillment": {"status": "missing", "refs": [], "facts": {}},
                "customer_policy": {"status": "missing", "refs": [], "facts": {}},
            },
        }],
        "policy_ref": "fixture-policy-v1",
        "portfolio_policy": {
            "available_direct_spend_minor": 32000000,
            "available_loss_minor": 72000000,
            "max_supplier_loss_minor": 72000000,
            "max_products": 2,
            "max_per_supplier": 2,
            "max_per_category": 2,
            "min_score_bps": 7500,
        },
    }


def observed_page():
    fixture = json.loads(OBSERVED_FIXTURE.read_text(encoding="utf-8"))
    if fixture["fixture_metadata"]["not_commercial_evidence"] is not True:
        raise AssertionError("Observed BIF fixture must remain explicitly non-commercial.")
    return fixture["artifact"]


def final_message(run_id, agent_id):
    evidence_ref = "sha256:" + DIGEST_A
    return {
        "run_id": run_id,
        "agent_id": agent_id,
        "status": "recommendation",
        "summary": "Análisis sintético; requiere revisión.",
        "facts": [{
            "statement": "El expediente es un fixture sintético.",
            "evidence_refs": [evidence_ref],
        }],
        "hypotheses": [{
            "statement": "La cobertura real debe validarse.",
            "evidence_refs": [evidence_ref],
        }],
        "evidence_refs": [evidence_ref],
        "missing_data": ["fuente comercial real no conectada"],
        "recommendation": "No ejecutar hasta validar evidencia real y obtener aprobación humana.",
        "human_approval_required": True,
        "actions_taken": [],
    }


def response(agent_id, *, stop_reason="end_turn", content=None, input_tokens=10, output_tokens=5, request_id="req-fixture"):
    if content is None:
        content = [{"text": json.dumps(final_message("bba-fixture-run-001", agent_id))}]
    return {
        "stopReason": stop_reason,
        "output": {"message": {"role": "assistant", "content": content}},
        "usage": {
            "inputTokens": input_tokens,
            "outputTokens": output_tokens,
            "totalTokens": input_tokens + output_tokens,
        },
        "ResponseMetadata": {"RequestId": request_id},
    }


class FakeClient:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def converse(self, **kwargs):
        self.calls.append(kwargs)
        response_item = self.responses.pop(0)
        if isinstance(response_item, Exception):
            raise response_item
        return response_item


class ProviderError(Exception):
    def __init__(self, code, request_id="failed-request"):
        super().__init__(code)
        self.response = {
            "Error": {"Code": code},
            "ResponseMetadata": {"RequestId": request_id},
        }


class FakeS3:
    def __init__(self, payload, version_id="fixture-input-version-001"):
        self.payload = payload
        self.version_id = version_id
        self.get_calls = []
        self.put_calls = []

    def get_object(self, **kwargs):
        self.get_calls.append(kwargs)
        return {
            "Body": InputLoadingTests.Body(self.payload),
            "VersionId": self.version_id,
        }

    def put_object(self, **kwargs):
        self.put_calls.append(kwargs)
        return {"VersionId": "fixture-result-version-001"}


class FakeDynamoResource:
    def __init__(self):
        self.table = MemoryTests.FakeTable()
        self.requested_tables = []

    def Table(self, name):
        self.requested_tables.append(name)
        return self.table


class FakeMemory:
    def __init__(self):
        self.checkpoints = []
        self.finished = None

    def recent(self, *, limit):
        return [{"run_id": "old-run", "status": "partial", "summary": "prior synthetic run"}]

    def checkpoint(self, run_id, agent_id, report, usage, *, input_digest=None):
        self.checkpoints.append((run_id, agent_id, report, usage, input_digest))

    def finish(self, result):
        self.finished = result


class AgentCatalogTests(unittest.TestCase):
    def test_exact_twelve_and_default_model_routing(self):
        self.assertEqual(len(AGENTS), 12)
        self.assertEqual(len(AGENT_BY_ID), 12)
        self.assertEqual(len(PIPELINE_ORDER), 12)
        defaults = model_assignments()
        self.assertEqual(defaults["director"], MODEL_GPT_OSS_120B)
        self.assertEqual(defaults["financial_controller"], MODEL_GPT_OSS_120B)
        self.assertEqual(defaults["inventory"], MODEL_GPT_OSS_20B)
        self.assertEqual(defaults["operations"], MODEL_GPT_OSS_20B)
        self.assertEqual(defaults["creative"], MODEL_NOVA_2_LITE)
        self.assertEqual(defaults["customer_experience"], MODEL_NOVA_2_LITE)

    def test_system_prompt_pins_machine_ids_and_compact_output_contract(self):
        prompt = system_prompt(AGENT_BY_ID["product_hunter"], "bba-fixture-run-001")
        self.assertIn('"run_id":"bba-fixture-run-001"', prompt)
        self.assertIn('"agent_id":"product_hunter"', prompt)
        self.assertIn("no los traduzcas", prompt)
        self.assertIn("máximo 180 caracteres", prompt)
        self.assertIn("IDs EV- exactos", prompt)
        self.assertIn("copia el ID corto", prompt)
        self.assertIn("submit_agent_report", prompt)
        self.assertIn('"list_shortlisted_candidates","get_candidate_evidence"', prompt)
        self.assertIn("No inventes nombres ni uses alias", prompt)

    def test_report_tool_schema_is_strict_only_for_open_weight_models(self):
        strict = agent_report_tool_config(strict=True)["tools"][0]["toolSpec"]
        standard = agent_report_tool_config(strict=False)["tools"][0]["toolSpec"]
        self.assertTrue(strict["strict"])
        self.assertNotIn("strict", standard)
        self.assertFalse(strict["inputSchema"]["json"]["additionalProperties"])

    def test_overrides_are_per_agent_and_allowlisted(self):
        self.assertEqual(
            model_assignments({"inventory": MODEL_GPT_OSS_120B})["inventory"],
            MODEL_GPT_OSS_120B,
        )
        for invalid in (
            {"unknown-agent": MODEL_GPT_OSS_20B},
            {"creative": "openai.gpt-6-luna"},
            {"market": "anthropic.claude"},
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                model_assignments(invalid)

    def test_fallbacks_are_bounded_configurable_and_allowlisted(self):
        assignments = model_assignments()
        defaults = model_fallbacks(assignments)
        self.assertEqual(defaults["director"], [MODEL_GPT_OSS_20B])
        self.assertEqual(defaults["inventory"], [MODEL_NOVA_2_LITE])
        self.assertEqual(defaults["creative"], [MODEL_GPT_OSS_20B])
        self.assertEqual(
            model_fallbacks(assignments, {"market": [MODEL_NOVA_2_LITE]})["market"],
            [MODEL_NOVA_2_LITE],
        )
        for invalid in (
            {"market": ["openai.gpt-6-luna"]},
            {"market": [MODEL_GPT_OSS_120B]},
            {"market": [MODEL_GPT_OSS_20B, MODEL_NOVA_2_LITE]},
            {"unknown-agent": [MODEL_GPT_OSS_20B]},
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                model_fallbacks(assignments, invalid)


class BBAContractTests(unittest.TestCase):
    def test_bif_context_reuses_deterministic_economics_without_authority(self):
        result = normalize_input(raw_input())
        self.assertEqual(result["mode"], "synthetic")
        self.assertFalse(result["execution_enabled"])
        self.assertTrue(result["human_approval_required"])
        self.assertEqual(result["economics"]["synthetic:dropify:7:1"]["max_cac_minor"], 1550000)
        self.assertFalse(result["portfolio"]["spend_authorized"])
        self.assertFalse(result["portfolio"]["woo_mutation"])

    def test_live_or_unauthorized_bif_scope_is_rejected_closed(self):
        data = raw_input()
        data["bif_filter"]["mode"] = "observed"
        with self.assertRaisesRegex(ValueError, "bif-scope-not-authorized"):
            normalize_input(data)
        data = raw_input()
        data["bif_filter"]["commercial_authorized"] = True
        with self.assertRaisesRegex(ValueError, "bif-scope-not-authorized"):
            normalize_input(data)

    def test_run_v2_requires_fail_closed_screening_and_run_v1_stays_compatible(self):
        data = raw_input()
        data["schema"] = "bakata-bba-run-v2"
        row = data["candidates"][0]
        screening = build_screening(candidate_id=row["candidate_id"])
        row["portfolio_ref"] = screening["product_ref"]
        row["score_bps"] = None
        row["score_ref"] = None
        row["campaign"] = None
        row["evidence_domains"] = {
            name: {"status": "missing", "refs": [], "facts": {}}
            for name in ("market", "supplier", "fulfillment", "customer_policy")
        }
        row["screening"] = screening
        data["portfolio_policy"]["available_direct_spend_minor"] = 0
        data["portfolio_policy"]["available_loss_minor"] = 0

        context = normalize_input(data)
        self.assertEqual(context["schema"], "bakata-bba-context-v2")
        self.assertEqual(context["candidates"][0]["screening"], screening)
        self.assertEqual(
            deterministic_decision_summary(context)["schema"],
            "bakata-bba-deterministic-decision-v2",
        )
        tool_result = ReadOnlyToolbox(context).execute(
            "get_candidate_evidence",
            {"candidate_id": row["candidate_id"]},
            allowed_tools=AGENT_BY_ID["product_hunter"].allowed_tools,
        )
        self.assertEqual(
            tool_result["screening"]["status"], "insufficient-evidence"
        )

        invalid = json.loads(json.dumps(data))
        invalid["candidates"][0]["screening"]["score_bps"] = 9000
        with self.assertRaisesRegex(ValueError, "BIF screening must fail closed"):
            normalize_input(invalid)
        invalid = json.loads(json.dumps(data))
        invalid["candidates"][0]["score_bps"] = 8000
        invalid["candidates"][0]["score_ref"] = "fixture-score"
        with self.assertRaisesRegex(ValueError, "bif-screening-conflicts"):
            normalize_input(invalid)
        invalid = json.loads(json.dumps(data))
        invalid["candidates"][0]["portfolio_ref"] = "fixture-product-1"
        with self.assertRaisesRegex(ValueError, "bif-screening-conflicts"):
            normalize_input(invalid)
        invalid = json.loads(json.dumps(data))
        invalid["candidates"][0]["evidence_domains"]["market"]["status"] = "synthetic"
        with self.assertRaisesRegex(ValueError, "bif-screening-conflicts"):
            normalize_input(invalid)
        invalid = json.loads(json.dumps(data))
        invalid["candidates"][0]["campaign"] = campaign()
        with self.assertRaisesRegex(ValueError, "bif-screening-conflicts"):
            normalize_input(invalid)
        invalid = json.loads(json.dumps(data))
        invalid["portfolio_policy"]["available_direct_spend_minor"] = 1
        with self.assertRaisesRegex(ValueError, "bif-screening-conflicts"):
            normalize_input(invalid)

    def test_synthetic_bif_adapter_emits_v2_without_file_lock_or_network(self):
        candidate_id = "synthetic:dropify:7:1"
        candidate = SimpleNamespace(
            candidate_id=candidate_id,
            title="Fixture only",
            source_digest=DIGEST_A,
            page_sha256=DIGEST_B,
            stock_reported=None,
            quality_flags=("stock-unknown",),
            categories=("Hogar",),
        )
        decision = SimpleNamespace(
            candidate_id=candidate_id,
            state="shortlisted",
            source_digest=DIGEST_A,
            page_sha256=DIGEST_B,
            stock_reported=None,
            evidence_flags=("stock-unknown",),
        )
        summary = {
            "schema": "bakata-bif-filter-v1",
            "mode": "synthetic",
            "commercial_authorized": False,
            "coverage_verified": False,
            "provider_queries": 0,
            "shortlist": [candidate_id],
            "policy_digest": DIGEST_C,
            "as_of": 1796500000,
            "policy_version": "bif-filter-fixture",
            "input_digest": DIGEST_B,
            "offset": 0,
            "limit": 20,
            "evaluated": 1,
            "counts": {
                "blocked": 0, "review": 0, "excluded": 0,
                "watch": 0, "shortlisted": 1,
            },
            "scope": "candidate-page",
        }
        result = SimpleNamespace(
            summary=lambda: summary,
            decisions=(decision,),
        )
        run = build_run_input(
            result, [candidate], run_id="bba-adapter-v2-fixture-001"
        )
        self.assertEqual(run["schema"], "bakata-bba-run-v2")
        self.assertEqual(
            run["candidates"][0]["screening"]["status"],
            "insufficient-evidence",
        )
        self.assertIsNone(run["candidates"][0]["screening"]["score_bps"])
        self.assertEqual(run["portfolio_policy"]["available_direct_spend_minor"], 0)
        self.assertEqual(normalize_input(run)["schema"], "bakata-bba-context-v2")

    def test_extra_fields_unknown_evidence_and_malformed_digest_are_rejected(self):
        data = raw_input()
        data["candidates"][0]["supplier_ref"] = "fake supplier "
        with self.assertRaisesRegex(ValueError, "invalid-supplier-reference"):
            normalize_input(data)
        data = raw_input()
        data["candidates"][0]["evidence_domains"]["supplier"]["status"] = "observed"
        with self.assertRaisesRegex(ValueError, "unsupported-evidence-source"):
            normalize_input(data)
        data = raw_input()
        data["extra"] = "not allowed"
        with self.assertRaisesRegex(ValueError, "invalid-run-input"):
            normalize_input(data)

    def test_agent_output_cannot_claim_actions_or_unknown_evidence(self):
        valid = final_message("bba-fixture-run-001", "market")
        known = {"sha256:" + DIGEST_A}
        self.assertEqual(
            validate_agent_output(valid, run_id="bba-fixture-run-001", agent_id="market", known_refs=known),
            valid,
        )
        invalid = {**valid, "actions_taken": ["publish"]}
        with self.assertRaisesRegex(ValueError, "agent-output-authorization-failed"):
            validate_agent_output(invalid, run_id="bba-fixture-run-001", agent_id="market", known_refs=known)
        invalid = {**valid, "evidence_refs": ["untrusted-ref"]}
        invalid["facts"] = []
        invalid["hypotheses"] = []
        with self.assertRaisesRegex(ValueError, "agent-cited-unknown-evidence"):
            validate_agent_output(invalid, run_id="bba-fixture-run-001", agent_id="market", known_refs=known)


class ObservedBIFContractTests(unittest.TestCase):
    NOW = datetime(2026, 12, 5, 22, 30, tzinfo=timezone.utc)

    def test_shared_fixture_normalizes_as_observed_without_commercial_economics(self):
        page = observed_page()
        context = normalize_observed_page(page, now=self.NOW)
        candidate = context["candidates"][0]
        candidate_id = "observed:dropify:store-fixture-01:fixture-001"

        self.assertEqual(context["mode"], "observed")
        self.assertEqual(
            context["run_id"],
            "bif-observed-" + page["batch_digest"] + "-p0",
        )
        self.assertEqual(
            context["input_digest"],
            hashlib.sha256(canonical(page)).hexdigest(),
        )
        self.assertEqual(candidate["candidate_id"], candidate_id)
        self.assertIsNone(candidate["stock_reported"])
        self.assertIsNone(candidate["score_bps"])
        self.assertEqual(context["portfolio"]["status"], "blocked-by-assumptions")
        self.assertEqual(context["portfolio"]["selected_product_refs"], [])
        self.assertIsNone(context["economics"][candidate_id]["max_cac_minor"])
        self.assertIn(
            "sha256:" + page["rows"][0]["receipt_ref"],
            context["known_evidence_refs"],
        )
        decision = deterministic_decision_summary(context)
        self.assertEqual(decision["mode"], "observed")
        self.assertEqual(
            decision["candidates"][0]["reported_observation"]["base_price_reported"],
            "1000.00",
        )
        self.assertFalse(context["bif_filter"]["commercial_authorized"])
        self.assertFalse(context["execution_enabled"])

        source_snapshot = {
            "kind": "s3-versioned",
            "key": "inputs/qa/bif-observed/" + page["batch_digest"] + "-p0.json",
            "version_id": "fixture-version-001",
            "sha256": "e" * 64,
            "pinned": True,
        }
        pinned_one = normalize_observed_page(
            page, now=self.NOW, source_snapshot=source_snapshot
        )
        pinned_two = normalize_observed_page(
            page, now=self.NOW,
            source_snapshot={**source_snapshot, "version_id": "fixture-version-002"},
        )
        self.assertEqual(pinned_one["run_id"], pinned_two["run_id"])
        self.assertNotEqual(pinned_one["input_digest"], pinned_two["input_digest"])

        toolbox = ReadOnlyToolbox(context)
        evidence = toolbox.execute(
            "get_candidate_evidence",
            {"candidate_id": candidate_id},
            allowed_tools=AGENT_BY_ID["product_hunter"].allowed_tools,
        )
        reported = evidence["reported_observation"]
        self.assertEqual(reported["base_price_reported"], "1000.00")
        self.assertIsNone(reported["price_currency"])
        self.assertIsNone(reported["stock_reported"])
        pricing_evidence = toolbox.execute(
            "get_candidate_evidence",
            {"candidate_id": candidate_id},
            allowed_tools=AGENT_BY_ID["pricing"].allowed_tools,
        )
        self.assertIsNone(
            pricing_evidence["reported_observation"]["price_currency"]
        )
        stock = toolbox.execute(
            "read_stock",
            {"candidate_id": candidate_id},
            allowed_tools=AGENT_BY_ID["inventory"].allowed_tools,
        )
        self.assertIsNone(stock["stock_reported"])
        self.assertEqual(stock["status"], "unknown")
        self.assertEqual(stock["source"], "observed-bif")
        self.assertFalse(stock["current_inventory_verified"])

    def test_observed_page_rejects_authorization_identity_and_integrity_mutations(self):
        mutations = (
            ("commercial_authorized", lambda page: page.update(commercial_authorized=True),
             "observed-page-authorization-failed"),
            ("global_snapshot", lambda page: page.update(global_snapshot=True),
             "observed-page-authorization-failed"),
            ("candidate_id", lambda page: page["rows"][0].update(candidate_id="observed:dropify:other:id"),
             "observed-candidate-identity-mismatch"),
            ("currency", lambda page: page["rows"][0].update(price_currency="COP"),
             "observed-price-currency-not-verified"),
            ("scored", lambda page: page["rows"][0]["screening"].update(score_bps=8000),
             "observed-screening-authorized"),
            ("eligible", lambda page: page["rows"][0]["screening"].update(eligible_for_test=True),
             "observed-screening-authorized"),
            ("bad-source-digest", lambda page: page["rows"][0].update(source_digest="bad"),
             "invalid-observed-provenance-digest"),
            ("extra-row-field", lambda page: page["rows"][0].update(unreviewed=True),
             "invalid-observed-row"),
        )
        for name, mutate, reason in mutations:
            with self.subTest(name=name):
                page = observed_page()
                mutate(page)
                with self.assertRaisesRegex(ValueError, reason):
                    normalize_observed_page(page, now=self.NOW)

    def test_observed_page_rejects_duplicate_stale_future_and_bad_pagination(self):
        page = observed_page()
        page["rows"].append(dict(page["rows"][0]))
        page["row_count"] = 2
        with self.assertRaisesRegex(ValueError, "duplicate-observed-candidate-id"):
            normalize_observed_page(page, now=self.NOW)

        page = observed_page()
        page["next_offset"] = 1
        with self.assertRaisesRegex(ValueError, "invalid-observed-pagination"):
            normalize_observed_page(page, now=self.NOW)

        page = observed_page()
        template = page["rows"][0]
        page["rows"] = []
        for index in range(21):
            row = dict(template)
            row["external_id"] = f"fixture-{index:03}"
            row["candidate_id"] = (
                "observed:dropify:store-fixture-01:" + row["external_id"]
            )
            page["rows"].append(row)
        page["row_count"] = len(page["rows"])
        with self.assertRaisesRegex(ValueError, "invalid-observed-page-size"):
            normalize_observed_page(page, now=self.NOW)

        page = observed_page()
        page["captured_at"] = "2026-12-04T21:00:00Z"
        page["rows"][0]["captured_at"] = page["captured_at"]
        page["rows"][0]["last_seen"] = page["captured_at"]
        with self.assertRaisesRegex(ValueError, "stale-or-future-observed-page"):
            normalize_observed_page(page, now=self.NOW)

        page = observed_page()
        page["captured_at"] = "2026-12-05T23:00:00Z"
        with self.assertRaisesRegex(ValueError, "stale-or-future-observed-page"):
            normalize_observed_page(page, now=self.NOW)

        page = observed_page()
        page["offset"] = 1
        with self.assertRaisesRegex(ValueError, "invalid-observed-pagination"):
            normalize_observed_page(page, now=self.NOW)

    def test_observed_page_rejects_missing_fields_and_oversized_payload(self):
        page = observed_page()
        del page["rows"][0]["receipt_ref"]
        with self.assertRaisesRegex(ValueError, "invalid-observed-row"):
            normalize_observed_page(page, now=self.NOW)

        page = observed_page()
        page["rows"][0]["title"] = "x" * (128 * 1024)
        with self.assertRaisesRegex(ValueError, "run-input-too-large"):
            normalize_observed_page(page, now=self.NOW)


class BifAdapterIntegrationTests(unittest.TestCase):
    @unittest.skipUnless(BIF_INTEGRATION_AVAILABLE, "BIF file-lock integration runs in Linux CI.")
    def test_real_bif_filter_fixture_flows_into_bba_without_invented_economics(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            receipts = LocalReceipts.initialize(root / "receipts.sqlite")
            history = LocalHistory.initialize(root / "history.sqlite")
            census = LocalCensus(receipts, "fixture-bba-adapter-fixture")
            census.initialize(max_page=1)
            plan = census.start_window(
                last=1, until=BIF_NOW + 600, now=BIF_NOW,
                operator="ci", source_ref="fixture-bba-adapter",
            )
            attempt = census.reserve(1, now=BIF_NOW)["attempt"]
            page = json.loads(bif_raw(plan, 1, BIF_NOW, count=1))
            page["rows"][0].update(categories=["Hogar"], simple_stock=12)
            census.persist(1, attempt, json.dumps(page).encode(), now=BIF_NOW)
            census.close_window(now=BIF_NOW)
            ingest_fixture(history, census, now=BIF_NOW)

            filtered = screen(history, now=BIF_NOW)
            candidates = bif_candidates(history, now=BIF_NOW)
            run = build_run_input(
                filtered, candidates, run_id="bba-bif-adapter-fixture-001"
            )
            self.assertEqual(run["schema"], "bakata-bba-run-v2")
            context = normalize_input(run)
            self.assertEqual(context["bif_filter"]["mode"], "synthetic")
            self.assertFalse(context["bif_filter"]["commercial_authorized"])
            self.assertEqual(len(context["candidates"]), 1)
            self.assertEqual(context["candidates"][0]["stock_reported"], 12)
            self.assertEqual(
                context["candidates"][0]["screening"]["status"],
                "insufficient-evidence",
            )
            self.assertIsNone(context["candidates"][0]["screening"]["score_bps"])
            self.assertIsNone(context["economics"][candidates[0].candidate_id]["max_cac_minor"])
            self.assertIn(
                "missing-explicit-campaign-inputs",
                context["economics"][candidates[0].candidate_id]["reasons"],
            )
            self.assertFalse(context["execution_enabled"])
            history.close()
            receipts.close()

    @unittest.skipUnless(BIF_INTEGRATION_AVAILABLE, "BIF file-lock integration runs in Linux CI.")
    def test_changed_page_evidence_cannot_be_attached_to_bif_shortlist(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            receipts = LocalReceipts.initialize(root / "receipts.sqlite")
            history = LocalHistory.initialize(root / "history.sqlite")
            census = LocalCensus(receipts, "fixture-bba-adapter-mismatch")
            census.initialize(max_page=1)
            plan = census.start_window(
                last=1, until=BIF_NOW + 600, now=BIF_NOW,
                operator="ci", source_ref="fixture-bba-adapter",
            )
            attempt = census.reserve(1, now=BIF_NOW)["attempt"]
            page = json.loads(bif_raw(plan, 1, BIF_NOW, count=1))
            page["rows"][0].update(categories=["Hogar"], simple_stock=12)
            census.persist(1, attempt, json.dumps(page).encode(), now=BIF_NOW)
            census.close_window(now=BIF_NOW)
            ingest_fixture(history, census, now=BIF_NOW)
            filtered = screen(history, now=BIF_NOW)
            candidates = bif_candidates(history, now=BIF_NOW)
            altered = (replace(candidates[0], source_digest="f" * 64),)
            with self.assertRaisesRegex(ValueError, "do not match"):
                build_run_input(
                    filtered, altered, run_id="bba-bif-adapter-mismatch-001"
                )
            history.close()
            receipts.close()


class ReadOnlyToolTests(unittest.TestCase):
    def setUp(self):
        self.context = normalize_input(raw_input())
        self.toolbox = ReadOnlyToolbox(self.context)

    def test_only_allowlisted_tools_and_exact_arguments_execute(self):
        market = self.toolbox.execute(
            "read_market_evidence",
            {"candidate_id": "synthetic:dropify:7:1"},
            allowed_tools=AGENT_BY_ID["market"].allowed_tools,
        )
        self.assertEqual(market["domain"], "market")
        self.assertFalse(market["facts"]["note"].startswith("real"))
        self.assertTrue(market["citation_guide"])
        self.assertTrue(market["citation_guide"][0]["id"].startswith("EV-"))
        self.assertEqual(len(market["refs"]), 1)
        self.assertTrue(market["refs"][0].startswith("EV-"))
        with self.assertRaisesRegex(ValueError, "Tool is not allowed"):
            self.toolbox.execute(
                "read_stock", {"candidate_id": "synthetic:dropify:7:1"},
                allowed_tools=AGENT_BY_ID["market"].allowed_tools,
            )
        with self.assertRaisesRegex(ValueError, "Tool arguments"):
            self.toolbox.execute(
                "read_stock", {"candidate_id": "synthetic:dropify:7:1", "write": True},
                allowed_tools=AGENT_BY_ID["inventory"].allowed_tools,
            )

    def test_economics_tool_is_deterministic_and_never_authorizes_spend(self):
        result = self.toolbox.execute(
            "calculate_max_cac", {"candidate_id": "synthetic:dropify:7:1"},
            allowed_tools=AGENT_BY_ID["growth"].allowed_tools,
        )
        self.assertEqual(result["max_cac_minor"], 1550000)
        self.assertFalse(result["spend_authorized"])


class BedrockToolLoopTests(unittest.TestCase):
    def setUp(self):
        self.context = normalize_input(raw_input())
        self.toolbox = ReadOnlyToolbox(self.context)

    def test_realistic_converse_tool_result_round_trip_is_bounded(self):
        tool_request = {
            "toolUse": {
                "toolUseId": "tooluse-fixture-001",
                "name": "get_policy_limits",
                "input": {},
            }
        }
        client = FakeClient([
            response("director", stop_reason="tool_use", content=[tool_request], request_id="req-1"),
            response("director", input_tokens=12, output_tokens=6, request_id="req-2"),
        ])
        report, usage = BedrockAgentRunner(client).run("director", self.context, self.toolbox)
        self.assertEqual(report["runtime_status"], "completed")
        self.assertEqual(usage["tool_call_count"], 1)
        self.assertEqual(usage["request_count"], 2)
        self.assertEqual(usage["total_tokens"], 33)
        self.assertEqual(len(client.calls), 2)
        tool_result = client.calls[1]["messages"][-1]["content"][0]["toolResult"]
        self.assertEqual(tool_result["toolUseId"], "tooluse-fixture-001")
        self.assertIn('"spend_authorized":false', tool_result["content"][0]["text"])

    def test_gpt_oss_uses_low_reasoning_and_strict_terminal_report_tool(self):
        final = final_message("bba-fixture-run-001", "market")
        client = FakeClient([
            response("market", stop_reason="tool_use", content=[{
                "toolUse": {
                    "toolUseId": "market-evidence",
                    "name": "read_market_evidence",
                    "input": {"candidate_id": "synthetic:dropify:7:1"},
                }
            }], request_id="market-evidence-request"),
            response("market", stop_reason="tool_use", content=[{
                "toolUse": {
                    "toolUseId": "market-report",
                    "name": "submit_agent_report",
                    "input": final,
                }
            }], request_id="market-report-request"),
        ])

        report, usage = BedrockAgentRunner(client).run("market", self.context, self.toolbox)

        self.assertEqual(report["runtime_status"], "completed")
        self.assertEqual(report["agent_id"], "market")
        self.assertEqual(usage["request_count"], 2)
        self.assertEqual(usage["tool_call_count"], 2)
        self.assertEqual(
            client.calls[0]["additionalModelRequestFields"],
            {"reasoning_effort": "low"},
        )
        report_spec = next(
            item["toolSpec"]
            for item in client.calls[1]["toolConfig"]["tools"]
            if item["toolSpec"]["name"] == "submit_agent_report"
        )
        self.assertTrue(report_spec["strict"])
        self.assertEqual(
            client.calls[1]["toolConfig"]["toolChoice"],
            {"any": {}},
        )

    def test_inventory_gpt_oss20b_request_schema_and_report_path_are_reproducible(self):
        final = final_message("bba-fixture-run-001", "inventory")
        client = FakeClient([
            response("inventory", stop_reason="tool_use", content=[{
                "toolUse": {
                    "toolUseId": "inventory-stock-read",
                    "name": "read_stock",
                    "input": {"candidate_id": "synthetic:dropify:7:1"},
                }
            }], request_id="inventory-stock-read-request"),
            response("inventory", stop_reason="tool_use", content=[{
                "toolUse": {
                    "toolUseId": "inventory-final-report",
                    "name": "submit_agent_report",
                    "input": final,
                }
            }], request_id="inventory-final-report-request"),
        ])
        report, usage = BedrockAgentRunner(client).run(
            "inventory", self.context, self.toolbox
        )

        self.assertEqual(report["runtime_status"], "completed")
        self.assertEqual(usage["request_count"], 2)
        self.assertEqual(client.calls[0]["modelId"], MODEL_GPT_OSS_20B)
        self.assertEqual(
            client.calls[0]["additionalModelRequestFields"],
            {"reasoning_effort": "low"},
        )
        self.assertEqual(
            [item["toolSpec"]["name"]
             for item in client.calls[0]["toolConfig"]["tools"]],
            list(AGENT_BY_ID["inventory"].allowed_tools),
        )
        report_spec = next(
            item["toolSpec"]
            for item in client.calls[1]["toolConfig"]["tools"]
            if item["toolSpec"]["name"] == "submit_agent_report"
        )
        self.assertTrue(report_spec["strict"])
        self.assertFalse(report_spec["inputSchema"]["json"]["additionalProperties"])
        self.assertEqual(
            client.calls[1]["toolConfig"]["toolChoice"], {"any": {}}
        )
        stock_result = json.loads(
            client.calls[1]["messages"][-1]["content"][0]["toolResult"]
            ["content"][0]["text"]
        )
        self.assertEqual(stock_result["source"], "synthetic-bif-capture")
        self.assertFalse(stock_result["current_inventory_verified"])

    def test_inventory_validation_exception_is_not_retried_or_fallen_back(self):
        client = FakeClient([ProviderError("ValidationException")])
        with self.assertRaisesRegex(
            AgentRunError, "bedrock-ValidationException"
        ) as caught:
            BedrockAgentRunner(client).run(
                "inventory", self.context, self.toolbox
            )
        telemetry = caught.exception.telemetry
        self.assertEqual(telemetry["request_count"], 1)
        self.assertEqual(telemetry["retry_count"], 0)
        self.assertEqual(telemetry["fallback_count"], 0)
        self.assertTrue(telemetry["usage_uncertain"])
        self.assertEqual(len(client.calls), 1)

    def test_nova_report_tool_is_locally_validated_without_unsupported_strict_mode(self):
        final = final_message("bba-fixture-run-001", "creative")
        client = FakeClient([
            response("creative", stop_reason="tool_use", content=[{
                "toolUse": {
                    "toolUseId": "creative-evidence",
                    "name": "get_candidate_evidence",
                    "input": {"candidate_id": "synthetic:dropify:7:1"},
                }
            }]),
            response("creative", stop_reason="tool_use", content=[{
                "toolUse": {
                    "toolUseId": "creative-report",
                    "name": "submit_agent_report",
                    "input": final,
                }
            }]),
        ])

        report, usage = BedrockAgentRunner(client).run("creative", self.context, self.toolbox)

        report_spec = next(
            item["toolSpec"]
            for item in client.calls[1]["toolConfig"]["tools"]
            if item["toolSpec"]["name"] == "submit_agent_report"
        )
        self.assertNotIn("strict", report_spec)
        self.assertNotIn("additionalModelRequestFields", client.calls[0])
        self.assertEqual(report["runtime_status"], "completed")
        self.assertEqual(usage["tool_call_count"], 2)

    def test_report_tool_cannot_claim_commercial_actions(self):
        invalid = final_message("bba-fixture-run-001", "market")
        invalid["actions_taken"] = ["publish"]
        client = FakeClient([
            response("market", stop_reason="tool_use", content=[{
                "toolUse": {
                    "toolUseId": "market-evidence",
                    "name": "read_market_evidence",
                    "input": {"candidate_id": "synthetic:dropify:7:1"},
                }
            }]),
            response("market", stop_reason="tool_use", content=[{
                "toolUse": {
                    "toolUseId": "market-invalid-report",
                    "name": "submit_agent_report",
                    "input": invalid,
                }
            }]),
        ])

        with self.assertRaises(AgentRunError) as error:
            BedrockAgentRunner(client).run("market", self.context, self.toolbox)

        self.assertEqual(error.exception.reason_code, "agent-output-authorization-failed")
        self.assertEqual(error.exception.telemetry["tool_call_count"], 2)

    def test_report_tool_is_terminal_after_two_evidence_round_trips(self):
        final = final_message("bba-fixture-run-001", "market")
        client = FakeClient([
            response("market", stop_reason="tool_use", content=[{
                "toolUse": {
                    "toolUseId": "market-evidence",
                    "name": "read_market_evidence",
                    "input": {"candidate_id": "synthetic:dropify:7:1"},
                }
            }]),
            response("market", stop_reason="tool_use", content=[{
                "toolUse": {
                    "toolUseId": "candidate-evidence",
                    "name": "get_candidate_evidence",
                    "input": {"candidate_id": "synthetic:dropify:7:1"},
                }
            }]),
            response("market", stop_reason="tool_use", content=[{
                "toolUse": {
                    "toolUseId": "market-report",
                    "name": "submit_agent_report",
                    "input": final,
                }
            }]),
        ])

        report, usage = BedrockAgentRunner(client).run("market", self.context, self.toolbox)

        self.assertEqual(report["runtime_status"], "completed")
        self.assertEqual(usage["request_count"], 3)
        self.assertEqual(usage["tool_call_count"], 3)
        self.assertEqual(
            [item["toolSpec"]["name"] for item in client.calls[2]["toolConfig"]["tools"]],
            ["submit_agent_report"],
        )
        self.assertEqual(
            client.calls[2]["toolConfig"]["toolChoice"],
            {"tool": {"name": "submit_agent_report"}},
        )

    def test_compact_evidence_alias_is_normalized_to_verified_sha256_reference(self):
        alias = next(iter(self.toolbox.evidence_alias_map))
        final = final_message("bba-fixture-run-001", "product_hunter")
        final["evidence_refs"] = [alias]
        final["facts"][0]["evidence_refs"] = [alias]
        final["hypotheses"][0]["evidence_refs"] = [alias]
        client = FakeClient([
            response("product_hunter", stop_reason="tool_use", content=[{
                "toolUse": {
                    "toolUseId": "tooluse-candidate",
                    "name": "get_candidate_evidence",
                    "input": {"candidate_id": "synthetic:dropify:7:1"},
                }
            }]),
            response("product_hunter", content=[{"text": json.dumps(final)}]),
        ])
        report, _ = BedrockAgentRunner(client).run(
            "product_hunter", self.context, self.toolbox
        )
        self.assertEqual(
            report["evidence_refs"],
            [self.toolbox.evidence_alias_map[alias]],
        )
        self.assertEqual(
            report["facts"][0]["evidence_refs"],
            [self.toolbox.evidence_alias_map[alias]],
        )
        tool_result = json.loads(
            client.calls[1]["messages"][-1]["content"][0]["toolResult"]["content"][0]["text"]
        )
        self.assertTrue(any(item["id"] == alias for item in tool_result["citation_guide"]))

    def test_two_sequential_read_only_tools_complete_within_three_turn_budget(self):
        final = final_message("bba-fixture-run-001", "customer_experience")
        client = FakeClient([
            response("customer_experience", stop_reason="tool_use", content=[{
                "toolUse": {
                    "toolUseId": "tooluse-candidate-cx",
                    "name": "get_candidate_evidence",
                    "input": {"candidate_id": "synthetic:dropify:7:1"},
                }
            }], request_id="cx-turn-1"),
            response("customer_experience", stop_reason="tool_use", content=[{
                "toolUse": {
                    "toolUseId": "tooluse-policy-cx",
                    "name": "read_customer_policy",
                    "input": {"candidate_id": "synthetic:dropify:7:1"},
                }
            }], request_id="cx-turn-2"),
            response("customer_experience", content=[{"text": json.dumps(final)}],
                     request_id="cx-turn-3"),
        ])
        report, usage = BedrockAgentRunner(client).run(
            "customer_experience", self.context, self.toolbox
        )
        self.assertEqual(report["runtime_status"], "completed")
        self.assertEqual(usage["request_count"], 3)
        self.assertEqual(usage["tool_call_count"], 2)
        self.assertEqual(usage["request_ids"], ["cx-turn-1", "cx-turn-2", "cx-turn-3"])

    def test_one_disallowed_tool_batch_is_rejected_then_agent_recovers(self):
        final = final_message("bba-fixture-run-001", "inventory")
        client = FakeClient([
            response("inventory", stop_reason="tool_use", content=[{
                "toolUse": {
                    "toolUseId": "inventory-stock",
                    "name": "read_stock",
                    "input": {"candidate_id": "synthetic:dropify:7:1"},
                }
            }], request_id="inventory-stock-request"),
            response("inventory", stop_reason="tool_use", content=[{
                "toolUse": {
                    "toolUseId": "inventory-invalid",
                    "name": "read_inventory_evidence",
                    "input": {"candidate_id": "synthetic:dropify:7:1"},
                }
            }], request_id="inventory-invalid-request"),
            response("inventory", stop_reason="tool_use", content=[{
                "toolUse": {
                    "toolUseId": "inventory-report",
                    "name": "submit_agent_report",
                    "input": final,
                }
            }], request_id="inventory-report-request"),
        ])

        report, usage = BedrockAgentRunner(client).run(
            "inventory", self.context, self.toolbox
        )

        self.assertEqual(report["runtime_status"], "completed")
        self.assertEqual(usage["request_count"], 3)
        self.assertEqual(usage["tool_call_count"], 2)
        rejected = client.calls[2]["messages"][-1]["content"][0]["toolResult"]
        self.assertEqual(rejected["status"], "error")
        rejected_json = json.loads(rejected["content"][0]["text"])
        self.assertEqual(rejected_json["error"], "tool-request-rejected")
        self.assertNotIn("read_inventory_evidence", rejected["content"][0]["text"])

    def test_mixed_report_batch_is_rejected_without_blocking_terminal_report(self):
        final = final_message("bba-fixture-run-001", "director")
        client = FakeClient([
            response("director", stop_reason="tool_use", content=[
                {
                    "toolUse": {
                        "toolUseId": "director-early-report",
                        "name": "submit_agent_report",
                        "input": final,
                    }
                },
                {
                    "toolUse": {
                        "toolUseId": "director-reports",
                        "name": "get_agent_reports",
                        "input": {},
                    }
                },
            ], request_id="director-mixed-request"),
            response("director", stop_reason="tool_use", content=[{
                "toolUse": {
                    "toolUseId": "director-final-report",
                    "name": "submit_agent_report",
                    "input": final,
                }
            }], request_id="director-final-request"),
        ])

        report, usage = BedrockAgentRunner(client).run(
            "director", self.context, self.toolbox
        )

        self.assertEqual(report["runtime_status"], "completed")
        self.assertEqual(usage["request_count"], 2)
        self.assertEqual(usage["tool_call_count"], 2)
        tool_results = client.calls[1]["messages"][-1]["content"]
        self.assertEqual(
            [item["toolResult"]["toolUseId"] for item in tool_results],
            ["director-early-report", "director-reports"],
        )
        by_id = {item["toolResult"]["toolUseId"]: item["toolResult"] for item in tool_results}
        self.assertNotIn("status", by_id["director-reports"])
        self.assertEqual(by_id["director-early-report"]["status"], "error")
        report_error = json.loads(by_id["director-early-report"]["content"][0]["text"])
        self.assertEqual(report_error["error"], "report-tool-must-be-requested-alone")

    def test_model_cannot_call_a_tool_outside_its_allowlist(self):
        invalid_request = response(
            "inventory",
            stop_reason="tool_use",
            content=[{"toolUse": {
                "toolUseId": "tooluse-invalid",
                "name": "calculate_max_cac",
                "input": {"candidate_id": "synthetic:dropify:7:1"},
            }}],
        )
        client = FakeClient([invalid_request, invalid_request])
        with self.assertRaises(AgentRunError) as error:
            BedrockAgentRunner(client).run("inventory", self.context, self.toolbox)
        self.assertEqual(error.exception.reason_code, "agent-requested-disallowed-tool")
        self.assertEqual(error.exception.telemetry["tool_call_count"], 0)

    def test_throttling_retries_once_without_counting_a_model_turn(self):
        sleeps = []
        client = FakeClient([
            ProviderError("ThrottlingException", "throttle-request"),
            response("market", request_id="retried-request"),
        ])
        _, usage = BedrockAgentRunner(
            client,
            sleep=sleeps.append,
        ).run("market", self.context, self.toolbox)
        self.assertEqual(usage["request_count"], 2)
        self.assertEqual(usage["retry_count"], 1)
        self.assertEqual(usage["fallback_count"], 0)
        self.assertEqual(usage["request_ids"], ["throttle-request", "retried-request"])
        self.assertEqual(len(sleeps), 1)

    def test_authorization_failure_uses_one_allowlisted_fallback(self):
        client = FakeClient([
            ProviderError("AccessDeniedException"),
            response("market", request_id="fallback-request"),
        ])
        _, usage = BedrockAgentRunner(client, sleep=lambda _: None).run(
            "market", self.context, self.toolbox
        )
        self.assertEqual(usage["request_count"], 2)
        self.assertEqual(usage["fallback_count"], 1)
        self.assertEqual(usage["model_ids"], [MODEL_GPT_OSS_120B, MODEL_GPT_OSS_20B])
        self.assertEqual(
            [call["modelId"] for call in client.calls],
            [MODEL_GPT_OSS_120B, MODEL_GPT_OSS_20B],
        )

    def test_ambiguous_timeout_is_not_retried_or_fallen_back(self):
        class ReadTimeout(Exception):
            pass

        client = FakeClient([ReadTimeout("response outcome unknown")])
        with self.assertRaises(AgentRunError) as error:
            BedrockAgentRunner(client, sleep=lambda _: None).run(
                "market", self.context, self.toolbox
            )
        self.assertEqual(error.exception.telemetry["request_count"], 1)
        self.assertEqual(error.exception.telemetry["fallback_count"], 0)
        self.assertTrue(error.exception.telemetry["usage_uncertain"])
        self.assertEqual(len(client.calls), 1)


class MultiAgentOrchestrationTests(unittest.TestCase):
    def test_all_twelve_agents_collaborate_and_checkpoint_without_side_effects(self):
        context = normalize_input(raw_input())
        responses = []
        for index, agent_id in enumerate(PIPELINE_ORDER):
            if agent_id == "director":
                responses.append(response("director", stop_reason="tool_use", content=[{
                    "toolUse": {
                        "toolUseId": "tooluse-reports",
                        "name": "get_agent_reports",
                        "input": {},
                    }
                }], request_id="director-tool"))
                responses.append(response("director", request_id="director-final"))
            else:
                responses.append(response(agent_id, request_id="req-" + str(index)))
        client = FakeClient(responses)
        memory = FakeMemory()
        result = run_agents(context, client, memory_store=memory)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["completed_agent_count"], 12)
        self.assertEqual(result["usage"]["request_count"], 13)
        self.assertEqual(result["usage"]["tool_call_count"], 1)
        self.assertEqual(result["usage"]["total_tokens"], 195)
        decision = result["decision_summary"]
        self.assertEqual(decision["mode"], "synthetic")
        self.assertFalse(decision["commercial_authorized"])
        self.assertEqual(
            decision["candidates"][0]["economics"]["max_cac_minor"],
            1550000,
        )
        self.assertFalse(decision["portfolio"]["spend_authorized"])
        self.assertFalse(decision["portfolio"]["woo_mutation"])
        self.assertTrue(result["human_approval_required"])
        self.assertFalse(result["execution_enabled"])
        self.assertFalse(result["commercial_authorized"])
        self.assertEqual(result["actions_taken"], [])
        self.assertEqual(len(memory.checkpoints), 12)
        self.assertIs(memory.finished, result)
        director_tool_result = client.calls[-1]["messages"][-1]["content"][0]["toolResult"]
        reports = json.loads(director_tool_result["content"][0]["text"])["reports"]
        self.assertEqual(len(reports), 11)
        self.assertEqual(reports[0]["agent_id"], "product_hunter")

    def test_interrupted_run_reuses_checkpoints_and_blocks_uncertain_agent(self):
        context = normalize_input(raw_input())
        table = MemoryTests.FakeTable()
        fixed = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)
        first_attempt = DynamoRunMemory(table, clock=lambda: fixed)
        self.assertTrue(first_attempt.claim(context["run_id"], context["input_digest"]))
        first_report = {
            **final_message(context["run_id"], "product_hunter"),
            "runtime_status": "completed",
        }
        first_usage = {
            "agent_id": "product_hunter",
            "model_id": model_assignments()["product_hunter"],
            "model_ids": [model_assignments()["product_hunter"]],
            "status": "completed",
            "request_count": 1,
            "tool_call_count": 0,
            "input_tokens": 10,
            "output_tokens": 5,
            "total_tokens": 15,
            "elapsed_ms": 1,
            "request_ids": ["checkpoint-request"],
            "fallback_count": 0,
            "fallback_errors": [],
            "retry_count": 0,
            "usage_uncertain": False,
            "cost_usd": None,
            "cost_note": "No tariff configured.",
        }
        first_attempt.checkpoint(
            context["run_id"], "product_hunter", first_report, first_usage,
            input_digest=context["input_digest"],
        )
        first_attempt.begin_agent(context["run_id"], "market")
        first_attempt.interrupt(context["run_id"], "fixture-interruption")

        resumed = DynamoRunMemory(table, clock=lambda: fixed)
        self.assertTrue(resumed.claim(context["run_id"], context["input_digest"]))
        self.assertTrue(resumed.resumed)
        self.assertEqual(resumed.attempt_number, 2)
        self.assertEqual(resumed.recovery_uncertain_agent, "market")
        client = FakeClient([
            response(agent_id, request_id="resume-" + agent_id)
            for agent_id in PIPELINE_ORDER
            if agent_id not in {"product_hunter", "market"}
        ])

        result = run_agents(context, client, memory_store=resumed)

        self.assertEqual(len(client.calls), 10)
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["blocked_agents"], ["market"])
        self.assertEqual(result["runtime_trace"]["attempt"], 2)
        self.assertTrue(result["runtime_trace"]["resumed"])
        self.assertEqual(
            result["reports"][0]["summary"],
            first_report["summary"],
        )
        self.assertEqual(result["reports"][1]["missing_data"], ["prior-agent-outcome-uncertain"])
        self.assertEqual(result["usage"]["request_count"], 11)
        self.assertEqual(result["persistence_status"], "saved")
        checkpoint_items = [
            item for item in table.items if item.get("kind") == "agent-checkpoint"
        ]
        self.assertEqual(len(checkpoint_items), 12)
        run_item = next(item for item in table.items if item.get("kind") == "run-memory")
        persisted = json.loads(run_item["payload"])
        self.assertEqual(len(persisted["telemetry"]), 12)
        self.assertIn("request_ids", persisted["telemetry"][0])
        self.assertNotIn("prompt", run_item["payload"])


class MemoryTests(unittest.TestCase):
    class ConditionalFailure(Exception):
        response = {"Error": {"Code": "ConditionalCheckFailedException"}}

    class FakeTable:
        def __init__(self):
            self.items = []
            self.put_calls = []
            self.update_calls = []
            self.query_items = []

        def put_item(self, **kwargs):
            self.put_calls.append(kwargs)
            item = kwargs["Item"]
            for old in self.items:
                if old["pk"] == item["pk"] and old["sk"] == item["sk"]:
                    if item["sk"] == "LOCK#GLOBAL" and old.get("expires_at", 0) < kwargs.get(
                        "ExpressionAttributeValues", {}
                    ).get(":now", 0):
                        old.update(item)
                        return
                    raise MemoryTests.ConditionalFailure()
            self.items.append(item)

        def query(self, **kwargs):
            values = kwargs.get("ExpressionAttributeValues", {})
            expression = kwargs.get("KeyConditionExpression", "")
            if ":sk" in values:
                matches = [
                    item for item in self.items
                    if item["pk"] == values[":pk"] and item["sk"] == values[":sk"]
                ]
            elif ":prefix" in values:
                prefix = values[":prefix"]
                if prefix == "RUN#" and self.query_items:
                    matches = list(self.query_items)
                else:
                    matches = [
                        item for item in self.items
                        if item.get("pk", TENANT_PK) == values[":pk"]
                        and item.get("sk", "").startswith(prefix)
                    ]
                if kwargs.get("ScanIndexForward") is False:
                    matches.sort(key=lambda item: item.get("sk", ""), reverse=True)
            else:
                matches = []
            limit = kwargs.get("Limit")
            if isinstance(limit, int):
                matches = matches[:limit]
            return {"Items": matches}

        def update_item(self, **kwargs):
            self.update_calls.append(kwargs)
            key = kwargs["Key"]
            item = next(
                old for old in self.items
                if old["pk"] == key["pk"] and old["sk"] == key["sk"]
            )
            values = kwargs["ExpressionAttributeValues"]
            expression = kwargs["UpdateExpression"]
            if key["sk"] == "LOCK#GLOBAL":
                item["status"] = values[":status"]
                item["expires_at"] = values[":expires"]
            elif "#attempt" in expression:
                item["status"] = values[":running"]
                item["lease_expires_at"] = values[":lease"]
                item["attempt"] = item.get("attempt", values[":zero"]) + values[":one"]
            elif "SET active_agent" in expression:
                item["active_agent"] = values[":agent"]
                item["active_agent_started_at"] = values[":started"]
                item["lease_expires_at"] = values[":lease"]
            elif ":interrupted" in values:
                item["status"] = values[":interrupted"]
                item["lease_expires_at"] = values[":expired"]
                item["interrupted_at"] = values[":at"]
                item["error_code"] = values[":error"]
            elif "finished_at" in expression:
                item["status"] = values[":status"]
                item["finished_at"] = values[":finished"]
                item["lease_expires_at"] = values[":expired"]
                item.pop("active_agent", None)
                item.pop("active_agent_started_at", None)
            elif expression.startswith("REMOVE active_agent"):
                item.pop("active_agent", None)
                item.pop("active_agent_started_at", None)

    def test_dynamodb_memory_claim_checkpoint_ttl_and_redaction(self):
        table = self.FakeTable()
        fixed = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)
        memory = DynamoRunMemory(table, clock=lambda: fixed)
        self.assertTrue(memory.claim("bba-fixture-run-001", DIGEST_A))
        duplicate = DynamoRunMemory(table, clock=lambda: fixed)
        self.assertFalse(duplicate.claim("bba-fixture-run-001", DIGEST_A))
        self.assertEqual(duplicate.claim_failure_reason, "another-bba-run-is-active")
        output = {
            **final_message("bba-fixture-run-001", "market"),
            "runtime_status": "completed",
        }
        usage = {
            "model_id": MODEL_GPT_OSS_120B,
            "input_tokens": 100,
            "output_tokens": 50,
            "tool_call_count": 1,
        }
        memory.checkpoint("bba-fixture-run-001", "market", output, usage)
        result = {
            "run_id": "bba-fixture-run-001",
            "input_digest": DIGEST_A,
            "status": "completed",
            "reports": [output],
            "usage": {
                "agent_count": 12, "request_count": 13,
                "tool_call_count": 1, "input_tokens": 1000,
                "output_tokens": 300, "total_tokens": 1300,
            },
        }
        memory.finish(result)
        self.assertEqual(len(table.items), 4)
        checkpoint = table.items[2]
        self.assertEqual(checkpoint["pk"], TENANT_PK)
        self.assertEqual(checkpoint["expires_at"], int(fixed.timestamp()) + 30 * 86400)
        saved_checkpoint = json.loads(checkpoint["payload"])
        self.assertEqual(saved_checkpoint["report"]["actions_taken"], [])
        self.assertNotIn("prompt", checkpoint["payload"])
        run_lock = next(item for item in table.items if item["sk"] == "LOCK#bba-fixture-run-001")
        self.assertEqual(run_lock["expires_at"], int(fixed.timestamp()) + 30 * 86400)
        self.assertTrue(table.update_calls)
        self.assertEqual(table.items[0]["expires_at"], int(fixed.timestamp()) - 1)

    def test_global_lease_serializes_distinct_runs_and_reopens_after_release(self):
        table = self.FakeTable()
        fixed = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)
        memory = DynamoRunMemory(table, clock=lambda: fixed)
        self.assertTrue(memory.claim("bba-first-run-001", DIGEST_A))
        self.assertFalse(memory.claim("bba-second-run-001", DIGEST_B))
        self.assertEqual(memory.claim_failure_reason, "another-bba-run-is-active")
        memory._release_global("bba-first-run-001", fixed, "complete")
        self.assertTrue(memory.claim("bba-second-run-001", DIGEST_B))
        memory._release_global("bba-second-run-001", fixed, "complete")
        self.assertFalse(memory.claim("bba-first-run-001", DIGEST_A))
        self.assertEqual(memory.claim_failure_reason, "duplicate-run-id")

    def test_duplicate_scheduled_delivery_and_recovery_attempts_are_bounded(self):
        table = self.FakeTable()
        fixed = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)
        run_id = "schedule-20261205T120000Z"
        digest = DIGEST_A
        first = DynamoRunMemory(table, clock=lambda: fixed)
        self.assertTrue(first.claim(run_id, digest))
        self.assertFalse(first.claim("schedule-20261205T120000Z", digest))
        self.assertEqual(first.claim_failure_reason, "another-bba-run-is-active")
        first.interrupt(run_id, "fixture-interruption")

        second = DynamoRunMemory(table, clock=lambda: fixed)
        self.assertTrue(second.claim(run_id, digest))
        self.assertEqual(second.attempt_number, 2)
        second.interrupt(run_id, "fixture-interruption")

        third = DynamoRunMemory(table, clock=lambda: fixed)
        self.assertTrue(third.claim(run_id, digest))
        self.assertEqual(third.attempt_number, 3)
        third.interrupt(run_id, "fixture-interruption")

        fourth = DynamoRunMemory(table, clock=lambda: fixed)
        self.assertFalse(fourth.claim(run_id, digest))
        self.assertEqual(fourth.claim_failure_reason, "recovery-attempt-limit")

    def test_recent_memory_converts_dynamodb_decimals_to_json_safe_counts(self):
        table = self.FakeTable()
        table.query_items = [{
            "run_id": "bba-prior-run-001",
            "status": "blocked",
            "summary": "Prior synthetic run",
            "input_digest": DIGEST_A,
            "usage": {
                "agent_count": Decimal("0"),
                "request_count": Decimal("23"),
                "tool_call_count": Decimal("11"),
                "input_tokens": Decimal("1000"),
                "output_tokens": Decimal("500"),
                "total_tokens": Decimal("1500"),
                "ignored_field": Decimal("99"),
            },
            "created_at": "2026-12-05T05:00:00+00:00",
        }]
        recent = DynamoRunMemory(table).recent()
        self.assertEqual(recent[0]["usage"]["request_count"], 23)
        self.assertEqual(recent[0]["usage"]["total_tokens"], 1500)
        self.assertNotIn("ignored_field", recent[0]["usage"])
        json.dumps(recent)


class InputLoadingTests(unittest.TestCase):
    class Body:
        def __init__(self, data):
            self.data = data

        def read(self, size):
            return self.data[:size]

    class FakeS3:
        def __init__(self, data):
            self.data = data
            self.calls = []

        def get_object(self, **kwargs):
            self.calls.append(kwargs)
            return {"Body": InputLoadingTests.Body(self.data), "VersionId": "fixture-version-001"}

    def test_observed_input_requires_and_checks_exact_s3_version_and_byte_sha(self):
        payload = json.dumps(
            observed_page(), ensure_ascii=False, separators=(",", ":")
        ).encode("utf-8")
        expected_sha256 = hashlib.sha256(payload).hexdigest()
        s3 = self.FakeS3(payload)
        raw, provenance = resolve_input_with_provenance(
            {
                "input_ref": "inputs/qa/bif-observed/" + "a" * 64 + "-p0.json",
                "input_version_id": "fixture-version-001",
                "input_sha256": expected_sha256,
                "scheduled": False,
            },
            s3_client=s3,
            bucket="bakata-bba-qa-data-765761474007-us-east-1",
        )
        self.assertEqual(raw["schema"], "bakata-bif-observed-page-v1")
        self.assertEqual(s3.calls[0]["VersionId"], "fixture-version-001")
        self.assertEqual(provenance["version_id"], "fixture-version-001")
        self.assertEqual(provenance["sha256"], expected_sha256)
        self.assertTrue(provenance["pinned"])

        with self.assertRaisesRegex(ValueError, "input-sha256-mismatch"):
            resolve_input_with_provenance(
                {
                    "input_ref": "inputs/qa/bif-observed/" + "a" * 64 + "-p0.json",
                    "input_version_id": "fixture-version-001",
                    "input_sha256": "0" * 64,
                    "scheduled": False,
                },
                s3_client=self.FakeS3(payload),
                bucket="bakata-bba-qa-data-765761474007-us-east-1",
            )
        with self.assertRaisesRegex(ValueError, "input-version-mismatch"):
            resolve_input_with_provenance(
                {
                    "input_ref": "inputs/qa/bif-observed/" + "a" * 64 + "-p0.json",
                    "input_version_id": "different-version",
                    "input_sha256": expected_sha256,
                    "scheduled": False,
                },
                s3_client=self.FakeS3(payload),
                bucket="bakata-bba-qa-data-765761474007-us-east-1",
            )

    def test_observed_input_rejects_inline_or_scheduled_delivery(self):
        with self.assertRaisesRegex(ValueError, "observed-input-requires-pinned-manual-s3"):
            resolve_input_with_provenance({
                "input": observed_page(),
                "scheduled": False,
            })
        payload = json.dumps(observed_page()).encode()
        with self.assertRaisesRegex(ValueError, "observed-input-requires-pinned-manual-s3"):
            resolve_input_with_provenance({
                "input_ref": "inputs/qa/bif-observed/" + "a" * 64 + "-p0.json",
                "input_version_id": "fixture-version-001",
                "input_sha256": hashlib.sha256(payload).hexdigest(),
                "scheduled": True,
            }, s3_client=self.FakeS3(payload),
                bucket="bakata-bba-qa-data-765761474007-us-east-1")

    def test_scheduled_input_uses_fixed_bucket_prefix_and_unique_utc_run_id(self):
        data = json.dumps(raw_input()).encode()
        s3 = self.FakeS3(data)
        result = resolve_input(
            {
                "input_ref": "inputs/qa/current.json",
                "scheduled": True,
                "scheduled_time": "2026-12-05T04:00:00Z",
            },
            s3_client=s3,
            bucket="bakata-bba-qa-data-765761474007-us-east-1",
        )
        self.assertEqual(result["run_id"], "schedule-20261205T040000Z")
        self.assertEqual(s3.calls, [{
            "Bucket": "bakata-bba-qa-data-765761474007-us-east-1",
            "Key": "inputs/qa/current.json",
        }])
        _, provenance = resolve_input_with_provenance(
            {"input_ref": "inputs/qa/current.json"},
            s3_client=s3,
            bucket="bakata-bba-qa-data-765761474007-us-east-1",
        )
        self.assertEqual(provenance["kind"], "s3-versioned")
        self.assertEqual(provenance["version_id"], "fixture-version-001")
        self.assertEqual(len(provenance["sha256"]), 64)

    def test_input_reference_and_duplicate_json_keys_fail_closed(self):
        with self.assertRaisesRegex(ValueError, "invalid-input-reference"):
            resolve_input(
                {"input_ref": "../secrets.json"},
                s3_client=self.FakeS3(b"{}"),
                bucket="bakata-bba-qa-data-765761474007-us-east-1",
            )
        s3 = self.FakeS3(b'{"schema":"one","schema":"two"}')
        with self.assertRaisesRegex(ValueError, "duplicate-input-key"):
            resolve_input(
                {"input_ref": "inputs/qa/current.json"},
                s3_client=s3,
                bucket="bakata-bba-qa-data-765761474007-us-east-1",
            )


class LambdaPackageTests(unittest.TestCase):
    def test_package_is_deterministic_and_contains_only_runtime_source(self):
        with tempfile.TemporaryDirectory() as directory:
            first = Path(directory) / "one.zip"
            second = Path(directory) / "two.zip"
            one = build_lambda_package(first)
            two = build_lambda_package(second)
            self.assertEqual(one["sha256"], two["sha256"])
            with zipfile.ZipFile(first) as archive:
                names = archive.namelist()
                self.assertIn("bba_runtime/lambda_handler.py", names)
                self.assertIn("intelligence/bif_filter.py", names)
                self.assertFalse(any("/tests/" in name or "__pycache__" in name for name in names))
                joined = b"\n".join(archive.read(name) for name in names)
                self.assertNotIn(b"gpt-6-luna", joined.lower())
                self.assertNotIn(b"ergo", joined.lower())


class LambdaHandlerTests(unittest.TestCase):
    def setUp(self):
        self.payload = json.dumps(raw_input(), separators=(",", ":")).encode()
        self.s3 = FakeS3(self.payload)
        self.dynamodb = FakeDynamoResource()
        responses = []
        for agent_id in PIPELINE_ORDER:
            tool_name = AGENT_BY_ID[agent_id].allowed_tools[0]
            arguments = (
                {"candidate_id": "synthetic:dropify:7:1"}
                if "candidate_id" in TOOL_SPECS[tool_name]["properties"]
                else {}
            )
            responses.append(response(
                agent_id,
                stop_reason="tool_use",
                content=[{"toolUse": {
                    "toolUseId": "handler-tool-" + agent_id,
                    "name": tool_name,
                    "input": arguments,
                }}],
                request_id="handler-first-" + agent_id,
            ))
            responses.append(response(
                agent_id,
                content=[{"text": json.dumps(final_message("bba-fixture-run-001", agent_id))}],
                request_id="handler-final-" + agent_id,
            ))
        self.bedrock = FakeClient(responses)

    def _configure(self):
        self.env = patch.dict("os.environ", {
            "AWS_REGION": "us-east-1",
            "BAKATA_BBA_DATA_BUCKET": "bakata-bba-qa-data-765761474007-us-east-1",
            "BAKATA_BBA_MEMORY_TABLE": "bakata-bba-qa-memory",
            "BAKATA_BBA_MODEL_ASSIGNMENTS": "{}",
        })
        self.env.start()
        self.addCleanup(self.env.stop)
        client_factory = patch.object(
            lambda_handler.boto3,
            "client",
            side_effect=lambda service, **kwargs: (
                self.s3 if service == "s3" else self.bedrock
            ),
        )
        resource_factory = patch.object(
            lambda_handler.boto3,
            "resource",
            return_value=self.dynamodb,
        )
        client_factory.start()
        resource_factory.start()
        self.addCleanup(client_factory.stop)
        self.addCleanup(resource_factory.stop)

    def test_authorized_lambda_invocation_runs_twelve_roles_and_persists_trace(self):
        self._configure()
        context = type("Context", (), {
            "invoked_function_arn":
                "arn:aws:lambda:us-east-1:765761474007:function:bakata-bba-qa-runtime",
        })()
        with redirect_stdout(io.StringIO()):
            result = lambda_handler.handler({
                "input_ref": "inputs/qa/current.json",
            }, context)
        self.assertEqual(result["completed_agent_count"], 12)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["source_snapshot"]["version_id"], "fixture-input-version-001")
        self.assertEqual(result["s3_result_version_id"], "fixture-result-version-001")
        self.assertEqual(result["persistence_status"], "saved")
        self.assertEqual(result["s3_export_status"], "saved")
        self.assertFalse(result["execution_enabled"])
        self.assertFalse(result["commercial_authorized"])
        self.assertEqual(result["actions_taken"], [])
        self.assertEqual(len(self.bedrock.calls), 24)
        self.assertEqual(len(self.dynamodb.table.items), 15)
        self.assertEqual(
            self.s3.put_calls[0]["ServerSideEncryption"],
            "AES256",
        )
        saved_result = json.loads(self.s3.put_calls[0]["Body"])
        self.assertIn("decision_summary", saved_result)
        self.assertNotIn("prompt", saved_result)

    def test_observed_input_runs_through_mocked_handler_with_pinned_provenance(self):
        self._configure()
        page = observed_page()
        captured = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
        captured = captured.replace("+00:00", "Z")
        page["captured_at"] = captured
        for row in page["rows"]:
            row["captured_at"] = captured
            row["first_seen"] = captured
            row["last_seen"] = captured
        candidate_id = page["rows"][0]["candidate_id"]
        evidence_ref = "sha256:" + page["rows"][0]["source_digest"]
        expected_run_id = (
            "bif-observed-" + page["batch_digest"] + "-p" + str(page["offset"])
        )
        for item in self.bedrock.responses:
            content = item["output"]["message"]["content"]
            for block in content:
                tool_use = block.get("toolUse")
                if tool_use and isinstance(tool_use.get("input"), dict):
                    if "candidate_id" in tool_use["input"]:
                        tool_use["input"]["candidate_id"] = candidate_id
                if "text" in block:
                    report = json.loads(block["text"])
                    report["run_id"] = expected_run_id
                    report["evidence_refs"] = [evidence_ref]
                    for claim_key in ("facts", "hypotheses"):
                        for claim in report[claim_key]:
                            claim["evidence_refs"] = [evidence_ref]
                    report["facts"][0]["statement"] = (
                        "Fixture observed de contrato, no evidencia comercial real."
                    )
                    block["text"] = json.dumps(report)
        self.payload = json.dumps(
            page, ensure_ascii=False, separators=(",", ":")
        ).encode("utf-8")
        self.s3 = FakeS3(self.payload)
        event = {
            "input_ref": (
                "inputs/qa/bif-observed/"
                + page["batch_digest"]
                + "-p0.json"
            ),
            "input_version_id": "fixture-input-version-001",
            "input_sha256": hashlib.sha256(self.payload).hexdigest(),
            "scheduled": False,
        }
        context = type("Context", (), {
            "invoked_function_arn":
                "arn:aws:lambda:us-east-1:765761474007:function:bakata-bba-qa-runtime",
        })()
        with redirect_stdout(io.StringIO()):
            result = lambda_handler.handler(event, context)
        self.assertEqual(result["run_id"], expected_run_id)
        self.assertEqual(result["mode"], "observed")
        self.assertEqual(result["completed_agent_count"], 12)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(self.s3.get_calls[0]["VersionId"], "fixture-input-version-001")
        self.assertEqual(result["source_snapshot"]["sha256"], event["input_sha256"])
        self.assertTrue(result["source_snapshot"]["pinned"])
        self.assertEqual(result["decision_summary"]["mode"], "observed")
        self.assertFalse(result["commercial_authorized"])
        self.assertFalse(result["execution_enabled"])
        self.assertEqual(result["actions_taken"], [])
        self.assertEqual(len(self.bedrock.calls), 24)

    def test_active_global_lease_blocks_a_second_run_before_bedrock(self):
        self._configure()
        now = int(datetime.now(timezone.utc).timestamp())
        self.dynamodb.table.items.append({
            "pk": TENANT_PK,
            "sk": "LOCK#GLOBAL",
            "run_id": "bba-another-run-001",
            "status": "running",
            "expires_at": now + 600,
        })
        context = type("Context", (), {
            "invoked_function_arn":
                "arn:aws:lambda:us-east-1:765761474007:function:bakata-bba-qa-runtime",
        })()
        with redirect_stdout(io.StringIO()):
            result = lambda_handler.handler({
                "input_ref": "inputs/qa/current.json",
            }, context)
        self.assertEqual(result["status"], "concurrency-blocked")
        self.assertEqual(result["reason_code"], "another-bba-run-is-active")
        self.assertEqual(self.bedrock.calls, [])

    def test_wrong_account_or_region_fails_before_creating_clients(self):
        client_calls = []
        with patch.object(
            lambda_handler.boto3,
            "client",
            side_effect=lambda *args, **kwargs: client_calls.append(args),
        ):
            context = type("Context", (), {
                "invoked_function_arn":
                    "arn:aws:lambda:us-east-1:111111111111:function:wrong",
            })()
            with self.assertRaisesRegex(RuntimeError, "runtime-account-or-region-not-authorized"):
                lambda_handler.handler({"input": raw_input()}, context)
        self.assertEqual(client_calls, [])


if __name__ == "__main__":
    unittest.main()
