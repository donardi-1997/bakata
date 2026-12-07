# BIF-01 — First real capture: completed

## Result — 2026-12-07

**COMPLETED: 30/30 real, unique Dropi products captured, durably archived,
persisted in the existing Intelligence catalog, and verified through its actual
WordPress renderer.** This is not publication to the WooCommerce storefront,
an order operation, a stock update, or recurring-reader authorization.

View, authenticated as an administrator:
`https://bakata.store/wp-admin/admin.php?page=bakata-visible-catalog&bk_view=cards`.

The owner explicitly authorized installation of the four recovery units and
historical drop-in, accepted future fail-closed Docker startup, and then
authorized dedicated-reader STS and capture up to 30 products under the existing
watchdog. No further production availability change was inferred.

### Executed evidence

| Step | Evidence / result |
|---|---|
| Exact source gate | Foundation run `47941664016` succeeded on `b8324bc3933ea7bcb5f56c0664067a3354c38b59`, all six lanes and `checks`. Reused the already-passed boot/rollback/recovery rehearsals; did not repeat them. |
| Permanent installation | SSM `1371db68-cd6a-4bbd-8f71-a0f5b5c19c8d`: `PRODUCTION_PERMANENT_GUARDS_INSTALL_PASS`. Four units, historical drop-in and enablement verified; primary and historical tables preserved. No Docker/container/host restart. |
| Reader STS | SSM `dbcd55d7-f651-4e1e-9704-24536bde82a2`: `reader-authentication-pass`, role `BakataIntelligenceDropiCatalogReader`, zero secret reads/provider calls during this probe. Watchdog `reader-e04c3854a7c84dc9`; reader disabled and owned schedules removed afterward. |
| Real capture | SSM `ce2418a7-2503-4e19-ba38-0479e0653911`; transient systemd invocation `2a178cab47f940d8b36a3ca4a4484a7e`, success, runtime 62.872 seconds. Three ten-row pages, 10 → 20 → 30 unique IDs; 12- and 13-second inter-page intervals. Watchdog `reader-68ab203103d644e9` armed/read back before enablement; manual/finally disable verified afterward. |
| Independent archive read | SSM `58e9f773-8199-4bb4-82e1-df91e769fc72`: SQLite integrity `ok`, 30 observations / 30 unique IDs; real names, SKUs and reported base prices inspected privately. No catalog payload committed to Git. |
| Intelligence persistence | SSM `7c105aa5-3896-455c-a2f8-681d6d70ccbd` inserted the 30 observations using the existing `VisibleCatalogPanel::decode/persist` methods. Its subsequent CLI rendering check failed due to missing WordPress admin helpers; persistence had committed. Diagnosed read-only; did not repeat capture or persistence. |
| UI verification | SSM `298a9815-c652-4d13-bdeb-23b16eda39c4`: with the normal WordPress admin template helpers loaded, `INTELLIGENCE_RENDERED_30`. Existing renderer, no new dashboard or plugin change. |
| Final independent verification | SSM `2de53a0c-ab4b-4811-8fba-16a334f206e9`: `REAL_CAPTURE_30_VERIFIED`; every batch identity, observation time and payload digest matched MariaDB; all 30 titles present in rendered HTML; three ledger pages archived; both SQLite integrity checks passed. |

The existing visible catalog already had 80 identities / 90 observations.
After this batch it has **90 identities / 120 observations**: twenty batch
identities already existed, ten were new; this capture still contains thirty
distinct source IDs, each verified at its new capture time. No prior data was
deleted or miscounted as a new capture.

### Source pages

| Page | Captured UTC | Rows | SHA-256 of exact projected page |
|---|---|---:|---|
| 1 | `2026-12-07T23:28:58Z` | 10 | `0422683a4aea14c9da23d61e94bb8b6eae596e5641f45903c7aa5900ecaac110` |
| 2 | `2026-12-07T23:29:10Z` | 10 | `00adcce5c103d7103e21ed0a92b698b3aae69b570909e9c9dcb66f82b719afeb` |
| 3 | `2026-12-07T23:29:23Z` | 10 | `fc7b90cf9efd46f3e7ef06c05f696188a76b77c78977856b2cf5c8ebba9ec28b` |

