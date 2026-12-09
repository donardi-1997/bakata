# Deterministic acquisition — proposed architecture (phase 1)

Status: offline spike, not admitted for live acquisition.

## Decision proposed
Use deterministic acquisition and validation before model inference. The existing
Dropify WooCommerce connector, guarded PHP worker, Python coordinator, archive,
history and Intelligence projection remain authoritative for Dropi. They already
perform acquisition without a model. Do not introduce a second Dropi reader,
change page semantics, bypass the proxy, or infer missing stock/cost.

Order of preference per authorized source:
1. Existing supported connector or authorized structured response.
2. Static structured/HTML extraction using versioned selectors and validation.
3. Playwright for a source that actually requires browser rendering, after
   separate review of its resource needs, permissions and network boundary.
4. Model-assisted diagnosis of structural drift only outside the capture path;
   reviewed selector changes and offline regression tests before use.

No new service, dependency, model or infrastructure is required in this spike.
The existing pinned Playwright QA dependency is reused only for synthetic tests.

## Evidence and contracts
PR #289 documents 130 real unique products in 13 pages historically; no global
coverage or current supplier total is established by that evidence. The live
catalog reader stays under its current reviewed policy, immutable images,
budget, ledger, mTLS, scoped identity, watchdog and fail-closed gates.
No historical call grants are expanded by this proposal.

The synthetic fixture test has a deliberately restricted markup grammar and
separate fixture schema. It emits a content digest, stable identity, literal
displayed price and null stock. Missing values remain unknown. It rejects
invalid/duplicate identities, malformed prices and unexpected markup. It is
not a live HTML sanitizer, supplier schema or publication adapter. Page-level
request count is not an OS-level network audit.

## Acceptance plan
- Inventory existing acquisition paths and identify actual model invocations;
  measure model requests, latency, bytes, error rates and observation validity
  per source and stage. No claimed performance gain until measured.
- Keep existing archives and catalog contracts unchanged; define source-specific
  normalization/provenance, versioned selectors and drift detection before
  extending to another source.
- Run the synthetic DOM spike in the existing QA environment:
  `node --test qa/intelligence-acquisition.test.mjs` (Chromium installed).
- Run `python scripts/bci.py fast` and the required exact-SHA Full CI before
  integration. The spike is not yet wired into the CI manifest.
- If evidence justifies a browser runtime, review sandbox, egress allowlist,
  request limits, retention, resources and source authorization. Do not install
  it in the production reader by default.
- The existing Intelligence catalog action should use the existing coordinator,
  not a browser bypass. Complete traversal, incremental refresh, and recurrence
  must retain their current admission policies and truthful coverage labels.
- Keep Bedrock downstream for analysis; no autonomous model-generated selector
  changes or model calls inside the normal capture path.

Non-goals: live provider requests, credentials, timers, production deployment,
new IAM, catalog publication, and changes to existing authorization scope.

## Phase 2 — targeted source audit and deterministic grounded query
Reviewed the source paths on the phase-1 branch (not a complete repository-wide
call graph or measured production usage):
- Dropify live capture, archive and census are already deterministic.
- extraction.py / listing.py / engine.py parse structured product data.
- market_adapters.py / market_run.py already query VTEX, Shopify and WooCommerce
  using the existing bounded PoliteFetcher; market_sources.py retains access
  status (including blocked sources). No additional live sources were admitted.
- agentcore_discovery.py defaults to deterministic query planning plus one
  external AgentCore Web Search request, not a Bedrock Converse invocation.
- grounded_query.py optionally calls Bedrock Converse when multiple validated
  phrases exist; agentcore_sso_operator.py activates the model role only with
  the existing explicit --grounded option.
- BIF market fixture workflows do not establish live integration.

Added an alternative --grounded-deterministic mode, mutually exclusive with
--grounded, retaining the existing behavior of the latter. The only automatic
expansion is the existing reviewed "limpia vaso" alias when exactly one distinct
eligible manual reference exists. All other cases keep the catalog phrase.
Same bound reference checks, measurement checks, single-use claim, search
quota, uncertainty semantics and unreviewed result contract; no model role or
Converse request in the new path. Strategy is labeled grounded-deterministic-v1.
The external search operation remains chargeable independently of inference.
No real call or cost reduction is claimed. Before enabling in real operations,
compare query quality on a representative reviewed fixture set and complete CI.

