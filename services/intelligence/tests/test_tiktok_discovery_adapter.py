import copy
import unittest

from intelligence import tiktok_discovery_adapter as tiktok

CAPTURED = "2026-12-16T15:00:00Z"
API_VERSION = "v1.3"
ADVERTISER_REF = "advertiser-ref-1"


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
            {"date": "2026-12-14", "rank_position_daily": 4, "views_daily": 900},
            {"date": "2026-12-15", "rank_position_daily": None, "views_daily": 1200},
        ],
    }
    data.update(overrides)
    return data


def inner(**overrides):
    data = {
        "filter_info": {"date_range": "7DAY", "country_code": "CO",
                        "category_name": "ALL", "industry_id": "ALL"},
        "list": [hashtag()],
    }
    data.update(overrides)
    return data


def payload(**overrides):
    data = {"code": 0, "message": "OK", "request_id": "fixture-request-1", "data": inner()}
    data.update(overrides)
    return data


class TikTokDiscoveryAdapterTests(unittest.TestCase):
    def normalize(self, data=None, **overrides):
        options = {"captured_at": CAPTURED, "api_version": API_VERSION,
                   "advertiser_ref": ADVERTISER_REF}
        options.update(overrides)
        return tiktok.normalize_trending_list(payload() if data is None else data, **options)

    def with_list(self, hashtags):
        return self.normalize(payload(data=inner(list=hashtags)))

    def test_valid_capture_normalizes_records(self):
        result = self.normalize()
        self.assertEqual(result["schema"], tiktok.SCHEMA)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["filters"]["country_code"], "CO")
        self.assertEqual(result["advertiser_ref"], ADVERTISER_REF)
        self.assertEqual(result["received"], 1)
        record = result["records"][0]
        self.assertEqual(record["rank_position"], 12)
        self.assertEqual(record["rank_change"], 3)
        self.assertEqual(record["posts"], 890)
        self.assertEqual(record["ttl_seconds"], tiktok.WINDOWS["7DAY"])
        self.assertEqual(record["metric_type"], "hashtag_rank")
        self.assertTrue(record["history_is_partial"])
        self.assertEqual(record["history_days"], 2)
        self.assertEqual(record["payload_sha256"], result["payload_sha256"])
        # Self-descriptive record: context travels with every row.
        for key in ("country_code", "date_range", "category_name", "industry_id",
                    "api_version", "advertiser_ref"):
            self.assertEqual(record[key], result["filters"][key] if key in result["filters"] else result[key])

    def test_advertiser_reference_is_opaque(self):
        for bad in ("", "has space", "https://example.invalid", 7000, None):
            with self.assertRaises(ValueError):
                self.normalize(advertiser_ref=bad)

    def test_rank_change_new_and_negative(self):
        self.assertEqual(self.with_list([hashtag(rank_change="NEW")])["records"][0]["rank_change"], "NEW")
        self.assertEqual(self.with_list([hashtag(rank_change="-4")])["records"][0]["rank_change"], -4)

    def test_empty_list_is_empty_not_zero(self):
        result = self.with_list([])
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
                self.normalize(payload(data=inner(filter_info={"date_range": date_range, "country_code": "CO", "category_name": "ALL", "industry_id": "ALL"})))
        for country in ("co", "COL", "", None):
            with self.assertRaises(ValueError):
                self.normalize(payload(data=inner(filter_info={"date_range": "7DAY", "country_code": country, "category_name": "ALL", "industry_id": "ALL"})))
        for key, value in (("category_name", "has space"), ("industry_id", "caf\u00e9"), ("category_name", ""), ("industry_id", 7)):
            info = {"date_range": "7DAY", "country_code": "CO", "category_name": "ALL", "industry_id": "ALL"}
            info[key] = value
            with self.assertRaises(ValueError):
                self.normalize(payload(data=inner(filter_info=info)))

    def test_numbers_reject_bools_floats_and_negatives(self):
        for field, value in (("views", True), ("views", 1.5), ("views", "-1"), ("rank_position", "0"), ("rank_position", "x"), ("posts", None)):
            with self.assertRaises(ValueError):
                self.with_list([hashtag(**{field: value})])

    def test_ranks_are_unique_and_within_the_top_200(self):
        for entries in (
            [hashtag(rank_position="201")],
            [hashtag(rank_position="1"), hashtag(hashtag_id="0000000000002", rank_position="1")],
        ):
            with self.assertRaises(ValueError):
                self.with_list(entries)

    def test_impossible_dates_are_rejected(self):
        for captured in ("2026-99-99T99:99:99Z", "2026-02-31T10:00:00Z", "2026-12-16T15:00:00", "0000-01-01T00:00:00Z"):
            with self.assertRaises(ValueError):
                self.normalize(captured_at=captured)
        for history_date in ("2026-02-31", "2026-13-01", "2026-12-17"):
            with self.assertRaises(ValueError):
                self.with_list([hashtag(trending_history=[{"date": history_date, "rank_position_daily": 1, "views_daily": 1}])])

    def test_history_is_ordered_unique_and_non_zero_rank(self):
        for history in (
            [{"date": "2026-12-15", "rank_position_daily": 0, "views_daily": 1}],
            [{"date": "2026-12-15", "rank_position_daily": 1, "views_daily": 1},
             {"date": "2026-12-15", "rank_position_daily": 2, "views_daily": 1}],
            [{"date": "2026-12-15", "rank_position_daily": 1, "views_daily": 1},
             {"date": "2026-12-14", "rank_position_daily": 2, "views_daily": 1}],
            [{"date": "2026-12-15", "rank_position_daily": 1}] * 31,
        ):
            with self.assertRaises(ValueError):
                self.with_list([hashtag(trending_history=history)])

    def test_top_countries_are_bounded(self):
        for countries in (["US", "US"], ["us"], ["USA"], ["US", "BR", "MX", "AR", "CL", "PE"]):
            with self.assertRaises(ValueError):
                self.with_list([hashtag(top_country_list=countries)])
        empty = self.with_list([hashtag(top_country_list=[])])["records"][0]
        self.assertFalse(empty["top_countries_observed"])

    def test_duplicate_hashtag_is_rejected_not_silently_dropped(self):
        with self.assertRaises(ValueError):
            self.with_list([hashtag(rank_position="1"), hashtag(rank_position="2")])
        result = self.normalize()
        self.assertEqual(result["received"], 1)

    def test_rank_change_magnitude_is_bounded(self):
        for value in ("201", "-201", 10**6):
            with self.assertRaises(ValueError):
                self.with_list([hashtag(rank_change=value)])

    def test_dedupe_key_distinguishes_industry_and_capture(self):
        first = self.normalize()
        info = {"date_range": "7DAY", "country_code": "CO", "category_name": "ALL", "industry_id": "BEAUTY"}
        second = self.normalize(payload(data=inner(filter_info=info)))
        self.assertNotEqual(first["records"][0]["dedupe_key"], second["records"][0]["dedupe_key"])
        third = self.normalize(captured_at="2026-12-16T16:00:00Z")
        self.assertNotEqual(first["records"][0]["dedupe_key"], third["records"][0]["dedupe_key"])

    def test_capture_and_version_are_strict(self):
        for captured in ("", "2026-12-16", 1700000000):
            with self.assertRaises(ValueError):
                self.normalize(captured_at=captured)
        for version in ("1.3", "v1", "", None, 1.3, "v0.0", "v9.9"):
            with self.assertRaises(ValueError):
                self.normalize(api_version=version)

    def test_returned_record_does_not_alias_input(self):
        data = payload()
        frozen = copy.deepcopy(data)
        result = self.normalize(data)
        result["records"][0]["top_country_list"].append("MX")
        self.assertEqual(data, frozen)
        data["data"]["list"][0]["top_country_list"].append("AR")
        self.assertEqual(result["records"][0]["top_country_list"], ["US", "BR", "MX"])
        self.assertEqual(data["data"]["list"][0]["top_country_list"], ["US", "BR", "AR"])


if __name__ == "__main__":
    unittest.main()
