# Offline MVP: pull-based Host Agent (phase 1, read-only + offline staging)

This directory is the **phase 1 MVP** of the Host Agent described in
`gen15-recovery-design/sol-host-agent-design.md` and
`consolidated-operational-architecture.md` §3. It is implemented and tested
**offline**: no AWS call, no IAM, no installation, no runtime switch and no
change to SSM, the latch, PROD or the 4 GB host is included here.

The pull protocol keeps Control authority, the dispatch latch, the fixed
installer and the host lock/marker/journal. It uses a pull-specific receipt and
closeout binding for that same Control evidence chain.

## What is implemented

| Contract | Module | Notes |
| --- | --- | --- |
| Closed operation envelope, slot states, pinned approval | `host_agent_envelope.py` | Strict canonical JSON, ≤ 8 KiB, no extra fields, no caller-chosen path/bucket/host/command. |
| Closed catalog v1 | `host_agent_catalog.py` | `observe` profiles plus `release.stage`/`release.install`; `backup.capture`, `backup.publish`, `bcs` and `scheduler-counts` are declared STOPs. |
| Fixed-key slot and approval readers, backoff/jitter | `host_agent_slot.py` | One key derived from the host id; no `ListBucket`; `403/404/checksum missing` are unavailability, never an empty slot. |
| Provisioned identity | `host_agent_identity.py` | `host_id` + `epoch` only from the root-owned registry. |
| Durable local custody | `host_agent_state.py` | Exclusive non-blocking guard, create-only entry mark with `fsync` of file and directory before the effect, monotonic `(epoch, sequence)` high-water, quarantine by version/hash. Plus the executor-side consumed-signal mark (`consumed-signal.json`, same atomic fsynced replace) naming the exact last signal identity a definitive poll consumed, so a re-fired path trigger for the same unchanged signal no-ops before any S3 session, and a create-only post-effect mark so receipt reconciliation can prove the effect already happened. Poller and executor keep private state roots; only `signal.json`/`consumed-signal.json` live in separate shared directories. |
| Create-only claim with verified CAS | `host_agent_claim.py` | One PUT attempt with `IfNoneMatch: "*"`; conflict/timeout/lost ACK transfer no authority. |
| Observe profiles | `host_agent_observe.py` | `host-health` reads the documents produced by `infra/prod4gb/bakata-prod-health`; `release-state` reuses `scripts/bakata_ops_ssm.build_observe_script()`; `backup-status` reuses `scripts/backup_status.status()`. |
| Offline `release.stage` | `host_agent_stage.py` | One pinned artifact read by `VersionId`, bounded/validated ZIP, quota, derived manifest, root-custodied policy/executor package, verified predecessor, and promotion under the shared operations lock with journal/activation/fresh-backup gates pinned in the accreditation. Exactly one immutable release. No switch, no WordPress start, no CID consumption, no latch. |
| Offline `release.install` | `host_agent_install.py` | Consumes a staged release: reads the deploy binding (read-only) for the releases root and coordination paths, re-verifies release/predecessor/journal/activation/fresh backup under the shared operations lock, requires an absent installation marker, consumes the correlation id once (create-only local custody), CASes the Control dispatch-latch successor with `If-Match` of the exact predecessor ETag (never an unconditional write), then invokes only `/usr/local/sbin/baketa-prod-release <sha> <correlation_id>` with a fixed argv list and no shell. The installer itself owns the pointer switch, marker and journal transaction; the Host Agent verifies its closed stdout receipt, the succeeded journal and the switched current pointer before sealing an accreditation. No SSM client exists on this path. |
| Host rollback execution (offline) | `host_agent_rollback.py` | Executes the Host half of a pull rollback release under the shared operations lock: finishes `switching`/`verifying` through `bakata_prod_release_executor.recover`, performs the documented manual cleanup of `reconciliation-required` (verified previous release, pointer move only when it points at the journal's target, terminal journal rewrite), or attests a terminal `succeeded`/`rolled-back` journal. It emits the exact `bakata-control-pull-host-recovery-evidence-v1` row Control signs into the rollback release, and never invokes the installer, consumes a correlation id or reads/writes the dispatch latch. CLI: `rollback-release --correlation-id --operation-id --observer` (local only). |
| Create-only receipt, no SSM fields | `host_agent_receipt.py` | `succeeded`/`blocked`/`failed`, `deployment_verified=false`, `execution_authorized=false`; stage receipts carry the accredited release name/digest. Mirrors the transport discipline of `infra/ops-control/release_receipt_transport.py` because the v1 receipt is SSM-bound. |
| Single-use runtime | `host_agent_runtime.py` | Re-reads the current slot under the guard, checks clock/window/epoch/sequence, obtains the per-operation narrowed client (fail-closed when unavailable), reads the approval pin, claims, marks the entry, executes once, seals the receipt. |
| Signal-only poller | `host_agent_poll_signal.py` + CLI `poll-signal` | Poller session reads only the exact slot; writes local `signal.json` (identifiers/hashes only, no parameters) on the first sight of a `ready` version and **re-arms the same identity** (rewrite, with backoff) on later cycles while the consumed-signal confirmation does not name it — covering a signal pre-existing at `.path` arm time, one arriving during a running oneshot, and recoverable executor failures — plus durable `poller-signal.json` last-seen/last-signaled custody (0600, file+dir fsync). Invalid/unavailable slot ⇒ local `blocked`, zero S3 writes, no claim/receipt/execution. `--cycles` (default: until stopped) / `--interval` (default 120 s ±15 s) mirror `poll`; blocked and re-armed cycles back off. Implemented offline; live accreditation (runbook gate A-2, collected via the `.path` in the A-12 window) still pending. |
| Own credential helper | `host_agent_credentials.py` | The broker runs the fixed Roles Anywhere helper with an exclusive root-owned descriptor. Service SDK sessions consume only the verified narrowed credential pair explicitly; they do not read the base signer credentials. The older per-service helper is a fenced manual/test path. |
| SSM usage meter (offline harness) | `host_agent_ssm_meter.py` | Counts routine `SendCommand` in 7/30-day windows from already-exported CloudTrail/Cost Explorer fixtures/files; baseline ~8006/30 d, USD 16.214/30 d. Post-migration live measurement is a gate after the authorized install, not claimed here. |
| CLI | `host_agent_cli.py` | `poll`, `run`, `poll-signal`, `status`; no SSM client and no role assumption on the poller path. On the executor path the base client serves only exact slot reads; after the slot read the runtime obtains the per-operation narrowed client from the session-policy factory (default: lazy boto3 STS provider imposing the exact policy; fail-closed `blocked/session-policy-unavailable` when the provider cannot impose it, never a silent fallback to the wider base client). In provisioned broker mode (`bakata-host-agent-broker-client-v1`) the CLI asks the root STS broker, validates the broker-written 0600 pair with strict custody/generation/expiry and builds every boto3 session from that terna explicitly; the per-operation session-policy factory binds delivery pins and requests `operation` from the broker (no STS client construction). Legacy manual `poll` without config requires explicit `--legacy-manual` outside approved units (BROKER-D14/D-17 pending Sol MAX). When `BAKATA_HOST_AGENT_CREDENTIALS_CONFIG` is provisioned, the CLI ensures the credential helper before building the S3 client (and renews it per cycle in both `poll-signal` and continuous `run`, rebuilding the base slot client on rotation) and builds every session from the validated helper terna explicitly. `status` does not require `--registry` by design: it reads only local high-water and uses neither the registry nor AWS. `--no-stage` wires no stage executor (unprivileged units); `--stage-only` executes only `release.stage` and skips every other type without claiming, quarantining or marking it; `--install-only` is the same filter for `release.install` (root units; `--deploy-binding` points at the read-only binding). `poll` (the unit the `.path` activates) gates on the consumed-signal mark before building any client/session/Agent (`skipped/signal-already-consumed`), records the mark only after a definitive outcome, and with no signal file keeps the pre-existing manual-poll contract; a consuming poll still re-reads/re-validates the slot from S3 -- the signal is never authority. Recoverable outcomes (future `not_before`, slot/approval/receipt transport timeouts, ambiguous claim/receipt ACKs) stay pending without receipt or consumable quarantine; an own entry mark reconciles the existing/entry receipt without re-claiming or re-executing, keeping `executed=True` when the effect mark proves the effect ran. |
| systemd template (not installed) | `systemd/bakata-host-agent@.service` | Unprivileged user, hardened unit; `%i` selects an optional environment file. Observe/poller only (`--no-stage`): `/srv/bakata` is read-only here. |
| systemd staging proposal (not installed) | `systemd/bakata-host-agent-stage@.service` | Separate privileged (root) unit running `--stage-only`: `release.stage` only (other types skipped unclaimed), root custody, shared operations lock, writable releases/state paths, read-only production journal. Proposal only; nothing is installed by this increment. |
| systemd pull installer proposal (not installed) | `systemd/bakata-host-agent-install@.service` | Operator-started root oneshot, `poll --install-only`. Shares the delivery guard/high-water with the executor and the root broker peer/cache with stage. The unprivileged `--no-stage` workers skip valid install deliveries without changing shared delivery state. |
| IAM identity proposals (not applied) | `infra/iam/bakata-host-agent-identity.proposed.json` + [`bakata-host-agent-broker.proposed.json`](bakata-host-agent-broker.proposed.json) | The existing proposal supplies the poller/executor policy maxima. The broker proposal (`activation:false`) adds the proposed `BakataHostAgentBroker` emission role and restricts destination trusts to that exact principal. |
| Root host-local STS broker (implemented offline; live NO-GO) | `host_agent_sts_broker.py`, `host_agent_broker_client.py`, `systemd/bakata-host-agent-sts-broker.{socket,service}` | Exact local UID/GID/operation allowlist, independent slot re-read, 900 s STS session with the exact derived `Policy`, and generation-bound 0600 credential pairs. No provisioned fallback. Ambiguous emissions remain blocked durably until reconciliation; the local clock alone cannot release them. |
| Per-operation executor session policy (implemented offline) | `host_agent_session_policy.py` | Builds and validates the exact session policy for the operation read from the slot: exact slot read, approval/artifact only by their pinned keys, exact `claims/<operation_id>.json`/`receipts/<operation_id>.json` create-only (`If-None-Match: *`, AES256), no `List`/`Delete`/wildcards/other hosts; proved a subset of the proposed executor identity policy (no new `Allow`). The runtime asks the injected provider for the narrowed client after the slot read and blocks `session-policy-unavailable` without claiming or executing when the provider cannot impose it. Live Roles Anywhere/STS enforcement remains an accreditation gate. |
| Split unit templates (not installed) | `systemd/bakata-host-agent-poller@.service`, `systemd/bakata-host-agent-executor@.service`, `systemd/bakata-host-agent-signal@.path`, `systemd/bakata-host-agent-stage@.service` | Poller (`bakata-poller`) is signal-only (`poll-signal` implemented offline; live accreditation A-2 pending, collected via the `.path` in the A-12 window); executor (`bakata-executor`) is on-demand `oneshot`, each with private state/config/key/cache and only the signal/confirmation files shared. The `.path` template (implemented offline, **not installed**) watches `PathChanged=/var/lib/bakata/host-agent-signal/signal.json` with no `AccuracySec` directive (systemd 255 ignores that key in `[Path]`; the poller alone marks the 120 s ±15 s cadence, not the `.path`) and fixed `Unit=bakata-host-agent-executor@%i.service` (`WantedBy=multi-user.target`): no shell, no payload parsing, local signal never authority, root stage unit never activated by this path. The executor never deletes `signal.json` (that would re-fire itself); the poller re-arms the same identity until the consumed confirmation arrives, and the consumed-signal mark + high-water/claim/quarantine make a consumed same-signal re-fire a no-op. Stage runs as root with its own `credentials-stage.json` and root cache, outside agent-writable state. |
| Install + accreditation runbook | `docs/host-agent-operations-runbook.md` | Reproducible sandbox install, rollback, and measurable PASS/FAIL accreditation incl. SSO/SSM-disabled test. |
| Ed25519 owner approval | `host_agent_owner_approval.py`, `host_agent_ed25519.py` | A pinned S3 approval must bind a valid owner signature under an independently provisioned key before a new claim. See the candidate contract and D-E1…D-E7 below. |

## S3 layout (Control bucket, derived only from the registry)

```
observability/host-agent/<host-id>/slot.json
observability/host-agent/<host-id>/approvals/<operation_id>.json
observability/host-agent/<host-id>/claims/<operation_id>.json
observability/host-agent/<host-id>/receipts/<operation_id>.json
observability/host-agent/<host-id>/artifacts/<composite-digest>.zip
```

The bucket, account, region and key templates are constants in
`host_agent_slot.py` (they must match `scripts/bakata_ops_targets.py`; a test
enforces it). Nothing in the payload can change them.

## `release.stage` parameters (closed)

Exactly the Sol §3 pins, no path, bucket, host, command or URL:

```
sha                     40-hex source commit (must equal manifest.source_commit)
ci_run_id, ci_run_attempt                 positive integers
bpr_run_id, bpr_run_attempt,
bpr_artifact_id                           positive integers
bpr_artifact_digest      64-hex (manifest.bpr_artifact_sha256)
composite_digest        64-hex (artifact object SHA-256)
composite_version       opaque S3 VersionId of that object
composite_bytes         positive integer size of that object
manifest_digest         64-hex (SHA-256 of runtime-manifest.json)
migration_policy_digest 64-hex (exact bytes of the custodied policy)
executor_package_digest 64-hex (exact bytes of the package manifest)
correlation_id          64-hex reference to the future release (not consumed)
operation_id            64-hex, equal to the envelope operation id
```

`release.install` admits exactly the same closed bag and nothing else (no
path, bucket, host, command, executable or URL): it consumes the release that
was staged under those pins. Its correlation id is recorded once in local
create-only custody and its dispatch-latch successor is CASed before the
fixed installer runs; a lost CAS burns the correlation on purpose.

`host_agent_stage.py` enforces 64 MiB compressed / 256 MiB expanded / 4096
files / 10 minutes (checked during extraction and tree verification) / at
least 2 GiB free; rejects symlinks, traversal, duplicates, encrypted or
bzip2/lzma members, non-allowlisted names and quota overflow (including a
member whose declared size understates its expanded bytes); re-derives the
manifest from the extracted bytes; requires the custodied
`bakata-migration-policy-v1` policy pinned to that manifest digest and the
custodied executor package digest; verifies the predecessor runtime; and
promotes at most one `/srv/bakata/releases/<sha>-<manifest-digest>` by rename.
Zero or more than one candidate release for the SHA blocks.

Custody and promotion gating (M1/M2):

- Custodied documents are **root-only** in production: file and parent owned
  by uid 0, file mode `0400`/`0600`, single link, parent without
  group/other write bits. Provision the policy directory
  `/etc/bakata/host-agent/policy` `root:root 0700` under the `root:root`
  `0751` `/etc/bakata/host-agent` (traverse-only parent; one file per release digest, files
  `root` `0400`/`0600`) — never under the agent-writable state directory,
  whose owner could replace the custody — and the executor package root-owned
  `0400`/`0600` under a root-owned directory. The unprivileged poller unit
  can never satisfy this custody (`--no-stage` there), so staging belongs in
  the separate privileged unit proposed in
  `systemd/bakata-host-agent-stage@.service` (`--stage-only`; not installed).
  Offline tests inject the fixture owner uid instead of
  root; no CLI flag or operation field can downgrade the production default.
- Promotion, the operations snapshot and accreditation run under the shared
  production operations lock (`bakata_prod_release_executor.operations_lock`
  on `/run/lock/bakata-candidate-ops.lock`, injectable in tests). Inside the
  lock staging re-verifies the predecessor, refuses a blocking journal
  (`journal_block`), records the activation marker state
  (`activation_state`: `active`/`pending` are both pinnable; anything else
  blocks) and requires a fresh verified backup (`verify_backup` on the
  newest `/var/backups/bakata-prod-candidate/backup-*` directory). Stale
  `.incoming-host-*` leftovers from an interrupted run are removed under
  the lock; promoted releases are never deleted by staging.
- The accreditation pins that snapshot (`operations`): lock path and held
  state, journal path/state, activation path/state, backup directory and
  its database/WordPress digests, and the releases root. A staging
  accreditation whose lock/journal/activation/backup snapshot no longer
  matches must not be treated as current by the installer.
- Executor package destinations must be normalized absolute POSIX paths
  strictly under `install_root`, with modes limited to `0644`/`0755`.

## Operation envelope (closed)

Exactly these fields, canonical JSON, ≤ 8192 bytes:

```json
{
  "approval": {"sha256": "<64 hex>", "version_id": "<opaque S3 VersionId>"},
  "claim_before": "2026-12-16T12:15:00+00:00",
  "host_epoch": 1,
  "host_id": "bakata-prod-4gb",
  "nonce": "<64 hex>",
  "not_before": "2026-12-16T12:00:00+00:00",
  "operation_id": "<64 hex>",
  "parameters": {"profile": "host-health"},
  "parameters_sha256": "<64 hex>",
  "schema": "bakata-host-agent-operation-v1",
  "sequence": 1,
  "type": "observe"
}
```

The approval object is read at the pinned `version_id` and must hash to the
pinned `sha256`. Every new claim also requires the signed owner approval
described below. A v1 approval by itself cannot authorize a new claim.

Idle/suspended slots use `bakata-host-agent-slot-v1` with exactly
`schema, state, host_id, host_epoch, sequence, updated_at`.

## Consumption invariants

- One visible slot per host; one claim per `operation_id`.
- Only a caller that verified its own CAS response records claim custody.
- The entry mark is created with `O_EXCL`, fsynced file **and** directory,
  under the local guard, before the observe effect.
- A restart loses cache, not consumption: an existing mark never executes
  again; it can only seal an honest `blocked` receipt (or reconcile).
- A `(host_epoch, sequence)` high-water mark rejects replays and regressions.
- Automatic trigger: systemd's `.path` unit starts the executor only when
  the shared `signal.json` changes; the poller re-arms the same identity
  (rewrite with backoff) while unconsumed, covering pre-existing-at-arm
  signals, arrivals during a running oneshot and recoverable executor
  failures. The executor never deletes/touches that file (a change would
  re-fire the path), records `consumed-signal.json` after a definitive
  outcome, and a consumed same-signal re-fire is a pre-session
  `signal-already-consumed` no-op; recoverable outcomes stay pending. The
  signal is a wake-up only: the executor re-reads and re-validates the
  slot/approval from S3 itself.
- Root↔executor shared state: the executor state directory and its
  pre-created `lock` file are provisioned to `bakata-executor` (runbook
  §2.3; the poller's state stays private to `bakata-poller`); in root mode only,
  `LocalState` chowns every created/replaced object (high-water, claims,
  consumed, quarantine, lock, directories) to that provisioned owner — no
  CLI flag exists for it and root policy custody is unchanged. Unreadable
  high-water or an unopenable lock maps to `blocked/local-state-invalid`,
  never a raw `EACCES` escaping `process()`.
- Invalid, foreign, stale or corrupt objects are quarantined by
  version/hash with an enumerated reason; they are not moved, deleted or
  reparsed on every poll.

## Declared but NOT implemented (STOP)

- `backup.publish`, `backup.capture`: need the dedicated backup-publisher
  session and the approved retention/restore policy.
- `observe` profiles `bcs`, `scheduler-counts`: need the validated local
  aggregate to replace `collect_bcs.py`'s SSM reads.

The runtime refuses all of them with `operation-declared-not-implemented`;
the envelope parser accepts them only as declared catalog entries.

## Pull install: IAM and operations runbook addendum (offline)

1. **Admit exactly one transport.** Before writing `send-intent`, Control
   records `transport=host-pull` in the canonical reservation whose digest is
   stored in `request_sha256`. The SSM dispatch path must refuse that
   reservation. Never publish a pull install for an SSM reservation or use
   SSM as a fallback for a pull timeout. Latch v1 `send-intent` alone cannot
   prove that another client did not send an SSM command. The owner signs
   the reservation digest, latch generation and nonce; the Host requires
   those pins, the correlation ID, `send-intent` and `command_id: null`.
2. **Broker and IAM.** Only the existing root `stage` peer may request the
   broker's `operation` for `release.install`. The broker independently
   matches the current slot and approval pins and issues a 900-second
   `release-install-latch` tagged session. Its policy covers the exact
   install delivery's slot/approval/claim/receipt and the single current
   latch key. The latch grant is `GetObject` plus `PutObject` with AES256
   and present, non-wildcard `If-Match`; the Host supplies the exact
   predecessor ETag and validates the new version/checksum. S3 conditions
   cannot validate the JSON phase or CID; the Host enforces those against
   the signed approval before using the grant. No version reads or
   create/delete/list permission on the latch are needed.
3. **Provision only with owner authorization.** The
   `install_latch_inline_policy` addendum in the broker proposal is for the
   broker-only `BakataHostAgentExecutor` role. Its latch statements require
   the broker's fixed host, root-service and install-purpose tags. The
   existing runbook §2 prohibition on latch access still applies to the
   slot-reader, observer and stage sessions, and to the legacy Host Agent
   policies validated by `infra/ops-control/release_recovery_iam.py`.
   The broker base role receives no latch permission. Before enabling this
   addendum, verify effective identity, bucket-policy and trust boundaries,
   including refusal of unconditional/wildcard writes and access by every
   other session. Do not attach the addendum to a role with the legacy
   direct Roles Anywhere trust.
4. **Run the proposed one-shot only for the admitted pull delivery.**
   Before any new claim, the unit verifies the staged release, both
   custodied digest pins (`migration_policy_digest`, `executor_package_digest`)
   and the fixed root-custodied executable, alongside the existing
   operations gates. These checks repeat before CID consumption and CAS.
   The Host transitions `send-intent` to `reconciliation-required` with
   `command_id: null`, then runs the fixed wrapper with no SSM context.
   Check the durable receipt and latch; the unit exit code is not proof of
   a completed release. An install that outlasts its session may leave a
   durable host result without a remote receipt. After an ambiguous
   claim/CAS/installer/receipt result, reconcile under the same generation.
   Never re-run the installer or reset the latch from the Host.

### Control pull closeout contract

Use a distinct `bakata-control-pull-dispatch-closeout-v1` schema at the same
create-only `observability/releases/production/dispatch-closeout/<cid>.json`
key as existing Control terminal outcomes. Its closed fields are `schema`,
`transport` (`host-pull`), `correlation_id`, `generation`, `operation_id`,
`latch_version_id`, `latch_etag`, `latch_sha256`, `receipt_version`,
`receipt_sha256`, `outcome` (`succeeded-verified`), `closed_at`, and
`execution_authorized` (`false`). The latch pins name the exact
`reconciliation-required` successor; `receipt_sha256` is the hash of the
raw version-pinned Host Agent receipt at `receipts/<operation_id>.json`.

Control verifies both the predecessor and successor latch versions against the
admitted pull reservation and the install accreditation. The current latch
must still be that successor. Control independently verifies the durable
slot/approval/claim bindings and a `succeeded` Host Agent install receipt
whose CID, generation, operation and version/ETag pairs match those pins.
Existing ledger and deployment verification requirements still apply.
Control alone creates the terminal record with `If-None-Match: *`. No SSM
`command_id`, managed node or document fields are synthesized. Failure or
insufficient evidence leaves the generation in reconciliation.

This is a contract for the Control consumer, which must be implemented and
verified before live pull. The existing SSM closeout reader/validator does
not accept this schema and remains unchanged. Control must recognize the new
terminal schema before releasing a pull generation for succession.

## Tests

```
python -m unittest discover -s scripts -p "test_bci_host_agent*.py" -v
python scripts/bci.py fast
```

POSIX-only behaviour (real `flock`, real directory `fsync`) is skipped on
Windows with an explicit reason; the surrounding logic is tested with
injected lock/durability doubles on every platform. Production is Linux.

## Open gaps (not resolved by this increment)

1. **Real IAM/identity**: an own-identity proposal now exists
   (`infra/iam/bakata-host-agent-identity.proposed.json`: separate poller
   with exact-slot `GetObject` only and executor with short-lived,
   per-operation claim/receipt access, both trusting only their own PKI,
   not the SSM-agent session). It is **not created or applied**: roles,
   anchor/profiles, certificates and bucket Deny guards still require
   owner authorization and live readback; the credential helper code is
   implemented offline, but its real signer binary and per-role PKI
   provisioning are not. Per-operation session narrowing is likewise
   implemented offline (`host_agent_session_policy.py`, fail-closed runtime
   hook, fake STS/boto3 providers recording the requested policy in tests);
   effective enforcement by the live Roles Anywhere/STS provider still
   requires the signer/broker trust and live accreditation (A-2/A-5/A-12).
2. **Installation**: a reproducible procedure and split unit templates now
   exist (`docs/host-agent-operations-runbook.md` §2), but nothing is
   installed. The signal-only poller mode (`poll-signal`) and the Roles
   Anywhere credential helper are now implemented offline (with fake-signer
   and SSM-disabled sandbox tests); the automatic local executor trigger
   (`.path` unit + consumed-signal gate) is implemented offline, and what
   remains is A3's real signer binary/PKI provisioning and live sandbox
   accreditation of that trigger (install/`systemd-analyze verify`/enable,
   real systemd permissions; gates A-2/A-12) under authorization. Nothing
   is installed.
3. **Document pin**: `Bakata-Prod-Deploy` version/hash pinning stays with the
   SSM emergency path; this MVP adds no SSM dependency.
4. **Host read**: the read-only host inventory (services, mounts, journal) is
   exercised through injected runners in tests; no readback on the real host
   was performed.
5. **Slot writer**: the dispatcher-side projection (`ready`/`idle`/`suspended`
   CAS, approval publication) is out of scope; this MVP only reads.
6. **Authenticated owner publisher**: the Host Agent verifies a signed
   approval before the claim. The Control-side publisher, key ceremony and
   binding of the registered owner key to the authenticated subject still
   require approval and coordination.

## Offline identity and owner-approval acceptance

### Broker and live PKI

The minimum safe candidate reuses `feat/host-agent-sts-broker` at `7b71a1b3`.
Adding `sts:AssumeRole` to a service's own signer would let that service skip
the application-supplied `Policy` and request the destination role directly.
The broker holds the emitter credentials and constructs the exact policy
itself. The socket peer may supply only delivery pins; the broker derives
policy after re-reading the pinned slot, and the destination IAM trusts must
accept only the broker. The existing bucket Deny guards are still required.

| Decisions | Offline evidence | Remaining decision or evidence |
| --- | --- | --- |
| D-1–D-3, D-15 | Host-local Unix socket and exact UID/GID/service allowlist; root/stage are inside the trusted boundary. Units declare the capability set. | Owner accepts that boundary and privilege model; sandbox verifies effective capabilities and isolation (AC-20–AC-23). |
| D-4, D-13, D-17 | Only the existing proposed broker role/CN/profile contract; exclusive root signer descriptor, base terna in memory, no legacy path on a provisioned host. | Owner approves the existing broker proposal, ARN source/custody and migration order; AWS readbacks establish actual anchor/profile and only-broker trusts. |
| D-5 | The candidate has no optional `ExternalId` or permissions boundary. Trust and the exact policy do the narrowing. | Owner ratifies the IAM design before creating or changing resources. |
| D-6–D-8, D-10, D-14, D-18 | Closed request matrix, slot pin re-read, no policy from the caller, separate purpose-bound pairs, metadata-only reply, legacy guard and time/epoch barriers. Covered offline. | Confirm the candidate config and units on the authorized host. |
| D-9, D-11 | Durable single-flight ledger, bounded requests, no reissue of `pending`/`uncertain` on time alone. | Owner decides capacity, retention/compaction, reconciliation and operational rate/budget thresholds. No automatic release is provided. |
| D-12 | Inherited `SourceIdentity`; broker sends no override. Exact destination principal and origin condition only on the Roles Anywhere trust. | AWS readback and CloudTrail must prove the behavior in the authorized sandbox. |
| D-16 | Offline captures prove requests and policy shape, not AWS enforcement. | AC-30–AC-32 and A-0/A-2/A-5/A-11/A-12 require the authorized AWS/host window. |

Required human actions, in order:

1. Approve the exact integrated SHA after Full CI and authorize a disposable
   sandbox, scoped operator, window and rollback. Resolve the outstanding
   broker decisions above before using the broker variant of the signer
   accreditation and operations runbooks.
2. Authorize the Host Agent CA ceremony and the dedicated broker leaf
   specified by the existing broker proposal. Record CA/leaf fingerprints,
   exact CN, serial, validity and CRL/disable decision. Keep the CA private
   key offline and the broker leaf key on the host under root custody.
3. Authorize creation of the disabled anchor/profile, exact issuer IAM and
   both destination trust replacements; obtain the AWS readbacks and verify
   the approved bucket Deny guards before enabling the profile. Verify the
   actual anchor/profile ARNs out of band. Do not use the per-service
   Roles Anywhere profiles as alternate issuers for broker destinations.
4. Authorize the official helper build/platform, version and vendor SHA-256.
   Verify the installed helper `root:root 0755` and PKI custody. Copy
   [`broker-base-signer.template.json`](broker-base-signer.template.json)
   to the broker config's `base_signer_config` path outside Git as
   `root:root 0600`, populating only the two ARN placeholders from the
   approved readbacks. The template itself fails before PKI/helper access.
   Authorize installation of the broker/socket and per-service broker-client
   configs, with the provisioned marker and root-managed directories.
5. Enable only within the approved window. Record STS/IAM/S3 policy
   intersection, request and CloudTrail attribution, negative IAM/guard
   cases, effective local units/custody and the A-12 SSM-disabled flow.
   Reconcile any uncertain issuance before any retry. Execute the approved
   sandbox rollback/disable procedure and retain the evidence outside Git.

### Owner approval candidate (D-E1, D-E5)

Every fresh claim for an implemented operation requires this closed canonical
JSON wrapper (at most 8 KiB): `schema` = `bakata-host-agent-signed-approval-v1`,
`approval` = the existing `bakata-host-agent-approval-v1` document, and
`owner_act` = `bakata-host-agent-act-v1` with `purpose` = `owner-authorization`.
Existing receipts can reconcile a delivery without claiming or executing again.

The signed payload contains the exact operation id/type/parameters hash,
host/epoch/sequence/window, nonce, `destination` = the fixed `s3://bucket/key`
of the approval, and `approval_sha256` = SHA-256 of the canonical inner
approval, including `owner_sub` and `approved_at`. The act's `signed_at`
equals the approval time in UTC Unix seconds. The v1 message uses the existing
`bakata-ed25519-v1|<purpose>|<sha256hex>` domain with the digest covering the
canonical projection `{schema, signed_at, sequence, payload}`: key validity
and replay rely on authenticated time and sequence. The publisher must use
this projection rather than the payload-only signing prototype.

Provision the current canonical `bakata-host-agent-ed25519-registry-v1`
out of band as `/etc/bakata/host-agent/owner-keys.json`, root-owned and
readable by executor/stage, with root-owned non-writable ancestors. Provision
`cryptography` for the units' Python interpreter. The verifier reads the
registry afresh for each approval. A revoked key cannot authorize a fresh
claim even if the signature predates revocation, provided the current registry
is provisioned. Runtime enforcement of an independently retained anchor and
registry timestamp floor is pending; restoring an older registry is not
covered by the operation high-water and create-only claim replay barriers.

The owner/A1 must ratify scope and format (D-E1/D-E5), register the
authenticated owner/delegate and custody/recovery method (D-E2), and decide
verifier and host signing custody/scope (D-E3/D-E4). They must approve the
registry publication/rotation/revocation channel and historical policy
(D-E6); stop/drain in-flight claims before emergency trust replacement.
Roles Anywhere certificates authenticate AWS sessions and are separate from
Ed25519 keys and ceremonies (D-E7). For the current latch v1, a signed
`release.install` payload must also carry `install.latch_generation` and
`install.latch_nonce` from the latch, and `install.reserve_pins` must be the
single-element list containing its `request_sha256` (the canonical
reservation digest written by `DispatchLatch.reserve`). The installer
compares all three before claiming and requires the same latch snapshot at
the conditional write. The Control stage projection accepts a document
signed externally by the owner, publishes and pins the full wrapper; v2
stage receipt admission compares that same wrapper digest. The Host is
responsible for cryptographic verification against its provisioned registry.
There is no live signing workflow or Control install dispatch/admission in
this increment. No live accreditation is claimed.

The package allowlist includes the two checked-in broker reference JSON files
by exact path. Provisioned broker configuration and owner key registries
remain outside the package.

Merge coordination: `host_agent_runtime.py:436–467` only adds the delivery
binder to `_narrowed_client`; line 785 passes `delivery` at its invocation.
Preserve both when integrating the parallel `release.install` runtime changes.