## Phase 3 — shared structured extraction
Consolidate JSON-LD document parsing and bounded node traversal in extraction.py.
The legacy ProductCandidate and richer Listing projections remain separate, with
their original size, per-document node and UTF-8 error policies. No browser,
model, network or new dependency is introduced in this parsing layer.

Correct the Shopify catalogue stopping condition: the raw response cardinality,
not the number of valid normalized listings, controls short-page termination.
Malformed envelopes or pages exceeding the requested 250 rows are unparseable,
not successful empty catalogues. Require the existing usable shopify-catalog
kind and respect its configured page budget within the existing four-page cap.
A terminal response or budget cap still does not certify supplier coverage.
Tests use only fixtures. No live acquisition, new source admission or publication.

## Phase 4 — registered structured adapters and response drift
The existing market_adapters module owns an immutable executable registry of
the four structured adapter types, endpoints, collection paths, maximum row
counts and parsers. It reuses the existing source status and transport controls.
Unsupported operations and non-usable sources are rejected before fetching.
No browser/model fallback is registered. Dropi's separate guarded connector and
JSON-LD enrichment are unchanged.

Validate media type, JSON syntax (including duplicate keys and non-finite
constants), collection envelope and row bounds before normalization.
A genuinely empty collection is distinct from a malformed response or a
nonempty collection with zero valid identities. Conflicting duplicate
identities are rejected; identical duplicates are collapsed. Partial
normalization records raw versus accepted counts. HTTP 401/403/429 are marked
blocked and not retried by these adapters. Catalogue summary preserves the
first non-ok page instead of hiding it behind a later successful page.
This is deterministic response validation, not a proof of source coverage or
comprehensive schema-drift detection. No live provider or competitor requests.

### Phase 4 CI reconciliation
Foundation run 48129039582, store_runtime job 147699872612, ran 1065 tests
(one failure, 22 skips). The two-run market fixture previously supplied two
contradictory records for the same VTEX ID and relied on first-record-wins.
The new conflict rejection correctly returned no VTEX observations; the old
fixture expected two matches across sources and observed one. Replace the
contradictory duplicate in that integration scenario with an identical copy,
and update both copies in its second run. Preserve all market/economics/history
assertions. Explicitly test both identical deduplication and conflicting
identity rejection with no rows returned. No production logic or security
gate changes; exact-head CI is required again.

## Phase 5 — incremental market observation summary
Reuse the existing market SQLite archive (no schema migration). The report adds
an observation_delta summary of distinct source/product identities compared
with their latest earlier completed run. Failed/running runs are not baselines.
Classify first observed, changed, unchanged; distinguish known-to-known price
(same explicit currency), stock and availability changes from information
gained/lost. First observed does not imply a new supplier product. Missing
identities are not treated as removed and coverage remains unverified. The
existing per-match price comparison now also requires matching currency.
No change to raw observations, retention, matching, publication projection,
provider calls or AI dispatch; this is incremental analysis, not an incremental
network capture or a measured reduction in external calls. Existing synthetic
Dropi history and real census contracts remain untouched.

## Phase 6 — scoped acquisition observability
Add acquisition_metrics to the local structured market-run report. A run-scoped
wrapper observes existing logical get calls, returned body bytes and elapsed
monotonic nanoseconds (including pacing and robots checks), with source outcome
and listing-row counters from the existing archived results. Distinct observed
identities come from observation_delta. PoliteFetcher exposes a copy of its
budgeted opener counters; subtract the pre-run snapshot to include only current
run attempts, including robots but not redirects inside the opener. Generic
transports report unknown attempts, not zero. Counts are not wire-level HTTP
requests; bytes exclude headers and internal robots bodies. The total elapsed
clock includes the measured market-run processing after metrics initialization.
No inference exists in this scoped path; model_calls=0 is a code-path assertion,
not a provider meter. Token usage and monetary costs remain unknown. No new
network calls, retained response bodies, URL telemetry, persistence schema or
publication change. Dropi and AgentCore metrics are outside this scope. Two
new offline regression tests plus integration assertions.

