# Real catalog census — BIF-01 continuation

## Status

**IN PROGRESS. No additional real page requested.** The first three BIF-01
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

## Next one-shot authorization to request

After exact-SHA Full CI and immutable image validation, request explicit owner
approval for **one** new isolated window, pages **4–13 inclusive**, store `1`,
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
