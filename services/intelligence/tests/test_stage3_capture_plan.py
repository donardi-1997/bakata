import copy
import json
import unittest

from intelligence import evidence_connector as connectors
from intelligence import stage3_capture_plan as capture_plan

TODAY = "2026-12-16"


def product(identity, layer=1, query_ref="1" * 64):
    return {"identity": identity, "pareto_layer": layer, "query_ref": query_ref}


def declaration(source_kind, authorization_state="requires_approval", **overrides):
    # Real source_kinds from the existing adapters; shape is exactly the
    # evidence_connector declaration contract.
    base = {
        "google_trends_rss": {
            "access_mode": "official_public_feed",
            "ttl_seconds": 3600,
            "dedupe_fields": ["country", "query", "window"],
            "provenance_fields": ["source_url", "captured_at", "payload_sha256"],
        },
        "mercado_libre_api": {
            "access_mode": "official_api",
            "ttl_seconds": 86400,
            "dedupe_fields": ["item_id", "seller_id"],
            "provenance_fields": ["source_url", "captured_at", "api_version", "payload_sha256"],
        },
        "tiktok_discovery_api": {
            "access_mode": "official_api",
            "ttl_seconds": 3600,
            "dedupe_fields": ["hashtag_id", "country", "window"],
            "provenance_fields": ["captured_at", "api_version", "payload_sha256"],
        },
    }[source_kind]
    data = {
        "schema": connectors.SCHEMA,
        "source_kind": source_kind,
        "access_mode": base["access_mode"],
        "authorization_state": authorization_state,
        "authorization_ref": "auth-test-1" if authorization_state == "authorized" else None,
        "ttl_seconds": base["ttl_seconds"],
        "dedupe_fields": list(base["dedupe_fields"]),
        "provenance_fields": list(base["provenance_fields"]),
        "rate_limit_note": None,
        "last_verified_on": TODAY,
        "doc_ref": "research-2026-12-16",
    }
    data.update(overrides)
    return data


def authorized_source():
    return declaration("google_trends_rss", "authorized")


def requires_approval_source():
    return declaration("mercado_libre_api", "requires_approval")


def policy(**overrides):
    data = {"max_calls_per_source": 100, "max_calls_total": 1000, "window_days": 7}
    data.update(overrides)
    return data


def sample_products():
    return [
        product("b" * 64, layer=2, query_ref="2" * 64),
        product("a" * 64, layer=1, query_ref="1" * 64),
    ]


