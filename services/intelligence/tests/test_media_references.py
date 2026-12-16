import json
import unittest

from intelligence import media_references as media
from intelligence import media_detail_budget as budget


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
        self.assertEqual(media.window_total([{"bytes": 48 * 1024}] * 10), 480 * 1024)
        self.assertEqual(media.window_total([{"bytes": media.MAX_WINDOW_BYTES}]), media.MAX_WINDOW_BYTES)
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
        result = media.capture_details(products, fetch, details_per_window=10)
        self.assertEqual(len(calls), 10)
        self.assertEqual(result["plan"]["counters"]["calls"], 10)
        self.assertEqual(result["plan"]["counters"]["deferred"], 10)
        calls.clear()
        result = media.capture_details(products, fetch, details_per_window=10)
        self.assertEqual(len(calls), 10)
        self.assertEqual(result["plan"]["counters"]["reused"], 0)
        calls.clear()
        duplicated = products + [dict(products[0])] * 5
        media.capture_details(duplicated, fetch, details_per_window=10)
        self.assertEqual(len(calls), 10)
        self.assertEqual(media.plan_details(duplicated, details_per_window=10)["counters"]["reused"], 5)

    def test_two_stores_invalid_and_default_zero(self):
        calls = []
        def fetch(item):
            calls.append((item["supplier_store_id"], item["external_id"]))
            return detail(external=item["external_id"])
        products = [product("77", "1", "1" * 64), product("77", "2", "2" * 64),
                    product("77", "1", "1" * 64), product("0"), product("78", "0")]
        media.capture_details(products, fetch, details_per_window=10)
        self.assertEqual(calls, [("1", "77"), ("2", "77")])
        calls.clear()
        media.capture_details(products, fetch, details_per_window=0)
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
        media.capture_details(products, fetch, details_per_window=10, known=is_known)
        self.assertEqual(len(calls), 10)
        media.capture_details(products, fetch, details_per_window=10, known=is_known)
        self.assertEqual(len(calls), 20)
        result = media.capture_details(products, fetch, details_per_window=10, known=is_known)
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


class DetailBudgetTests(unittest.TestCase):
    NOW = 1_800_000_000

    def census(self, **changes):
        value = {"schema": budget.CENSUS_SCHEMA, "approved": True, "store": "1",
                 "mode": "maintenance", "interval_seconds": 300, "pages_per_window": 10,
                 "max_requests_per_day": 40, "total_request_budget": 280,
                 "max_catalog_page": 2000, "valid_until": self.NOW + 3600,
                 "approval_ref": "census-fixture", "goal_unique_products": None}
        value.update(changes)
        return value

    def policy(self, census, **changes):
        value = {"schema": budget.POLICY_SCHEMA, "approved": True, "supplier_store_id": "1",
                 "details_total": 100, "details_per_day": 10, "details_per_window": 5,
                 "valid_until": self.NOW + 1800, "approval_ref": "media-fixture",
                 "census_policy_digest": budget.policy_digest(census)}
        value.update(changes)
        return value

    def test_default_and_valid_authorization(self):
        census = self.census()
        self.assertEqual(budget.details_per_window(None, census, now=self.NOW), 0)
        self.assertEqual(budget.details_per_window(self.policy(census), None, now=self.NOW), 0)
        policy = self.policy(census)
        self.assertEqual(budget.details_per_window(policy, census, now=self.NOW), 5)
        self.assertEqual(budget.details_per_window(policy, census, now=self.NOW,
                                                   expected_digest=budget.policy_digest(policy)), 5)
        self.assertEqual(budget.details_per_window(policy, census, now=self.NOW,
                                                   charged_day=38, charged_total=10), 2)
        self.assertEqual(budget.details_per_window(policy, census, now=self.NOW,
                                                   charged_total=279), 1)
        self.assertEqual(budget.details_per_window(policy, census, now=self.NOW,
                                                   charged_details_total=99), 1)
        self.assertEqual(budget.details_per_window(policy, census, now=self.NOW,
                                                   pages_count=8), 2)
        self.assertEqual(budget.details_per_window(policy, census, now=self.NOW,
                                                   pages_count=11), 0)

    def test_fail_closed_cases(self):
        census = self.census()
        policy = self.policy(census)
        cases = [
            (self.policy(census, valid_until=self.NOW), census, {}),
            (policy, self.census(valid_until=self.NOW), {}),
            (policy, self.census(approved=False), {}),
            (self.policy(census, approved=False), census, {}),
            (self.policy(census, census_policy_digest="0" * 64), census, {}),
            (self.policy(census, details_per_window=11), census, {}),
            (self.policy(census, details_per_day=0), census, {}),
            (policy, census, {"expected_digest": "0" * 64}),
            (policy, self.census(max_requests_per_day=0), {}),
            (policy, census, {"charged_day": 40}),
            (policy, census, {"charged_total": 280}),
        ]
        for index, (one, two, kwargs) in enumerate(cases):
            with self.subTest(case=index):
                self.assertEqual(budget.details_per_window(one, two, now=self.NOW, **kwargs), 0)
        self.assertEqual(budget.details_per_window({"schema": budget.POLICY_SCHEMA},
                                                   census, now=self.NOW), 0)

    def test_capture_requires_authorization(self):
        census = self.census()
        policy = self.policy(census)
        calls = []
        def fetch(item):
            calls.append(item["external_id"])
            return detail(external=item["external_id"])
        products = [product(str(900000 + i), identity=f"{i:064x}") for i in range(8)]
        result = budget.capture_authorized(products, fetch, None, census, now=self.NOW)
        self.assertEqual(calls, [])
        self.assertEqual(result["plan"]["counters"]["deferred"], 8)
        result = budget.capture_authorized(products, fetch, policy, census, now=self.NOW)
        self.assertEqual(len(calls), 5)
        self.assertEqual(result["plan"]["counters"]["calls"], 5)

    def test_digest_binds_the_existing_census_policy(self):
        census = self.census()
        policy = self.policy(census)
        self.assertEqual(budget.details_per_window(policy, census, now=self.NOW), 5)
        changed = dict(census, max_requests_per_day=39)
        self.assertEqual(budget.details_per_window(policy, changed, now=self.NOW), 0)


if __name__ == "__main__":
    unittest.main()
