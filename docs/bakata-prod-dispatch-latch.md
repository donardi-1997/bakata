# BCO-07 — Persistent production dispatch latch (offline candidate)

The host-side operations lock and BPR durable lease remain mandatory. A separate control-plane latch serializes requests across GitHub runners. Fixed key: observability/releases/production/dispatch-latch.json in the existing Control bucket. First creation requires IfNoneMatch "*"; later transitions require IfMatch on the last verified ETag. Every generation has a distinct nonce; validate schema, checksums, version and exact request hash. No expiry, delete, blind retry or automatic takeover. A 403 or generic 404 is not proof that the object is absent.

States: reserved -> send-intent -> command-recorded -> reconciliation-required. A current claim can cancel only before send-intent; a distinct request/run may then claim the next generation. Once intent exists, a lost response, crash, or ambiguous outcome stays blocked. There is deliberately no release-after-send path yet: implement independent command and runtime/rollback evidence admission before that transition. This candidate does not send commands or authorize deployment, and is not wired to API, workflow or portal. A repeated historical request beyond the last generation also requires durable per-request dispatch history before activation.

Before live use, provision an independently authorized dispatcher with one exact key and conditional-write enforcement, no delete or competing writers, no lifecycle removal of current latch, trusted time and fresh identity. Bootstrap the latch explicitly or establish authoritative absence (S3 may return 403 for absent keys without listing permission); do not broaden portal permissions to solve this. Configure SDK to avoid automatic write retries. Reconcile with C1 host lock, immutable request history and S3 receipt admission. A successful CAS is not a proof of host deployment.

Also align the direct rehearsal engine's preparation binding with the bare hexadecimal digest introduced by #598; external GitHub artifact pins retain sha256: prefix.

No AWS, PROD or TEST changes; no new resources or routes. Full CI and live negative-policy tests remain pending.

## BCO-11.1 — Immutable request custody and history

The dispatcher candidate now admits only an exact version of the intake object identified by independently trusted correlation, version ID and SHA-256. It verifies the canonical bytes, S3 checksum, encryption and reservation schema before any write. Each correlation gets a separate create-only history object at `observability/releases/production/dispatch-history/<cid>.json`, recording the exact claim and intake version. Write that object before the target CAS; if admission or target CAS is uncertain, do not retry that correlation. A CAS loser or crash between writes consumes the correlation deliberately. A new distinct request may claim a cancelled/free target, but no historical correlation can ever reacquire it. The target remains non-authorizing and there is no unlock after send intent. Tests cover two generations, lost admission response, exact-version mismatch and a competing writer.

Before any live use: establish trusted version/digest custody and verified operator approval independent of the blocked intake; provision a dispatcher role with GetObjectVersion on requests, create-only history writes and conditional CAS on the one latch key; enforce both history and latch restrictions in the bucket policy, prevent deletes and lifecycle expiry, validate effective permissions, and disable automatic SDK retries. The role and storage guards are NOT provisioned by this PR. No host adapter changes, no SSM calls, no execution authorization. Branch based on the last green main 155dc863; subsequent main a17395e has a failed Full CI and must be repaired and retested before integration.

Validation follow-up: main f30c9c7d passed Foundation checks after the unrelated regression. Merge that reviewed main into this branch without overwriting any concurrent paths. Restore the existing receipt transport's single-write assertions; only dispatch admission uses two separate conditional writes. The dedicated Control validation is mandatory in addition to Full CI; the earlier branch Full CI did not exercise the failing receipt test. Retest both on the new exact head before merging.

## BCO-13a/13b — Gen15 recovery contract and pre-send staging preflight (offline)

This section records two increments that are implemented and unit-tested offline but
are **not activated**. No AWS, IAM, SSM document, bucket policy or PROD host was
changed, and no PR was opened from the implementing branch.

### Failed-verified-no-effect closeout

