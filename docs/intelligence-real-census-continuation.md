# Real catalog census — BIF-01 continuation

## Status

**AUTHORIZED RANGE RECONCILED: 130 real unique products / thirteen contiguous
pages verified; next page 14. Overall goal remains IN PROGRESS.**
Owner approved deployment and one pages 4–13 window, at most ten new catalog
calls, conditional on CI/image validation. Recurrence remains unapproved.

### Final result — 2026-12-08 UTC

| Indicator | Verified value |
|---|---:|
| Unique real census products | 130 |
| Contiguous completed pages | 13 |
| Next page | 14 |
| Additional calls under this authorization | 10 / 10 |
| Historical calls, including BIF-01 seed | 13 |
| New unique census products beyond BIF-01 | 100 |
| New / changed / unchanged panel identities in those 100 observations | 40 / 60 / 0 |
| New persisted observations | 100 (page 4: 10; pages 5–13: 90) |
| Duplicate IDs / provider errors | 0 / 0 |
| Capture-coordinator errors | 1, diagnosed and reconciled without recapture |
| Current visible catalog totals | 130 identities / 220 observations |
| Verified census identities in the actual admin renderer | 130, over three UI pages |
| Terminal supplier response observed | No |
| Coverage / supplier total certified | No / no |
| Recurrence / next update | Disabled / awaiting explicit policy and admitted adapter |

Full CI `47952727733` passed on exact handoff source
`2a718230882b5437d9f2076a89998d151943079d`, all six lanes plus `checks`.
Image contents did not change in the handoff-only commit; every worker/proxy
file hash was compared with the already-validated images before reuse.

SSM `4b8fad59-6004-4b4b-bc27-05752cd59e02` ran the handoff contracts and
explicitly sealed page 4 only after confirming archived evidence, permanent
stop, empty timed set, absent pilot resources and removed disposable credentials.
The successor was scoped to **5–13 / nine calls**, not another ten-call grant.
BIF-01's v1 ledger was never modified.

SSM `98d511b4-19ca-4726-b93d-bbeb132a70fd` succeeded: systemd invocation
`8a0fd3c5ee3c4bb1a47189f269e64859`, 142.774 seconds, 89.5 MiB peak,
zero swap peak. Pages 5 through 13 each archived ten rows before advancing;
inter-page captures were approximately 12–13 seconds apart. Watchdog
`reader-cfcf3fdd16374c38` was armed/read back before enablement. Reader finally
disabled and owned schedules removed after verified closure.

SSM `6ff13e1c-c7ba-4296-a664-33228c231e93` returned
`REAL_CENSUS_WINDOW_RECONCILED`: SQLite integrity, all three window manifests/
receipts, exact source chronology and cross-window IDs reconciled; all 130
MariaDB identities, observation times and digests matched the private source
projections, and all 130 rendered titles and identity links were present across
the existing three admin pages. Only the ninety not-yet-published observations
were inserted in that operation; neither BIF-01 nor page 4 persistence replayed.

Private retained evidence:

- `/var/lib/bakata-research/census-pages-5-13/bridge.sqlite`
- `verified-windows/window-1` through `window-3` (including explicit partial
  window closure), `visible-publication-receipt.json`, `census-checkpoint.json`,
  `window-history-comparison.json`
- `/var/lib/bakata-research/census-remainder-2a71823`: exact source manifest,
  source patch/package lineage, immutable image mapping, scoped boot receipt,
  and executed one-shot composition `capture_pages_5_13.py`, SHA-256
  `cf1d8a2febfb16803d84b67411d8b79774201d120d03dfefe0032c8a91bc4b15`.

The original BIF-01 archive and seed ledger are unchanged. Both later
permanent stops (`bk_stop_38f319213db57d5e` and
`bk_stop_587c92cb4b06beb7`), BIF-01 stop and original three barriers remain.
Both scoped recovery drop-ins remain on the existing required Docker stop.
No store/DB/Docker restart occurred: baseline IDs/start times and Docker PID/
invocation match, commerce healthy. No research containers/networks, DB password
or per-run PKI remain; timed set empty and ordinary deny restored. Final AWS
readback: profile false, anchor false, watchdog schedules `[]`.

