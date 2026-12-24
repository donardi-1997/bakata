import base64
import hashlib
import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
from email.utils import format_datetime

from intelligence import media_authorization as auth
from intelligence import media_detail_budget as budget
from intelligence import media_population as popmod
from intelligence import media_references as media
from intelligence.adaptive_rate_regulator import AdaptiveRateRegulator, RegulatorConfig
from intelligence.media_detail_budget import InMemoryRunLock, MediaRequestLedger


def photo(s3=None, url=None):
    value = {}
    if s3 is not None:
        value["urlS3"] = s3
    if url is not None:
        value["url"] = url
    return value


def detail(gallery=(), photos=(), external="900001", success=True):
    return {"isSuccess": success,
            "objects": {"id": external, "gallery": list(gallery), "photos": list(photos)}}


def product(external, supplier="1", identity=None):
    return {"identity": identity or "a" * 64, "supplier_store_id": supplier,
            "external_id": external}


EXAMPLE_URLS = [
    "https://d39ru7awumhhs2.cloudfront.net/products/900001/main.jpg",
    "https://d39ru7awumhhs2.cloudfront.net/products/900001/alt-1.jpg",
    "https://api.dropi.co/storage/900001/alt-2.jpg",
]


class MediaReferenceTests(unittest.TestCase):
    def test_contract_examples(self):
        self.assertEqual(media.campaign_id("APROB-SINTETICA-0001", "initial", "1"),
                         "3066238c7dcfa7c02c0eb50b01499ac535870d64e4be247da8696ea5569d8e2f")
        entries = [{"url_sha256": media.sha256_hex(url)} for url in EXAMPLE_URLS]
        self.assertEqual(media.refs_digest(entries),
                         "a65723ce62cb23b3986514de264178938c3e42b26750a21e1a2bc245b00848c4")

    def test_canonicalization_and_idempotence(self):
        self.assertEqual(media.canonicalize("/images/real.png", "url"),
                         ("https://api.dropi.co/images/real.png", None))
        self.assertEqual(media.canonicalize("https://api.dropi.co/a/%7euser.jpg", "url"),
                         ("https://api.dropi.co/a/~user.jpg", None))
        for raw in ("https://api.dropi.co/a/b.jpg",):
            url, reason = media.canonicalize(raw, "url")
            self.assertEqual(url, raw)
            self.assertIsNone(reason)
            self.assertEqual(media.canonicalize(url, "url"), (url, None))
        cases = {
            "https://api.dropi.co/a.jpg?token=x": "rejected_query",
            "https://api.dropi.co/a.jpg#access_token=x": "rejected_fragment",
            "https://user:pass@api.dropi.co/a.jpg": "rejected_userinfo",
            "https://api.dropi.co:443/a.jpg": "rejected_port",
            "http://api.dropi.co/a.jpg": "rejected_scheme",
            "//api.dropi.co/a.jpg": "rejected_scheme",
            "data:image/jpeg;base64,AAAA": "rejected_scheme",
            "javascript:alert(1)": "rejected_scheme",
            "https://evil.example/a.jpg": "rejected_host",
            "https://api.dropi.co/a//b.jpg": "rejected_path",
            "https://api.dropi.co/a/../b.jpg": "rejected_path",
            "https://api.dropi.co/a/%2e%2e/b.jpg": "rejected_path",
            "https://api.dropi.co/a/%2f/b.jpg": "rejected_path",
            "https://api.dropi.co/a\\b.jpg": "rejected_path",
        }
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(media.canonicalize(raw, "url"), (None, expected))
        self.assertEqual(media.canonicalize("https://evil.example/a.jpg", "urlS3")[1],
                         "rejected_host")
        self.assertEqual(media.canonicalize("x" * 1025, "url")[1], "rejected_path")

    def test_order_dedupe_roles_and_sources(self):
        result = media.detail_references(detail(
            gallery=[photo("https://d39ru7awumhhs2.cloudfront.net/a.jpg")],
            photos=[photo("https://d39ru7awumhhs2.cloudfront.net/a.jpg"),
                    photo(url="https://api.dropi.co/b.jpg"),
                    photo("https://d39ru7awumhhs2.cloudfront.net/c.jpg")]),
            supplier_store_id="1", external_id="900001")
        self.assertEqual(result["state"], "disponible")
        self.assertFalse(result["truncated"])
        entries = result["entries"]
        self.assertEqual([entry["url"] for entry in entries],
                         ["https://d39ru7awumhhs2.cloudfront.net/a.jpg",
                          "https://api.dropi.co/b.jpg",
                          "https://d39ru7awumhhs2.cloudfront.net/c.jpg"])
        self.assertEqual([entry["position"] for entry in entries], [0, 1, 2])
        self.assertEqual([entry["source"] for entry in entries], ["gallery", "photos", "photos"])
        self.assertEqual([entry["role"] for entry in entries], ["primary", "additional", "additional"])
        self.assertEqual(result["counters"]["duplicate_refs"], 1)
        self.assertEqual(result["downloadable"], [0, 2])
        self.assertEqual(result["counters"]["accepted_refs"], 3)

    def test_single_source_only_gallery_and_photos_from_detail(self):
        objects = {"id": "900001", "gallery": [photo("https://d39ru7awumhhs2.cloudfront.net/a.jpg")],
                   "photos": [], "image": "https://evil.invalid/x.jpg",
                   "thumbnail": "https://evil.invalid/y.jpg",
                   "images": ["https://evil.invalid/z.jpg"], "src": "https://evil.invalid/w.jpg"}
        result = media.detail_references({"isSuccess": True, "objects": objects},
                                         supplier_store_id="1", external_id="900001")
        self.assertEqual([entry["url"] for entry in result["entries"]],
                         ["https://d39ru7awumhhs2.cloudfront.net/a.jpg"])
        self.assertNotIn("evil.invalid", json.dumps(result))

    def test_signed_urls_are_discarded_and_never_persisted(self):
        result = media.detail_references(detail(
            gallery=[photo("https://d39ru7awumhhs2.cloudfront.net/x.jpg?Signature=abc&Key-Pair-Id=K1"),
                     photo("https://d39ru7awumhhs2.cloudfront.net/y.jpg#access_token=abc")],
            photos=[photo(url="https://api.dropi.co/z.jpg?token=secret")]),
            supplier_store_id="1", external_id="900001")
        self.assertEqual(result["entries"], [])
        self.assertEqual(result["state"], "no_disponible")
        self.assertEqual(result["counters"]["rejected_query"], 2)
        self.assertEqual(result["counters"]["rejected_fragment"], 1)
        self.assertNotIn("Signature", json.dumps(result))
        self.assertNotIn("access_token", json.dumps(result))

    def test_urls3_fallback_policy(self):
        result = media.detail_references(detail(
            gallery=[photo("https://evil.invalid/x.jpg", "https://api.dropi.co/images/real.png"),
                     photo("https://d39ru7awumhhs2.cloudfront.net/ok.jpg", "javascript:alert(1)"),
                     photo("../x.jpg", "https://api.dropi.co/second.png"),
                     photo("", "https://api.dropi.co/third.png"),
                     photo("https://evil.invalid/a.jpg", "../b.jpg")]),
            supplier_store_id="1", external_id="900001")
        self.assertEqual([entry["url"] for entry in result["entries"]],
                         ["https://api.dropi.co/images/real.png",
                          "https://d39ru7awumhhs2.cloudfront.net/ok.jpg",
                          "https://api.dropi.co/second.png",
                          "https://api.dropi.co/third.png"])
        self.assertEqual([entry["host"] for entry in result["entries"]],
                         ["dropi-api", "dropi-cdn", "dropi-api", "dropi-api"])
        self.assertEqual(result["counters"]["urls3_invalid_fallback_url"], 2)
        self.assertEqual(result["counters"]["urls3_invalid_dropped"], 1)
        self.assertNotIn("evil.invalid", json.dumps(result))

    def test_reference_and_download_caps(self):
        unique = [photo(f"https://d39ru7awumhhs2.cloudfront.net/{i}.jpg") for i in range(25)]
        result = media.detail_references(detail(gallery=unique),
                                         supplier_store_id="1", external_id="900001")
        self.assertEqual(len(result["entries"]), media.MAX_REFERENCES)
        self.assertTrue(result["truncated"])
        self.assertEqual(result["truncation_reason"], "reference_cap")
        self.assertEqual(result["counters"]["over_reference_cap"], 5)
        self.assertEqual([entry["position"] for entry in result["entries"]], list(range(20)))
        self.assertEqual(len(result["downloadable"]), media.MAX_DOWNLOADABLE)
        self.assertEqual(result["counters"]["over_download_cap"], 12)
        twelve = [photo(f"https://d39ru7awumhhs2.cloudfront.net/t{i}.jpg") for i in range(12)]
        result = media.detail_references(detail(gallery=twelve),
                                         supplier_store_id="1", external_id="900001")
        self.assertEqual(len(result["entries"]), 12)
        self.assertEqual(result["truncated"], True)
        self.assertEqual(result["truncation_reason"], "download_cap")
        self.assertEqual(result["downloadable"], list(range(8)))
        self.assertEqual(result["counters"]["over_download_cap"], 4)

    def test_detail_failures_never_invent_images(self):
        cases = [
            ({"isSuccess": False, "objects": {"id": "900001", "gallery": []}}, "STOP-DETAIL-PARTIAL"),
            ({"isSuccess": True, "objects": None}, "STOP-DETAIL-PARTIAL"),
            ({"isSuccess": True, "objects": []}, "STOP-DETAIL-PARTIAL"),
            ({"isSuccess": True, "objects": {"id": "900002", "gallery": []}}, "STOP-DETAIL-PARTIAL"),
            ({"isSuccess": True, "objects": {"id": "900001", "gallery": "x"}}, "STOP-MEDIA-SHAPE"),
        ]
        for value, code in cases:
            with self.subTest(code=code):
                result = media.detail_references(value, supplier_store_id="1", external_id="900001")
                self.assertEqual(result["state"], "error_transitorio")
                self.assertEqual(result["error"], code)
                self.assertTrue(result["parked"])
                self.assertEqual(result["entries"], [])
        result = media.detail_references(detail(
            gallery=[photo("https://evil.invalid/x.jpg"),
                     photo("https://d39ru7awumhhs2.cloudfront.net/ok.jpg")]),
            supplier_store_id="1", external_id="900001")
        self.assertEqual(len(result["entries"]), 1)
        self.assertEqual(result["counters"]["rejected_host"], 1)
        empty = media.detail_references({"isSuccess": True, "objects": {"id": "900001"}},
                                        supplier_store_id="1", external_id="900001")
        self.assertEqual(empty["state"], "no_disponible")
        self.assertFalse(empty["truncated"])

    def test_detail_response_size_gate_before_parse(self):
        prefix = b'{"isSuccess":true,"objects":{"id":"900001","gallery":[],"photos":[],"pad":"'
        suffix = b'"}}'
        size = media.DETAIL_RESPONSE_LIMIT
        raw = prefix + b"a" * (size - len(prefix) - len(suffix)) + suffix
        self.assertEqual(len(raw), size)
        accepted = media.decode_detail(raw, supplier_store_id="1", external_id="900001")
        self.assertEqual(accepted["state"], "no_disponible")
        oversized_invalid = b"x" * (media.DETAIL_RESPONSE_LIMIT + 1)
        rejected = media.decode_detail(oversized_invalid, supplier_store_id="1", external_id="900001")
        self.assertEqual(rejected["error"], "STOP-DETAIL-PARTIAL")
        self.assertEqual(rejected["entries"], [])
        self.assertEqual(media.decode_detail(b"{", supplier_store_id="1", external_id="900001")["error"],
                         "STOP-DETAIL-PARTIAL")

    def test_window_cap(self):
        per_item = 48 * 1024 + media.ITEM_OVERHEAD_BYTES
        self.assertEqual(media.window_total([{"bytes": 48 * 1024}] * 10),
                         10 * per_item)
        self.assertEqual(media.window_total(
            [{"bytes": media.MAX_WINDOW_BYTES - media.ITEM_OVERHEAD_BYTES}]),
            media.MAX_WINDOW_BYTES)
        with self.assertRaises(ValueError):
            media.window_total([{"bytes": media.MAX_WINDOW_BYTES}])
        with self.assertRaises(ValueError):
            media.window_total([{"bytes": media.MAX_WINDOW_BYTES + 1}])
        with self.assertRaises(ValueError):
            media.window_total([{"bytes": "1"}])


class DetailPlanTests(unittest.TestCase):
    def test_one_call_per_product_not_per_image(self):
        calls = []
        def fetch(item):
            calls.append(item["external_id"])
            return detail(gallery=[photo(f"https://d39ru7awumhhs2.cloudfront.net/{i}.jpg") for i in range(20)],
                          external=item["external_id"])
        products = [product(str(900000 + i), identity=f"{i:064x}") for i in range(20)]
        result = media.capture_details(products, fetch, slice_size=10)
        self.assertEqual(len(calls), 10)
        self.assertEqual(result["plan"]["counters"]["calls"], 10)
        self.assertEqual(result["plan"]["counters"]["deferred"], 10)
        calls.clear()
        result = media.capture_details(products, fetch, slice_size=10)
        self.assertEqual(len(calls), 10)
        self.assertEqual(result["plan"]["counters"]["reused"], 0)
        calls.clear()
        duplicated = products + [dict(products[0])] * 5
        media.capture_details(duplicated, fetch, slice_size=10)
        self.assertEqual(len(calls), 10)
        self.assertEqual(media.plan_details(duplicated, slice_size=10)["counters"]["reused"], 5)

    def test_two_stores_invalid_and_default_zero(self):
        calls = []
        def fetch(item):
            calls.append((item["supplier_store_id"], item["external_id"]))
            return detail(external=item["external_id"])
        products = [product("77", "1", "1" * 64), product("77", "2", "2" * 64),
                    product("77", "1", "1" * 64), product("0"), product("78", "0")]
        media.capture_details(products, fetch, slice_size=10)
        self.assertEqual(calls, [("1", "77"), ("2", "77")])
        calls.clear()
        media.capture_details(products, fetch, slice_size=0)
        self.assertEqual(calls, [])

    def test_archive_replay_makes_no_new_calls(self):
        archive = {}
        calls = []
        def fetch(item):
            key = (item["supplier_store_id"], item["external_id"])
            if key in archive:
                return archive[key]
            calls.append(key)
            archive[key] = detail(external=item["external_id"])
            return archive[key]
        products = [product(str(900000 + i), identity=f"{i:064x}") for i in range(20)]
        is_known = lambda item: (item["supplier_store_id"], item["external_id"]) in archive
        media.capture_details(products, fetch, slice_size=10, known=is_known)
        self.assertEqual(len(calls), 10)
        media.capture_details(products, fetch, slice_size=10, known=is_known)
        self.assertEqual(len(calls), 20)
        result = media.capture_details(products, fetch, slice_size=10, known=is_known)
        self.assertEqual(len(calls), 20)
        self.assertEqual(result["plan"]["counters"]["reused"], 20)
        self.assertEqual(result["plan"]["counters"]["calls"], 0)