The single create-only closeout slot `dispatch-closeout/<cid>.json` now admits a
second terminal outcome, `failed-verified-no-effect`, under its own closed schema
(`bakata-control-dispatch-closeout-failed-no-effect-v1`). It never carries receipt or
success fields; it pins the exact failed latch row by `VersionId`, ETag and row
SHA-256, the append-only dossier manifest by key/version/digest, two distinct human
identities with signatures, one exclusion epoch and the proven interval.
`execution_authorized` is always `false`. A reader that only knows the success
schema (`v1`) rejects it by schema; the new reader discriminates by schema and keeps
accepting success `v1` unchanged. Success and failure compete on the same key with
`If-None-Match: "*"` and can never coexist. The failure outcome is never projected
into `observability/releases/ledger.jsonl`; Gen14 remains the last verified deploy.

### Succession from a verified failed predecessor

`DispatchLatch.reserve` accepts a failure closeout only when all of the following
hold: the predecessor is still `command-recorded` with a known command; the
closeout's pinned latch `VersionId`, ETag and row digest equal the current row; the
new request has a different correlation id and a different run id; and the CAS
`If-Match` still wins the exact predecessor ETag. On success it creates
`generation+1` with a fresh CSPRNG nonce, `command_id=null` and `phase=reserved`.
The failed generation is preserved as a historical S3 version and its admission
history is never rewritten or reused. Two valid successors race on the same ETag;
the loser consumes its admission and never retries with the old pins.

### Append-only recovery dossier

`infra/ops-control/release_recovery.py` defines the create-only dossier under
`dispatch-closeout/recovery/<cid>/`: `claim.json`, chained numbered events
(`events/<ordinal>.json`, each binding the previous version and digest), SHA-256
addressed evidence envelopes (`evidence/<digest>.json`, Base64 plus length of the
original) and one canonical `manifest.json` linking key, version, digest, size,
source, identity, capture time, challenge and evaluation. Every write is
`If-None-Match: "*"` with verified checksum, VersionId and SSE; every read is
version-pinned. The pure `evaluate` decision is closed and fail-closed
(`release-verified-no-effect` only when every no-effect fact holds, otherwise a
fixed `recovery-*` reason); it has no clock, TTL or expiry input.

### Live staging preflight before any dispatch write

`scripts/bakata_ops_preflight.py` parses one canonical JSON line from the fixed
read-only SSM document `Bakata-Prod-Staging-Observe` (never
`AWS-RunShellScript`), compares it with the prepared plan and binding, and only
then permits intake/reserve/send. Zero, more than one, obstructed, unverified,
source/digest/aux divergence, `current` divergence, journal/marker/pointer/lock
blocking, policy or backup divergence and host identity mismatch all block before
the latch is consumed. The preflight digest and the closed observation are
admitted in the latch history as schema v2 (`bakata-control-dispatch-admission-v2`)
before the latch CAS; v1 history remains readable and old readers reject v2 by
schema. `scripts/bakata_ops_dispatch.py` runs the preflight inside
`dispatch-production` before any write and performs a bounded (180 s) post-send
follow: a failed, blocked or unobserved command makes the run red and the receipt
keeps `deployment_verified=false`. The dispatch receipt is v2
(`bakata-control-dispatch-receipt-v2`); the operator follow path accepts v1 and v2.

### Pending owner decisions and gaps (not decided here)

1. Automatic `command-recorded -> reconciliation-required` on a terminal command
   failure versus the recovery route: the code exposes `on_command_failure`
   (`record-only` default, `reconcile` opt-in) and does not choose.
2. Separate `BakataReleaseProductionObserver` role: proposed only
   (`infra/iam/bakata-prod-observer.proposed.json`), not created.
3. Host package window for `prod_staging_observe.py`: the document execs the
   installed module; without a package window it fails closed (STOP).
4. `RuntimeDigest` pin in `Bakata-Prod-Deploy` v3: not created; the residual TOCTOU
   window remains documented.
5. The full recovery coordinator (claim/fence/independent verification/approval/
   apply) and the IAM adapter remain for the next increment; this increment ships
   the persisted contracts, the closeout, the succession and their tests.