SSM `7b896758-a9da-498f-94ea-dae0f8b73d52` independently compared all hundred
new observations with the immediately preceding stored observations: forty
new identities, sixty changed, zero unchanged. Sixty `display_stock` fields
changed to **unknown**, and one title differed. This is **not evidence of an
actual supplier inventory movement**; no stock was invented or aggregated.
All 130 current census stock values remain unknown. Reported base prices are
not certified costs. Previous observations remain intact.

CloudTrail readback for `00:12:00–00:28:00Z` independently found exactly ten
successful `GetSecretValue` events from the dedicated reader, exact pinned
version and `AWSCURRENT`: one at `00:12:53Z`, nine from `00:25:36Z` through
`00:27:18Z`. No operator identity substituted for the reader.

Next action is an explicitly approved recurrent authorization envelope and
admitted live coordinator adapter. The prepared timer is **not operational**
and must not be enabled merely because the manual range succeeded. There is
no authorization for page 14 in the consumed one-shot window.

### Page provenance for the additional authorized range

| Page | Rows | SHA-256 |
|---|---:|---|
| 4 | 10 | `c8c622a60369a1f4cf822d9f732f1cad7fefa1743925d81a8a964a029b0150fb` |
| 5 | 10 | `caf8ff8b928eb5c46ac6508b5e1d4929453075aefa238ef9ccec8e9aa81f3f85` |
| 6 | 10 | `cb5dd099fccc406896b39c990b11df4aaf4519607233cd98bc1866abf8b4dbee` |
| 7 | 10 | `e90280be19a8d10579092ba15474b25bb351db6494bc93df49a70ac779aeae3f` |
| 8 | 10 | `e222de81061c304375ab93995c833e6c60e24ebae4fe91620f7e253baf8278b4` |
| 9 | 10 | `e1ea3bfd6eaa6f219c5695b58769c7f6feeb6a8498e1dc9d95ffc882fc07bff8` |
| 10 | 10 | `a60425bca296c6a5507bbe6a4f4bbbfc7584c40e962c8cb99eaa68c7b2f00a4c` |
| 11 | 10 | `1ef6929f5ac00b102c371536eca0f1b9999bd11e02ceb5234f434231d436b335` |
| 12 | 10 | `55f226900946c111d9258d1c3fa3d91dfae13ebffe41dd00bc8c0091716f6c8b` |
| 13 | 10 | `fd910c1a33e168e1aab6e5082d72b074e395ad9ce125d5661a87d7f9773a5325` |

### Executed continuation and bounded recovery

- Full CI `47949763461` passed on exact source
  `25000301ea27bffb005f325ed488ef7d6e055ebf`, six lanes plus `checks`.
- SSM `3732a00a-102e-46fe-9203-d73ae19dec8f`: COPY-only, offline builds on the
  approved BIF-01 immutable worker/proxy bases; unchanged inherited runtime
  configuration, base layer prefix and exact Git file hashes verified.
  Worker `sha256:49e9ca9b37db4085dc4bd4ad787692f7464233355d6b9bae284d354434739ae8`;
  proxy `sha256:988d5854dc2b3a056123143431107e3766e199491b859d1595789b4c9eac602f`.
  No dependency download, supplier call, reader activation or commerce restart.
- SSM `9c7ecb3c-71ae-4dc8-8104-ad30f2d0ec29`: core reader tests and PHP legacy/
  ten-page gate/credential contracts passed against the retained exact source
  and isolated image. Zero supplier calls.
- SSM `69e6d388-a5c5-4dbe-855d-df5c8bc13d6c`: watchdog
  `reader-7807c206a2b348cb` armed/read back before enablement; independently
  supervised service stopped after 53.373 seconds. Page **4** was captured at
  `2026-12-08T00:12:55Z`, ten rows, SHA-256
  `c8c622a60369a1f4cf822d9f732f1cad7fefa1743925d81a8a964a029b0150fb`.
  Then a **local operator-composition error**, not a supplier error: a status
  check requested 200 archive candidates although that API caps a browse at
  100. Archiving had already committed. No page 5 reservation was made.
