import copy
import json
import subprocess
import sys
import unittest

from intelligence.marketing_attribution import report


def fixture():
    return {
        "version": "marketing-attribution-v1", "product_ref": "dropify.7.12",
        "experiment_ref": "exp-1", "review_ref": "review-1", "platform": "meta",
        "attribution": {"model": "last-paid-click", "window_days": 7},
        "start_utc": "2026-12-01T00:00:00Z", "end_utc": "2026-12-08T00:00:00Z",
        "destination": "https://bakata.store/product/test-product/",
        "campaigns": [{"campaign_ref": "c-1", "variants": ["v-1", "v-2"]},
                      {"campaign_ref": "c-2", "variants": ["v-1"]}],
    }


class MarketingAttributionTests(unittest.TestCase):
    def test_canonical_links_and_no_authority(self):
        data = fixture()
        original = copy.deepcopy(data)
        result = report(data)
        self.assertEqual(data, original)
        self.assertEqual(result["links"][0], {
            "campaign_ref": "c-1", "variant_ref": "v-1",
            "url": "https://bakata.store/product/test-product/?utm_source=meta&utm_medium=paid_social&utm_campaign=exp-1~c-1&utm_content=v-1",
        })
        self.assertEqual(len({x["url"] for x in result["links"]}), 3)
        for flag in ("spend_authorized", "campaign_activated", "tracking_enabled", "woo_mutation"):
            self.assertIs(result[flag], False)
        self.assertEqual(result, report(json.loads(json.dumps(data))))
        self.assertEqual(result["manifest"], original)

    def test_rejects_untrusted_destinations(self):
        for url in ["http://bakata.store/product/a/", "https://bakata.store.evil/product/a/",
                    "https://bakata.store@evil.test/product/a/", "https://evil@bakata.store/product/a/",
                    "https://bakata.store:443/product/a/", "https://bakata.store/product/a/?",
                    "https://bakata.store/product/a/?utm_source=evil", "https://bakata.store/product/a/#",
                    "https://bakata.store/product/a/#secret", "https://bakata.store/product/../",
                    "https://bakata.store/product/%2f%2fevil/", "https://bakata.store//product/a/",
                    "https://bakata.store/product/a/\n", " https://bakata.store/product/a/",
                    "https://bakata.store/product/a\\b/", "https://bakata.store/redirect/"]:
            with self.subTest(url=url), self.assertRaises(ValueError):
                report(dict(fixture(), destination=url))

    def test_rejects_invalid_manifest_fields(self):
        for key, value in [("version", "v2"), ("product_ref", "user@example.test"),
                           ("experiment_ref", "x~y"), ("review_ref", None), ("platform", []),
                           ("platform", "unknown"), ("start_utc", "2026-12-01T00:00:00+00:00"),
                           ("end_utc", "2026-12-01T00:00:00Z"), ("end_utc", "2027-05-01T00:00:00Z"),
                           ("end_utc", "2026-12-31T24:00:00Z"), ("extra", True)]:
            with self.subTest(key=key,value=value), self.assertRaises(ValueError):
                report(dict(fixture(), **{key: value}))
        for attribution in [{"model":"view-through", "window_days":7}, {"model":"last-paid-click", "window_days":True},
                            {"model":"last-paid-click", "window_days":31}, {"model":"last-paid-click"},
                            {"model":"last-paid-click", "window_days":0}]:
            with self.subTest(attribution=attribution), self.assertRaises(ValueError):
                report(dict(fixture(), attribution=attribution))

    def test_rejects_duplicate_and_unbounded_campaigns(self):
        for campaigns in [[], [{"campaign_ref":"c", "variants":["v","v"]}],
                          [{"campaign_ref":"c", "variants":["v"]}]*2,
                          [{"campaign_ref":"c", "variants":[]}],
                          [{"campaign_ref":"c", "variants":["v"], "platform":"google"}],
                          [{"campaign_ref":"c", "variants":[str(i) for i in range(11)]}],
                          [{"campaign_ref":str(i), "variants":["v"]} for i in range(21)],
                          [{"campaign_ref":"c", "variants":["a&x=y"]}]]:
            with self.subTest(campaigns=campaigns), self.assertRaises(ValueError):
                report(dict(fixture(), campaigns=campaigns))

    def test_channel_mapping(self):
        for platform, medium in [("google","paid_search"),("tiktok","paid_social")]:
            result=report(dict(fixture(), platform=platform))
            self.assertIn(f"utm_source={platform}&utm_medium={medium}&",result["links"][0]["url"])

    def test_cli_rejects_duplicate_keys_and_oversize_without_output(self):
        for raw in [b'{"version":1,"version":2}', b' '*65537, b'\xff', b'['*1000+b']'*1000]:
            result=subprocess.run([sys.executable,"-m","intelligence.marketing_attribution"],input=raw,capture_output=True)
            self.assertNotEqual(result.returncode,0)
            self.assertEqual(result.stdout,b'')
            self.assertNotIn(b'Traceback', result.stderr)
        result=subprocess.run([sys.executable,"-m","intelligence.marketing_attribution"],input=json.dumps(fixture()).encode(),capture_output=True)
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertEqual(json.loads(result.stdout),report(fixture()))


if __name__ == "__main__":
    unittest.main()
