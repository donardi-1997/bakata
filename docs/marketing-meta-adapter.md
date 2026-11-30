# MKT-06 — Meta Insights fixture adapter (offline)

Candidate platform: Meta Ads. The adapter currently accepts only the concrete in-memory FixtureTransport; no HTTP client, SDK, token, DNS, credentials, OAuth, real API access, provider actions or production configuration. It generates a candidate GET request and normalizes synthetic Insights responses into the exact MKT-02 contract. Meta API compatibility has not been verified through an authorized live call.

## Provider reference and least privilege

Official reference consulted 2026-11-29:
- https://developers.facebook.com/docs/marketing-api/insights/v9.0/ (Insights, ads_read permission; example API v27.0).
- https://developers.facebook.com/docs/graph-api/reference/adaccount/insights/ (account Insights edge).
- https://developers.facebook.com/docs/graph-api/overview/rate-limiting/ (limits).
- https://developers.facebook.com/docs/marketing-api/insights/best-practices/v2.9/ (Insights semantics and throttling).

Pin v27.0 as a candidate, not a guarantee of available API version or supported filters. Recheck current official version, requested fields, filter, pagination, account timezone, currency, app/access tier and account assignment before live adapter work. A future live transport requires a separately reviewed implementation and explicit authorization, exact account scope and minimal ads_read access (no ads_management), independently checked account metadata, bounded TLS transport with no redirects, Authorization header rather than query tokens, secret injection outside config/logs, deadline, retry/backoff and throttle handling, and explicit stop/revocation. Never follow URLs supplied by the provider. No automatic grant of permission or spend. No scraping.

## API contract

Python: intelligence.marketing_meta.collect(config, FixtureTransport(pages)).
Required config: version=meta-insights-fixture-v1, manifest, manifest_sha256, api_version=v27.0, account_id, account_currency=COP, account_timezone=UTC, account_review_ref, source_ref, review_ref, reviewed_at_utc, mappings. Mappings: campaign_ref, variant_ref, campaign_id, ad_id. One-to-one mapping of each local variant to exactly one provider ad; one local campaign to one provider campaign. Provider IDs decimal strings (1–20 digits). No provider IDs in the normalized batch, no secrets in config, no PII. Source and account reviews are trusted operator assertions, not independently authenticated. Restrict to Meta manifests, full closed UTC midnight reporting period and declared review no earlier than end. Day-based reporting in non-UTC accounts (including America/Bogota) is explicitly rejected rather than mislabeling local days as UTC; future timezone contract required, not a recommendation to change existing account timezone.

Fixture transport page dictionary indexed by "" for the first page and bounded opaque after cursors for subsequent pages. Each response has status (integer) and body (object). Candidate GET path /v27.0/act_{account_id}/insights, level ad, all_days, time_range since/until, requested fields and reviewed ad ID filter. Meta's date_stop is inclusive; adapter checks exact date_stop = manifest end minus one day. No conversion/event requests, no raw provider URLs copied into requests or results. Fixture response rows require account_id, campaign_id, ad_id, account_currency, date_start, date_stop, impressions, inline_link_clicks, spend. Counts canonical unsigned decimal strings, spend canonical nonnegative decimal COP pesos up to two decimals converted exactly to integer centavos. No float arithmetic or currency conversion. Missing metrics are rejected, never assumed zero. Reported conversions remain null deliberately: Meta attribution settings do not establish Bakatá's last-paid-click order evidence, and modeled/fractional conversions need separate semantics. The MKT-02 attribution policy remains the internal reviewed model, not a claim about Meta conversion measurement.

Pagination is bounded to 20 pages, 100 rows per page, 256 KiB per body, with exact ad scope and duplicate/missing-row checks. A next URL is only a continuation signal; the next request uses the validated cursor with the same fixed path and query. Empty continuations, repeated cursors, unexpected scope, unsupported fields, malformed money and incomplete data fail closed. An absent ad is not a zero-traffic row. 401/403, common permission/token error codes, 429/common rate errors and 5xx stop immediately with sanitized diagnostics; no retries or sleep. This is a fixture simulation of stopping, not operational token revocation or live rate-limit enforcement. No partial output on any failure. No persistent import or cross-batch deduplication. Keep raw evidence/config privately if authorized later.

Output: mode fixture-only, page count, review and config digest, normalized batch and recomputed MKT-02 metrics, explicit false authority and live flags. The normalized evidence references digest each reviewed row; not signed or authenticated. Never feed fixtures as production evidence. No actual spend or account configuration has been obtained.

## Validation

Seven unit test methods cover exact COP normalization, MKT-02 integration, scope, malformed amounts, incomplete/duplicate pages, pagination loop, rate/revocation/5xx failure, no partial output, invalid mappings and no arbitrary transport or next-URL following. Tests committed before implementation; execution not verified locally. MKT-05 Foundation checks passed (46344501159); new cumulative CI pending.

Next: MKT-07 supervised offline pilot gates; live connector and first-party attribution remain separate approval gates.