- SSM `64bda7b0-b421-47b9-a292-4bc43d3602f0`: independent read-only diagnosis
  confirmed exactly one archived reservation (page 4), next page 5, forty
  unique IDs, no uncertain request, disposable password/PKI absent, no pilot
  resources, original commercial IDs/start times unchanged and healthy.
- Reader profile/anchor disabled; own schedules removed. A local AWS wrapper
  wrongly parsed the empty successful DeleteSchedule response as JSON, leaving
  one redundant disable schedule; this was diagnosed and removed only after
  independent readback that both reader targets were disabled.
- SSM `d54a8871-b98b-4946-8d3d-9854c26055d0` explicitly revoked the consumed
  timed set; permanent stop retained. This closes rather than renews a lease.
- SSM `e7c7878b-af9d-4d0c-97d0-422ed5331580`: full contiguous census audit
  through page 4, all ten additional MariaDB identities/time/digests and
  rendered admin cards verified. The initial publication verification had
  already committed and rendered successfully before checking the not-yet-
  expired lease; **persist was not replayed**. Final check was read-only.
  Intelligence totals: 90 identities / 130 observations. Ten new **census**
  products, no repeat census IDs; not ten new panel identities.
- BIF-01 ledger and original archive remain unchanged. New archive/receipts:
  `/var/lib/bakata-research/census-pages-4-13`. Old three barriers, BIF-01's
  stop and new `bk_stop_38f319213db57d5e` retained. A separate scoped
  `20-census-pages-4-13.conf` adds recovery to the existing required Docker
  stop service, with daemon-reload only; no original unit/drop-in overwritten.

To finish the already-authorized range without replaying page 4, a partial
v2 ledger can now be **explicitly sealed by the operator only after teardown**.
This is not an automatic retry. It requires at least one archived page, no
saved/reserved/uncertain page, and immutable raw hash reconciliation. v1
BIF-01 cannot be sealed. The successor must start at the exact checkpoint and
cannot expand the sealed authorization ceiling. `closed.json` lets the existing
census auditor verify a truncated window and its remaining authorization;
it cannot conceal a later attempted reservation. The remaining envelope is
pages **5–13**, at most **nine** supplier calls: one consumed plus nine
remaining, never a fresh ten-call allowance. This handoff was subsequently
deployed after its exact-SHA Full CI gate, as recorded above.

### Original seed adoption

The first three BIF-01
pages have been adopted as a durable seed, without recapture or replay of their
consumed reservations. The supplier total and complete coverage remain unknown.

Production SSM `d8542295-c92d-4970-91c8-2f283effe5cb` succeeded:

```json
{
  "state": "REAL_CENSUS_SEED_ADOPTED",
  "unique_products": 30,
  "pages_completed": 3,
  "next_page": 4,
  "requests_observed": 3,
  "requests_new": 0,
  "duplicates": 0,
  "errors": 0,
  "intelligence_verified": 30,
  "coverage_verified": false,
  "recurrence_authorized": false
}
```

Private receipt:
`/var/lib/bakata-research/first-real-capture/census-checkpoint.json`,
SHA-256 `f86e24fd205c6ce099000277e6c3b86d8eb097a58480587235986711f3241848`.
The operation used only the already-approved retained reader/archive code and
standard-library file handling. It verified original ledger integrity, closed
state, page hashes, source metadata, increasing IDs/timestamps, every archived
observation and the Intelligence publication receipt. Original ledger/pages
were not modified. No new runtime module was installed.

Subsequent AWS readback confirmed the reader profile and trust anchor remain
disabled. New/updated products **in this operation**: 0/0, because this was an
evidence adoption, not another observation. BIF-01's batch had thirty unique
source IDs; twenty identities already existed in Intelligence and ten were new.
The historical panel totals (90 identities, 120 observations) are not a new
provider census or a current deletion/absence assessment.

## Minimal reader changes

- Reuse `PilotLedger`, `DockerPageLauncher`, `ReservationAdmission`, HTTP gate,
  credential provisioning, `BridgeArchive` and `dropify_census.audit`.