The existing connector's minimum page is ten, not one. The first response's
products were validated and persisted before allowing page two. No claim is made
that a one-row provider request was executed.

CloudTrail independently recorded three successful `GetSecretValue` calls from
the dedicated reader role, exact pinned version and `AWSCURRENT`, at
`23:28:55Z`, `23:29:08Z`, `23:29:20Z`; event IDs respectively
`0dd3735b-71eb-4f1f-bf79-7fdb6886a546`,
`25f3537e-0089-4eac-8fc1-0af2b938ebf5`,
`3f990cd5-9af1-423b-8ddd-480ae321d9a6`. Operator/writer credentials were not
substituted for the reader.

### Persistence, meaning and final safety

- Private original pages, `bridge.sqlite`, immutable pilot ledger and
  `visible-publication-receipt.json` remain under
  `/var/lib/bakata-research/first-real-capture`. The receipt records the
  full readback, page hashes, health, closure and renderer hash.
- The displayed store label is `bakata.store`, mapped explicitly from the
  dedicated reader's local store ID `1`. Original page metadata is retained.
  Reported whole-unit base/suggested prices were copied without rounding.
  Base price is **not** a certified acquisition cost or margin.
- All thirty projected stock values are unknown. No stock was invented or
  inferred by aggregating variants. Unknown remains unknown in Intelligence.
- Renderer HTML SHA-256:
  `5eb2182240bb2f4af8cbaa93629b52f15ab1d6741ea9c09f078c2c7e3e71ffde`.
  This verifies the existing server-side admin renderer, not an authenticated
  browser screenshot.
- Final independent AWS readback: reader profile and trust anchor both
  `enabled=false`; watchdog group empty. Already-issued 900-second sessions
  are not claimed to be instantly revoked by disabling those resources.
- Final host verification: zero research containers/networks; disposable
  DB password and per-run PKI absent; kernel lease empty; permanent emergency
  drop and ordinary deny verified. Original three barriers retained, plus the
  new run's stop `bk_stop_65c9baf3c1d01413`. Retained deny evidence is intentional.
- Docker PID `758`, InvocationID `c78d03a5e164465e9cad560315d06eee`, and both
  commercial container IDs/start times match installation baseline; both healthy.
  Zero commercial restarts, no supplier write or order operation.
- No additional instance/role was created. The short-lived package-transfer S3
  object version was deleted; transfer fragments removed. Exact code, package,
  installation journal and receipts remain root-only for reproducibility.
  The one-shot operator composition is retained at
  `/var/lib/bakata-research/boot-install-b8324bc3/capture_once.py`, SHA-256
  `da16ef0353a2dafb81e11354de9d6d3daacf1bc6f50506da7d369b5e996e4622`.
  It reused the exact `b8324bc3` worker/proxy/ledger/credential/egress functions;
  its transient systemd stop hook performed independent scoped recovery.

For read-only evidence reproduction, retrieve the final SSM invocation above,
compare the private page hashes and SQLite/MariaDB readback against the retained
receipt, and reopen the existing admin URL. **Do not replay the capture**:
the one-shot state, reservations and grant are consumed. Any subsequent capture
requires its own separately scoped authorization.

## Historical preparation and resolved admission gate

The sections below preserve the earlier blocked checkpoint and authorized
installation plan. Their pending-authorization wording is historical, not a
current request or an instruction to install/replay again.

Initially reviewed `origin/main` at `7ee06155a0b4919ee9e7ad54527c974f69ca0ebf`.
Subsequently updated from merged PR #286 at
`b8324bc3933ea7bcb5f56c0664067a3354c38b59`.
Work is isolated on `feat/bif-01-first-real-capture`. The production installation
is still awaiting the explicit availability authorization below.

## Verified observations

