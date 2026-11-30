import copy
import json
import subprocess
import sys
import unittest

from intelligence.marketing_attribution import report as manifest_report
from intelligence.marketing_metrics import report
from test_marketing_attribution import fixture


def batch():
    manifest = fixture()
    rows = []
    for i, (campaign, variant) in enumerate((('c-1','v-1'), ('c-1','v-2'), ('c-2','v-1'))):
        rows.append(dict(campaign_ref=campaign, variant_ref=variant, evidence_ref=f'row-{i}',
                         start_utc=manifest['start_utc'], end_utc=manifest['end_utc'],
                         impressions=1000, link_clicks=50, spend_minor=200000, reported_conversions=2))
    return dict(version='marketing-metrics-v1', manifest=manifest,
                manifest_sha256=manifest_report(manifest)['manifest_sha256'], platform='meta',
                attribution=copy.deepcopy(manifest['attribution']), currency='COP',
                review_ref='metrics-review', source_ref='export-1',
                reviewed_at_utc='2026-12-09T00:00:00Z', start_utc=manifest['start_utc'],
                end_utc=manifest['end_utc'], rows=rows)


class MarketingMetricsTests(unittest.TestCase):
    def test_exact_totals_and_replay(self):
        data = batch()
        original = copy.deepcopy(data)
        out = report(data)
        self.assertEqual(data, original)
        self.assertEqual(out['totals'], dict(impressions=3000, link_clicks=150, spend_minor=600000,
            reported_conversions=6, ctr={'numerator':150,'denominator':3000},
            cpc_minor={'numerator':600000,'denominator':150},
            cpm_minor={'numerator':600000000,'denominator':3000}))
        self.assertEqual(len(out['variants']), 3)
        self.assertEqual(out, report(dict(data, rows=list(reversed(data['rows'])))))
        self.assertFalse(out['spend_authorized'])
        self.assertFalse(out['sales_verified'])

    def test_zero_denominators_and_unknown_conversion(self):
        data = batch()
        for row in data['rows']:
            row.update(impressions=0, link_clicks=0, spend_minor=100, reported_conversions=None)
        totals = report(data)['totals']
        for key in ('ctr','cpc_minor','cpm_minor','reported_conversions'):
            self.assertIsNone(totals[key])
        self.assertEqual(totals['spend_minor'],300)
        data['rows'][0]['reported_conversions']=0
        self.assertIsNone(report(data)['totals']['reported_conversions'])

    def test_adjacent_intervals_aggregate_without_double_counting(self):
        data = batch()
        first = data['rows'][0]
        second = dict(first, evidence_ref='split-2', start_utc='2026-12-04T00:00:00Z')
        first['end_utc'] = second['start_utc']
        data['rows'].append(second)
        self.assertEqual(report(data)['totals']['impressions'],4000)
        self.assertEqual(report(data)['variants'][0]['metrics']['spend_minor'],400000)
        for start in ('2026-12-03T00:00:00Z','2026-12-05T00:00:00Z'):
            second['start_utc']=start
            with self.assertRaises(ValueError): report(data)

    def test_rejects_missing_duplicate_and_unmapped_rows(self):
        for change in ('missing','duplicate','unknown','duplicate-evidence','out-of-window'):
            data = batch()
            if change=='missing': data['rows'].pop()
            if change=='duplicate': data['rows'].append(dict(data['rows'][0], evidence_ref='duplicate'))
            if change=='unknown': data['rows'][0]['variant_ref']='unknown'
            if change=='duplicate-evidence': data['rows'][1]['evidence_ref']='row-0'
            if change=='out-of-window': data['rows'][0]['start_utc']='2026-11-30T00:00:00Z'
            with self.subTest(change=change), self.assertRaises(ValueError): report(data)

    def test_rejects_mismatched_scope_and_unclosed_window(self):
        for key,value in [('manifest_sha256','0'*64),('platform','google'),('currency','USD'),
                          ('attribution',{'model':'last-paid-click','window_days':8}),
                          ('reviewed_at_utc','2026-12-07T00:00:00Z'),('extra',1)]:
            with self.subTest(key=key),self.assertRaises(ValueError): report(dict(batch(),**{key:value}))

    def test_rejects_invalid_values_and_missing_metrics(self):
        for key,value in [('impressions',True),('link_clicks',-1),('spend_minor',1.5),
                          ('spend_minor',10**12+1),('reported_conversions',False),('evidence_ref','a@b')]:
            data=batch(); data['rows'][0][key]=value
            with self.subTest(key=key,value=value),self.assertRaises(ValueError): report(data)
        data=batch(); del data['rows'][0]['reported_conversions']
        with self.assertRaises(ValueError): report(data)

    def test_cli_fails_closed(self):
        for raw in [b'{"rows":[],"rows":[]}', b' '*1048577, b'\xff']:
            p=subprocess.run([sys.executable,'-m','intelligence.marketing_metrics'],input=raw,capture_output=True)
            self.assertEqual(p.returncode,2); self.assertEqual(p.stdout,b''); self.assertNotIn(b'Traceback',p.stderr)
        p=subprocess.run([sys.executable,'-m','intelligence.marketing_metrics'],input=json.dumps(batch()).encode(),capture_output=True)
        self.assertEqual(p.returncode,0,p.stderr); self.assertEqual(json.loads(p.stdout),report(batch()))