- Existing v1 ledgers retain their exact schema and three-page restriction.
  New expanded windows use v2 with an explicit `first` page. No migration,
  reset or editing of consumed BIF-01 state.
- Maximum ten pages per authorization, absolute page ceiling 2000 (not an
  authorized call budget), existing 30-minute authorization ceiling and
  ten-second minimum pause. Terminal responses stop immediately.
- A continuation requires a closed, fully archived predecessor with the same
  store/source binding, a new run identity and `first = predecessor.last + 1`.
  Reverify predecessor raw digests and chronology; carry its last source ID,
  capture timestamp and pause boundary into the new ledger.
- Bind the exact first/last scope in the container environment and verify it
  before starting the worker or delivering a credential. PHP checks both ends
  against the authoritative reservation. A new disposable DB provisions its
  credential only on the first authorized page, not necessarily page one.
- The live proxy admits at most ten sequential reserved pages; the generic
  relay still defaults to three attempts for existing fixture callers.
  One tunnel per attempt, no concurrency, redirects, alternate endpoints,
  credential fallback or automatic retry.
- The existing closure/watchdog, timed kernel lease, mTLS, host deny rules,
  permanent historical stops and commercial-health checks are not relaxed.
  Network lease remains at most 300 seconds. Source changes alone do not
  authorize rebuilding/deploying images or enabling a reader.

## Checkpoint/coordinator preparation (not deployed)

### Recurrent control adapter: offline validated, not operational

`research_reader_window.reader_window` now implements the control-plane
lifecycle using the existing autocensus lock and watchdog builder/readback:

- Same private store root serializes activation, execution and finally-disable.
- Approved root-only policy and dedicated control STS identity checked before
  mutation; reader/writer/operator identities explicitly rejected as controllers.
- Both independent disable schedules created/read back before enabling either
  reader target. Scope is pinned to the existing reader profile/anchor/role.
- Admission callback rechecks policy, time, identity state and both exact
  schedules before a page. Deadline remains 270 seconds.
- Callback closes/verifies the run's existing egress and teardown before
  finally disabling both targets. Partial enable and task failures still close.
  Ambiguous egress/disable retains watchdog schedules and raises, never retries.
- No credential chain, provider transport, secret read, CLI activation, timer
  installation or IAM provisioning is added. Explicit SDK clients only.

Eleven offline tests passed, including concurrent exclusion, partial arm/enable,
policy revocation, expiry, task exceptions, failed closure, and rejecting a prior
active window. This is **not** proof of a deployed recurrent worker.

Read-only AWS discovery found only `bakata-prod-dropi-catalog-reader` (disabled)
and `bakata-prod-dropi-credential-writer` (enabled) Roles Anywhere profiles.
`GetRole(BakataIntelligenceCatalogCensusController)` returned `NoSuchEntity`.
That role name is a proposed admission contract, not a provisioned identity.
The reader's inline policy is named `PinnedCurrentSecretReadOnly`; no reader
or writer permissions were expanded. No operator SSO credentials were placed
on the host.

Remaining integration requires an owner-approved, independently bootstrappable
restricted control identity and recurrent policy. Its reviewed permission
proposal must cover enable/disable/get of only the exact reader targets,
bounded own watchdog create/get/list/delete and passing only the existing
disable-only watchdog role; **no provider secret read or IAM policy mutation**.
Trust/bootstrap and least-privilege policy require separate review before
provisioning. Do not turn the disabled reader into its own always-on controller.

The timer's current `AF_UNIX`-only sandbox intentionally cannot call AWS.
Completing admission also requires a reviewed network/sandbox change and wiring
the control adapter to durable budget/checkpoint/receipt reconciliation and
the existing isolated runtime. The window adapter deliberately does not claim
to perform that still-pending integration. Timer remains uninstalled/disabled,
the CLI `tick` remains fail-closed, and no page 14 was requested.