class ReceiptCacheTests(unittest.TestCase):
    NOW = 1_800_000_000

    def receipt(self, supplier="1", detail="900001", **changes):
        value = {"identity": "a" * 64, "supplier_store_id": supplier, "detail_id": detail,
                 "observed_at": self.NOW, "response_sha256": "b" * 64,
                 "refs_sha256": "c" * 64, "reuse_until": self.NOW + 3600}
        value.update(changes)
        return value

    def test_bounded_per_identity_ttl(self):
        cache = media.DetailReceiptCache(max_entries=2)
        cache.put(self.receipt(), now=self.NOW)
        self.assertEqual(cache.get("1", "900001", now=self.NOW)["detail_id"], "900001")
        self.assertIsNone(cache.get("2", "900001", now=self.NOW))
        self.assertIsNone(cache.get("1", "900001", now=self.NOW + 3600))
        cache.put(self.receipt(detail="900001"), now=self.NOW)
        cache.put(self.receipt(detail="900002"), now=self.NOW)
        cache.put(self.receipt(detail="900003"), now=self.NOW)
        self.assertIsNone(cache.get("1", "900001", now=self.NOW))
        self.assertIsNotNone(cache.get("1", "900003", now=self.NOW))

    def test_rejects_urls_long_ttl_and_oversize(self):
        cache = media.DetailReceiptCache()
        with self.assertRaises(ValueError):
            cache.put(dict(self.receipt(), url="https://cdn/x.jpg"), now=self.NOW)
        with self.assertRaises(ValueError):
            cache.put(self.receipt(reuse_until=self.NOW + media.RECEIPT_TTL_SECONDS + 1), now=self.NOW)
        with self.assertRaises(ValueError):
            cache.put(self.receipt(reuse_until=self.NOW), now=self.NOW)
        small = media.DetailReceiptCache(max_bytes=10)
        with self.assertRaises(ValueError):
            small.put(self.receipt(), now=self.NOW)


NOW = 1_800_000_000
# Amendment v3.5 digest -- the only contract digest the host verifier
# accepts (R-N-01). The v3.4 digest below names a grant bound to the old
# contract, which must now be rejected even when passed as "expected".
CONTRACT_DIGEST = "a1c79a54b7de484ec845e222ccf286672754b98d65fa7e8c6041bf87a77ba42b"
CONTRACT_DIGEST_V34 = "483711819885cd0efe0b1d13f88d91f4958532cb63671864ede1fd38a4599674"
HOST_MEMORY_OK = 10 ** 12
FIXTURE_KEY_ID = "media-fixture-key-1"
_fixture_private_key = None


def _fixture_key():
    """Test-only Ed25519 fixture keypair. Never used outside tests."""
    global _fixture_private_key
    if _fixture_private_key is None:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import (
            Ed25519PrivateKey,
        )
        _fixture_private_key = Ed25519PrivateKey.generate()
    return _fixture_private_key


def _raw_public_key(private_key) -> str:
    from cryptography.hazmat.primitives import serialization
    raw = private_key.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return base64.b64encode(raw).decode("ascii")


def registry_document(public_key, *, status="active", not_before=0,
                      not_after=None, rotated_from=None, key_id=FIXTURE_KEY_ID,
                      extra_keys=None):
    keys = {
        key_id: {"public_key": public_key, "status": status,
                 "not_before": not_before, "not_after": not_after,
                 "rotated_from": rotated_from},
    }
    if extra_keys:
        keys.update(extra_keys)
    return {"schema": auth.KEY_REGISTRY_SCHEMA, "keys": keys}


def pinned(document, digest=None):
    if digest is None:
        digest = hashlib.sha256(auth.canonical_bytes(document)).hexdigest()
    return auth.PublicKeyRegistry(document, pinned_digest=digest)


def fixture_registry_document(**entry):
    return registry_document(_raw_public_key(_fixture_key()), **entry)


def fixture_public_keys():
    return pinned(fixture_registry_document())


def fixture_registry_digest():
    return hashlib.sha256(
        auth.canonical_bytes(fixture_registry_document())).hexdigest()


_SCOPE_KEYS = {"schema", "policy_version", "store", "provider", "mode",
               "operations", "executor_identity", "valid_from",
               "valid_until", "approval_ref", "key_id"}


def make_grant(sign=True, scope_overrides=None, signing_key=None,
               **overrides):
    """Builds a signed durable-grant fixture (test-only signing).

    Scope fields may be passed either inside ``scope_overrides`` or as
    top-level keyword arguments (routed into the signed scope object).
    """
    scope = {
        "schema": auth.SCOPE_SCHEMA,
        "policy_version": 1,
        "store": "1",
        "provider": "dropi",
        "mode": "accessible_catalog",
        "operations": ["detail.read", "media.persist_refs"],
        "executor_identity": "intelligence-media-capture",
        "valid_from": NOW - 100,
        "valid_until": NOW + 86400,
        "approval_ref": "owner-fixture-1",
        "key_id": FIXTURE_KEY_ID,
    }
    for key in list(overrides):
        if key in _SCOPE_KEYS:
            scope[key] = overrides.pop(key)
    if scope_overrides:
        scope.update(scope_overrides)
    payload = {
        "schema": auth.GRANT_SCHEMA,
        "authorization_id": "media-grant-fixture-1",
        "sequence": 1,
        "status": "granted",
        "scope": scope,
        "scope_digest": auth.compute_scope_digest(scope),
        "priority_binding_digest": "b" * 64,
        "release_digest": "c" * 64,
        "release_ref": "d" * 40,
        "contract_digest": CONTRACT_DIGEST,
        "regulator": {"initial_concurrency": 1, "max_concurrency": 1,
                      "max_attempts_per_product": 2,
                      "backoff_base_seconds": 1.0, "backoff_cap_seconds": 60.0,
                      "breaker_base_seconds": 10.0},
        "supersedes_authorization_id": None,
    }
    payload.update(overrides)
    if sign:
        message = auth.canonical_bytes(payload)
        signature = (signing_key or _fixture_key()).sign(message)
        payload["signature"] = {
            "alg": "ed25519", "key_id": scope.get("key_id", FIXTURE_KEY_ID),
            "value_b64": base64.b64encode(signature).decode("ascii")}
    return payload


def sealed_artifact_for(products, grant=None):
    store = (grant or {}).get("scope", {}).get("store", "1") \
        if isinstance(grant, dict) else "1"
    return popmod.population_artifact(
        store, "dropi", [p["external_id"] for p in products
                         if isinstance(p, dict) and p.get("external_id")])


def anchored_population_for(products, grant=None):
    """Sealed artifact + hash-chained ledger + signed external anchor."""
    grant = grant if grant is not None else make_grant()
    artifact = sealed_artifact_for(products, grant)
    classification = popmod.classify_population(
        {}, {external: "a" * 64 for external in artifact["identities"]})
    ledger = popmod.PopulationLedger()
    entry = ledger.seal(
        scope_digest_value=grant["scope_digest"], policy_version=1,
        authorization_id=grant["authorization_id"], sequence=grant["sequence"],
        artifact=artifact, previous_artifact_sha=None,
        classification=classification,
        sweep_range={"sweep_ref": "sweep-fixture", "started_at": NOW - 10,
                     "completed_at": NOW, "complete": True,
                     "absence_assessed": True},
        source_refs=[], observed_at=NOW)
    message = popmod.anchor_message(entry, NOW, popmod.GENESIS_ANCHOR)
    anchor = {
        "ledger_seq": entry["ledger_seq"],
        "entry_sha256": entry["entry_sha256"],
        "population_sha256": entry["population_sha256"],
        "scope_digest": entry["scope_digest"],
        "anchored_at": NOW,
        "prev_anchor_sha256": popmod.GENESIS_ANCHOR,
        "key_id": FIXTURE_KEY_ID,
        "value_b64": base64.b64encode(
            _fixture_key().sign(message)).decode("ascii"),
    }
    return artifact, ledger, anchor


