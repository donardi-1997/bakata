# BCO-07 — Persistent production dispatch latch (offline candidate)

The host-side operations lock and BPR durable lease remain mandatory. A separate control-plane latch serializes requests across GitHub runners. Fixed key: observability/releases/production/dispatch-latch.json in the existing Control bucket. First creation requires IfNoneMatch "*"; later transitions require IfMatch on the last verified ETag. Every generation has a distinct nonce; validate schema, checksums, version and exact request hash. No expiry, delete, blind retry or automatic takeover. A 403 or generic 404 is not proof that the object is absent.

States: reserved -> send-intent -> command-recorded -> reconciliation-required. A current claim can cancel only before send-intent; a distinct request/run may then claim the next generation. Once intent exists, a lost response, crash, or ambiguous outcome stays blocked in this base contract: there is deliberately no generic release-after-send unlock here. The Gen15 recovery path added in BCO-13c (below) is a separate, evidence-gated exception — a verified-no-effect closeout plus a durable coordinator release — and it never authorizes a dispatch or send by itself. This candidate does not send commands or authorize deployment, and is not wired to API, workflow or portal. A repeated historical request beyond the last generation also requires durable per-request dispatch history before activation.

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
SHA-256, the append-only dossier manifest by key/version/digest, the exact
`release-verified-no-effect` decision and evidence digests, the terminal SSM
status/response code, two distinct human identities with attestations, one
exclusion epoch and the proven interval. `execution_authorized` is always `false`.
An *attestation* is a 64-hex binding to an external signature check: no
cryptographic key is pinned in this module, so the operator IAM/authentication
adapter must verify the signature before invoking it (declared gap, not a claim of
cryptographic verification). A reader that only knows the success schema (`v1`)
rejects it by schema; the new reader discriminates by schema and keeps accepting
success `v1` unchanged. Success and failure compete on the same key with
`If-None-Match: "*"` and can never coexist. The failure outcome is never projected
into `observability/releases/ledger.jsonl`; Gen14 remains the last verified deploy.

### Succession from a verified failed predecessor

`DispatchLatch.reserve` accepts a failure closeout only when all of the following
hold: the predecessor is still `command-recorded` or `reconciliation-required`
with a known command; the closeout's latch `VersionId`, ETag and row digest bind
the current row; the coordinator's verified successor grant is durable and
unblocked; the new request has a different correlation id and run id and a
preflight; and `If-Match` still wins the exact predecessor ETag. On success it creates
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
5. At the `713a165f` stage the full recovery coordinator and the IAM adapter
   remained for the next increment; BCO-13c below records the coordinator
   increment (offline, not activated). The IAM policies/roles and the real
   owner authentication remain external adapters.

## BCO-13c — Recovery coordinator and review hardening (offline)

This section records the coordinator increment plus the fixes for the
independent review of `713a165f`. Nothing is activated: no AWS, IAM, SSM, bucket
policy, PROD host or real latch was touched, no PR was opened and no secret or key
material exists in the repository.

### Coordinator

`infra/ops-control/release_recovery_coordinator.py` serializes one recovery case
over the append-only dossier of `release_recovery.py`:

`retained -> recovery-claimed -> recovery-fenced -> recovery-evidence-verified
-> released-after-verified-no-effect`, plus a separate delivery of the successor
`reserved(g+1)` through the one `DispatchLatch.reserve` CAS.

- The claim fixes `L15` by generation, command, `VersionId`, ETag and row SHA-256
  and the first exclusion epoch. A reassignment may commit `epoch+1` only on a
  fenced event carrying revocation and drain evidence; an older worker has no
  authority once the greater epoch is durable.
- Events use the closed v2 extension
  (`bakata-control-dispatch-recovery-event-v2`) with `epoch`, `grant` and
  nullable `manifest_sha256`/`approval_sha256`/`closeout_sha256`. v1 events stay
  readable. One create-only ordinal per event is chained to the last confirmed
  event by version and digest.
- A restart starts closed: state is rebuilt from the pinned claim plus the
  verified chain, and any missing/gap/unreadable link blocks. No TTL, no
  automatic takeover and no inference from a lost ACK.
- The only grant is `successor-reservation` in the released state, after the
  closeout is verified by version and digest. No state grants a dispatch or a
  send.
- The create-only CAS commits the failure closeout. The grant requires the
  separate durable release event, so a crash between those writes leaves the
  latch held. A rerun can complete that event once after an identical closeout.
  A later durable block leaves that closeout intact and revokes the grant.
