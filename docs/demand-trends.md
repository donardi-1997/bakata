# IC-04 — Demand and supply signal review

Offline descriptive analysis of reviewed weekly counts. No scraping, API, credentials, AWS, WooCommerce, automated scoring or advertising. Run from services/intelligence:

```sh
python3 -m intelligence.demand_trends < /private/demand.json
python3 -m unittest discover -s tests -p 'test_demand_trends.py' -v
```

Input keys: product_ref, policy_ref, as_of, window_end (canonical ISO dates, UTC calendar), policy, series (1–80). Each series has source_ref, metric, definition_ref, scope_ref, weeks, prior_year_weeks. References are opaque ASCII identifiers, operator assertions, not authenticated. The same product, region, population, exposure definition, capture method, deduplication and attribution must be verified by the operator; shared references do not prove them. Canonical source IDs must denote distinct sources; syndicated/duplicated data do not establish independence. No cross-product or cross-source rate pooling.

Supported metrics (all numerator subsets of denominator):
- search-share: searches matching reviewed product query / all searches in a fixed defined population.
- listing-view-share: views of equivalent product listings / all listing views in fixed population.
- placed-order-rate: placed orders / eligible order opportunities defined so at most one counted order per opportunity; not fulfilled sales or net profit.
- active-offer-share: eligible active offers of reviewed product / eligible offers in fixed population, counted consistently each week; supply signal, not proof of competition or saturation.

No relative proprietary index, rank, estimated volumes, absolute counts without denominator, or metrics whose numerator can exceed denominator. Each metric has one common definition_ref/scope_ref across sources (max 20 sources), one series per source/metric. Eight consecutive complete calendar weeks ending at window_end (exclusive Monday), ascending start dates. as_of permits the latest elapsed Monday or explicit lag of 0–4 weeks. Optional prior_year_weeks is four matched weeks ending exactly 52 weeks before window_end, not exact calendar-year alignment; one comparison cannot establish seasonality. Each weekly row has week_start, numerator, denominator, complete (boolean), evidence_ref. Unknown counts both null only when incomplete; valid counts bounded 0–1e9 and numerator <= denominator. Incomplete or small weeks block comparison, not replaced with zeros or skipped. Input max 256 KiB, duplicate keys rejected.

Explicit policy: min_week_denominator (1–1e9), min_baseline_events (1–4e9), change_threshold_bps (1–10000, relative change), min_sources (2–20), max_lag_weeks (0–4). No default Bakatá policy. Compare sums of numerator / sums of denominator in preceding four vs recent four weeks, not averages of percentages. Both windows need every week complete and minimum denominator; baseline needs minimum total events and positive rate. Relative change = (recent-baseline)/baseline, exact rational, not percentage points. Inclusive threshold gives rising/falling, otherwise stable. Zero recent counts are valid when denominator and completeness are sufficient. No confidence interval or significance test.

Group only within the same metric: conflicting rising/falling means mixed even with few usable sources; otherwise minimum usable sources required. Corroboration requires at least min_sources agreeing and no usable dissent (including stable vs rising/falling); otherwise mixed. Missing/incomplete series are reported separately, not treated as votes. Corroborated means descriptive agreement of declared sources, not independent validation. Prior-year comparison reported per source only. Supply remains separate from demand. All authorization, forecast, authentication, score and seasonality/saturation flags false. No automatic product recommendation or updates to INT-06 scoring.

Synthetic example: two declared search sources each move from 10/100 to 15/100 per week with adequate sample policy. Relative change 1/2 (+50%), corroborated-rising; if one moves to 5/100, mixed. An increase in denominator alone with unchanged proportion is stable. These are not real market observations. Next: approved source capture, outcome calibration, and linking reviewed evidence to commercial dossiers. Real seasonality needs multiple years and coverage checks, and saturation needs verified seller/offer structure and demand context.