class Stage3CapturePlanTests(unittest.TestCase):
    def test_authorized_and_requires_approval_both_appear_only_one_executable(self):
        result = capture_plan.plan(
            sample_products(),
            [requires_approval_source(), authorized_source()],
            policy=policy(), today=TODAY)
        self.assertEqual(result["schema"], "bakata-stage3-capture-plan-v1")
        self.assertEqual(result["generated_for"],
                         {"products": 2, "sources": 2, "window_days": 7})
        self.assertEqual(result["policy"], policy())
        self.assertEqual(len(result["operations"]), 4)
        by_kind = {}
        for operation in result["operations"]:
            by_kind.setdefault(operation["source_kind"], []).append(operation)
        self.assertEqual(set(by_kind), {"google_trends_rss", "mercado_libre_api"})
        for operation in by_kind["google_trends_rss"]:
            self.assertTrue(operation["executable"])
            self.assertNotIn("blocked_reason", operation)
            self.assertEqual(operation["access_mode"], "official_public_feed")
            self.assertEqual(operation["ttl_seconds"], 3600)
            self.assertEqual(operation["planned_calls"], 1)
        for operation in by_kind["mercado_libre_api"]:
            self.assertFalse(operation["executable"])
            self.assertEqual(operation["blocked_reason"], "requires_approval")
            self.assertEqual(operation["authorization_state"], "requires_approval")
            self.assertEqual(operation["planned_calls"], 1)
        self.assertEqual(result["totals"], {
            "operations": 4,
            "executable": 2,
            "blocked": 2,
            "by_source": {"google_trends_rss": 2, "mercado_libre_api": 2},
            "by_authorization_state": {"authorized": 2, "requires_approval": 2},
        })

    def test_blocked_reasons_for_human_only_and_restricted(self):
        result = capture_plan.plan(
            [product("a" * 64)],
            [declaration("google_trends_rss", "human_only"),
             declaration("mercado_libre_api", "restricted")],
            policy=policy(), today=TODAY)
        reasons = {op["source_kind"]: op["blocked_reason"] for op in result["operations"]}
        self.assertEqual(reasons, {
            "google_trends_rss": "human_only",
            "mercado_libre_api": "restricted",
        })
        self.assertTrue(all(not op["executable"] for op in result["operations"]))
        self.assertEqual(result["totals"]["blocked"], 2)
        self.assertEqual(result["totals"]["by_authorization_state"],
                         {"human_only": 1, "restricted": 1})
        self.assertEqual(result["totals"], {
            "operations": 2,
            "executable": 0,
            "blocked": 2,
            "by_source": {"google_trends_rss": 1, "mercado_libre_api": 1},
            "by_authorization_state": {"human_only": 1, "restricted": 1},
        })

    def test_unknown_future_authorization_state_falls_back_to_unavailable(self):
        # Simulates AUTHORIZATION_STATES gaining a new non-authorized
        # state with no _BLOCKED_REASONS entry: the plan must block it
        # as "unavailable" (the explicit .get fallback), never KeyError
        # and never silently omit the operation.
        original_states = connectors.AUTHORIZATION_STATES
        connectors.AUTHORIZATION_STATES = original_states + ("pending_review",)
        try:
            result = capture_plan.plan(
                [product("a" * 64)],
                [declaration("google_trends_rss", "pending_review")],
                policy=policy(), today=TODAY)
        finally:
            connectors.AUTHORIZATION_STATES = original_states
        self.assertEqual(len(result["operations"]), 1)
        operation = result["operations"][0]
        self.assertFalse(operation["executable"])
        self.assertEqual(operation["authorization_state"], "pending_review")
        self.assertEqual(operation["blocked_reason"], "unavailable")
        self.assertEqual(result["totals"]["by_authorization_state"],
                         {"pending_review": 1})

    def test_layer_one_first_and_layers_2_to_13_all_included(self):
        # Identities run counter to the layer order, so only a
        # (pareto_layer, identity) sort puts layer 1 first.
        products = [
            product(("%02x" % (14 - layer)) * 32, layer=layer)
            for layer in range(13, 0, -1)
        ]
        result = capture_plan.plan(products, [authorized_source()],
                                   policy=policy(), today=TODAY)
        layers = [op["pareto_layer"] for op in result["operations"]]
        self.assertEqual(layers, list(range(1, 14)))
        self.assertEqual(result["generated_for"]["products"], 13)

    def test_same_layer_ordered_by_identity(self):
        result = capture_plan.plan(
            [product("c" * 64, layer=1), product("a" * 64, layer=1)],
            [authorized_source()], policy=policy(), today=TODAY)
        self.assertEqual([op["identity"] for op in result["operations"]],
                         ["a" * 64, "c" * 64])

    def test_total_limit_exceeded_rejected(self):
        with self.assertRaises(ValueError):
            capture_plan.plan(
                [product("%064x" % number) for number in range(3)],
                [authorized_source(), requires_approval_source()],
                policy=policy(max_calls_per_source=10, max_calls_total=5),
                today=TODAY)

    def test_per_source_limit_exceeded_rejected(self):
        with self.assertRaises(ValueError):
            capture_plan.plan(
                [product("%064x" % number) for number in range(3)],
                [authorized_source()],
                policy=policy(max_calls_per_source=2, max_calls_total=1000),
                today=TODAY)

    def test_limits_at_boundary_are_allowed(self):
        result = capture_plan.plan(
            [product("%064x" % number) for number in range(3)],
            [authorized_source(), requires_approval_source()],
            policy=policy(max_calls_per_source=3, max_calls_total=6),
            today=TODAY)
        self.assertEqual(result["totals"]["operations"], 6)

    def test_policy_out_of_range_rejected(self):
        # Bounds are the existing schema, unchanged: per-source calls
        # 1..1000, total calls 1..100000, window_days 1..30. Both 0
        # (below minimum) and maximum+1 (above maximum) are rejected
        # for every field, window_days included.
        maxima = {
            "max_calls_per_source": 1000,
            "max_calls_total": 100000,
            "window_days": 30,
        }
        for field, maximum in maxima.items():
            for value in (0, maximum + 1):
                with self.subTest(field=field, value=value), \
                        self.assertRaises(ValueError):
                    capture_plan.plan(sample_products(), [authorized_source()],
                                      policy=policy(**{field: value}), today=TODAY)

    def test_invalid_today_rejected(self):
        for today in ("2026-13-01", "2026-02-30", "16/12/2026",
                      "2026-12-16T00:00:00Z", "", None, 20261216):
            with self.subTest(today=today), self.assertRaises(ValueError):
                capture_plan.plan(sample_products(), [authorized_source()],
                                  policy=policy(), today=today)

    def test_duplicate_product_identity_rejected(self):
        with self.assertRaises(ValueError):
            capture_plan.plan(
                [product("a" * 64, layer=1), product("a" * 64, layer=9)],
                [authorized_source()], policy=policy(), today=TODAY)

    def test_duplicate_source_kind_rejected(self):
        with self.assertRaises(ValueError):
            capture_plan.plan(
                sample_products(),
                [authorized_source(), declaration("google_trends_rss", "restricted")],
                policy=policy(), today=TODAY)

    def test_bool_as_int_rejected(self):
        with self.assertRaises(ValueError):
            capture_plan.plan([product("a" * 64, layer=True)],
                              [authorized_source()], policy=policy(), today=TODAY)
        for overrides in ({"max_calls_per_source": True},
                          {"max_calls_total": True},
                          {"window_days": False}):
            with self.subTest(overrides=overrides), self.assertRaises(ValueError):
                capture_plan.plan(sample_products(), [authorized_source()],
                                  policy=policy(**overrides), today=TODAY)

    def test_invalid_query_ref_rejected(self):
        # query_ref must be really opaque: exactly hex-64 lowercase.
        # Token-like or free-text values that the looser references.ref
        # policy ([A-Za-z0-9._-]{1,128}) used to accept, query text, a
        # URL and PII-like strings must now all be rejected, as must
        # uppercase/short/long/non-hex values.
        for value in ("https://example.com/search?token=abc123", "has space",
                      "comprar zapatillas rojas", "token-abc123",
                      "query-ref-1", "user@example.com", "", "a" * 63,
                      "a" * 65, "a" * 129, "A" * 64, "0123456789ABCDEF" * 4,
                      "g" * 64, "query/with-slash", 123, None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                capture_plan.plan([product("a" * 64, query_ref=value)],
                                  [authorized_source()], policy=policy(), today=TODAY)

    def test_future_last_verified_on_rejected(self):
        with self.assertRaises(ValueError):
            capture_plan.plan(
                sample_products(),
                [declaration("google_trends_rss", "authorized",
                             last_verified_on="2026-12-17")],
                policy=policy(), today=TODAY)

    def test_flags_always_false(self):
        for sources in ([authorized_source()], [requires_approval_source()]):
            result = capture_plan.plan(sample_products(), sources,
                                       policy=policy(), today=TODAY)
            self.assertIs(result["external_queries_allowed"], False)
            self.assertIs(result["commercial_authorized"], False)
            self.assertIs(result["dispatch_authorized"], False)

    def test_deterministic_order_regardless_of_input_order(self):
        products = sample_products() + [product("c" * 64, layer=1, query_ref="3" * 64)]
        sources = [requires_approval_source(), authorized_source()]
        first = capture_plan.plan(copy.deepcopy(products), copy.deepcopy(sources),
                                  policy=policy(), today=TODAY)
        second = capture_plan.plan(list(reversed(copy.deepcopy(products))),
                                   list(reversed(copy.deepcopy(sources))),
                                   policy=policy(), today=TODAY)
        self.assertEqual(first, second)
        keys = [(op["pareto_layer"], op["identity"], op["source_kind"])
                for op in first["operations"]]
        self.assertEqual(keys, sorted(keys))

    def test_empty_and_unknown_or_missing_keys_rejected(self):
        with self.assertRaises(ValueError):
            capture_plan.plan([], [authorized_source()], policy=policy(), today=TODAY)
        with self.assertRaises(ValueError):
            capture_plan.plan(sample_products(), [], policy=policy(), today=TODAY)
        extra_product = {**product("a" * 64), "title": "fictitious"}
        with self.assertRaises(ValueError):
            capture_plan.plan([extra_product], [authorized_source()],
                              policy=policy(), today=TODAY)
        missing_product = product("a" * 64)
        del missing_product["query_ref"]
        with self.assertRaises(ValueError):
            capture_plan.plan([missing_product], [authorized_source()],
                              policy=policy(), today=TODAY)
        with self.assertRaises(ValueError):
            capture_plan.plan(sample_products(), [authorized_source()],
                              policy=policy(extra=1), today=TODAY)
        incomplete_policy = policy()
        del incomplete_policy["window_days"]
        with self.assertRaises(ValueError):
            capture_plan.plan(sample_products(), [authorized_source()],
                              policy=incomplete_policy, today=TODAY)

    def test_invalid_identity_and_layer_rejected(self):
        for bad in ("not-hex", "a" * 63, "g" * 64, 123):
            with self.subTest(identity=bad), self.assertRaises(ValueError):
                capture_plan.plan([product(bad)], [authorized_source()],
                                  policy=policy(), today=TODAY)
        for layer in (0, -1, 1.5, "1"):
            with self.subTest(layer=layer), self.assertRaises(ValueError):
                capture_plan.plan([product("a" * 64, layer=layer)],
                                  [authorized_source()], policy=policy(), today=TODAY)

    def test_output_carries_no_urls_tokens_or_authorization_refs(self):
        result = capture_plan.plan(sample_products(), [authorized_source()],
                                   policy=policy(), today=TODAY)
        serialized = json.dumps(result)
        self.assertNotIn("://", serialized)
        self.assertNotIn("http", serialized)
        self.assertNotIn("auth-test-1", serialized)
        self.assertNotIn("authorization_ref", serialized)
        for operation in result["operations"]:
            self.assertNotIn("source_url", operation)
            self.assertIn(operation["query_ref"], ("1" * 64, "2" * 64))

    def test_rate_limit_note_with_url_or_token_not_leaked_into_plan(self):
        note_token = "leak-token-xyz-123"
        note_url = "https://example.com/internal/rate-limit?token=" + note_token
        result = capture_plan.plan(
            [product("a" * 64)],
            [declaration("google_trends_rss", "authorized",
                         rate_limit_note=note_url)],
            policy=policy(), today=TODAY)
        serialized = json.dumps(result)
        self.assertNotIn(note_token, serialized)
        self.assertNotIn(note_url, serialized)
        self.assertNotIn("rate_limit_note", serialized)
        for operation in result["operations"]:
            self.assertNotIn("rate_limit_note", operation)


if __name__ == "__main__":
    unittest.main()