## Phase 7 — optional admin projection
Expose only bounded aggregate acquisition/delta counts and elapsed milliseconds
in the existing private market projection. No URLs, host telemetry, raw
responses, costs or tokens are added. Validate scope, run binding (delta),
counter types and arithmetic in Python; PHP validates the optional exact
key set and arithmetic before rendering a read-only KPI section in Radar de
mercado. Legacy projections remain valid. The publisher default intentionally
retains the legacy shape; --include-acquisition is an explicit opt-in only
after the compatible reader is deployed, because older readers reject extra
keys. No production flag, file or publication was changed. No authorization
or AI scheduling is implied. Python projection and PHP contract tests cover
the optional shape, invalid values, privacy and scope.

## Phase 8 — market-change advisory triage
Reuse existing market economics, matches, source outcomes and previous completed
observations. Add a bounded local review_triage projection; no parallel BIF
funnel, agent, database or model dispatcher. Default advisory policy: absolute
same-currency price change of at least 500 basis points and shortlist up to ten
candidates (policy values are versioned by the schema and explicit in output).
First-observed matched listing, material price change or known availability
change are signals, not proof of demand. Require complete source outcomes,
known costs and positive median contribution, a confirmed available COP-priced
match and fresh supplier evidence when a Dropi ID is present. Non-COP priced
matches block advisory promotion because existing economics assumes COP.
No qualifying signal means monitor, not proof of valid prior AI analysis.
No coverage claim, commercial approval or model execution permission. Local
report only; existing admin publication unchanged. Four new offline unit tests
and integration assertions. No reduction of provider calls claimed.

## Phase 9 — offline comparative validation
Seven paired fixture cases compare grounded model selection (scripted response)
and deterministic selection using identical synthetic snapshots, references and
search results. Assert exact search query/filter parity and returned reference
parity for the scripted conservative baseline, 4 simulated model calls vs
zero and 7 simulated search calls for each mode. A separate ambiguity case
explicitly verifies divergence when the scripted model expands instead of
retaining the original title. This is a contract experiment, not real-world
accuracy, token, cost, latency or coverage measurement. Wire the existing
synthetic Chromium spike into both parallel and serial browser_catalog lanes
using existing locked Playwright dependencies. Update the required-step
manifest and verified workflow SHA-256 without removing gates or changing
workflow permissions. No deployment or external provider calls.

## Dropi bridge reference interoperability — 2026-12-08
A read-only audit of the retained BIF-01 archive confirmed three distinct 70-character page approval references, all accepted by the existing `references.ref` contract (1–128 ASCII alphanumeric/dot/underscore/hyphen). All thirty identities and page links were present. The market reader and PHP market snapshot had inconsistent 64-character limits. Reuse the original reference validator at the reader and publisher boundaries and align only `dropi_approval_ref` in PHP. Preserve references verbatim; do not truncate, hash-substitute, migrate, or treat these identifiers as authorization. Other reference/identity limits and publication gates remain unchanged. Synthetic roundtrip and invalid-input regressions cover 70 and 128 characters and malformed values. Deploy the compatible PHP reader before publishing projections containing longer references. No fresh supplier capture, real archive mutation, or provider search is authorized by this correction.

## Bounded public-market pilot — transport admission preparation
The source-terms review dated 2026-12-05 remains authoritative for the open gaps: technical `usable` is not permission for a new automated collection. Olímpica remains blocked; no source is newly admitted by this change. Before a live pilot, independently review applicable terms and retention for each exact source/endpoint and use a separate network-restricted execution environment. Proposed first window: at most 30 archived candidates, one explicitly reviewed search source, no publication, no model calls or commercial decisions. The actual source/request scope and egress admission must be confirmed before network execution. The shared fetcher now conservatively treats only robots 404/410 as absence, refuses redirects, stops a host after 202/401/403/429 or 3xx for its lifetime, and denies crawl delays exceeding 60 seconds instead of silently shortening them. First access response remains available for a receipt; other hosts remain independent. These are transport guards, not a complete DNS/IP egress boundary, source permission, live pilot, or coverage claim. Tests use injected responses only. No production changes.
