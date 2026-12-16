import unittest

from intelligence import tiktok_discovery_adapter as tiktok

CAPTURED = "2026-12-16T15:00:00Z"
API_VERSION = "v1.3"


def hashtag(**overrides):
    data = {
        "hashtag_id": "0000000000001",
        "hashtag_name": "ejemplo_sintetico",
        "rank_position": "12",
        "rank_change": "3",
        "views": 1234567,
        "posts": "890",
        "views_global_lifetime": 7654321098,
        "posts_global_lifetime": "45678",
        "top_country_list": ["US", "BR"],
        "trending_history": [
            {"date": "2026-12-15", "rank_position_daily": None, "views_daily": 1200},
        ],
    }
    data.update(overrides)
    return data


def payload(**overrides):
    data = {
        "code": 0,
        "message": "OK",
        "request_id": "fixture-request-1",
        "data": {
            "filter_info": {"date_range": "7DAY", "country_code": "CO",
                            "category_name": "ALL", "industry_id": "ALL"},
            "list": [hashtag()],
        },
    }
    data.update(overrides)
    return data


class TikTokDiscoveryAdapterTests(unittest.TestCase):
    def normalize(self, data=None, **overrides):
        options = {"captured_at": CAPTURED, "api_version": API_VERSION, "advertiser_id": 7000}
        options.update(overrides)
        return tiktok.normalize_trending_list(payload() if data is None else data, **options)

    def test_valid_capture_normalizes_records(self):
        result = self.normalize()
        self.assertEqual(result["schema"], tiktok.SCHEMA)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["filters"]["country_code"], "CO")
        self.assertEqual(result["filters"]["date_range"], "7DAY")
        self.assertEqual(len(result["advertiser_ref"]), 64)
        record = result["records"][0]
        self.assertEqual(record["rank_position"], 12)
        self.assertEqual(record["rank_change"], 3)
        self.assertEqual(record["posts"], 890)
        self.assertEqual(record["ttl_seconds"], tiktok.WINDOWS["7DAY"])
        self.assertEqual(record["metric_type"], "hashtag_rank")
        self.assertTrue(record["history_is_partial"])
        self.assertEqual(record["payload_sha256"], result["payload_sha256"])

    def test_raw_advertiser_id_never_appears(self):
        result = self.normalize()
        self.assertNotIn("7000", str(result["advertiser_ref"]))
        self.assertNotIn("advertiser_id", result)
        second = self.normalize(advertiser_id=7001)
        self.assertNotEqual(result["advertiser_ref"], second["advertiser_ref"])

    def test_rank_change_new_and_negative(self):
        self.assertEqual(self.normalize(payload(data={"filter_info": {"date_range": "7DAY", "country_code": "CO", "category_name": "ALL", "industry_id": "ALL"}, "list": [hashtag(rank_change="NEW")]}))["records"][0]["rank_change"], "NEW")
        self.assertEqual(self.normalize(payload(data={"filter_info": {"date_range": "7DAY", "country_code": "CO", "category_name": "ALL", "industry_id": "ALL"}, "list": [hashtag(rank_change="-4")]}))["records"][0]["rank_change"], -4)

    def test_empty_list_is_empty_not_zero(self):
        result = self.normalize(payload(data={"filter_info": {"date_range": "7DAY", "country_code": "CO", "category_name": "ALL", "industry_id": "ALL"}, "list": []}))
        self.assertEqual(result["status"], "empty")
        self.assertEqual(result["records"], [])

    def test_api_error_is_rejected(self):
        for code in (40100, 1, "0", True):
            with self.assertRaises(ValueError):
                self.normalize(payload(code=code))

    def test_envelope_and_filters_are_strict(self):
        with self.assertRaises(ValueError):
            self.normalize(payload(extra="x"))
        for date_range in ("2DAY", "", None, 7):
            with self.assertRaises(ValueError):
                self.normalize(payload(data={"filter_info": {"date_range": date_range, "country_code": "CO", "category_name": "ALL", "industry_id": "ALL"}, "list": []}))
        for country in ("co", "COL", "", None):
            with self.assertRaises(ValueError):
                self.normalize(payload(data={"filter_info": {"date_range": "7DAY", "country_code": country, "category_name": "ALL", "industry_id": "ALL"}, "list": []}))

    def test_numbers_reject_bools_floats_and_negatives(self):
        for field, value in (("views", True), ("views", 1.5), ("views", "-1"), ("rank_position", "0"), ("rank_position", "x"), ("posts", None)):
            with self.assertRaises(ValueError):
                self.normalize(payload(data={"filter_info": {"date_range": "7DAY", "country_code": "CO", "category_name": "ALL", "industry_id": "ALL"}, "list": [hashtag(**{field: value})]}))

    def test_history_is_bounded_and_not_future(self):
        for history in (
            [{"date": "2026-12-17", "rank_position_daily": 1, "views_daily": 1}],
            [{"date": "2026-13-01", "rank_position_daily": 1, "views_daily": 1}],
            [{"date": "2026-12-15", "rank_position_daily": 1}],
            [{"date": "2026-12-15", "rank_position_daily": 1, "views_daily": 1}] * 31,
        ):
            with self.assertRaises(ValueError):
                self.normalize(payload(data={"filter_info": {"date_range": "7DAY", "country_code": "CO", "category_name": "ALL", "industry_id": "ALL"}, "list": [hashtag(trending_history=history)]}))

    def test_top_countries_are_bounded(self):
        for countries in (["US", "US"], ["us"], ["USA"], ["US"] * 6):
            with self.assertRaises(ValueError):
                self.normalize(payload(data={"filter_info": {"date_range": "7DAY", "country_code": "CO", "category_name": "ALL", "industry_id": "ALL"}, "list": [hashtag(top_country_list=countries)]}))

    def test_duplicate_hashtags_are_deduplicated(self):
        result = self.normalize(payload(data={"filter_info": {"date_range": "7DAY", "country_code": "CO", "category_name": "ALL", "industry_id": "ALL"}, "list": [hashtag(), hashtag()]}))
        self.assertEqual(len(result["records"]), 1)

    def test_capture_and_version_are_strict(self):
        for captured in ("", "2026-12-16", 1700000000):
            with self.assertRaises(ValueError):
                self.normalize(captured_at=captured)
        for version in ("1.3", "v1", "", None, 1.3):
            with self.assertRaises(ValueError):
                self.normalize(api_version=version)
        for advertiser in (0, -1, True, "7000", 7.0):
            with self.assertRaises(ValueError):
                self.normalize(advertiser_id=advertiser)


if __name__ == "__main__":
    unittest.main()
