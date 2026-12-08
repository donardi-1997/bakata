# Real catalog census — BIF-01 continuation

## Status

**IN PROGRESS: 40 real unique products / four pages verified; next page 5.**
Owner approved deployment and one pages 4–13 window, at most ten new catalog
calls, conditional on CI/image validation. Recurrence remains unapproved.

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
remaining, never a fresh ten-call allowance. Its deployment needs Full CI for
the updated exact source before execution.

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

**Not COMPLETED:** additional capture, reconciliation/publication of that
window, approved recurring policy and operational recurrent updates remain
outstanding.
