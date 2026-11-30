"""Offline, closed-window advertising metrics; no sales or spending authority."""
import hashlib
import json
import sys

from .marketing_attribution import report as manifest_report, _record, _utc, _object, _constant
from .references import ref

VERSION = 'marketing-metrics-v1'
MAX_INPUT = 1048576
MAX_ROWS = 2000
MAX_VALUE = 10**12
FIELDS = {'version','manifest','manifest_sha256','platform','attribution','currency',
          'review_ref','source_ref','reviewed_at_utc','start_utc','end_utc','rows'}
ROW_FIELDS = {'campaign_ref','variant_ref','evidence_ref','start_utc','end_utc',
              'impressions','link_clicks','spend_minor','reported_conversions'}


def _amount(value):
    if type(value) is not int or not 0 <= value <= MAX_VALUE:
        raise ValueError('Invalid metric')
    return value


def _ratio(n, d):
    return {'numerator':n,'denominator':d} if d else None


def _metrics(rows):
    impressions, clicks, spend = (sum(r[k] for r in rows) for k in ('impressions','link_clicks','spend_minor'))
    conversions = [r['reported_conversions'] for r in rows]
    return dict(impressions=impressions, link_clicks=clicks, spend_minor=spend,
                reported_conversions=None if None in conversions else sum(conversions),
                ctr=_ratio(clicks, impressions), cpc_minor=_ratio(spend, clicks),
                cpm_minor=_ratio(1000*spend, impressions))


def report(data):
    _record(data, FIELDS)
    if data['version'] != VERSION or data['currency'] != 'COP':
        raise ValueError('Unsupported metrics contract')
    manifest = manifest_report(data['manifest'])
    m = manifest['manifest']
    if (data['manifest_sha256'] != manifest['manifest_sha256'] or
            data['platform'] != m['platform'] or data['attribution'] != m['attribution']):
        raise ValueError('Manifest scope mismatch')
    # Dict equality alone accepts bool == 1; revalidate exact policy types.
    _record(data['attribution'], {'model','window_days'})
    if type(data['attribution']['window_days']) is not int:
        raise ValueError('Invalid attribution window')
    for key in ('review_ref','source_ref'):
        ref(data[key])
    start, end, reviewed = (_utc(data[k]) for k in ('start_utc','end_utc','reviewed_at_utc'))
    if not _utc(m['start_utc']) <= start < end <= _utc(m['end_utc']) or reviewed < end:
        raise ValueError('Invalid closed reporting window')
    rows = data['rows']
    if type(rows) is not list or not 1 <= len(rows) <= MAX_ROWS:
        raise ValueError('Invalid row count')
    groups = {(c['campaign_ref'],v): [] for c in m['campaigns'] for v in c['variants']}
    seen = set()
    for row in rows:
        _record(row, ROW_FIELDS)
        key = (ref(row['campaign_ref']),ref(row['variant_ref']))
        evidence = ref(row['evidence_ref'])
        if key not in groups or evidence in seen:
            raise ValueError('Unknown variant or duplicate evidence')
        seen.add(evidence)
        a,b = _utc(row['start_utc']),_utc(row['end_utc'])
        if not start <= a < b <= end:
            raise ValueError('Row outside reporting window')
        for field in ('impressions','link_clicks','spend_minor'):
            _amount(row[field])
        if row['reported_conversions'] is not None:
            _amount(row['reported_conversions'])
        groups[key].append(row)
    ordered = []
    variants = []
    for (campaign,variant), group in sorted(groups.items()):
        group.sort(key=lambda r: r['start_utc'])
        cursor = start
        for row in group:
            if _utc(row['start_utc']) != cursor:
                raise ValueError('Gap or overlapping interval')
            cursor = _utc(row['end_utc'])
        if cursor != end:
            raise ValueError('Incomplete variant coverage')
        ordered.extend(group)
        variants.append(dict(campaign_ref=campaign, variant_ref=variant, metrics=_metrics(group)))
    canonical = json.dumps(dict(data,rows=ordered),sort_keys=True,separators=(',',':'),ensure_ascii=True).encode('ascii')
    if len(canonical) > MAX_INPUT:
        raise ValueError('Metrics input too large')
    return dict(version=VERSION, manifest_sha256=manifest['manifest_sha256'],
                metrics_sha256=hashlib.sha256(canonical).hexdigest(),
                product_ref=m['product_ref'], experiment_ref=m['experiment_ref'],
                platform=m['platform'], currency='COP', attribution=dict(m['attribution']),
                start_utc=data['start_utc'], end_utc=data['end_utc'], reviewed_at_utc=data['reviewed_at_utc'],
                review_ref=data['review_ref'], source_ref=data['source_ref'],
                row_count=len(rows), coverage='declared-complete', variants=variants,
                totals=_metrics(ordered), spend_authorized=False, sales_verified=False,
                source_authenticated=False, campaign_activated=False, woo_mutation=False)


def main():
    try:
        raw = sys.stdin.buffer.read(MAX_INPUT+1)
        if len(raw) > MAX_INPUT:
            raise ValueError('Oversized input')
        result = report(json.loads(raw.decode('utf-8'),object_pairs_hook=_object,parse_constant=_constant))
        print(json.dumps(result,sort_keys=True,separators=(',',':')))
        return 0
    except (ValueError,TypeError,RecursionError,OverflowError):
        print('Invalid marketing metrics batch',file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
