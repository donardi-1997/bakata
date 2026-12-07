# BIF-01 — First real capture: blocked before reader activation

## Result — 2026-12-07

**BLOCKED. Real products: 0/30.** No product was captured or presented as real
in this session. No reader session, secret-value retrieval or supplier request
was attempted. No installation, store restart, firewall change or IAM mutation
was performed.

Reviewed `origin/main` at `7ee06155a0b4919ee9e7ad54527c974f69ca0ebf`.
Work is isolated on `feat/bif-01-first-real-capture`; PR #286 owns the pending
production historical-stop changes. Do not duplicate its implementation or
merge/install it as part of an unreviewed capture attempt.

## Verified observations

| Boundary | Observation / evidence |
|---|---|
| Production host | SSM `ea9116ec-d925-4ea1-828e-fb967385d347`, `mi-03c850e1e5e8f0cc5`, `ip-172-26-1-7`, successful at `2026-12-07T23:08:57Z`. |
| Commercial runtime | `bakata-wordpress-1` and `bakata-db-1` healthy. Docker active, PID `758`, InvocationID `c78d03a5e164465e9cad560315d06eee`, matching the prior recorded observation. |
| Installed recovery | `bakata-live-pilot-recovery.service` enabled; `bakata-staged-pilot.service` static. New guarded/live-egress boot-stop units were not in the installed `bakata*` unit inventory; no Docker/historical-stop drop-in files were reported. |
| Reader | Exact reader profile `e4832a27-3259-44e5-a53d-92bd746fa470` and anchor `bab496f6-d084-4b2b-903a-4766c7f692f2` both disabled. Profile duration `900` seconds, only role `BakataIntelligenceDropiCatalogReader`. |
| Secret metadata only | Fixed secret `bakata/research/dropify/intelligence` exists, not scheduled for deletion; pinned version `d1f4c18f9a1503feac4cc72c575c02bd` is `AWSCURRENT`. Secret value not read. |
| Watchdog | Existing `bakata-prod-reader-stop-watchdog` stack `CREATE_COMPLETE`; `bakata-prod-reader-stop` schedule group empty. Prior delivery evidence is in `intelligence-reader-boot-admission-production.md`. No new schedules needed while activation is blocked. |
| PR #286 | Open at `f08aab1d5d74b16b5bf8652d7dd01fbfca977ac9`, no submitted reviews. Foundation `47940177134` and boot admission `47940177023` succeeded. Its description explicitly says no production installation and that the systemd drop-in transaction / availability review are pending. |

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

Minimum next action: the owner/security reviewer must resolve PR #286's exact
systemd installation/rollback admission and authorize the shared-host
availability impact, or approve a specific already-reviewed isolation route
that does not need that migration. Do not remove historical stop tables, bypass
the gate, substitute the operator/writer identity, or invent another architecture.
No store or Docker restart is requested or authorized by this record.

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
