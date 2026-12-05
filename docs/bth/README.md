# Bakatá Test Harness (BTH) — 01–10 pilot

Independent from RC2 #138 and BCI #145. Main inspected at 0a7b7e8.
No existing workflows, commerce code, production or AWS settings changed.

## 01 — Inventory

Same-SHA BCI comparison 93c56b7: legacy run 46977128377 elapsed 411 s,
checks job 392 s; parallel 46977129174 elapsed 434 s, runtime 388 s,
offline 31 s, restore 119 s, parity 7 s, gate 5 s = 550 job seconds.
Legacy steps: browser installation 40 s, bootstrap 32 s, Intelligence 39 s,
restore drill 51 s. Parallel backup lane bootstrap 39 s; the drill itself
bootstraps a fresh store again. Browser scripts already reuse a browser
within each script but launch separate processes per suite.

## 02 — Cache

Composite action bth-browser uses exact Node, npm ci, lock keyed npm cache,
Chromium cache keyed by OS/arch/lock and no fallback keys; still invokes
Playwright install --with-deps. Cache only unprivileged QA binaries and
downloads, never database, config, cookies, logs or secrets. Cache restore
is not provenance proof. No privileged workflow consumes these caches.
Docker image built once per hosted runner, not pushed or cached cross-run;
measure before adding remote Docker layer caching.

## 03 — Reproducible image

Use existing digest-pinned Intelligence Dockerfile and exact checked-out
source. Build once into SHA-tagged local image; both isolated fixture and
scheduler use it with their original runtime limits and no networking.
The store uses existing Compose digest-pinned images and exact WP/WC
versions. Upstream WooCommerce ZIP checksum remains a BCI-03 follow-up.

## 04 — Synthetic snapshots

Hosted-only pilot with random credentials and unique Compose project names;
creates a fresh source from scratch, installs an inert MU guard, snapshots
using the existing consistency script, verifies SHA256 and restores two
fresh isolated clones with independent named volumes/internal networks.
No external WordPress HTTP or email via core hooks after guard installed.
Snapshot stays in mode-0700 runner temp, never uploaded or cached, removed
on exit. No real data. Source bootstrap must access public package sources.
Source uses a fixed loopback port. Clones publish no Docker ports: a host-only
TCP relay binds 127.0.0.1 and uses docker exec into the exact verified WordPress
container, connecting only to its own 127.0.0.1:80. It cannot forward arbitrary
hosts or give the clone outbound network access. Relay processes are bounded
and terminated before teardown. No existing environment touched.
Same-run hashes detect corruption, not malicious replacement/provenance.
A future cross-run base must omit secrets and regenerate credentials.

## 05–07 — Browser harness and shared utilities

Shared Playwright library (existing lock, not a new @playwright/test
dependency) reuses one browser per clone, two concurrent independent
contexts with service workers blocked and external URLs aborted. New
storefront smoke at 320/1440; no mutation of shopping state. Shared PHP
clone assertion verifies markers, COP, empty order set, HTTP/mail gates;
Python resolved-Compose guard rejects wrong project, shared volumes,
network, mutable images, unsafe binds and ports. Two clone markers prove
basic DB separation; this is not a general network/IAM security audit.
Do not parallelize existing mutable cart/checkout/order fixtures until
per-worker data ownership is proven. Keep all original accessibility,
payment, privacy, backup and safety tests. Migration to Playwright Test
runner and remaining shared PHP/Python helpers is pending equivalence.

## 08–09 — Reports and comparison

Only sanitized phase timings/status uploaded, seven-day retention.
BTH report distinguishes partial/failed runs and missing phases. No raw
logs, snapshots or credentials. Compare repeated cold/warm runs with
original jobs; pilot is NOT full-suite equivalent, so times are not savings.
Target 3–4 minutes only after full coverage and measurements demonstrate it.

## 10 — Migration gates

Standalone bth-harness.yml is callable by future CI or manually; path
trigger is narrow to avoid extra cost in unrelated PRs. Existing checks
remain authoritative. Adoption checklist:
- Green BTH contract and real synthetic runtime checks.
- Repeat cold and warm; compare job and elapsed seconds separately.
- Migrate one suite at a time, preserve assertions and negative fixtures;
  compare reports and failure injection against legacy on identical SHA.
- Preserve at least one clean bootstrap and independent restore drill.
- Coordinate RC2, BCI and BQI; then update existing CI in reviewed PR.
- If regression or no benefit, revert migration, keep original suite.

No automated deployment or release authority. Final cutover remains NO-GO
until measured full coverage. All 10 stages addressed; pilot limitations
are explicit, not a claim that legacy suites have been migrated.

## Correction — first pilot 46980257845

Image build/reuse, clean bootstrap and snapshot passed. Clone A passed internal
WordPress checks but HTTP from host failed on internal-only Docker networking.
Keep internal networking; remove published ports and use a fixed loopback relay.
Add negative test rejecting even loopback Docker port publication on clones.
Foundation original passed 46980257865. Retest both clones before claiming GO.

## 11–16 — Same-runner concurrency and adoption

Parallel is default; manual dispatch supports sequential and compare. Two
worker pairs: Intelligence / clean bootstrap + snapshot; then clone A
restore + browser / clone B restore + browser. Join both workers before
next stage, then recheck clone markers. Each worker has its own process
group, shell environment, relay ownership and phase file. Maximum two
worker lanes. Failed worker prevents downstream work; sibling joined
before cleanup. Parent handles TERM/INT and terminates active worker
groups before Compose cleanup. All phase assertions retained.

Report wall seconds separately from phase sum, SHA and mode. Compare mode
runs both modes on same runner; second may benefit from warm Docker state.
Repeat matched runs before claiming savings. Baseline bd32999: 199 summed
seconds, 261 workflow elapsed, cold Chromium; new workload adds checkout
accessibility. BTH-16 first adoption extracts the existing checkout
accessibility assertion body into a shared function; legacy entrypoint
retained, both clone suites exercise it in fresh contexts. Remaining
stateful suites need equivalence and isolation; no legacy workflow changed.


## Bounded same-SHA benchmark — draft #146
Two comparison jobs on separate hosted runners, sequential-first and parallel-first, each executes both pilot modes on the identical checked-out SHA and requires all nine phases to succeed. Each job has its own artifact name and explicit execution order. This is a two-pair order-balanced experiment, not proven cold-cache equivalence or full Foundation coverage. The temporary PR-number override was removed after the benchmark; normal mode remains parallel, and manual compare-reverse remains available. No legacy suite removal or cutover.

## Benchmark receipt and pilot-only acceptance (2026-12-05)
Run [47562915517](https://github.com/donardi-1997/bakata/actions/runs/47562915517), checkout merge SHA `44d520dcff88af01aeeeb4d1681dd75fc56016fc` (parents `aa0e3381`, `25f65ae`): all four reports complete, nine successful phases per run. Sequential-first 186 s vs parallel 100 s (46.24%); parallel-first 116 s vs sequential 164 s (29.27%). Wall elapsed excludes setup/cleanup. Two independent runners, two matched pairs only; no p50/p95, cold-cache guarantee or billed-minutes claim.

Merged #166 into this candidate; the standalone checkout assertion body matches the shared helper after normalizing its relative script path and blank lines, including the removed-error-relation regression. Runtime JS is byte-identical. Retain the legacy entrypoint and all Foundation jobs; no full-suite replacement, stateful migration or cutover is accepted. Owner requested code integration as an additive synthetic pilot. Full assertion equivalence for remaining suites and further measurement remain mandatory before cutover. New exact-head Foundation and ordinary parallel BTH CI required before merge.
