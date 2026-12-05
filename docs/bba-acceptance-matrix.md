# BBA acceptance matrix

Snapshot: 2026-12-05. Statuses are `PASS`, `FAIL` or `BLOCKED`; synthetic
acceptance is not evidence of a real product, supplier, market or customer
source.

The BBA change reuses the BIF adapter from PR #157, merged into `main`
(`55c594b`). PR #158 merged into `main` as `f559c6a` at
`2026-12-05T16:56:03Z`; BPR PR #159 later merged as `eaa01ca` at
`2026-12-05T17:16:16Z`. These are repository merges, not production deployments
or commercial authorization. PR #156 remains an independent payment-QA change
and is not modified or treated as a BBA dependency.

At the latest branch audit, `origin/main` was fast-forwarded through `88ab5db`;
the intervening BLV changes had no BBA runtime paths. OC-5's PRs #169 (BIF
projection/panel) and #174 (MVP readiness documentation) remain open; their
current diffs do not change the BIF→BBA input adapter. BBA continues to consume
the merged PR #157 contract. Re-run the cross-contract check if OC-5 changes
the adapter/field contract or either PR adds such a change. A compatibility
note was posted to OC-5's PR #174 discussion
(`issuecomment-7445187711`) requesting coordinated review before any such change.

| Acceptance criterion | Status | Evidence / remaining limit |
|---|---|---|
| Approved model access and real inference | **PASS — prior runs; revalidated current role** | AWS Bedrock Converse used only GPT-OSS 120B, GPT-OSS 20B and Nova 2 Lite; the initial full run's 29 requests and the 09:00 run's 25 request IDs are recorded in `docs/evidence/bba-live-acceptance-12-agents-2026-12-05.json` and `docs/evidence/bba-scheduled-acceptance-2026-12-05.json`. On 2026-12-05 the deployed Lambda role's IAM simulation allowed `bedrock:InvokeModel` for each configured model/profile ARN, and Bedrock reported all three models `AVAILABLE`/`AUTHORIZED`; no new inference was started during this revalidation. |
| Twelve roles and selected routing | **PASS** | 8 roles used GPT-OSS 120B, 2 used GPT-OSS 20B and 2 used Nova 2 Lite; all 12 completed in pipeline order. |
| Bounded final-report contract across approved models | **PASS — probe** | GPT-OSS 120B/20B accepted Bedrock strict report-tool schemas; Nova 2 Lite rejected provider strict mode and passed the equivalent locally validated tool contract. Three real single-agent adapter runs and request/token counts are in `docs/evidence/bba-report-tool-live-probes-2026-12-05.json`; they used only the synthetic fixture and did not persist or mutate commerce. |
| Collaboration and bounded tool use | **PASS** | Shared read-only tools/reports let later roles and Director consume prior context; per role the runtime permits at most 2 read-only evidence calls plus one terminal report call within 3 turns. |
| Persistent memory and result evidence | **PASS** | 12 DynamoDB agent checkpoints; run/global locks completed; versioned S3 result hash is recorded in the AWS evidence. |
| Persistent-store recovery safeguards | **PASS** | DynamoDB PITR is `ENABLED`; QA memory-table deletion protection was enabled by a reviewed CloudFormation update that changed only `BbaMemoryTable.DeletionProtectionEnabled`. See `docs/evidence/bba-infrastructure-protection-2026-12-05.json`. |
| Real BIF adapter path with fixture | **PASS** | Linux run passed 25/25 BBA tests including both BIF adapter integration cases; BIF fixture generator produced a normalized synthetic input. See `docs/evidence/bba-linux-fixture-tests-2026-12-05.json` and `docs/evidence/bba-bif-linux-fixture-2026-12-05.json`. |
| Bounded retry/fallback and checkpoint recovery implementation | **PASS — local deterministic tests** | The current branch tests explicit throttling retry, allowlisted fallback, no retry/fallback on ambiguous timeout, duplicate schedule claims, same-digest resume, checkpoint reuse, uncertain in-flight agent blocking and a three-attempt ceiling. `python services/bba/tests/test_bba_runtime.py`: 38 passed, 2 Linux-only BIF integration tests skipped in this Windows environment. Not deployed or proven against a live interrupted AWS invocation. |
| Evidence-separated report contract | **PASS — Python and local PHP-container tests** | Current runtime requires cited `facts` and cited `hypotheses` separately from `missing_data`; evidence aliases are normalized to SHA-256 before persistence. Dashboard preserves legacy `unknowns` up to the prior limit of 20 while the new `missing_data` contract remains bounded to 4; PHP fixtures accept five legacy unknowns and reject 21. BBA runtime tests pass. `php:8.3-cli` container passed Dashboard PHP lint and `scripts/test-bba-dashboard.php`; PHP is not installed on the Windows host. Full CI remains required before merge. |
| Version-pinned S3 → QA dashboard import path | **BLOCKED — AWS CLI absent; registered host role has no S3 read grant** | Identity tracing confirms the SSH target is the `bakata-qa-2gb` Lightsail instance in authorized account `765761474007` (same public IP and private address). Its SSM hybrid managed-node registration is `mi-0a10430256ad6f22d`, assigned `BakataQaSSMRole`. Direct IMDSv2 credentials resolve to `AmazonLightsailInstanceRole` in `022499043430`; separately, the root shared-credentials file resolves by STS to `BakataQaSSMRole` in `765761474007`. The host has no AWS CLI, so `import-s3` would stop at its CLI prerequisite and its account guard has not been exercised. IAM simulation for `s3:GetObjectVersion` on the pinned result key with `BakataQaSSMRole` returns `implicitDeny`. Do not alter the account guard or infer S3 access from the IMDS role. No host S3 request/body download, import, IAM change or QA mutation occurred. The fixed bucket and pinned object metadata were read only from the authorized workstation session; the dashboard remains active and the latest report `pending`. See `docs/evidence/bba-qa-identity-investigation-2026-12-05.json` and the earlier preflight snapshot. |
| Automatic BIF → BBA ingestion | **BLOCKED — no observed BIF publisher or agreed observed-data contract** | The current adapter accepts only synthetic `bakata-bif-filter-v1` pages (`provider_queries=0`, `commercial_authorized=false`, `coverage_verified=false`); the BBA Lambda consumes an explicitly supplied `input_ref` from S3. No BIF-to-BBA S3/event publisher is implemented, and the requested observed products/costs/demand/competition/scoring/evidence-quality contract is not agreed. Coordination request posted to OC-5 on PR #169 (`issuecomment-7445526351`). Do not substitute a new manual JSON handoff or claim commercial usefulness from synthetic fixtures. |
| Authorized controlled Bedrock QA run, cumulative inference ceiling USD 10 | **BLOCKED — no new run authorized; S3 handoff and run-level cost evidence pending** | No new BBA invocation was started. Cost Explorer reports account-wide Amazon Bedrock unblended cost of USD `0.16387021` for 2026-12-01 through 2026-12-05; this is not attributable to a specific BBA run and billing may lag, so `cost_usd` remains `null`. Identity tracing shows the QA Lightsail/SSM resources are in the authorized account, but the host lacks AWS CLI and its registered `BakataQaSSMRole` has an implicit deny for the pinned S3 version read. Await OC-4/OC-1 confirmation of an authorized least-privilege host credential path before import or any new inference. Read-only recheck at `2026-12-05T22:20:18Z` confirms the daily schedule is `DISABLED` and there are zero running Step Functions executions. |
| CI validation of this branch | **PASS — Full CI for SHA `a44608a`** | Foundation run `47571123372` passed all six required lanes (`offline_contracts`, `backup_restore`, `store_runtime`, `browser_admin`, `browser_catalog`, `browser_commerce`) and the `checks` gate, including the legacy Dashboard compatibility fixture. Optional serial-control lanes were skipped outside `control` mode. `bci fast` passed 76 Python tests and dependency/security/parallel/design checks, but its command stopped because native Windows `node.exe` is absent; the equivalent Node 24 test and both Compose config checks passed separately. `affected --plan-only` conservatively requires Full CI. This acceptance-matrix refresh creates a new documentation-only head, whose own PR checks must pass before integration. |
| EventBridge scheduling and cleanup | **PASS — bounded one-time / daily DISABLED (live check 18:14:22Z)** | One-time schedules `055700Z`, `080000Z`, `083000Z` and `090000Z` dispatched with zero retries and auto-deleted; the 09:00 invocation count is 1. Read-only AWS checks at `2026-12-05T18:08:06Z` and a schedule/running-execution recheck at `18:14:22Z` confirmed `bakata-bba-qa-daily` remains `DISABLED` (`rate(1 day)`), last modified `16:12:38Z`, with zero running executions. Latest listed Step Functions execution is the already documented manual post-hardening smoke, `bba-post-hardening-20261205T1323Z`, `SUCCEEDED`; it is not automatic Scheduler delivery. The schedule must remain disabled until automatic delivery, persistence/recovery, alerting and source gates pass. Its prior enabled interval had no verified automatic delivery. Scheduler trust remains limited to this schedule/account; target-error alarm was `OK`, dropped-invocation alarm `INSUFFICIENT_DATA`. See `docs/evidence/bba-qa-live-read-only-checkpoint-2026-12-05.json`, `docs/evidence/bba-scheduler-smoke-2026-12-05.json` and `docs/evidence/bba-schedule-gates-disabled-2026-12-05.json`. |
| One-time scheduled / post-hardening runtime | **PASS — distinct trigger evidence; recurring schedule BLOCKED** | The `schedule-20261205T090000Z` one-time schedule dispatch completed 12/12 with 12 DynamoDB checkpoints and exact fixture key/version/SHA match. The post-hardening 13:23 execution was a manual Step Functions start, not a Scheduler delivery. The recurring schedule's enabled interval has no verified automatic-delivery evidence and is now disabled. Earlier 05:57/08:00/08:30 one-time runs remain documented as partial. See `docs/evidence/bba-scheduled-acceptance-2026-12-05.json`, `docs/evidence/bba-post-hardening-runtime-acceptance-2026-12-05.json` and `docs/evidence/bba-schedule-gates-disabled-2026-12-05.json`. |
| Post-hardening runtime deployment and 12-agent smoke | **PASS — manual runtime smoke** | Change Set `bba-qa-daily-schedule-hardening-v2-20261205T130800Z` finished `UPDATE_COMPLETE` with artifact SHA `aaa24986…`, exact pinned S3 version and no replacements. A single manual Step Functions start using the scheduled payload completed 12/12, persisted 12 checkpoints and 29 real Bedrock requests; this is not misrepresented as an automatic Scheduler delivery. Full sanitized evidence, IAM/concurrency checks and token totals are in `docs/evidence/bba-post-hardening-runtime-acceptance-2026-12-05.json`. |
| WooCommerce QA integration | **PASS — read-only checkpoint** | The 05:30 and 09:00 reports plus the post-hardening 13:23 synthetic runtime report are imported with review `pending`; none is approved. Wrapper postflight shows `history_count=3`, `pending_report_count=3`, six review controls and 3 products from read-only WooCommerce CRUD; no IDs were stored or commerce writes made. A fresh read-only runtime check confirmed MariaDB `SELECT 1`, WordPress `7.1.5`, WooCommerce `11.3.1` and Bakatá Core active, with 68 tables; it did not query orders. Unauthenticated HTTPS still returns `401` with a Basic Auth challenge. QA PHP CLI is `8.3.37`; database container health is `healthy`. Backup `bba-qa-20261205T131253Z-5fb9f7d3cceb` preserved the QA candidate commit and its nine pre-existing dirty entries. This does not validate authenticated checkout, relay, worker or callback E2E. |
| Human approval boundary | **PASS** | Imported review is `pending`; all reports require human approval; `actions_taken=[]`, `execution_enabled=false`, and `commercial_authorized=false`. Review records do not execute commerce actions. |
| Synthetic 12-agent business cycle | **PASS** | BIF fixture → deterministic economics/CAC ceiling → agent recommendations → QA review panel. Input is explicitly synthetic; provider queries are zero and coverage is unverified. |
| Real commercial recommendation/cycle | **BLOCKED** | No authorized current catalog, product, supplier, market, fulfillment, customer-policy or demand source was verified. No products were published, prices changed, ads started, commercial email sent, orders created/charged, or dispatches made. |
| Monetary cost reconciliation | **BLOCKED — account/service total only** | Cost Explorer now returns USD `0.16387021` unblended for Amazon Bedrock account-wide from 2026-12-01 through 2026-12-05. It is not attributed to BBA/model/run and may lag; no per-run charge evidence exists. No unverified per-token rate is used and `cost_usd` remains `null`. |
| Production deployment or commercial activation | **BLOCKED** | No production, Dev or DNS changes. PR #158's merge is repository integration only and did not deploy this branch or authorize commerce. The schedule remains disabled pending its operational gates. |
| Commit / draft PR handoff | **PASS — draft handoff created** | The user authorized `Adrian Felipe Guerra <adrianguerra9703@gmail.com>`; the identity is configured locally in this worktree only. Implementation and documentation commits are pushed on `feat/bba-autonomous-readiness-2026-12-05`; the single draft PR is [#177](https://github.com/donardi-1997/bakata/pull/177). No merge is authorized. |

## AWS live-run usage

Full run `bba-synthetic-full-v3-20261205T053000Z`: 29 Converse requests, 17
tool calls, 70,888 input tokens and 5,480 output tokens (76,368 total).
Scheduled attempts `055700Z`, `080000Z`, `083000Z` and `090000Z` used
respectively 26/14/72,705, 25/18/71,137, 28/21/79,763 and
25/23/73,064 requests/tool calls/total tokens.
The three-model report-tool probes used 10 requests, 10 tool calls and 16,185
tokens. The post-hardening runtime smoke used 29 requests, 23 tool calls,
82,356 input tokens and 2,870 output tokens (85,226 total). These documented
executions total 172 requests, 126 tool calls and 474,448 tokens; this includes
the ambiguous 08:30 attempt and the new smoke. Money cost remains `null` because
no account/model billing evidence is available; do not infer a per-token charge.
The recurring schedule is disabled pending automated-delivery and operational
gates. Its earlier enabled period did not produce verifiable automatic-delivery
evidence; manual and one-time runs are not counted as such.

## QA dashboard deployment

The BBA-only wrapper deployed plugin archive SHA-256
`319b452bb8694522a94d3eba4c8249fef9cb284f72c8129751e239290b5256b2` and
imported the validated AWS result into QA. Backup
`bba-qa-20261205T054857Z-319b452bb869` is private and scoped to BBA plugin,
activation and options state; it is not a customer-database dump. The dirty QA
candidate remained at `6f4768dbb7b7136e374341c9caf03c71d11a57f8` with its nine
pre-existing entries preserved. Full postflight details:
`docs/evidence/bba-qa-dashboard-integration-2026-12-05.json`.

The 09:00 run was imported after CI passed the dashboard tool-call-bound fix.
The three-file plugin archive SHA-256 is
`043b4e2b0f4390348e2acf315b06aaaa846e4a35d1fbac7f05f2fdb754d3dfc3`;
backup `bba-qa-20261205T092417Z-043b4e2b0f43` is private, and its report SHA
matches the exact versioned S3 result. Postflight preserved the same dirty QA
candidate, left review `pending`, rendered the dashboard for an authorized user,
and made only a read-only WooCommerce sample query. See
`docs/evidence/bba-scheduled-acceptance-2026-12-05.json`.