| Boundary | Observation / evidence |
|---|---|
| Production host | SSM `ea9116ec-d925-4ea1-828e-fb967385d347`, `mi-03c850e1e5e8f0cc5`, `ip-172-26-1-7`, successful at `2026-12-07T23:08:57Z`. |
| Commercial runtime | `bakata-wordpress-1` and `bakata-db-1` healthy. Docker active, PID `758`, InvocationID `c78d03a5e164465e9cad560315d06eee`, matching the prior recorded observation. |
| Installed recovery | `bakata-live-pilot-recovery.service` enabled; `bakata-staged-pilot.service` static. New guarded/live-egress boot-stop units were not in the installed `bakata*` unit inventory; no Docker/historical-stop drop-in files were reported. |
| Reader | Exact reader profile `e4832a27-3259-44e5-a53d-92bd746fa470` and anchor `bab496f6-d084-4b2b-903a-4766c7f692f2` both disabled. Profile duration `900` seconds, only role `BakataIntelligenceDropiCatalogReader`. |
| Secret metadata only | Fixed secret `bakata/research/dropify/intelligence` exists, not scheduled for deletion; pinned version `d1f4c18f9a1503feac4cc72c575c02bd` is `AWSCURRENT`. Secret value not read. |
| Watchdog | Existing `bakata-prod-reader-stop-watchdog` stack `CREATE_COMPLETE`; `bakata-prod-reader-stop` schedule group empty. Prior delivery evidence is in `intelligence-reader-boot-admission-production.md`. No new schedules needed while activation is blocked. |
| PR #286 | Merged as `b8324bc3933ea7bcb5f56c0664067a3354c38b59`. Foundation `47940177134` and boot admission `47940177023` succeeded. No production installation is implied by merge. |

The local operator STS call identified the existing SSO operator role in account
`765761474007`; it is **not** reader authentication and was not used for a
`GetSecretValue` call or supplier access.

## Indispensable blocker and minimum external action

**Without this change, can the 30 products be captured safely through the
approved route? No:** the existing runbooks keep reader activation gated on
production boot/lifecycle admission. A successful disposable EC2 reboot and a
read-only production preflight do not establish that the guards are installed
on the commercial host.

PR #286's proposed required pre-Docker recovery can block commercial Docker
startup on an invalid historical intent. Installing/enabling it changes
production availability, which the mission explicitly reserves for escalation.
It also retains a pending exact installation/rollback review; passing CI does
not provide that approval.

Minimum next action: authorize the exact shared-host availability impact and
installation/rollback scope below. Do not remove historical stop tables, bypass
the gate, substitute the operator/writer identity, or invent another architecture.
No store or Docker restart is requested or authorized by this record.

## Prepared permanent installation — awaiting authorization

Production read-only SSM `71bec670-7feb-45b1-b892-7ecbed959351` succeeded at
`2026-12-07T23:11:35Z`. Both commercial containers remain healthy; Docker PID
and InvocationID match the observation above. The staged creator is inactive,
the guarded creator absent/inactive, the release root absent and live-egress
state absent. Reader profile and anchor independently remain disabled.

Existing prior recovery unit SHA-256:
`d816bcc94685d0575aec75a6b5371b8f7d625083fd705ee753fea0850a6222df`.
Existing enablement link:
`/etc/systemd/system/multi-user.target.wants/bakata-live-pilot-recovery.service`
points to `/etc/systemd/system/bakata-live-pilot-recovery.service`.
The current state/intent hashes were recorded by this SSM command; compare them
again under the existing creator locks before any write.

Prepared locally, without repeating rehearsals: 41-file commit-bound ZIP from
`b8324bc3933ea7bcb5f56c0664067a3354c38b59`, 263442 bytes, SHA-256
`8e8cfcd87ca45edee7483a111b7c42b3096b2a1103d8bc9abbe8eada026710d0`.
Every packaged file was compared with the exact Git source by the existing
package verifier. This is byte verification, not a new CI/deployment approval.

Reuse successful boot-admission run `47940177023`, whose logs contain
`REAL_HISTORICAL_STOP_RESTORE_PASS`,
`REAL_SYSTEMD_INSTALL_ROLLBACK_REHEARSAL_PASS`,
`REAL_DOCKER_ADMISSION_REHEARSAL_PASS` and `REAL_DOCKER_POSTBOOT_RECOVERY_PASS`.
Its package was bound to synthetic merge `dd3089a9d64b140a5754ab5ca80e08d896e59907`,
not the permanent production target path above; do not confuse their ZIP hashes.

### Exact scope