- `scripts/bakata_ops_recovery.py` accepts authenticated, case-scoped clients
  from the external adapter. The standalone CLI stops before using credentials.
  Succession also requires the adapter's alert state and preflight result.
  Live activation requires the external fence to cover the grant check and latch
  CAS: S3 cannot condition the latch write on an event in a different object.

### Review fixes in this lane

- **B1:** the latch now admits the real `bakata_ops_preflight.compare()` envelope
  (`{"evidence", "preflight_sha256"}`) as well as the legacy
  `{"schema", "observation", "preflight_sha256"}`, with an integration test
  `compare -> validate_result -> DispatchLatch.reserve` (no patched
  `validate_result`, no fake durable).
- **A3:** the failure closeout requires the exact
  `release-verified-no-effect` decision over the same evidence digest, exact SSM
  `Failed/2`, and a pinned dossier manifest parsed and bound
  to the closeout correlation and epoch.
- **A4:** fields are named *attestations*; cryptographic signature verification
  is declared as an external gap (no keys pinned here).
- **A5:** `evaluate()` always rejects `switching`/`verifying`/
  `reconciliation-required` journals (even when equal to the baseline), rejects
  null policy digests and pins SSM document version `2` and plugin
  `installProdRelease`.
- **M4:** the pinned manifest is parsed, validated and crossed with the closeout
  correlation/epoch.
- **M5:** the proven interval must contain the latch row's `updated_at`.
- **M6:** the baseline carries its pre-send admission `VersionId`/SHA-256 and
  release/node; the coordinator re-reads that admission with
  `DispatchLatch.read_history` and checks the request, runtime target, journal
  and policy. Release requires the same evidence digest the verifier sealed.
- **M7:** evidence strings/collections are bounded and an oversized row is a
  block, never an exception.
- **M8:** `reconciliation-required` with a known command is recoverable under the
  same exact binding (claim and closeout), instead of being incompatible with
  the `reconcile` dispatch mode.
- **M13:** the claim revalidates the live latch after its create-only slot, and
  claim/manifest/approval/closeout share one epoch.
- Low: pinned dossier reads are restricted to the recovery prefix, and the
  first event must chain to the exact written claim version.

### Crash seam

The coordinator suite covers interruption at claim, the attestation event CAS
and closeout. After a crash at the attestation CAS, the same event is recovered
with no grant and no additional write. The ledger suite exercises the storage
crash matrix, including admission and latch CAS at succession.

## BCO-13d — Extraordinary Gen15 → Gen16 succession (offline, not activated)

When the pre-send baseline is decided irreconstructible, the same
create-only closeout slot admits a third terminal outcome,
`failed-insufficient-evidence` (schema
`bakata-control-dispatch-closeout-failed-insufficient-evidence-v1`):
`attempt_status=FAILED`, `evidence_status=INSUFFICIENT`,
`historical_no_effect=not-established`, `execution_authorized=false`, no
receipt/success fields and no proven historical interval. It never enters
the success ledger and by itself grants nothing. Readers discriminate by
schema; a success-only reader rejects it. The PNE outcome, its evaluator
and `_require_baseline` are unchanged: a current snapshot is never a
historical baseline and a v1 admission is never filled.

Succession is a separate typed, create-only grant,
`extraordinary-successor-reservation`, bound to one concrete Gen16 plan
(exact `L15` and `C15` by version/digest, cut and revalidation manifests,
epoch/challenge, window, single transport, new CID/nonce/run/attempt/
artifact and v2 admission). `reserve()` accepts it only for that exact
Gen15 `command-recorded` row, after a consumed attempt event and with
`If-Match` on the exact L15 ETag; Gen15 stays byte-for-byte readable by
its `VersionId`. The successor nonce is minted dispatcher-side with a
CSPRNG before dual signing and recorded as a dossier mint blob; the grant
rejects any nonce without that blob, and `reserve()` uses the signed
nonce rather than re-minting at CAS time. Owner and verifier approvals
are real Ed25519 records verified against public keys pinned outside the
dossier (distinct purposes per act and role), and the signing owner must
equal the claim authorization `owner_id` in both acts; opaque hex
attestations, one signer, or two signatures of one person/key fail
closed. See
`docs/bakata-gen16-extraordinary-succession.md` for the A1 coordination
contract, the fencing inventory (document only, not executed) and the
declared gaps. No AWS, SSM send, PROD host, latch CAS or Deny change was
executed by this increment.