`catalog_census_coordinator` reuses the existing durable local receipt store,
exclusive autocensus file lock, archive auditor and history field-comparison
function. Fixture-specific census/schedule/receipt APIs are **not** opened to
live input. The historical seed adapter is covered with synthetic tests;
the production seed receipt above was written separately using approved code.

The service/timer and `catalog-census-policy.example.json` are preparation,
not an operational recurring reader. They are not installed or enabled.
An absent/unapproved policy returns `awaiting-recurring-policy`; even an
approved policy cannot invoke the not-yet-admitted live adapter. `tick` reports
`blocked-reader-window-extension` until deployment admission/controller wiring
is completed. It must not be presented as working recurrence.

## Approved one-shot envelope (not recurrence)

Owner explicitly approved, conditional on exact-SHA Full CI and immutable image
validation, **one** new isolated logical window, pages **4–13 inclusive**, store `1`,
at most ten supplier catalog calls, minimum ten-second pause, no retries and no
supplier writes. Stop earlier for a valid terminal response, deadline, overlap,
rate limit, ambiguous response, persistence failure or guard/health failure.
The independently supervised execution keeps the prior 270-second cap and
at-most-300-second kernel lease; ten pages are an upper bound, not a guarantee
within that time. Bind a fresh watchdog before any reader enablement. Disable
profile/anchor in `finally`, close egress and clean only new run resources.
Keep all historical barriers and all consumed run manifests.

Before this can run, build and validate new immutable isolated worker/proxy
images from the reviewed source; never edit a running production container or
restart commerce. Reuse the BIF-01 operator composition with a fresh state root,
fresh network identities/PKI/lease/watchdog and v2 ledger bound to the seed.
The consumed BIF-01 launcher/state is not executable authorization.

After a window, reconcile all attempted reservations and archived pages,
audit the contiguous traversal from page one, publish only verified new
observations through the existing Intelligence path, read back identity/time/
digests, and record request budget, new/changed/unchanged observations,
duplicates/errors and next page. A saved/interrupted reservation is recovered
from its existing evidence; an uncertain request is never automatically
reissued or skipped. No absence/deletion claim from an incomplete traversal.

## Recurrent policy proposal — requires separate approval

Proposed initial envelope (not approved, not activated):

- One window every six hours, configurable within 6–24 hours.
- Up to ten calls per window, forty calls per UTC day, 280 total calls over
  at most seven days; stop at the earlier budget, expiry, terminal response or
  explicitly authorized page ceiling. These are maxima, not a claim that the
  full catalog fits.
- Persist a claim/budget reservation before side effects; account uncertain
  calls as consumed. A single store-wide lock covers manual and timer windows.
  Any interrupted active claim blocks later ticks pending reconciliation.
- Fresh bounded reader enablement and independent watchdog per window; never
  leave the profile/anchor permanently enabled. No catch-up burst or automatic
  retry. Check budget/expiry/due time independently of the timer pulse.
- A terminal traversal may close the observed census, not certify a global
  simultaneous snapshot or provider total. Starting a refresh round at page
  one requires a fresh round identity under the approved refresh policy;
  keep prior observations and comparison events.

Required approval must specify the one-shot deployment/window and, separately,
frequency, duration, daily/total request budgets, authorized page ceiling,
refresh-round behavior and an owner approval reference. No recurrence is
inferred from BIF-01 or the present continuation work.

## Validation evidence

- `python scripts/bci.py fast`: passed (77 BCI tests and static/Compose checks).
- WSL Linux reader/research tests: 316 executed, 21 skipped; includes
  ten sequential proxy admissions, loopback relay budget, predecessor
  continuity, cross-window overlap denial and no replay.
- Checkpoint adapter test: one passed; synthetic store-1 shape only, zero
  provider calls, receipt revalidation and corruption rejection.
- PHP egress, HTTP gate (legacy and pages 4–13), credential frame/provisioning
  and entry contracts passed locally; changed PHP files linted.
- Full CI for the proposed commit is a separate required deployment gate.

**Not COMPLETED:** the authorized pages 4–13 are captured, reconciled and
consultable, but approved recurring policy, admitted recurring live adapter
and operational recurrent updates remain outstanding. No complete supplier
coverage or total is claimed.
