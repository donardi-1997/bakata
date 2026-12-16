import unittest

from intelligence import trends_rss_adapter as trends

CAPTURED = "2026-12-16T15:00:00Z"

RSS = """<?xml version="1.0" encoding="UTF-8"?>
<rss xmlns:ht="https://trends.google.com/trending/rss" version="2.0">
  <channel>
    <title>Daily Search Trends</title>
    <item>
      <title>organizador de cocina</title>
      <ht:approx_traffic>2000+</ht:approx_traffic>
      <pubDate>Mon, 15 Dec 2026 23:05:00 -0700</pubDate>
      <link>https://example.invalid/news</link>
    </item>
    <item>
      <title>termo acero</title>
      <ht:approx_traffic>100+</ht:approx_traffic>
      <pubDate>Mon, 15 Dec 2026 23:05:00 -0700</pubDate>
    </item>
  </channel>
</rss>
"""


class TrendsRssAdapterTests(unittest.TestCase):
    def test_valid_feed_normalizes_records(self):
        parsed = trends.parse(RSS, geo="CO", captured_at=CAPTURED)
        self.assertEqual(parsed["schema"], trends.SCHEMA)
        self.assertEqual(parsed["status"], "ok")
        self.assertEqual(len(parsed["records"]), 2)
        first = parsed["records"][0]
        self.assertEqual(first["title"], "organizador de cocina")
        self.assertEqual(first["approx_traffic_bucket"], "2000+")
        self.assertEqual(first["published_at"], "2026-12-16T06:05:00Z")
        self.assertEqual(first["source_url"], "https://trends.google.com/trending/rss?geo=CO")
        self.assertEqual(first["ttl_seconds"], 3600)
        self.assertEqual(first["metric_type"], "approx_traffic_bucket")
        self.assertEqual(len(first["dedupe_key"]), 64)
        self.assertEqual(first["payload_sha256"], parsed["payload_sha256"])

    def test_empty_feed_is_empty_not_zero_demand(self):
        empty = RSS.split("<item>")[0] + "</channel></rss>"
        parsed = trends.parse(empty, geo="CO", captured_at=CAPTURED)
        self.assertEqual(parsed["status"], "empty")
        self.assertEqual(parsed["records"], [])

    def test_duplicate_items_are_deduplicated(self):
        item = RSS.split("<item>")[1].split("</item>")[0]
        duplicated = RSS.replace("</channel>", "<item>" + item + "</item></channel>")
        parsed = trends.parse(duplicated, geo="CO", captured_at=CAPTURED)
        self.assertEqual(len(parsed["records"]), 2)

    def test_geo_and_capture_are_strict(self):
        for geo in ("co", "COL", "", None, "CO-DC-1"):
            with self.assertRaises(ValueError):
                trends.parse(RSS, geo=geo, captured_at=CAPTURED)
        for captured in ("", "2026-12-16", "2026-12-16T15:00:00", 1700000000):
            with self.assertRaises(ValueError):
                trends.parse(RSS, geo="CO", captured_at=captured)
        self.assertEqual(trends.parse(RSS, geo="CO-DC", captured_at=CAPTURED)["geo"], "CO-DC")

    def test_entity_declarations_are_rejected(self):
        evil = '<?xml version="1.0"?><!DOCTYPE rss [<!ENTITY a "b">]>' + RSS
        with self.assertRaises(ValueError):
            trends.parse(evil, geo="CO", captured_at=CAPTURED)

    def test_invalid_xml_or_shape_is_rejected(self):
        with self.assertRaises(ValueError):
            trends.parse("<rss><channel>", geo="CO", captured_at=CAPTURED)
        with self.assertRaises(ValueError):
            trends.parse("<feed></feed>", geo="CO", captured_at=CAPTURED)

    def test_item_without_date_is_rejected(self):
        broken = RSS.replace("<pubDate>Mon, 15 Dec 2026 23:05:00 -0700</pubDate>", "", 1)
        with self.assertRaises(ValueError):
            trends.parse(broken, geo="CO", captured_at=CAPTURED)

    def test_invalid_traffic_bucket_is_rejected(self):
        broken = RSS.replace("2000+", "many")
        with self.assertRaises(ValueError):
            trends.parse(broken, geo="CO", captured_at=CAPTURED)

    def test_size_bounds(self):
        with self.assertRaises(ValueError):
            trends.parse("", geo="CO", captured_at=CAPTURED)
        with self.assertRaises(ValueError):
            trends.parse(b"x" * (trends.MAX_BYTES + 1), geo="CO", captured_at=CAPTURED)


if __name__ == "__main__":
    unittest.main()