def attacker_public_keys():
    """A substituted registry: attacker key material under the fixture pin."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import (
        Ed25519PrivateKey,
    )
    key = Ed25519PrivateKey.generate()
    document = registry_document(_raw_public_key(key))
    return pinned(document, fixture_registry_digest()), key


def verify(grant, **kwargs):
    kwargs.setdefault("public_keys", fixture_public_keys())
    kwargs.setdefault("now", NOW)
    kwargs.setdefault("expected_release_digest", "c" * 64)
    kwargs.setdefault("expected_contract_digest", CONTRACT_DIGEST)
    kwargs.setdefault("expected_priority_binding_digest", "b" * 64)
    return auth.verify_grant(grant, **kwargs)


class FakeClock:
    def __init__(self, mono=1000.0, wall=None):
        self.mono = float(mono)
        self.wall = float(NOW if wall is None else wall)

    def monotonic(self):
        return self.mono

    def wall_clock(self):
        return self.wall

    def advance(self, mono=0.0, wall=0.0):
        self.mono += mono
        self.wall += wall


def make_regulator(clock, grant=None, **overrides):
    params = auth.regulator_params(grant) if grant else {
        "initial_concurrency": 1, "max_concurrency": 1,
        "max_attempts_per_product": 2, "backoff_base_seconds": 1.0,
        "backoff_cap_seconds": 60.0, "breaker_base_seconds": 10.0}
    config = {
        "initial_interval_seconds": 10.0,
        "conservative_min_interval_seconds": 1.0,
        "max_interval_seconds": 120.0,
        "provider_window_seconds": None,
        "max_concurrency": params["max_concurrency"],
        "failure_threshold": 3,
        "breaker_cooldown_seconds": float(params["breaker_base_seconds"]),
        "max_breaker_cooldown_seconds": 300.0,
        "backoff_base_seconds": float(params["backoff_base_seconds"]),
        "backoff_cap_seconds": float(params["backoff_cap_seconds"]),
        "success_threshold": 1000,
    }
    config.update(overrides)
    return AdaptiveRateRegulator(
        RegulatorConfig(**config), monotonic_clock=clock.monotonic,
        wall_clock=clock.wall_clock, rng=lambda: 0.5,
        initial_concurrency=params["initial_concurrency"])


class ScriptedTransport:
    """Simulated transport: records calls, optionally advances a FakeClock."""

    def __init__(self, script, clock=None, advance=11.0):
        self.script = script
        self.clock = clock
        self.advance_by = advance
        self.calls = []

    def __call__(self, item):
        key = (item["supplier_store_id"], item["external_id"])
        self.calls.append(key)
        if self.clock is not None:
            self.clock.advance(self.advance_by, self.advance_by)
        value = self.script[key]
        if callable(value):
            value = value(item)
        if isinstance(value, BaseException):
            raise value
        return value


def ok_script(items, headers=None):
    script = {}
    for item in items:
        script[(item["supplier_store_id"], item["external_id"])] = (
            media.SimulatedResponse(200, headers,
                                    detail(external=item["external_id"]))
            if headers is not None else detail(external=item["external_id"]))
    return script


def batch(count, start=900000):
    return [product(str(start + i), identity=f"{i:064x}") for i in range(count)]


class DurableGrantTests(unittest.TestCase):
    def test_valid_grant_verifies_and_authorizes_identity(self):
        grant = make_grant()
        result = verify(grant)
        self.assertTrue(result.ok, result.code)
        allowed, code = auth.identity_in_scope(
            grant, product("900001", identity="a" * 64),
            population_external_ids=["900001"])
        self.assertTrue(allowed, code)
        denied, code = auth.identity_in_scope(
            grant, {"identity": "a" * 64, "supplier_store_id": "2",
                    "external_id": "900001"},
            population_external_ids=["900001"])
        self.assertFalse(denied)
        self.assertEqual(code, auth.STOP_SCOPE_CHECKPOINT)
        denied, _ = auth.identity_in_scope(
            grant, product("900002", identity="a" * 64),
            population_external_ids=["900001"])
        self.assertFalse(denied)
        denied, _ = auth.identity_in_scope(
            grant, product("900001", identity="a" * 64))
        self.assertFalse(denied)

    def test_legacy_approved_digest_policy_is_rejected(self):
        legacy = {"schema": "bakata-media-detail-policy-v1",
                  "approved": True, "supplier_store_id": "1",
                  "details_total": 100, "details_per_day": 40,
                  "details_per_window": 5, "valid_until": NOW + 3600,
                  "approval_ref": "media-fixture",
                  "census_policy_digest": "0" * 64}
        result = verify(legacy)
        self.assertFalse(result.ok)
        self.assertEqual(result.code, auth.STOP_SCHEMA)

    def test_legacy_pilot_scope_is_not_a_durable_grant(self):
        pilot = make_grant()
        pilot["scope"] = {"supplier_store_id": "1", "mode": "catalog",
                          "tiers": ["pareto_layer_1"],
                          "scope_digest": "a" * 64}
        pilot["scope_digest"] = "a" * 64
        self.assertEqual(verify(pilot).code, auth.STOP_SCHEMA)
        pilot_mode = make_grant(scope_overrides={"mode": "catalog"})
        self.assertEqual(verify(pilot_mode).code, auth.STOP_SCHEMA)

    def test_signature_key_and_binding_failures(self):
        tampered = make_grant()
        tampered["release_digest"] = "e" * 64
        self.assertEqual(verify(tampered).code, auth.STOP_SIGNATURE)
        tampered_scope = make_grant()
        tampered_scope["scope"] = dict(tampered_scope["scope"], store="2")
        self.assertEqual(verify(tampered_scope).code, auth.STOP_SCOPE_DIGEST)
        hand_adjusted = make_grant()
        hand_adjusted["scope"] = dict(hand_adjusted["scope"], store="2")
        hand_adjusted["scope_digest"] = auth.compute_scope_digest(
            hand_adjusted["scope"])
        self.assertEqual(verify(hand_adjusted).code, auth.STOP_SIGNATURE)
        key_mismatch = make_grant()
        key_mismatch["signature"] = dict(key_mismatch["signature"],
                                         key_id="unknown-key")
        self.assertEqual(verify(key_mismatch).code, auth.STOP_SCHEMA)
        attacker_keys, _attacker = attacker_public_keys()
        substituted = auth.verify_grant(
            make_grant(), public_keys=attacker_keys, now=NOW,
            expected_release_digest="c" * 64,
            expected_contract_digest=CONTRACT_DIGEST,
            expected_priority_binding_digest="b" * 64)
        self.assertEqual(substituted.code, auth.STOP_SIGNATURE)
        wrong_release = make_grant(release_digest="e" * 64)
        self.assertEqual(verify(wrong_release).code, auth.STOP_RELEASE)
        wrong_contract = make_grant(contract_digest="e" * 64)
        self.assertEqual(verify(wrong_contract).code, auth.STOP_CONTRACT)
        wrong_priority = make_grant(priority_binding_digest="e" * 64)
        self.assertEqual(verify(wrong_priority).code, auth.STOP_PRIORITY)
        wrong_executor = verify(make_grant(), expected_executor_id="other-exec")
        self.assertEqual(wrong_executor.code, auth.STOP_EXECUTOR)
        empty_keys = auth.verify_grant(make_grant(), public_keys={}, now=NOW)
        self.assertEqual(empty_keys.code, auth.STOP_SIGNATURE)

    def test_contract_digest_hard_pinned_to_v35(self):
        # R-N-01: only the v3.5 amendment digest authenticates. A
        # correctly signed v3.4-bound grant (and any unknown digest) is
        # rejected with the sanitized STOP code -- even when the caller
        # passes the v3.4 digest as "expected", and even with no
        # caller expectation at all (the pin is in the verifier).
        self.assertEqual(auth.REQUIRED_CONTRACT_DIGEST, CONTRACT_DIGEST)
        v35 = make_grant(contract_digest=CONTRACT_DIGEST)
        self.assertTrue(auth.verify_grant(
            v35, public_keys=fixture_public_keys(), now=NOW,
            expected_release_digest="c" * 64,
            expected_priority_binding_digest="b" * 64).ok)
        v34 = make_grant(contract_digest=CONTRACT_DIGEST_V34)
        self.assertEqual(verify(v34).code, auth.STOP_CONTRACT)
        self.assertEqual(auth.verify_grant(
            v34, public_keys=fixture_public_keys(), now=NOW,
            expected_release_digest="c" * 64,
            expected_contract_digest=CONTRACT_DIGEST_V34,
            expected_priority_binding_digest="b" * 64).code,
            auth.STOP_CONTRACT)
        self.assertEqual(auth.verify_grant(
            v34, public_keys=fixture_public_keys(), now=NOW,
            expected_release_digest="c" * 64,
            expected_priority_binding_digest="b" * 64).code,
            auth.STOP_CONTRACT)
        unknown = make_grant(contract_digest="e" * 64)
        self.assertEqual(auth.verify_grant(
            unknown, public_keys=fixture_public_keys(), now=NOW,
            expected_release_digest="c" * 64,
            expected_priority_binding_digest="b" * 64).code,
            auth.STOP_CONTRACT)
        # A v3.5 grant against a caller expecting anything else also
        # fails closed, and the result never echoes a digest.
        wrong_expectation = auth.verify_grant(
            v35, public_keys=fixture_public_keys(), now=NOW,
            expected_contract_digest=CONTRACT_DIGEST_V34)
        self.assertEqual(wrong_expectation.code, auth.STOP_CONTRACT)
        self.assertNotIn(CONTRACT_DIGEST_V34, wrong_expectation.code)
        self.assertNotIn(CONTRACT_DIGEST, wrong_expectation.code)

    def test_registry_epoch_bounds_rejected(self):
        # Owner-report R-N-03 analogue: an incoherent validity window
        # beyond EPOCH_MAX must not be registrable (the verifier would
        # reject the entry later; the registry refuses it up front).
        public_key = _raw_public_key(_fixture_key())
        with self.assertRaises(ValueError):
            pinned(registry_document(
                public_key, not_after=auth.EPOCH_MAX_SECONDS + 1))
        with self.assertRaises(ValueError):
            pinned(registry_document(
                public_key, not_before=auth.EPOCH_MAX_SECONDS + 1))
        self.assertEqual(
            verify(make_grant(
                valid_until=auth.EPOCH_MAX_SECONDS + 1)).code,
            auth.STOP_SCHEMA)
        self.assertEqual(verify(make_grant(
            status="revoked", sequence=2,
            revocation={"revoked_at": auth.EPOCH_MAX_SECONDS + 1,
                        "reason_code": "owner_decision"})).code,
            auth.STOP_SCHEMA)

    def test_watermark_from_dict_roundtrip_and_coherence(self):
        watermark = auth.SequenceWatermark()
        watermark.advance("media-grant-fixture-1", 5, "a" * 64)
        watermark.advance("media-grant-fixture-2", 2, "b" * 64)
        exported = watermark.to_dict()
        restored = auth.SequenceWatermark.from_dict(exported)
        self.assertEqual(restored.to_dict(), exported)
        self.assertEqual(restored.check(
            "media-grant-fixture-1", 4, "a" * 64), auth.STOP_SEQUENCE)
        self.assertIsNone(restored.check(
            "media-grant-fixture-2", 2, "b" * 64))
        # Legacy single-lineage form (no "lineages") still loads.
        legacy = auth.SequenceWatermark.from_dict(
            {"authorization_id": "media-grant-fixture-1", "sequence": 3,
             "digest": "a" * 64})
        self.assertEqual(legacy.to_dict()["lineages"],
                         {"media-grant-fixture-1":
                          {"sequence": 3, "digest": "a" * 64}})
        # Downgrading one lineage behind a coherent-looking primary, or
        # downgrading the primary itself, is rejected (fail-closed).
        downgraded = json.loads(json.dumps(exported))
        downgraded["lineages"]["media-grant-fixture-1"]["sequence"] = 1
        with self.assertRaises(ValueError):
            auth.SequenceWatermark.from_dict(downgraded)
        lowered_primary = json.loads(json.dumps(exported))
        lowered_primary["sequence"] = 1
        with self.assertRaises(ValueError):
            auth.SequenceWatermark.from_dict(lowered_primary)
        empty_primary = dict(exported, lineages={})
        with self.assertRaises(ValueError):
            auth.SequenceWatermark.from_dict(empty_primary)

    def test_canonical_bytes_rejected_not_normalized(self):
        grant = make_grant()
        canonical = auth.canonical_bytes(grant)
        ok = auth.verify_grant_bytes(
            canonical, public_keys=fixture_public_keys(), now=NOW,
            expected_release_digest="c" * 64,
            expected_contract_digest=CONTRACT_DIGEST,
            expected_priority_binding_digest="b" * 64)
        self.assertTrue(ok.ok, ok.code)
        shuffled = json.dumps(grant).encode("utf-8")
        rejected = auth.verify_grant_bytes(
            shuffled, public_keys=fixture_public_keys(), now=NOW)
        self.assertEqual(rejected.code, auth.STOP_SCHEMA)
        duplicate = canonical.replace(
            b'"sequence":1', b'"sequence":1,"sequence":1')
        self.assertEqual(auth.verify_grant_bytes(
            duplicate, public_keys=fixture_public_keys(), now=NOW).code,
            auth.STOP_SCHEMA)
        leading_zero = canonical.replace(b'"sequence":1', b'"sequence":01')
        self.assertEqual(auth.verify_grant_bytes(
            leading_zero, public_keys=fixture_public_keys(), now=NOW).code,
            auth.STOP_SCHEMA)

    def test_window_status_and_sequence_failures(self):
        self.assertEqual(verify(make_grant(valid_from=NOW + 100)).code,
                         auth.STOP_NOT_YET_VALID)
        self.assertEqual(verify(make_grant(valid_until=NOW)).code,
                         auth.STOP_EXPIRED)
        self.assertTrue(auth.verify_grant(
            make_grant(), public_keys=fixture_public_keys(), now=NOW - 100,
            expected_release_digest="c" * 64,
            expected_contract_digest=CONTRACT_DIGEST,
            expected_priority_binding_digest="b" * 64).ok)
        self.assertEqual(verify(make_grant(), now=NOW + 86400).code,
                         auth.STOP_EXPIRED)
        revoked = make_grant(status="revoked", sequence=2,
                             revocation={"revoked_at": NOW,
                                         "reason_code": "owner_decision"})
        self.assertEqual(verify(revoked).code, auth.STOP_REVOKED)
        superseded = make_grant(status="superseded", sequence=2)
        self.assertEqual(verify(superseded).code, auth.STOP_SUPERSEDED)
        watermark = auth.SequenceWatermark("media-grant-fixture-1", 5, "f" * 64)
        self.assertEqual(verify(make_grant(), watermark=watermark).code,
                         auth.STOP_SEQUENCE)
        same_seq_other_digest = auth.SequenceWatermark(
            "media-grant-fixture-1", 1, "f" * 64)
        self.assertEqual(verify(make_grant(), watermark=same_seq_other_digest).code,
                         auth.STOP_SEQUENCE)
        same_seq_same = auth.SequenceWatermark(
            "media-grant-fixture-1", 1, auth.grant_digest(make_grant()))
        self.assertTrue(verify(make_grant(), watermark=same_seq_same).ok)
        self.assertEqual(verify(make_grant(), clock_watermark=NOW + 10).code,
                         auth.STOP_CLOCK)

    def test_closed_schema_rejects_extras_and_denied_operations(self):
        extra = make_grant()
        extra["unexpected"] = 1
        self.assertEqual(verify(extra).code, auth.STOP_SCHEMA)
        denied_op = make_grant(scope_overrides={
            "operations": ["detail.read", "binary.download"]})
        self.assertEqual(verify(denied_op).code, auth.STOP_SCHEMA)
        unordered_ops = make_grant(scope_overrides={
            "operations": ["media.persist_refs", "detail.read"]})
        self.assertEqual(verify(unordered_ops).code, auth.STOP_SCHEMA)
        bad_policy = make_grant(scope_overrides={"policy_version": 99})
        self.assertEqual(verify(bad_policy).code, auth.STOP_SCHEMA)
        too_long = make_grant(valid_until=NOW + auth.MAX_SCOPE_VALIDITY_SECONDS + 1)
        self.assertEqual(verify(too_long).code, auth.STOP_SCHEMA)
        no_detail = make_grant(scope_overrides={
            "operations": ["media.persist_refs"]})
        result = verify(no_detail)
        self.assertTrue(result.ok, result.code)
        allowed, _ = auth.identity_in_scope(
            no_detail, product("900001", identity="a" * 64),
            population_external_ids=["900001"])
        self.assertFalse(allowed)


class GrantChannelTests(unittest.TestCase):
    def _write(self, directory, name="grant.json", mode=None):
        path = os.path.join(directory, name)
        with open(path, "wb") as handle:
            handle.write(auth.canonical_bytes(make_grant()))
        if os.name == "posix":
            # Channel fixtures must satisfy the 0600 loader contract on
            # POSIX (umask would otherwise leave a group-readable file).
            os.chmod(path, 0o600 if mode is None else mode)
        return path

    def test_valid_single_link_file_loads(self):
        with tempfile.TemporaryDirectory() as directory:
            path = self._write(directory)
            document = auth.load_grant_document(path)
            self.assertEqual(document["schema"], auth.GRANT_SCHEMA)

    def test_hardlink_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path = self._write(directory)
            alias = os.path.join(directory, "alias.json")
            try:
                os.link(path, alias)
            except OSError as error:
                self.skipTest(f"hardlink unavailable: {error}")
            with self.assertRaises(auth.GrantChannelError):
                auth.load_grant_document(path)

    def test_symlink_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path = self._write(directory)
            link = os.path.join(directory, "link.json")
            try:
                os.symlink(path, link)
            except OSError as error:
                self.skipTest(f"symlink unavailable: {error}")
            with self.assertRaises(auth.GrantChannelError):
                auth.load_grant_document(link)

    @unittest.skipUnless(os.name == "posix", "POSIX mode bits")
    def test_group_readable_mode_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path = self._write(directory, mode=0o644)
            with self.assertRaises(auth.GrantChannelError):
                auth.load_grant_document(path)
            good = self._write(directory, "good.json", mode=0o600)
            self.assertEqual(auth.load_grant_document(good)["schema"],
                             auth.GRANT_SCHEMA)

    @unittest.skipUnless(os.name == "posix", "POSIX owner check")
    def test_require_root_rejects_non_root(self):
        if os.getuid() == 0:
            self.skipTest("running as root")
        with tempfile.TemporaryDirectory() as directory:
            path = self._write(directory, mode=0o600)
            with self.assertRaises(auth.GrantChannelError):
                auth.load_grant_document(path, require_root=True)




class AdaptiveWiringTests(unittest.TestCase):
    def capture(self, products, transport, grant=None, clock=None, **kwargs):
        grant = grant if grant is not None else make_grant()
        clock = clock if clock is not None else FakeClock()
        regulator = kwargs.pop("regulator", None) or make_regulator(clock, grant)
        kwargs.setdefault("expected_release_digest", "c" * 64)
        kwargs.setdefault("expected_contract_digest", CONTRACT_DIGEST)
        kwargs.setdefault("expected_priority_binding_digest", "b" * 64)
        sealed = kwargs.pop("sealed_population", "auto")
        ledger = kwargs.pop("population_ledger", "auto")
        anchor = kwargs.pop("anchor_record", "auto")
        if sealed == "auto":
            sealed, auto_ledger, auto_anchor = anchored_population_for(
                products, grant)
            if ledger == "auto":
                ledger = auto_ledger
            if anchor == "auto":
                anchor = auto_anchor
        else:
            if ledger == "auto":
                ledger = None
            if anchor == "auto":
                anchor = None
        kwargs["sealed_population"] = sealed
        kwargs.setdefault("population_ledger", ledger)
        kwargs.setdefault("anchor_record", anchor)
        kwargs.setdefault("anchor_public_keys", fixture_public_keys())
        kwargs.setdefault("host_available_memory_bytes", HOST_MEMORY_OK)
        result = budget.capture_authorized(
            products, transport, grant, public_keys=fixture_public_keys(),
            now=NOW, regulator=regulator, **kwargs)
        return result, regulator, clock

    def test_census_page_budget_no_longer_gates_details(self):
        ledger = MediaRequestLedger()
        for _ in range(300):
            ledger.record_send("page", None)
            ledger.record_result("page", None, "answered_2xx")
        items = batch(3)
        clock = FakeClock()
        transport = ScriptedTransport(ok_script(items), clock=clock)
        result, _, _ = self.capture(items, transport, clock=clock, ledger=ledger)
        self.assertEqual(len(transport.calls), 3)
        self.assertEqual(ledger.counters("page")["sent"], 300)
        detail_events = [e for e in ledger.snapshot()["events"]
                         if e["identity"] is not None]
        self.assertTrue(detail_events)
        self.assertTrue(all(e["kind"] == "detail" for e in detail_events))
        self.assertEqual(ledger.counters("detail")["sent"], 3)
        self.assertTrue(ledger.reconciles("detail"))
        self.assertIsNone(result["stop_code"])

    def test_missing_or_legacy_grant_sends_zero(self):
        items = batch(2)
        transport = ScriptedTransport(ok_script(items))
        clock = FakeClock()
        no_grant = budget.capture_authorized(
            items, transport, None, public_keys=fixture_public_keys(),
            now=NOW, regulator=make_regulator(clock))
        self.assertEqual(no_grant["stop_code"], auth.STOP_SCHEMA)
        legacy = {"schema": "bakata-media-detail-policy-v1", "approved": True}
        legacy_result = budget.capture_authorized(
            items, transport, legacy, public_keys=fixture_public_keys(),
            now=NOW, regulator=make_regulator(clock))
        self.assertEqual(legacy_result["stop_code"], auth.STOP_SCHEMA)
        self.assertEqual(transport.calls, [])

    def test_nr01_429_without_retry_after_waits_and_counts_attempt(self):
        items = batch(3)
        clock = FakeClock()
        grant = make_grant()
        regulator = make_regulator(clock, grant, failure_threshold=1)
        script = ok_script(items)
        script[(items[0]["supplier_store_id"], items[0]["external_id"])] = \
            media.SimulatedResponse(429, {}, None)
        transport = ScriptedTransport(script, clock=clock, advance=0.0)
        ledger = MediaRequestLedger()
        result, _, _ = self.capture(items, transport, grant=grant, clock=clock,
                                    regulator=regulator, ledger=ledger)
        self.assertEqual(len(transport.calls), 1)
        self.assertEqual(result["stop_code"], "STOP-RATE-429")
        self.assertEqual(ledger.counters("detail")["answered_429"], 1)
        self.assertEqual(ledger.counters("detail")["sent"], 1)
        transport2 = ScriptedTransport(ok_script(items), clock=clock)
        result2, _, _ = self.capture(items, transport2, grant=grant,
                                     clock=clock, regulator=regulator)
        self.assertEqual(transport2.calls, [])
        self.assertEqual(result2["results"][0]["state"], "wait")

    def test_nr02_malformed_retry_after_never_zero_wait(self):
        items = batch(1)
        clock = FakeClock()
        grant = make_grant()
        script = {(items[0]["supplier_store_id"], items[0]["external_id"]):
                  media.SimulatedResponse(429, {"Retry-After": "soon"}, None)}
        transport = ScriptedTransport(script, clock=clock, advance=0.0)
        result, regulator, _ = self.capture(items, transport, grant=grant,
                                            clock=clock)
        self.assertEqual(len(transport.calls), 1)
        self.assertGreaterEqual(result["header_malformed"], 1)
        self.assertGreater(regulator.wait_seconds(), 0.0)

    def test_nr03_far_future_retry_after_date_not_capped(self):
        items = batch(1)
        clock = FakeClock()
        grant = make_grant()
        future = datetime.fromtimestamp(NOW + 3600, timezone.utc)
        script = {(items[0]["supplier_store_id"], items[0]["external_id"]):
                  media.SimulatedResponse(
                      429, {"Retry-After": format_datetime(future)}, None)}
        transport = ScriptedTransport(script, clock=clock, advance=0.0)
        _result, regulator, _ = self.capture(items, transport, grant=grant,
                                             clock=clock)
        self.assertEqual(len(transport.calls), 1)
        self.assertGreater(regulator.wait_seconds(), 3000.0)

    def test_nr04_expanding_headers_never_raise_ceiling(self):
        items = batch(2)
        clock = FakeClock()
        headers = {"RateLimit-Limit": "999999999",
                   "X-RateLimit-Remaining": "999999", "RateLimit-Reset": "60"}
        transport = ScriptedTransport(ok_script(items, headers), clock=clock)
        _result, regulator, _ = self.capture(items, transport, clock=clock)
        self.assertEqual(len(transport.calls), 2)
        self.assertEqual(regulator.config.max_concurrency, 1)
        self.assertEqual(regulator.current_interval_seconds, 10.0)

    def test_nr05_remaining_zero_blocks_until_reset(self):
        items = batch(2)
        clock = FakeClock()
        headers = {"RateLimit-Remaining": "0", "RateLimit-Reset": "60"}
        transport = ScriptedTransport(ok_script(items, headers), clock=clock)
        result, regulator, _ = self.capture(items, transport, clock=clock)
        self.assertEqual(len(transport.calls), 1)
        self.assertEqual(result["results"][1]["state"], "wait")
        clock.advance(30.0, 30.0)
        transport2 = ScriptedTransport(ok_script(items), clock=clock)
        _result2, _, _ = self.capture(items[1:], transport2, clock=clock,
                                      regulator=regulator)
        self.assertEqual(transport2.calls, [])
        clock.advance(31.0, 31.0)
        transport3 = ScriptedTransport(ok_script(items), clock=clock)
        result3, _, _ = self.capture(items[1:], transport3, clock=clock,
                                     regulator=regulator)
        self.assertEqual(len(transport3.calls), 1)
        self.assertEqual(result3["results"][0]["state"], "captured")

    def test_nr06_regressive_clock_sends_zero(self):
        items = batch(1)
        transport = ScriptedTransport(ok_script(items))
        result, _, _ = self.capture(items, transport, clock_watermark=NOW + 10)
        self.assertEqual(result["stop_code"], auth.STOP_CLOCK)
        self.assertEqual(transport.calls, [])

    def test_nr07_grant_outside_window_sends_zero(self):
        items = batch(1)
        transport = ScriptedTransport(ok_script(items))
        future = self.capture(items, transport,
                              grant=make_grant(valid_from=NOW + 100))[0]
        self.assertEqual(future["stop_code"], auth.STOP_NOT_YET_VALID)
        expired = self.capture(items, transport,
                               grant=make_grant(valid_until=NOW))[0]
        self.assertEqual(expired["stop_code"], auth.STOP_EXPIRED)
        self.assertEqual(transport.calls, [])

    def _checkpoint_fixture(self):
        items = batch(2)
        clock = FakeClock()
        grant = make_grant()
        regulator = make_regulator(clock, grant)
        ledger = MediaRequestLedger()
        artifact = sealed_artifact_for(items, grant)
        head = budget.make_checkpoint(
            authorization_id="media-grant-fixture-1", sequence=1,
            grant_digest_value=auth.grant_digest(grant),
            scope_digest_value=grant["scope_digest"],
            population_sha256=artifact["population_sha256"],
            ledger=ledger, regulator=regulator)
        transport = ScriptedTransport(ok_script(items), clock=clock)
        return items, clock, grant, regulator, ledger, artifact, head, transport

    def _checkpoint_capture(self, items, transport, grant, regulator, ledger,
                            artifact, head, expected, pop_ledger=None,
                            anchor=None):
        if pop_ledger is None or anchor is None:
            rebuilt, pop_ledger, anchor = anchored_population_for(items, grant)
            self.assertEqual(rebuilt["population_sha256"],
                             artifact["population_sha256"])
        return budget.capture_authorized(
            items, transport, grant, public_keys=fixture_public_keys(),
            now=NOW, regulator=regulator, ledger=ledger, checkpoint=head,
            sealed_population=artifact, population_ledger=pop_ledger,
            anchor_record=anchor, anchor_public_keys=fixture_public_keys(),
            expected_checkpoint_digest=expected,
            host_available_memory_bytes=HOST_MEMORY_OK,
            expected_release_digest="c" * 64,
            expected_contract_digest=CONTRACT_DIGEST,
            expected_priority_binding_digest="b" * 64)

    def test_nr08_stale_checkpoint_sends_zero(self):
        items, _clock, grant, regulator, ledger, artifact, head, transport = \
            self._checkpoint_fixture()
        stale = self._checkpoint_capture(
            items, transport, grant, regulator, ledger, artifact, head,
            "0" * 64)
        self.assertEqual(stale["stop_code"], "STOP-CHECKPOINT-STALE")
        self.assertEqual(transport.calls, [])

    def test_positive_nr09_exact_head_resume(self):
        items, _clock, grant, regulator, ledger, artifact, head, transport = \
            self._checkpoint_fixture()
        exact = self._checkpoint_capture(
            items, transport, grant, regulator, ledger, artifact, head,
            head["digest"])
        self.assertEqual(len(transport.calls), 2)
        self.assertIsNone(exact["stop_code"])

    def test_nr10_run_lock_held_sends_zero(self):
        items = batch(1)
        transport = ScriptedTransport(ok_script(items))
        lock = InMemoryRunLock()
        self.assertTrue(lock.acquire_nowait())
        try:
            result, _, _ = self.capture(items, transport, run_lock=lock)
        finally:
            lock.release()
        self.assertEqual(result["stop_code"], "STOP-RUN-LOCK-HELD")
        self.assertEqual(transport.calls, [])

    def test_nr11_sequential_pulse_same_head_reuses_receipts(self):
        items = batch(2)
        clock = FakeClock()
        transport = ScriptedTransport(ok_script(items), clock=clock)
        _first, regulator, _ = self.capture(items, transport, clock=clock)
        self.assertEqual(len(transport.calls), 2)
        known = {(i["supplier_store_id"], i["external_id"]) for i in items}
        is_known = lambda item: (
            item["supplier_store_id"], item["external_id"]) in known
        second, _, _ = self.capture(items, transport, clock=clock,
                                    regulator=regulator, known=is_known)
        self.assertEqual(len(transport.calls), 2)
        self.assertEqual(second["plan"]["counters"]["reused"], 2)

    def test_nr12_long_absence_of_429_never_raises_ceiling(self):
        items = batch(6)
        clock = FakeClock()
        transport = ScriptedTransport(ok_script(items), clock=clock)
        ledger = MediaRequestLedger()
        _result, regulator, _ = self.capture(items, transport, clock=clock,
                                             ledger=ledger)
        self.assertEqual(len(transport.calls), 6)
        self.assertEqual(regulator.current_interval_seconds, 10.0)
        self.assertIsNone(regulator.observability()["provider_limit"])
        self.assertEqual(ledger.snapshot()["provider_limit_status"], "unknown")

    def test_nr13_revocation_mid_burst_stops_next_send(self):
        items = batch(3)
        clock = FakeClock()
        granted = make_grant()
        revoked = make_grant(status="revoked", sequence=2,
                             revocation={"revoked_at": NOW,
                                         "reason_code": "owner_decision"})
        calls = {"n": 0}

        def refresher():
            calls["n"] += 1
            return granted if calls["n"] < 3 else revoked

        transport = ScriptedTransport(ok_script(items), clock=clock)
        result, _, _ = self.capture(items, transport, grant=granted,
                                    clock=clock, grant_refresher=refresher)
        self.assertEqual(len(transport.calls), 1)
        self.assertEqual(result["stop_code"], auth.STOP_REVOKED)
        self.assertTrue(result["checkpoint_sealed"])

    def test_nr14_replayed_sequence_sends_zero(self):
        items = batch(1)
        transport = ScriptedTransport(ok_script(items))
        watermark = auth.SequenceWatermark("media-grant-fixture-1", 5, "f" * 64)
        result, _, _ = self.capture(items, transport, watermark=watermark)
        self.assertEqual(result["stop_code"], auth.STOP_SEQUENCE)
        self.assertEqual(transport.calls, [])

    def test_nr15_bad_signature_release_or_store_sends_zero(self):
        items = batch(1)
        transport = ScriptedTransport(ok_script(items))
        bad_sig = make_grant()
        bad_sig["priority_binding_digest"] = "e" * 64
        result, _, _ = self.capture(items, transport, grant=bad_sig)
        self.assertEqual(result["stop_code"], auth.STOP_SIGNATURE)
        wrong_release = self.capture(
            items, transport, grant=make_grant(release_digest="e" * 64))[0]
        self.assertEqual(wrong_release["stop_code"], auth.STOP_RELEASE)
        foreign = [product("900001", supplier="2", identity="a" * 64)]
        transport_f = ScriptedTransport(ok_script(foreign))
        result_f, _, _ = self.capture(foreign, transport_f)
        self.assertEqual(transport_f.calls, [])
        self.assertEqual(result_f["results"][0]["error"],
                         auth.STOP_SCOPE_CHECKPOINT)
        self.assertEqual(transport.calls, [])

    def test_nr16_out_of_scope_identity_and_priority_binding(self):
        inside = product("900001", identity="a" * 64)
        outside = product("900002", identity="b" * 64)
        items = [inside, outside]
        grant = make_grant()
        artifact, pop_ledger, anchor = anchored_population_for([inside], grant)
        clock = FakeClock()
        transport = ScriptedTransport(ok_script(items), clock=clock)
        result, _, _ = self.capture(items, transport, grant=grant, clock=clock,
                                    sealed_population=artifact,
                                    population_ledger=pop_ledger,
                                    anchor_record=anchor)
        self.assertEqual(len(transport.calls), 1)
        self.assertEqual(result["results"][1]["error"],
                         auth.STOP_SCOPE_CHECKPOINT)
        self.assertEqual(result["stop_code"], auth.STOP_SCOPE_CHECKPOINT)
        transport2 = ScriptedTransport(ok_script(items))
        anchored, anchored_ledger, anchored_anchor = anchored_population_for(items)
        priority = budget.capture_authorized(
            items, transport2, make_grant(),
            public_keys=fixture_public_keys(), now=NOW,
            expected_priority_binding_digest="e" * 64,
            expected_release_digest="c" * 64,
            expected_contract_digest=CONTRACT_DIGEST,
            sealed_population=anchored,
            population_ledger=anchored_ledger,
            anchor_record=anchored_anchor,
            anchor_public_keys=fixture_public_keys())
        self.assertEqual(priority["stop_code"], auth.STOP_PRIORITY)
        self.assertEqual(transport2.calls, [])

    def test_nr17_timeout_is_uncertain_and_never_reemitted(self):
        items = batch(2)
        clock = FakeClock()
        script = ok_script(items)
        script[(items[0]["supplier_store_id"], items[0]["external_id"])] = \
            TimeoutError("simulated timeout")
        transport = ScriptedTransport(script, clock=clock)
        ledger = MediaRequestLedger()
        result, regulator, _ = self.capture(items, transport, clock=clock,
                                            ledger=ledger)
        self.assertEqual(transport.calls.count(
            (items[0]["supplier_store_id"], items[0]["external_id"])), 1)
        self.assertEqual(result["results"][0]["error"], "STOP-DETAIL-UNCERTAIN")
        self.assertEqual(ledger.counters("detail")["uncertain"], 1)
        self.assertGreaterEqual(
            result["regulator_snapshot"]["timeouts"]["product_detail"], 1)
        # The timeout also lengthens the cadence: the next identity waits in
        # this burst and is only sent after the wait, on resume.
        self.assertEqual(result["results"][1]["state"], "wait")
        clock.advance(100.0, 100.0)
        transport2 = ScriptedTransport(ok_script(items), clock=clock)
        resumed, _, _ = self.capture(items[1:], transport2, clock=clock,
                                     regulator=regulator)
        self.assertEqual(resumed["results"][0]["state"], "captured")
        self.assertEqual(len(transport2.calls), 1)

    def test_nr18_401_stops_globally_without_retry(self):
        items = batch(3)
        clock = FakeClock()
        script = ok_script(items)
        script[(items[0]["supplier_store_id"], items[0]["external_id"])] = \
            media.SimulatedResponse(401, {}, None)
        transport = ScriptedTransport(script, clock=clock, advance=0.0)
        result, _, _ = self.capture(items, transport, clock=clock)
        self.assertEqual(len(transport.calls), 1)
        self.assertEqual(result["stop_code"], "STOP-AUTH-401")

    def test_nr19_half_open_probe_429_reopens_with_larger_cooldown(self):
        items = batch(3)
        clock = FakeClock()
        grant = make_grant()
        regulator = make_regulator(clock, grant, failure_threshold=1)
        script = ok_script(items)
        for item in items:
            script[(item["supplier_store_id"], item["external_id"])] = \
                media.SimulatedResponse(429, {}, None)
        transport = ScriptedTransport(script, clock=clock, advance=0.0)
        first, _, _ = self.capture(items[:1], transport, grant=grant,
                                   clock=clock, regulator=regulator)
        self.assertEqual(first["regulator_snapshot"]["breaker_state"], "open")
        self.assertEqual(
            first["regulator_snapshot"]["breaker_cooldown_seconds"], 20.0)
        clock.advance(100.0, 100.0)
        second, _, _ = self.capture(items[1:], transport, grant=grant,
                                    clock=clock, regulator=regulator)
        self.assertEqual(len(transport.calls), 2)
        self.assertEqual(
            second["regulator_snapshot"]["breaker_cooldown_seconds"], 40.0)

    def test_nr20_restart_keeps_breaker_open(self):
        items = batch(1)
        clock = FakeClock()
        grant = make_grant()
        regulator = make_regulator(clock, grant, failure_threshold=1)
        script = {(items[0]["supplier_store_id"], items[0]["external_id"]):
                  media.SimulatedResponse(429, {}, None)}
        transport = ScriptedTransport(script, clock=clock, advance=0.0)
        result, _, _ = self.capture(items, transport, grant=grant, clock=clock,
                                    regulator=regulator)
        restored = AdaptiveRateRegulator.from_snapshot(
            result["regulator_snapshot"], monotonic_clock=clock.monotonic,
            wall_clock=clock.wall_clock, rng=lambda: 0.5)
        denied = restored.acquire("product_detail", "9:900001")
        self.assertFalse(denied.allowed)
        self.assertEqual(restored.snapshot()["breaker_cooldown_seconds"], 20.0)

    def test_nr21_redirect_parked_and_headers_ignored(self):
        items = batch(1)
        clock = FakeClock()
        script = {(items[0]["supplier_store_id"], items[0]["external_id"]):
                  media.SimulatedResponse(
                      302, {"RateLimit-Remaining": "9999",
                            "RateLimit-Limit": "9999"}, None)}
        transport = ScriptedTransport(script, clock=clock, advance=0.0)
        result, regulator, _ = self.capture(items, transport, clock=clock)
        self.assertEqual(result["results"][0]["error"], "STOP-DETAIL-REDIRECT")
        self.assertIsNone(regulator.observability()["provider_limit"])

    def test_nr22_capacity_projection_sends_zero(self):
        items = batch(2)
        transport = ScriptedTransport(ok_script(items))
        result, _, _ = self.capture(items, transport,
                                    capacity_ok=lambda item: False)
        self.assertEqual(result["stop_code"], "STOP-MEDIA-CAPACITY")
        self.assertEqual(transport.calls, [])



    def test_scope_denial_stops_burst_globally(self):
        # #799 residual: STOP-AUTH-SCOPE (identity not authorized by the
        # signed operations) is a grant-level failure -- the burst stops
        # at the first identity instead of parking every identity.
        items = batch(3)
        clock = FakeClock()
        grant = make_grant(scope_overrides={
            "operations": ["media.persist_refs"]})
        transport = ScriptedTransport(ok_script(items), clock=clock)
        result, _, _ = self.capture(items, transport, grant=grant,
                                    clock=clock)
        self.assertEqual(transport.calls, [])
        self.assertEqual(result["stop_code"], auth.STOP_SCOPE)
        self.assertEqual(len(result["results"]), 1)
        self.assertEqual(result["results"][0]["error"], auth.STOP_SCOPE)
        self.assertEqual(result["plan"]["counters"]["deferred"], 2)


class SliceBoundAndHeaderTests(unittest.TestCase):
    def test_derived_slice_bound_from_local_resources(self):
        per_item = media.MAX_DETAIL_BYTES + media.ITEM_OVERHEAD_BYTES
        self.assertEqual(media.derive_slice_bound(),
                         media.MAX_WINDOW_BYTES // per_item)
        self.assertEqual(media.derive_slice_bound(
            slice_memory_budget_bytes=0), 0)
        self.assertEqual(media.derive_slice_bound(
            slice_memory_budget_bytes=per_item * 3), 3)
        self.assertEqual(media.derive_slice_bound(
            slice_memory_budget_bytes=10 ** 12),
            media.MAX_WINDOW_BYTES // per_item)
        with self.assertRaises(ValueError):
            media.derive_slice_bound(slice_memory_budget_bytes=-1)

    def test_slice_above_derived_bound_fails_closed(self):
        items = batch(3)
        transport = ScriptedTransport(ok_script(items))
        with self.assertRaises(ValueError):
            media.capture_details(items, transport, slice_size=13)
        self.assertEqual(transport.calls, [])

    def test_zero_memory_budget_sends_zero(self):
        items = batch(2)
        clock = FakeClock()
        transport = ScriptedTransport(ok_script(items), clock=clock)
        artifact, pop_ledger, anchor = anchored_population_for(items)
        outcome = budget.capture_authorized(
            items, transport, make_grant(),
            public_keys=fixture_public_keys(), now=NOW,
            regulator=make_regulator(clock, make_grant()),
            slice_memory_budget_bytes=0,
            host_available_memory_bytes=HOST_MEMORY_OK,
            expected_release_digest="c" * 64,
            expected_contract_digest=CONTRACT_DIGEST,
            expected_priority_binding_digest="b" * 64,
            sealed_population=artifact,
            population_ledger=pop_ledger, anchor_record=anchor,
            anchor_public_keys=fixture_public_keys())
        self.assertEqual(transport.calls, [])
        self.assertEqual(outcome["plan"]["counters"]["calls"], 0)

    def test_header_overflow_and_conflict_sanitizer(self):
        cases = [
            {"Retry-After": "1000000000000"},
            {"Retry-After": "Wed, 01 Jan 9999 00:00:00 GMT"},
            {"RateLimit-Reset": "1000000000000"},
            {"RateLimit-Reset": "1796000000"},
            {"RateLimit-Remaining": str(2 ** 63)},
        ]
        for headers in cases:
            with self.subTest(headers=headers):
                clean, malformed = media.sanitize_provider_headers(
                    headers, now_wall=NOW)
                self.assertEqual(clean, {})
                self.assertGreaterEqual(malformed, 1)
        clean, malformed = media.sanitize_provider_headers(
            {"RateLimit-Remaining": "5", "X-RateLimit-Remaining": "9"},
            now_wall=NOW)
        self.assertNotIn("RateLimit-Remaining", clean)
        self.assertGreaterEqual(malformed, 1)
        clean, malformed = media.sanitize_provider_headers(
            {"RateLimit-Remaining": "5", "X-RateLimit-Remaining": "5",
             "RateLimit-Limit": "100", "RateLimit-Reset": "60",
             "Retry-After": "30"}, now_wall=NOW)
        self.assertEqual(malformed, 0)
        self.assertEqual(clean["RateLimit-Remaining"], "5")
        self.assertEqual(clean["Retry-After"], "30")


class AdditionalNegativeTests(unittest.TestCase):
    def capture(self, products, transport, grant=None, clock=None, **kwargs):
        return AdaptiveWiringTests().capture(
            products, transport, grant=grant, clock=clock, **kwargs)

    def test_retry_after_past_date_never_zero_wait(self):
        items = batch(1)
        clock = FakeClock()
        past = format_datetime(
            datetime.fromtimestamp(NOW - 3600, timezone.utc))
        script = {(items[0]["supplier_store_id"], items[0]["external_id"]):
                  media.SimulatedResponse(429, {"Retry-After": past}, None)}
        transport = ScriptedTransport(script, clock=clock, advance=0.0)
        result, _regulator, _ = self.capture(items, transport, clock=clock)
        self.assertEqual(len(transport.calls), 1)
        self.assertEqual(result["results"][0]["state"], "wait")
        self.assertGreaterEqual(result["results"][0]["wait_seconds"], 1.0)

    def test_burst_deadline_stops_instead_of_retrying_early(self):
        items = batch(1)
        clock = FakeClock()
        script = {(items[0]["supplier_store_id"], items[0]["external_id"]):
                  media.SimulatedResponse(429, {"Retry-After": "3600"}, None)}
        transport = ScriptedTransport(script, clock=clock, advance=0.0)
        result, _, _ = self.capture(items, transport, clock=clock,
                                    burst_deadline_seconds=10.0)
        self.assertEqual(len(transport.calls), 1)
        self.assertEqual(result["results"][0]["state"], "wait")
        self.assertEqual(result["stop_code"], "STOP-RATE-429")

    def test_burst_deadline_uses_injected_monotonic_clock(self):
        # R-N-01 (#799 residual 1): the deadline must discriminate on the
        # *injected* monotonic clock. Each fetch jumps the fake clock
        # 11 s; with a 10 s deadline only the first item is sent. If the
        # implementation read real time instead, all three would send.
        items = batch(3)
        readings = {"now": 1000.0}

        def monotonic():
            return readings["now"]

        def advancing_fetch(item):
            readings["now"] += 11.0
            return detail(external=item["external_id"])

        result = media.capture_details(
            items, advancing_fetch, burst_deadline_seconds=10.0,
            monotonic_clock=monotonic)
        calls = [row for row in result["results"]
                 if row["state"] == "captured"]
        self.assertEqual(len(calls), 1)
        self.assertEqual(result["stop_code"], "STOP-RATE-429")
        # Control: a frozen injected clock never trips the deadline.
        control = media.capture_details(
            items, lambda item: detail(external=item["external_id"]),
            burst_deadline_seconds=10.0,
            monotonic_clock=lambda: 1000.0)
        self.assertEqual(
            [row["state"] for row in control["results"]],
            ["captured", "captured", "captured"])
        self.assertIsNone(control["stop_code"])

    def test_503_without_retry_after_parked_not_retried(self):
        items = batch(2)
        clock = FakeClock()
        script = ok_script(items)
        script[(items[0]["supplier_store_id"], items[0]["external_id"])] = \
            media.SimulatedResponse(503, {}, None)
        transport = ScriptedTransport(script, clock=clock, advance=0.0)
        result, _, _ = self.capture(items, transport, clock=clock)
        self.assertEqual(transport.calls,
                         [(items[0]["supplier_store_id"],
                           items[0]["external_id"])])
        self.assertEqual(result["results"][0]["error"], "STOP-DETAIL-5XX")

    def test_503_with_retry_after_resumes_after_wait(self):
        items = batch(1)
        clock = FakeClock()
        key = (items[0]["supplier_store_id"], items[0]["external_id"])
        script = {key: media.SimulatedResponse(
            503, {"Retry-After": "30"}, None)}
        transport = ScriptedTransport(script, clock=clock, advance=0.0)
        result, regulator, _ = self.capture(items, transport, clock=clock)
        self.assertEqual(len(transport.calls), 1)
        self.assertEqual(result["results"][0]["state"], "wait")
        clock.advance(100.0, 100.0)
        transport2 = ScriptedTransport(ok_script(items), clock=clock)
        resumed, _, _ = self.capture(items, transport2, clock=clock,
                                     regulator=regulator)
        self.assertEqual(resumed["results"][0]["state"], "captured")

    def test_truncated_body_after_headers_parked(self):
        items = batch(1)
        clock = FakeClock()
        key = (items[0]["supplier_store_id"], items[0]["external_id"])
        oversized = b"x" * (media.DETAIL_RESPONSE_LIMIT + 1)
        script = {key: media.SimulatedResponse(
            200, {"RateLimit-Remaining": "5"}, oversized)}
        transport = ScriptedTransport(script, clock=clock, advance=0.0)
        result, _, _ = self.capture(items, transport, clock=clock)
        self.assertEqual(result["results"][0]["error"], "STOP-DETAIL-PARTIAL")

    def test_remaining_two_one_zero_blocks_fourth(self):
        items = batch(4)
        clock = FakeClock()
        script = {}
        for item, remaining in zip(items, ("2", "1", "0", "0")):
            script[(item["supplier_store_id"], item["external_id"])] = \
                media.SimulatedResponse(
                    200, {"RateLimit-Remaining": remaining,
                          "RateLimit-Reset": "60"},
                    detail(external=item["external_id"]))
        transport = ScriptedTransport(script, clock=clock)
        result, _, _ = self.capture(items, transport, clock=clock)
        self.assertEqual(len(transport.calls), 3)
        self.assertEqual(result["results"][3]["state"], "wait")

    def test_half_open_success_does_not_raise_ceiling(self):
        items = batch(2)
        clock = FakeClock()
        grant = make_grant()
        regulator = make_regulator(clock, grant, failure_threshold=1)
        key0 = (items[0]["supplier_store_id"], items[0]["external_id"])
        script = ok_script(items)
        script[key0] = media.SimulatedResponse(429, {}, None)
        transport = ScriptedTransport(script, clock=clock, advance=0.0)
        self.capture(items[:1], transport, grant=grant, clock=clock,
                     regulator=regulator)
        clock.advance(100.0, 100.0)
        transport2 = ScriptedTransport(ok_script(items), clock=clock)
        result, _, _ = self.capture(items[1:], transport2, grant=grant,
                                    clock=clock, regulator=regulator)
        self.assertEqual(result["regulator_snapshot"]["breaker_state"],
                         "closed")
        self.assertEqual(regulator.config.max_concurrency, 1)
        self.assertEqual(regulator.current_interval_seconds, 20.0)

    def test_consecutive_redirects_both_parked(self):
        items = batch(2)
        clock = FakeClock()
        script = {(i["supplier_store_id"], i["external_id"]):
                  media.SimulatedResponse(302, {}, None) for i in items}
        transport = ScriptedTransport(script, clock=clock)
        result, _, _ = self.capture(items, transport, clock=clock)
        self.assertEqual(len(transport.calls), 2)
        self.assertEqual([r["error"] for r in result["results"]],
                         ["STOP-DETAIL-REDIRECT"] * 2)
        self.assertIsNone(result["stop_code"])

    def test_403_global_stop_without_evasion(self):
        items = batch(3)
        clock = FakeClock()
        script = ok_script(items)
        key = (items[0]["supplier_store_id"], items[0]["external_id"])
        script[key] = media.SimulatedResponse(403, {}, None)
        transport = ScriptedTransport(script, clock=clock, advance=0.0)
        result, _, _ = self.capture(items, transport, clock=clock)
        self.assertEqual(len(transport.calls), 1)
        self.assertEqual(result["stop_code"], "STOP-AUTH-403")
        self.assertEqual(
            result["regulator_snapshot"]["issued"]["catalog_page"], 0)

    def test_crash_between_reserve_and_send_exactly_once(self):
        class Crash(BaseException):
            pass

        items = batch(1)
        clock = FakeClock()
        grant = make_grant()
        regulator = make_regulator(clock, grant)
        key = (items[0]["supplier_store_id"], items[0]["external_id"])
        script = {key: Crash("simulated crash after reserve")}
        transport = ScriptedTransport(script, clock=clock, advance=0.0)
        ledger = MediaRequestLedger()
        with self.assertRaises(Crash):
            self.capture(items, transport, grant=grant, clock=clock,
                         regulator=regulator, ledger=ledger)
        self.assertEqual(len(transport.calls), 1)
        self.assertEqual(ledger.pending_identities(),
                         [items[0]["identity"]])
        restored = AdaptiveRateRegulator.from_snapshot(
            regulator.snapshot(), monotonic_clock=clock.monotonic,
            wall_clock=clock.wall_clock, rng=lambda: 0.5)
        denied = restored.acquire(
            "product_detail", f"{key[0]}:{key[1]}")
        self.assertFalse(denied.allowed)
        self.assertEqual(denied.reason, "duplicate-captured")
        ledger.reconcile(items[0]["identity"], "e" * 64)
        with self.assertRaises(ValueError):
            ledger.reconcile(items[0]["identity"], "e" * 64)
        transport2 = ScriptedTransport(ok_script(items), clock=clock)
        done = MediaRequestLedger()
        result, _, _ = self.capture(
            items, transport2, grant=grant, clock=clock, regulator=regulator,
            ledger=done,
            known=lambda item: item["identity"] == items[0]["identity"])
        self.assertEqual(transport2.calls, [])
        self.assertEqual(result["plan"]["counters"]["reused"], 1)

    def test_rollback_bundle_components_must_match(self):
        items = batch(1)
        clock = FakeClock()
        grant = make_grant()
        regulator = make_regulator(clock, grant)
        ledger = MediaRequestLedger()
        watermark = auth.SequenceWatermark()
        artifact, pop_ledger, anchor = anchored_population_for(items, grant)
        head = budget.make_checkpoint(
            authorization_id="media-grant-fixture-1", sequence=1,
            grant_digest_value=auth.grant_digest(grant),
            scope_digest_value=grant["scope_digest"],
            population_sha256=artifact["population_sha256"],
            ledger=ledger, regulator=regulator, watermark=watermark)
        ledger.record_send("page", None)
        transport = ScriptedTransport(ok_script(items), clock=clock)
        result = budget.capture_authorized(
            items, transport, grant, public_keys=fixture_public_keys(),
            now=NOW, regulator=regulator, ledger=ledger, watermark=watermark,
            checkpoint=head, sealed_population=artifact,
            population_ledger=pop_ledger, anchor_record=anchor,
            anchor_public_keys=fixture_public_keys(),
            expected_checkpoint_digest=head["digest"],
            host_available_memory_bytes=HOST_MEMORY_OK,
            expected_release_digest="c" * 64,
            expected_contract_digest=CONTRACT_DIGEST,
            expected_priority_binding_digest="b" * 64)
        self.assertEqual(result["stop_code"], "STOP-CHECKPOINT-STALE")
        self.assertEqual(transport.calls, [])

    def test_checkpoint_outside_signed_scope_sends_zero(self):
        items = batch(1)
        clock = FakeClock()
        grant = make_grant()
        artifact, pop_ledger, anchor = anchored_population_for(items, grant)
        head = budget.make_checkpoint(
            authorization_id="media-grant-fixture-1", sequence=1,
            grant_digest_value=auth.grant_digest(grant),
            scope_digest_value="e" * 64,
            population_sha256=artifact["population_sha256"])
        transport = ScriptedTransport(ok_script(items), clock=clock)
        result = budget.capture_authorized(
            items, transport, grant, public_keys=fixture_public_keys(),
            now=NOW, regulator=make_regulator(clock, grant),
            checkpoint=head, sealed_population=artifact,
            population_ledger=pop_ledger, anchor_record=anchor,
            anchor_public_keys=fixture_public_keys(),
            expected_checkpoint_digest=head["digest"],
            host_available_memory_bytes=HOST_MEMORY_OK,
            expected_release_digest="c" * 64,
            expected_contract_digest=CONTRACT_DIGEST,
            expected_priority_binding_digest="b" * 64)
        self.assertEqual(result["stop_code"], auth.STOP_SCOPE_CHECKPOINT)
        self.assertEqual(transport.calls, [])

    def test_no_sealed_population_sends_zero(self):
        items = batch(1)
        transport = ScriptedTransport(ok_script(items))
        result, _, _ = self.capture(items, transport, sealed_population=None)
        self.assertEqual(transport.calls, [])
        self.assertEqual(result["stop_code"], auth.STOP_SCOPE_CHECKPOINT)

    def test_capacity_projection_rows_and_bytes_separately(self):
        limit_rows = int(budget.MAX_ROWS * budget.CAPACITY_STOP_FRACTION)
        limit_bytes = int(budget.MAX_BYTES * budget.CAPACITY_STOP_FRACTION)
        self.assertTrue(budget.within_capacity(
            current_rows=limit_rows - 1, current_bytes=0,
            added_rows=1, added_bytes=0))
        self.assertFalse(budget.within_capacity(
            current_rows=limit_rows, current_bytes=0,
            added_rows=1, added_bytes=0))
        self.assertFalse(budget.within_capacity(
            current_rows=0, current_bytes=limit_bytes,
            added_rows=0, added_bytes=1))
        self.assertTrue(budget.within_capacity(
            current_rows=0, current_bytes=limit_bytes - 1,
            added_rows=0, added_bytes=1))

    def test_concurrency_two_sibling_slot_survives_429(self):
        items = batch(2)
        clock = FakeClock()
        grant = make_grant(regulator={
            "initial_concurrency": 2, "max_concurrency": 2,
            "max_attempts_per_product": 1, "backoff_base_seconds": 1.0,
            "backoff_cap_seconds": 60.0, "breaker_base_seconds": 10.0})
        regulator = make_regulator(clock, grant)
        sibling = {}
        first_key = (items[0]["supplier_store_id"], items[0]["external_id"])

        def first_response(item):
            clock.advance(11.0, 11.0)
            sibling["grant"] = regulator.acquire(
                "product_detail",
                f"{items[1]['supplier_store_id']}:{items[1]['external_id']}")
            return media.SimulatedResponse(429, {}, None)

        script = ok_script(items)
        script[first_key] = first_response
        transport = ScriptedTransport(script, clock=clock, advance=0.0)
        _result, _, _ = self.capture(items[:1], transport, grant=grant,
                                     clock=clock, regulator=regulator)
        self.assertTrue(sibling["grant"].allowed)
        self.assertEqual(len(transport.calls), 1)
        recorded = regulator.record_response(
            "product_detail", status=200, headers=None,
            key=f"{items[1]['supplier_store_id']}:{items[1]['external_id']}")
        self.assertEqual(recorded.outcome, "success")


    def test_factory_from_grant_uses_local_policy_caps(self):
        grant = make_grant(regulator={
            "initial_concurrency": 2, "max_concurrency": 4,
            "max_attempts_per_product": 3, "backoff_base_seconds": 2.0,
            "backoff_cap_seconds": 30.0, "breaker_base_seconds": 15.0})
        clock = FakeClock()
        regulator = budget.build_regulator_from_grant(
            grant, monotonic_clock=clock.monotonic,
            wall_clock=clock.wall_clock, rng=lambda: 0.5)
        # The grant's max_concurrency is the cap; initial_concurrency is
        # only the starting point of the adaptive limit.
        self.assertEqual(regulator.config.max_concurrency, 4)
        self.assertEqual(regulator.concurrency_limit, 2)
        self.assertEqual(regulator.config.failure_threshold,
                         budget.LOCAL_BREAKER_FAILURE_THRESHOLD)
        self.assertEqual(
            regulator.config.conservative_min_interval_seconds,
            budget.LOCAL_MIN_INTERVAL_SECONDS)
        self.assertEqual(regulator.config.initial_interval_seconds,
                         budget.LOCAL_INITIAL_INTERVAL_SECONDS)
        self.assertEqual(regulator.config.breaker_cooldown_seconds, 15.0)
        self.assertIsNone(regulator.config.provider_window_seconds)

    def test_denied_operation_and_bad_provider_send_zero(self):
        items = batch(1)
        transport = ScriptedTransport(ok_script(items))
        no_detail = make_grant(scope_overrides={
            "operations": ["media.persist_refs"]})
        result, _, _ = self.capture(items, transport, grant=no_detail)
        self.assertEqual(transport.calls, [])
        self.assertEqual(result["results"][0]["error"], auth.STOP_SCOPE)
        self.assertEqual(verify(make_grant(scope_overrides={
            "provider": "other"})).code, auth.STOP_SCHEMA)
        self.assertEqual(verify(make_grant(), expected_scope_digest="e" * 64).code,
                         auth.STOP_SCOPE_DIGEST)

    def test_500_parked_without_global_stop(self):
        items = batch(1)
        clock = FakeClock()
        key = (items[0]["supplier_store_id"], items[0]["external_id"])
        script = {key: media.SimulatedResponse(500, {}, None)}
        transport = ScriptedTransport(script, clock=clock, advance=0.0)
        result, _, _ = self.capture(items, transport, clock=clock)
        self.assertEqual(result["results"][0]["error"], "STOP-DETAIL-5XX")
        self.assertIsNone(result["stop_code"])

    def test_census_lock_held_blocks_media_pulse(self):
        items = batch(1)
        transport = ScriptedTransport(ok_script(items))
        census_lock = InMemoryRunLock()
        self.assertTrue(census_lock.acquire_nowait())
        try:
            result, _, _ = self.capture(items, transport, run_lock=census_lock)
        finally:
            census_lock.release()
        self.assertEqual(result["stop_code"], "STOP-RUN-LOCK-HELD")
        self.assertEqual(transport.calls, [])



def reseal(checkpoint):
    payload = {key: value for key, value in checkpoint.items()
               if key != "digest"}
    return dict(payload, digest=hashlib.sha256(
        auth.canonical_bytes(payload)).hexdigest())


class StopFindingProbeTests(unittest.TestCase):
    """Probes for the STOP findings of the independent SubQ review (#799)."""

    def capture(self, *args, **kwargs):
        return AdaptiveWiringTests().capture(*args, **kwargs)

    def test_c5_grant_max_concurrency_respected_and_adaptive(self):
        grant = make_grant(regulator={
            "initial_concurrency": 1, "max_concurrency": 4,
            "max_attempts_per_product": 1, "backoff_base_seconds": 1.0,
            "backoff_cap_seconds": 60.0, "breaker_base_seconds": 10.0})
        clock = FakeClock()
        regulator = budget.build_regulator_from_grant(
            grant, monotonic_clock=clock.monotonic,
            wall_clock=clock.wall_clock, rng=lambda: 0.5)
        self.assertEqual(regulator.config.max_concurrency, 4)
        self.assertEqual(regulator.concurrency_limit, 1)
        for index in range(100):
            key = f"1:{900000 + index}"
            self.assertTrue(regulator.acquire("product_detail", key).allowed)
            regulator.record_response("product_detail", status=200, key=key)
            clock.advance(200.0, 200.0)
        self.assertEqual(regulator.concurrency_limit, 4)
        key = "1:999999"
        self.assertTrue(regulator.acquire("product_detail", key).allowed)
        regulator.record_response("product_detail", status=429,
                                  headers={"Retry-After": "1"}, key=key)
        self.assertEqual(regulator.concurrency_limit, 2)
        clock.advance(400.0, 400.0)
        key = "1:999998"
        self.assertTrue(regulator.acquire("product_detail", key).allowed)
        regulator.record_response("product_detail", status=500, key=key)
        self.assertEqual(regulator.concurrency_limit, 1)
        clock.advance(400.0, 400.0)
        key = "1:999997"
        self.assertTrue(regulator.acquire("product_detail", key).allowed)
        regulator.record_response("product_detail", timeout=True, key=key)
        self.assertEqual(regulator.concurrency_limit, 1)

    def test_c5_burst_deadline_accumulates_elapsed_time(self):
        items = batch(2)
        clock = FakeClock()
        grant = make_grant()
        regulator = make_regulator(
            clock, grant, initial_interval_seconds=1.0,
            conservative_min_interval_seconds=1.0, max_interval_seconds=4.0)
        script = ok_script(items)
        script[(items[1]["supplier_store_id"], items[1]["external_id"])] = \
            media.SimulatedResponse(429, {"Retry-After": "5"}, None)
        transport = ScriptedTransport(script, clock=clock, advance=4.0)
        result, _, _ = self.capture(
            items, transport, grant=grant, clock=clock, regulator=regulator,
            burst_deadline_seconds=10.0,
            # R-N-01 (#799 residual 1): inject the fake monotonic clock
            # into the burst-deadline path itself. Without it the elapsed
            # reading is real time (~0) and this test would pass on the
            # regulator's Retry-After alone, even with deadline=1000.
            monotonic_clock=clock.monotonic)
        # The single wait (5 s) is below the 10 s deadline, but 8 s of
        # elapsed burst time plus it is not: the deadline is cumulative.
        self.assertEqual(len(transport.calls), 2)
        self.assertEqual(result["stop_code"], "STOP-RATE-429")
        self.assertEqual(len(result["results"]), 2)

    def test_c4_revocation_advances_watermark_per_lineage(self):
        watermark = auth.SequenceWatermark(
            "media-grant-fixture-1", 1, auth.grant_digest(make_grant()))
        revoked = make_grant(
            status="revoked", sequence=2,
            revocation={"revoked_at": NOW, "reason_code": "owner_decision"})
        result = verify(revoked, watermark=watermark)
        self.assertEqual(result.code, auth.STOP_REVOKED)
        self.assertEqual(watermark.sequence, 2)
        replay = verify(make_grant(), watermark=watermark)
        self.assertFalse(replay.ok)
        self.assertEqual(replay.code, auth.STOP_SEQUENCE)
        # A second lineage does not erase the first lineage's protection.
        other = make_grant(authorization_id="media-grant-fixture-2")
        self.assertTrue(verify(other, watermark=watermark).ok)
        self.assertEqual(verify(make_grant(), watermark=watermark).code,
                         auth.STOP_SEQUENCE)
        self.assertEqual(verify(revoked, watermark=watermark).code,
                         auth.STOP_REVOKED)

    def test_c4_clock_revalidated_per_send_not_frozen(self):
        items = batch(2)
        clock = FakeClock()
        grant = make_grant(valid_until=NOW + 10)
        regulator = make_regulator(clock, grant)
        transport = ScriptedTransport(ok_script(items), clock=clock,
                                      advance=11.0)
        result, _, _ = self.capture(
            items, transport, grant=grant, clock=clock, regulator=regulator,
            now_refresher=clock.wall_clock)
        self.assertEqual(len(transport.calls), 1)
        self.assertEqual(result["stop_code"], auth.STOP_EXPIRED)
        # Same burst with a frozen `now`: the expiry would be missed.
        clock2 = FakeClock()
        frozen_transport = ScriptedTransport(ok_script(items), clock=clock2,
                                             advance=11.0)
        _frozen, _, _ = self.capture(
            items, frozen_transport, grant=make_grant(valid_until=NOW + 10),
            clock=clock2, regulator=make_regulator(clock2, grant))
        self.assertEqual(len(frozen_transport.calls), 2)
    def test_frozen_wall_staleness_accumulates_across_polls(self):
        # #799 residual 4: the staleness anchor is the last wall *change*.
        # Polling with a frozen wall every 11 s must trip STOP-CLOCK once
        # cumulative monotonic time since the wall last moved exceeds
        # 30 s -- frequent polls must not reset the budget.
        items = batch(5)
        clock = FakeClock()
        grant = make_grant()
        transport = ScriptedTransport(ok_script(items), clock=clock,
                                      advance=11.0)
        result, _, _ = self.capture(
            items, transport, grant=grant, clock=clock,
            regulator=make_regulator(clock, grant),
            now_refresher=lambda: NOW,
            monotonic_clock=clock.monotonic)
        self.assertEqual(len(transport.calls), 3)
        self.assertEqual(result["stop_code"], auth.STOP_CLOCK)

    def test_no_refresher_burst_expires_on_monotonic_staleness(self):
        # Without now_refresher/wall_clock the initial `now` is fresh for
        # one staleness window only; a long burst then fails closed
        # instead of sending indefinitely on a frozen reading.
        items = batch(3)
        clock = FakeClock()
        grant = make_grant()
        transport = ScriptedTransport(ok_script(items), clock=clock,
                                      advance=31.0)
        result, _, _ = self.capture(
            items, transport, grant=grant, clock=clock,
            regulator=make_regulator(clock, grant),
            monotonic_clock=clock.monotonic)
        self.assertEqual(len(transport.calls), 1)
        self.assertEqual(result["stop_code"], auth.STOP_CLOCK)

    def test_host_memory_reading_is_mandatory(self):
        # #799 residual 3: no MemAvailable reading, no sends -- the
        # internal 1 MiB window bound alone never verifies the host.
        items = batch(1)
        transport = ScriptedTransport(ok_script(items))
        result, _, _ = self.capture(
            items, transport, host_available_memory_bytes=None)
        self.assertEqual(result["stop_code"], budget.STOP_MEDIA_MEMORY)
        self.assertEqual(transport.calls, [])

    def test_checkpoint_persists_full_watermark_lineages(self):
        # #799 residual 4: the checkpoint must carry every lineage, and a
        # rollback of a non-primary lineage must fail the joint check.
        watermark = auth.SequenceWatermark()
        watermark.advance("media-grant-fixture-1", 5, "a" * 64)
        watermark.advance("media-grant-fixture-2", 2, "b" * 64)
        checkpoint = budget.make_checkpoint(
            authorization_id="media-grant-fixture-1", sequence=5,
            grant_digest_value="c" * 64, watermark=watermark)
        self.assertEqual(
            checkpoint["watermark_lineages"],
            {"media-grant-fixture-1": {"sequence": 5, "digest": "a" * 64},
             "media-grant-fixture-2": {"sequence": 2, "digest": "b" * 64}})
        self.assertTrue(budget._checkpoint_components_match(
            checkpoint, ledger=None, regulator=None, watermark=watermark))
        rolled_back = auth.SequenceWatermark.from_dict({
            "authorization_id": "media-grant-fixture-1", "sequence": 5,
            "digest": "a" * 64,
            "lineages": {
                "media-grant-fixture-1":
                    {"sequence": 5, "digest": "a" * 64},
                "media-grant-fixture-2":
                    {"sequence": 1, "digest": "b" * 64}}})
        self.assertFalse(budget._checkpoint_components_match(
            checkpoint, ledger=None, regulator=None,
            watermark=rolled_back))

    def test_c8_checkpoint_missing_identity_fields_stops(self):
        fixture = AdaptiveWiringTests()
        for missing in ("scope_digest", "population_sha256", "grant_digest",
                        "authorization_id", "sequence"):
            with self.subTest(missing=missing):
                (items, _clock, grant, regulator, ledger, artifact, head,
                 transport) = fixture._checkpoint_fixture()
                broken = reseal(dict(head, **{missing: None}))
                result = fixture._checkpoint_capture(
                    items, transport, grant, regulator, ledger, artifact,
                    broken, broken["digest"])
                self.assertEqual(result["stop_code"],
                                 auth.STOP_SCOPE_CHECKPOINT)
                self.assertEqual(transport.calls, [])

    def test_c8_checkpoint_population_and_lineage_mismatch_stops(self):
        fixture = AdaptiveWiringTests()
        (items, _clock, grant, regulator, ledger, artifact, head,
         transport) = fixture._checkpoint_fixture()
        foreign = sealed_artifact_for(batch(1, start=800000), grant)
        for change in ({"population_sha256": foreign["population_sha256"]},
                       {"authorization_id": "media-grant-fixture-9"},
                       {"sequence": 9},
                       {"cursor_identity": "999999"},
                       {"grant_digest": "e" * 64}):
            with self.subTest(change=change):
                broken = reseal(dict(head, **change))
                result = fixture._checkpoint_capture(
                    items, transport, grant, regulator, ledger, artifact,
                    broken, broken["digest"])
                self.assertEqual(result["stop_code"],
                                 auth.STOP_SCOPE_CHECKPOINT)
                self.assertEqual(transport.calls, [])

    def test_c8_anchor_is_mandatory_before_sending(self):
        items = batch(1)
        transport = ScriptedTransport(ok_script(items))
        artifact = sealed_artifact_for(items)
        result = budget.capture_authorized(
            items, transport, make_grant(), public_keys=fixture_public_keys(),
            now=NOW, regulator=make_regulator(FakeClock()),
            sealed_population=artifact, population_ledger=None,
            anchor_record=None)
        self.assertEqual(result["stop_code"],
                         popmod.STOP_ANCHOR_UNAVAILABLE)
        self.assertEqual(transport.calls, [])
        anchored, pop_ledger, _anchor = anchored_population_for(items)
        no_anchor = budget.capture_authorized(
            items, transport, make_grant(), public_keys=fixture_public_keys(),
            now=NOW, regulator=make_regulator(FakeClock()),
            sealed_population=anchored, population_ledger=pop_ledger,
            anchor_record=None, anchor_public_keys=fixture_public_keys())
        self.assertEqual(no_anchor["stop_code"],
                         popmod.STOP_ANCHOR_UNAVAILABLE)
        self.assertEqual(transport.calls, [])

    def test_n12_substituted_registry_and_self_signed_grant(self):
        attacker_registry, attacker_key = attacker_public_keys()
        forged = make_grant(signing_key=attacker_key)
        result = verify(forged, public_keys=attacker_registry)
        self.assertFalse(result.ok)
        self.assertEqual(result.code, auth.STOP_SIGNATURE)
        # A registry substituted under the legitimate pin is rejected even
        # when the grant and registry agree with each other.
        self.assertEqual(verify(make_grant()).ok, True)

    def test_n12_registry_rotation_state_and_window(self):
        from cryptography.hazmat.primitives.asymmetric.ed25519 import (
            Ed25519PrivateKey,
        )
        self.assertEqual(
            verify(make_grant(),
                   public_keys=pinned(fixture_registry_document(
                       status="retired"))).code,
            auth.STOP_SIGNATURE)
        self.assertEqual(
            verify(make_grant(),
                   public_keys=pinned(fixture_registry_document(
                       not_after=NOW))).code,
            auth.STOP_SIGNATURE)
        self.assertEqual(
            verify(make_grant(),
                   public_keys=pinned(fixture_registry_document(
                       not_before=NOW + 10))).code,
            auth.STOP_SIGNATURE)
        new_key = Ed25519PrivateKey.generate()
        incoherent = {"schema": auth.KEY_REGISTRY_SCHEMA, "keys": {
            FIXTURE_KEY_ID: {"public_key": _raw_public_key(_fixture_key()),
                             "status": "active", "not_before": 0,
                             "not_after": None, "rotated_from": None},
            "media-fixture-key-2": {"public_key": _raw_public_key(new_key),
                                    "status": "active", "not_before": NOW,
                                    "not_after": None,
                                    "rotated_from": FIXTURE_KEY_ID}}}
        with self.assertRaises(ValueError):
            pinned(incoherent)  # rotation from an active key is incoherent
        rotated = {"schema": auth.KEY_REGISTRY_SCHEMA, "keys": {
            FIXTURE_KEY_ID: {"public_key": _raw_public_key(_fixture_key()),
                             "status": "retired", "not_before": 0,
                             "not_after": NOW, "rotated_from": None},
            "media-fixture-key-2": {"public_key": _raw_public_key(new_key),
                                    "status": "active", "not_before": NOW,
                                    "not_after": None,
                                    "rotated_from": FIXTURE_KEY_ID}}}
        registry = pinned(rotated)
        self.assertEqual(verify(make_grant(), public_keys=registry).code,
                         auth.STOP_SIGNATURE)
        successor = make_grant(
            signing_key=new_key,
            scope_overrides={"key_id": "media-fixture-key-2"})
        self.assertTrue(verify(successor, public_keys=registry).ok)

    def test_n01_checkpoint_identity_outside_population(self):
        fixture = AdaptiveWiringTests()
        (items, _clock, grant, regulator, ledger, artifact, head,
         transport) = fixture._checkpoint_fixture()
        foreign = reseal(dict(head, cursor_identity="999999"))
        result = fixture._checkpoint_capture(
            items, transport, grant, regulator, ledger, artifact, foreign,
            foreign["digest"])
        self.assertEqual(result["stop_code"], auth.STOP_SCOPE_CHECKPOINT)
        self.assertEqual(transport.calls, [])

    def test_memory_guard_derived_from_available_budget(self):
        items = batch(2)
        per_item = media.MAX_DETAIL_BYTES + media.ITEM_OVERHEAD_BYTES
        clock = FakeClock()
        transport = ScriptedTransport(ok_script(items), clock=clock)
        low, _, _ = self.capture(
            items, transport, clock=clock,
            host_available_memory_bytes=budget.HOST_MEMORY_RESERVE_BYTES - 1)
        self.assertEqual(low["stop_code"], budget.STOP_MEDIA_MEMORY)
        self.assertEqual(transport.calls, [])
        tight, _, _ = self.capture(
            items, transport, clock=clock, slice_size=2,
            host_available_memory_bytes=budget.HOST_MEMORY_RESERVE_BYTES
            + per_item)
        self.assertEqual(tight["stop_code"], budget.STOP_MEDIA_MEMORY)
        self.assertEqual(transport.calls, [])
        ok, _, _ = self.capture(
            items, transport, clock=clock, slice_size=2,
            host_available_memory_bytes=budget.HOST_MEMORY_RESERVE_BYTES
            + per_item * 2)
        self.assertIsNone(ok["stop_code"])
        self.assertEqual(len(transport.calls), 2)
        with self.assertRaises(ValueError):
            budget.memory_budget_guard(available_bytes=-1, requested_bytes=0)
        self.assertEqual(
            budget.memory_budget_guard(
                available_bytes=budget.HOST_MEMORY_RESERVE_BYTES,
                requested_bytes=1),
            (False, budget.STOP_MEDIA_MEMORY))


class PopulationTests(unittest.TestCase):
    def _anchor(self, entry, anchored_at=NOW, prev=popmod.GENESIS_ANCHOR):
        message = popmod.anchor_message(entry, anchored_at, prev)
        signature = _fixture_key().sign(message)
        return {
            "ledger_seq": entry["ledger_seq"],
            "entry_sha256": entry["entry_sha256"],
            "population_sha256": entry["population_sha256"],
            "scope_digest": entry["scope_digest"],
            "anchored_at": anchored_at,
            "prev_anchor_sha256": prev,
            "key_id": FIXTURE_KEY_ID,
            "value_b64": base64.b64encode(signature).decode("ascii"),
        }

    def _sealed_ledger(self, externals=("900001", "900002")):
        grant = make_grant()
        artifact = popmod.population_artifact(
            "1", "dropi", list(externals))
        current = {e: "a" * 64 for e in externals}
        classification = popmod.classify_population({}, current)
        ledger = popmod.PopulationLedger()
        entry = ledger.seal(
            scope_digest_value=grant["scope_digest"], policy_version=1,
            authorization_id="media-grant-fixture-1", sequence=1,
            artifact=artifact, previous_artifact_sha=None,
            classification=classification,
            sweep_range={"sweep_ref": "sweep-fixture",
                         "started_at": NOW - 10, "completed_at": NOW,
                         "complete": True, "absence_assessed": True},
            source_refs=[{"kind": "latest_snapshot",
                          "sha256": "f" * 64}],
            observed_at=NOW)
        return grant, artifact, ledger, entry

    def test_derive_latest_dedupes_and_conflicts(self):
        latest = popmod.derive_latest([
            {"external_id": "900001", "observed_at": 10, "digest": "a" * 64},
            {"external_id": "900001", "observed_at": 10, "digest": "a" * 64},
            {"external_id": "900001", "observed_at": 20, "digest": "b" * 64},
            {"external_id": "900002", "observed_at": 5, "digest": "c" * 64},
        ])
        self.assertEqual(latest["900001"]["digest"], "b" * 64)
        with self.assertRaises(popmod.PopulationConflict):
            popmod.derive_latest([
                {"external_id": "900001", "observed_at": 10,
                 "digest": "a" * 64},
                {"external_id": "900001", "observed_at": 10,
                 "digest": "b" * 64},
            ])

    def test_classification_classes_and_assessed_absence(self):
        previous = {"900001": "a" * 64, "900002": "a" * 64,
                    "900003": "a" * 64, "900004": "a" * 64}
        current = {"900001": "a" * 64, "900002": "b" * 64,
                   "900003": "c" * 64, "900005": "a" * 64,
                   "900006": "a" * 64}
        result = popmod.classify_population(
            previous, current, changed={"900002"},
            absence_assessed=True, previously_retired={"900006"})
        classes = result["classes"]
        self.assertEqual(classes["unchanged"], ["900001"])
        self.assertEqual(classes["modified"], ["900002"])
        self.assertEqual(classes["unchanged_format"], ["900003"])
        self.assertEqual(classes["new"], ["900005"])
        self.assertEqual(classes["reobserved_after_retirement"], ["900006"])
        self.assertEqual(classes["retired_not_observed"], ["900004"])
        partial = popmod.classify_population(
            previous, current, changed={"900002"}, absence_assessed=False)
        self.assertEqual(partial["classes"]["not_assessed_absent"],
                         ["900004"])
        self.assertEqual(partial["classes"]["retired_not_observed"], [])

    def test_artifact_and_ledger_chain_tampering(self):
        _grant, artifact, ledger, _entry = self._sealed_ledger()
        self.assertTrue(popmod.verify_population_artifact(artifact))
        tampered = dict(artifact, count=99)
        self.assertFalse(popmod.verify_population_artifact(tampered))
        self.assertTrue(ledger.verify_chain())
        ledger._entries[0]["count"] = 999
        self.assertFalse(ledger.verify_chain())

    def test_retired_requires_assessed_complete_sweep(self):
        grant = make_grant()
        artifact = popmod.population_artifact("1", "dropi", ["900001"])
        classification = popmod.classify_population(
            {"900001": "a" * 64, "900002": "a" * 64},
            {"900001": "a" * 64}, absence_assessed=True)
        ledger = popmod.PopulationLedger()
        with self.assertRaises(ValueError):
            ledger.seal(
                scope_digest_value=grant["scope_digest"], policy_version=1,
                authorization_id="media-grant-fixture-1", sequence=1,
                artifact=artifact, previous_artifact_sha=None,
                classification=classification,
                sweep_range={"sweep_ref": "partial", "started_at": NOW - 10,
                             "completed_at": NOW, "complete": True,
                             "absence_assessed": False},
                source_refs=[], observed_at=NOW)

    def test_order_by_priority_derived_never_literal(self):
        ordered = popmod.order_by_priority(
            ["900003", "900001", "900002"],
            {"900001": "pareto_layer_1", "900002": "apt_stage1",
             "900003": "rest"})
        self.assertEqual(ordered, ["900001", "900002", "900003"])
        with self.assertRaises(ValueError):
            popmod.order_by_priority(["900001"], {})

    def test_anchor_verification_outcomes(self):
        _grant, _artifact, _ledger, entry = self._sealed_ledger()
        anchor = self._anchor(entry)
        ok, code = popmod.verify_anchor(
            entry, anchor, anchor_public_keys=fixture_public_keys(),
            now=NOW, max_anchor_age_seconds=86400)
        self.assertTrue(ok, code)
        ok, code = popmod.verify_anchor(
            entry, None, anchor_public_keys=fixture_public_keys(),
            now=NOW, max_anchor_age_seconds=86400)
        self.assertEqual((ok, code), (False, popmod.STOP_ANCHOR_UNAVAILABLE))
        stale = self._anchor(entry, anchored_at=NOW - 999999)
        ok, code = popmod.verify_anchor(
            entry, stale, anchor_public_keys=fixture_public_keys(),
            now=NOW, max_anchor_age_seconds=86400)
        self.assertEqual((ok, code), (False, popmod.STOP_ANCHOR_UNAVAILABLE))
        ledger2 = popmod.PopulationLedger()
        grant2 = make_grant()
        artifact2 = popmod.population_artifact(
            "1", "dropi", ["900001", "900002", "900003"])
        class2 = popmod.classify_population(
            {"900001": "a" * 64, "900002": "a" * 64},
            {e: "a" * 64 for e in ("900001", "900002", "900003")})
        sweep2 = {"sweep_ref": "sweep-2", "started_at": NOW - 10,
                  "completed_at": NOW, "complete": True,
                  "absence_assessed": True}
        entry1 = ledger2.seal(
            scope_digest_value=grant2["scope_digest"], policy_version=1,
            authorization_id="media-grant-fixture-1", sequence=1,
            artifact=popmod.population_artifact("1", "dropi",
                                                ["900001", "900002"]),
            previous_artifact_sha=None,
            classification=popmod.classify_population(
                {}, {"900001": "a" * 64, "900002": "a" * 64}),
            sweep_range=sweep2, source_refs=[], observed_at=NOW)
        entry2 = ledger2.seal(
            scope_digest_value=grant2["scope_digest"], policy_version=1,
            authorization_id="media-grant-fixture-1", sequence=1,
            artifact=artifact2,
            previous_artifact_sha=entry1["population_sha256"],
            classification=class2, sweep_range=sweep2, source_refs=[],
            observed_at=NOW)
        ahead = self._anchor(entry2, prev=popmod.GENESIS_ANCHOR)
        ok, code = popmod.verify_anchor(
            entry1, ahead, anchor_public_keys=fixture_public_keys(),
            now=NOW, max_anchor_age_seconds=86400)
        self.assertEqual((ok, code), (False, popmod.STOP_ANCHOR_AHEAD))
        tampered = dict(anchor, entry_sha256="e" * 64)
        ok, code = popmod.verify_anchor(
            entry, tampered, anchor_public_keys=fixture_public_keys(),
            now=NOW, max_anchor_age_seconds=86400)
        self.assertEqual((ok, code), (False, popmod.STOP_ANCHOR_MISMATCH))

    def test_anchor_keys_require_pin_and_typed_fields(self):
        # #799 residual 5: a bare dict of anchor keys carries no pin, no
        # status and no window -- rejected even with a valid signature.
        _grant, _artifact, _ledger, entry = self._sealed_ledger()
        anchor = self._anchor(entry)
        bare = {FIXTURE_KEY_ID: _raw_public_key(_fixture_key())}
        self.assertIsNone(auth.lookup_public_key(bare, FIXTURE_KEY_ID, NOW))
        ok, code = popmod.verify_anchor(
            entry, anchor, anchor_public_keys=bare,
            now=NOW, max_anchor_age_seconds=86400)
        self.assertEqual((ok, code), (False, popmod.STOP_ANCHOR_UNAVAILABLE))
        retired = pinned(fixture_registry_document(status="retired"))
        ok, code = popmod.verify_anchor(
            entry, anchor, anchor_public_keys=retired,
            now=NOW, max_anchor_age_seconds=86400)
        self.assertEqual((ok, code), (False, popmod.STOP_ANCHOR_UNAVAILABLE))
        # Typed fields: ledger_seq must be a real int, key_id a string.
        for change in ({"ledger_seq": "1"}, {"ledger_seq": True},
                       {"ledger_seq": 0}, {"key_id": ["x"]},
                       {"entry_sha256": "zz"}):
            tampered = dict(anchor, **change)
            ok, code = popmod.verify_anchor(
                entry, tampered, anchor_public_keys=fixture_public_keys(),
                now=NOW, max_anchor_age_seconds=86400)
            self.assertEqual((ok, code),
                             (False, popmod.STOP_ANCHOR_UNAVAILABLE), change)
        # Chain linkage: a signed prev-anchor that is not the expected
        # predecessor is a mismatch; the genesis predecessor passes.
        ok, code = popmod.verify_anchor(
            entry, anchor, anchor_public_keys=fixture_public_keys(),
            now=NOW, max_anchor_age_seconds=86400,
            expected_prev_anchor_sha256="e" * 64)
        self.assertEqual((ok, code), (False, popmod.STOP_ANCHOR_MISMATCH))
        ok, code = popmod.verify_anchor(
            entry, anchor, anchor_public_keys=fixture_public_keys(),
            now=NOW, max_anchor_age_seconds=86400,
            expected_prev_anchor_sha256=popmod.GENESIS_ANCHOR)
        self.assertTrue(ok, code)

    def test_seal_rejects_false_previous_population(self):
        # #799 residual: seal must bind previous_artifact_sha to the
        # actual previous sealed population (or None at genesis).
        grant = make_grant()
        artifact = popmod.population_artifact("1", "dropi", ["900001"])
        classification = popmod.classify_population(
            {}, {"900001": "a" * 64})
        sweep = {"sweep_ref": "sweep-fixture", "started_at": NOW - 10,
                 "completed_at": NOW, "complete": True,
                 "absence_assessed": True}
        ledger = popmod.PopulationLedger()
        with self.assertRaises(ValueError):
            ledger.seal(
                scope_digest_value=grant["scope_digest"], policy_version=1,
                authorization_id="media-grant-fixture-1", sequence=1,
                artifact=artifact, previous_artifact_sha="f" * 64,
                classification=classification, sweep_range=sweep,
                source_refs=[], observed_at=NOW)
        first = ledger.seal(
            scope_digest_value=grant["scope_digest"], policy_version=1,
            authorization_id="media-grant-fixture-1", sequence=1,
            artifact=artifact, previous_artifact_sha=None,
            classification=classification, sweep_range=sweep,
            source_refs=[], observed_at=NOW)
        with self.assertRaises(ValueError):
            ledger.seal(
                scope_digest_value=grant["scope_digest"], policy_version=1,
                authorization_id="media-grant-fixture-1", sequence=2,
                artifact=artifact, previous_artifact_sha="f" * 64,
                classification=classification, sweep_range=sweep,
                source_refs=[], observed_at=NOW)
        second = ledger.seal(
            scope_digest_value=grant["scope_digest"], policy_version=1,
            authorization_id="media-grant-fixture-1", sequence=2,
            artifact=artifact,
            previous_artifact_sha=first["population_sha256"],
            classification=classification, sweep_range=sweep,
            source_refs=[], observed_at=NOW)
        self.assertEqual(second["ledger_seq"], 2)
        self.assertTrue(ledger.verify_chain())

    def test_anchor_preflight_gates_capture(self):
        grant, artifact, ledger, entry = self._sealed_ledger()
        items = [product("900001", identity="a" * 64),
                 product("900002", identity="b" * 64)]
        clock = FakeClock()
        transport = ScriptedTransport(ok_script(items), clock=clock)
        result = budget.capture_authorized(
            items, transport, grant, public_keys=fixture_public_keys(),
            now=NOW, regulator=make_regulator(clock, grant),
            sealed_population=artifact, population_ledger=ledger,
            anchor_record=None, anchor_public_keys=fixture_public_keys(),
            expected_release_digest="c" * 64,
            expected_contract_digest=CONTRACT_DIGEST,
            expected_priority_binding_digest="b" * 64)
        self.assertEqual(result["stop_code"],
                         popmod.STOP_ANCHOR_UNAVAILABLE)
        self.assertEqual(transport.calls, [])
        result2 = budget.capture_authorized(
            items, transport, grant, public_keys=fixture_public_keys(),
            now=NOW, regulator=make_regulator(clock, grant),
            sealed_population=artifact, population_ledger=ledger,
            anchor_record=self._anchor(entry),
            anchor_public_keys=fixture_public_keys(),
            host_available_memory_bytes=HOST_MEMORY_OK,
            expected_release_digest="c" * 64,
            expected_contract_digest=CONTRACT_DIGEST,
            expected_priority_binding_digest="b" * 64)
        self.assertEqual(len(transport.calls), 2)
        self.assertIsNone(result2["stop_code"])




if __name__ == "__main__":
    unittest.main()
