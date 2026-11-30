import copy
import unittest

from intelligence.marketing_attribution import report as manifest_report
from intelligence.marketing_metrics import report as metrics_report
from intelligence.marketing_meta import collect, FixtureTransport, AdapterBlocked
from test_marketing_attribution import fixture


def config():
    m=fixture()
    return dict(version="meta-insights-fixture-v1", manifest=m,
                manifest_sha256=manifest_report(m)["manifest_sha256"],
                api_version="v27.0", account_id="12345", account_currency="COP",
                account_timezone="UTC", account_review_ref="account-review",
                source_ref="meta-export", review_ref="metrics-review",
                reviewed_at_utc="2026-12-09T00:00:00Z",
                mappings=[dict(campaign_ref=c,variant_ref=v,ad_id=str(100+i),campaign_id=pid)
                          for i,(c,v,pid) in enumerate((("c-1","v-1","11"),("c-1","v-2","11"),("c-2","v-1","22")))])


def row(i):
    return dict(account_id="12345",campaign_id="11" if i<2 else "22",ad_id=str(100+i),
                account_currency="COP",date_start="2026-12-01",date_stop="2026-12-07",
                impressions="1000",inline_link_clicks="50",spend="2000.00")


def pages():
    return {"":dict(status=200,body=dict(data=[row(0)],paging=dict(cursors=dict(after="next-1"),next="fixture-next"))),
            "next-1":dict(status=200,body=dict(data=[row(1),row(2)]))}


class MetaAdapterTests(unittest.TestCase):
    def test_normalizes_and_reuses_mkt02(self):
        t=FixtureTransport(pages())
        out=collect(config(),t)
        self.assertEqual(out["metrics"]["totals"]["spend_minor"],600000)
        self.assertEqual(out["metrics"]["totals"]["link_clicks"],150)
        self.assertIsNone(out["metrics"]["totals"]["reported_conversions"])
        self.assertEqual(metrics_report(out["batch"]),out["metrics"])
        self.assertEqual(out["page_count"],2)
        self.assertFalse(out["live_access"])
        self.assertFalse(out["spend_authorized"])
        self.assertEqual(t.requests[0]["path"],"/v27.0/act_12345/insights")
        self.assertEqual(t.requests[0]["method"],"GET")
        self.assertEqual(t.requests[1]["params"]["after"],"next-1")
        self.assertNotIn("access_token",str(t.requests))

    def test_reject_scope_and_bad_money(self):
        for key,value in [("account_id","999"),("campaign_id","99"),("ad_id","999"),
                          ("account_currency","USD"),("date_stop","2026-12-08"),
                          ("spend","2.001"),("spend","1e3"),("impressions",True),
                          ("inline_link_clicks",None),("spend","-1")]:
            p=pages();p[""]["body"]["data"][0][key]=value
            with self.subTest(key=key,value=value),self.assertRaises(AdapterBlocked):
                collect(config(),FixtureTransport(p))

    def test_missing_duplicate_and_pagination_loop(self):
        for change in ("missing","duplicate","loop","cursor-missing"):
            p=pages()
            if change=="missing":p["next-1"]["body"]["data"].pop()
            if change=="duplicate":p["next-1"]["body"]["data"].append(row(0))
            if change=="loop":p["next-1"]["body"]["paging"]=copy.deepcopy(p[""]["body"]["paging"])
            if change=="cursor-missing":del p[""]["body"]["paging"]["cursors"]
            with self.subTest(change=change),self.assertRaises(AdapterBlocked):
                collect(config(),FixtureTransport(p))

    def test_revocation_and_rate_limit_no_partial_report(self):
        for status,body,reason in [(429,{},"rate-limited"),(401,{},"access-revoked"),
                                    (200,{"error":{"code":190,"message":"secret"}},"access-revoked"),
                                    (200,{"error":{"code":17}},"rate-limited"),
                                    (503,{},"provider-unavailable")]:
            p=pages();p["next-1"]=dict(status=status,body=body)
            t=FixtureTransport(p)
            with self.subTest(status=status,body=body),self.assertRaisesRegex(AdapterBlocked,reason) as error:
                collect(config(),t)
            self.assertNotIn("secret",str(error.exception))
            self.assertEqual(len(t.requests),2)

    def test_reject_unreviewed_scope_and_live_transport(self):
        for key,value in [("account_timezone","America/Bogota"),("account_currency","USD"),
                          ("api_version","latest"),("manifest_sha256","0"*64),("account_id","123/evil"),
                          ("mappings",[]),("extra",True)]:
            t=FixtureTransport(pages())
            with self.subTest(key=key),self.assertRaises(AdapterBlocked):
                collect(dict(config(),**{key:value}),t)
            self.assertEqual(t.requests,[])
        with self.assertRaises(AdapterBlocked):collect(config(),object())

    def test_ignores_provider_next_url_and_rejects_unsafe_cursor(self):
        p=pages();p[""]["body"]["paging"]["next"]="https://evil.invalid/?access_token=secret"
        t=FixtureTransport(p);out=collect(config(),t)
        self.assertEqual(out["page_count"],2)
        self.assertNotIn("evil",str(t.requests))
        self.assertNotIn("secret",str(out))
        p[""]["body"]["paging"]["cursors"]["after"]="https://evil.invalid/"
        with self.assertRaises(AdapterBlocked):collect(config(),FixtureTransport(p))

    def test_mapping_uniqueness_and_batch_boundaries(self):
        for change in ("duplicate-ad","duplicate-variant","wrong-platform","unclosed"):
            c=config()
            if change=="duplicate-ad":c["mappings"][1]["ad_id"]="100"
            if change=="duplicate-variant":c["mappings"][1]["variant_ref"]="v-1"
            if change=="wrong-platform":
                c["manifest"]["platform"]="google"
                c["manifest_sha256"]=manifest_report(c["manifest"])["manifest_sha256"]
            if change=="unclosed":c["reviewed_at_utc"]="2026-12-07T00:00:00Z"
            t=FixtureTransport(pages())
            with self.subTest(change=change),self.assertRaises(AdapterBlocked):
                collect(c,t)
            self.assertEqual(t.requests,[])