- Host: only `mi-03c850e1e5e8f0cc5` / `ip-172-26-1-7`, production.
- Stage immutable, root-owned source under
  `/opt/bakata/research-boot/releases/b8324bc3933ea7bcb5f56c0664067a3354c38b59`.
  Leave `/opt/bakata/research` and all durable intents/ledgers unchanged.
- Install the packaged `bakata-guarded-boot-stop.service`,
  `bakata-live-egress-stop.service`, `bakata-guarded-boot-recovery.service`;
  replace only the exactly pinned prior `bakata-live-pilot-recovery.service`,
  retaining its bytes, mode and enablement link in a root-only transaction journal.
- Add only
  `/etc/systemd/system/bakata-guarded-boot-stop.service.d/10-historical-stop.conf`:

  ```ini
  [Service]
  ExecStartPost=/usr/bin/python3 -m intelligence.research_live_historical_stop
  ```

  It inherits the primary unit's exact versioned `PYTHONPATH` and restrictions.
  Preserve/verify all three existing scoped stop tables; never flush them.
- With both existing creator locks held and creators inactive, validate the
  effective unit graph including that drop-in before enablement. Enable the
  two stop dependencies for `docker.service` and the two cleanup-only recovery
  units for `multi-user.target`, then `daemon-reload`. Never use `--now` on Docker,
  restart/reload Docker, reboot, or recreate commercial containers.
- Start/verify only the scoped stop/recovery operations needed for installation
  acceptance; retain all historical state. Confirm effective dependencies,
  exact table restoration/verification, no pilot resources, unchanged Docker
  PID/InvocationID and unchanged commercial container IDs/start times/health.
  A failed acceptance blocks reader activation.

### Availability and rollback decision requested

The running store is not intentionally interrupted. Future Docker starts,
including socket activation or host boot, will require successful pre-Docker
stops; missing/corrupt intent, drift, permission failure or timeout can therefore
deny Docker startup and keep the storefront unavailable until repaired. The two
pre-Docker units each have a 30-second start timeout; do not interpret that as a
guaranteed total boot-delay bound. Existing absent live-egress state legitimately
skips that conditional stop.

Authorize this availability tradeoff explicitly. On partial failure, restore only
recorded old unit bytes/modes/links and remove only exact newly installed unit or
drop-in files after checking for drift. Run `daemon-reload`, retain the release
and journal, never remove stop tables/intents, never restart Docker, and leave
the reader disabled. Do not remove barriers if active/uncertain research
operations exist; stop and escalate instead.

After installation acceptance, continue the separately authorized STS-only reader
probe and bounded capture under the watchdog, with finally-path disablement.
This installation approval does not authorize new roles, expenditure, store
restarts, supplier writes or relaxed capture limits.

## Resume the existing capture path after admission

1. Recheck exact installed recovery, unchanged commercial health, disabled reader
   and pinned secret version; retain all prior intents and ledgers.
2. Serialize the operation and arm/read back both existing watchdog targets
   before any bounded reader enablement. Use the dedicated certificate/helper
   and `research_reader_identity.probe_identity` for STS only, with a real
   admission check, never an unconditional success callback.
3. Only after reader identity passes, use the existing isolated WooCommerce
   live worker, launcher, proxy/egress lease, pilot ledger and `BridgeArchive`.
   Do not execute the staging-only paged-capture CLI against the public store.
   The current pilot consumes ten-row pages, at most three, with a minimum
   ten-second pause. Do not claim a one-product provider request where the
   existing connector actually requests a ten-product page.
4. Validate the first response and durable provenance/hash before continuing
   the already-authorized remaining pages. Count unique source product IDs,
   not observations. Preserve an uncertain reservation; do not retry it.
5. Verify all 30 source products, available name/cost/stock fields, capture time,
   persistence and the existing Intelligence read path. Do not label a reported
   price as a verified cost if the source does not establish that.
6. Close egress and the reader through the existing finally/manual closure path,
   verify both reader resources disabled, reconcile owned temporary resources
   and schedules, and recheck WordPress/MariaDB health. Already-issued sessions
   can remain valid until their recorded expiry.

This is a blocked handoff, not a completed capture or deployment authorization.
