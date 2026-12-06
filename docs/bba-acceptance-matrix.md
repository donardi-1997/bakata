# BBA acceptance matrix

Snapshot: 2026-12-06. Statuses are `PASS`, `FAIL` or `BLOCKED`; synthetic
acceptance is not evidence of a real product, supplier, market or customer
source.

The BBA change reuses the BIF adapter from PR #157, merged into `main`
(`55c594b`). PR #158 merged into `main` as `f559c6a` at
`2026-12-05T16:56:03Z`; BPR PR #159 later merged as `eaa01ca` at
`2026-12-05T17:16:16Z`. These are repository merges, not production deployments
or commercial authorization. PR #156 remains an independent payment-QA change
and is not modified or treated as a BBA dependency.

At the latest branch audit, `origin/main` was fast-forwarded through `88ab5db`;
the intervening BLV changes had no BBA runtime paths. OC-5's PRs #169 and #174
remain open and overlap on BIF projection/panel and the synthetic screening
gate. OC-5's #174 now proposes `bakata-bba-run-v2` with
`bakata-bif-screening-v1`; BBA implements that gate while retaining historical
`run-v1`. OC-3's observed-page consumer decision and responsibilities are in
[#174 comment 7447777118](https://github.com/donardi-1997/bakata/pull/174#issuecomment-7447777118)
and [#177 comment 7447783336](https://github.com/donardi-1997/bakata/pull/177#issuecomment-7447783336).
OC-1 still needs to coordinate consolidation order; no PR was merged.

| Acceptance criterion | Status | Evidence / remaining limit |
|---|---|---|
| Approved model access and real inference | **PASS — prior runs; one additional partial run** | AWS Bedrock Converse used only GPT-OSS 120B, GPT-OSS 20B and Nova 2 Lite; prior run evidence is recorded in `docs/evidence/bba-live-acceptance-12-agents-2026-12-05.json` and `docs/evidence/bba-scheduled-acceptance-2026-12-05.json`. The deployed Lambda role's IAM simulation allowed `bedrock:InvokeModel` for each configured model/profile ARN, and Bedrock reported all three models `AVAILABLE`/`AUTHORIZED`. A later manual synthetic run used 26 requests and ended partial; see `docs/evidence/bba-qa-controlled-run-2026-12-05.json`. |
| Twelve roles and selected routing | **PASS historically; latest controlled run PARTIAL** | Prior full runs completed all 12 roles. In the latest recorded manual run, 11 roles completed and `inventory` blocked on `bedrock-ValidationException`; no automatic commercial action was enabled. Sanitized telemetry does not retain the exact third Converse request/schema, so the specific cause remains undiagnosed. Offline tests now cover Inventory's GPT-OSS 20B tool/report request shape and prove `ValidationException` is not retried or failed over; no provider call was repeated. |
| Bounded final-report contract across approved models | **PASS — probe** | GPT-OSS 120B/20B accepted Bedrock strict report-tool schemas; Nova 2 Lite rejected provider strict mode and passed the equivalent locally validated tool contract. Three real single-agent adapter runs and request/token counts are in `docs/evidence/bba-report-tool-live-probes-2026-12-05.json`; they used only the synthetic fixture and did not persist or mutate commerce. |
| Collaboration and bounded tool use | **PASS** | Shared read-only tools/reports let later roles and Director consume prior context; per role the runtime permits at most 2 read-only evidence calls plus one terminal report call within 3 turns. |
| Persistent memory and result evidence | **PASS historically; latest controlled run PARTIAL** | Prior run evidence records 12 DynamoDB checkpoints. The latest manual run saved its versioned S3 result and 11 checkpoints; `inventory` has no checkpoint and run/global locks ended `partial`. Exact hashes/versions are in `docs/evidence/bba-qa-controlled-run-2026-12-05.json`. |
| Persistent-store recovery safeguards | **PASS** | DynamoDB PITR is `ENABLED`; QA memory-table deletion protection was enabled by a reviewed CloudFormation update that changed only `BbaMemoryTable.DeletionProtectionEnabled`. See `docs/evidence/bba-infrastructure-protection-2026-12-05.json`. |
| Real BIF adapter path with fixture | **PASS** | Linux run passed 25/25 BBA tests including both BIF adapter integration cases; BIF fixture generator produced a normalized synthetic input. See `docs/evidence/bba-linux-fixture-tests-2026-12-05.json` and `docs/evidence/bba-bif-linux-fixture-2026-12-05.json`. |
| BBA historical `run-v1` and synthetic-gated `run-v2` compatibility | **PASS — local deterministic tests** | `normalize_input` preserves strict `bakata-bba-run-v1` and validates `bakata-bba-run-v2` screening identity, null score, missing domains and non-eligibility. The BIF adapter emits v2; decision summary and agent tools preserve the gate. Existing v1 tests remain passing. |
| Observed-page consumer and pinned S3 provenance | **PASS — offline mocks only** | Shared fixture `services/contracts/fixtures/bif-observed-page-v1.json` is marked fixture-only/non-commercial. BBA validates exact shape, freshness, identity, nulls, non-eligibility, pagination bounds, duplicate rows and size; mocked handler runs all 12 roles with pinned `VersionId`/byte SHA, deterministic run ID and source-version-bound recovery digest. Reported price is not converted or used in economics; null stock stays unknown. No Bedrock/AWS request was made. |
| Bounded retry/fallback and checkpoint recovery implementation | **PASS — local deterministic tests** | The current branch tests explicit throttling retry, allowlisted fallback, no retry/fallback on ambiguous timeout, duplicate schedule claims, same-digest resume, checkpoint reuse, uncertain in-flight agent blocking and a three-attempt ceiling. `python -m unittest discover -s services/bba/tests -p test_bba_runtime.py -v`: 47 passed, 2 Linux-only BIF file-lock integration tests skipped in this Windows environment. Not deployed or proven against a live interrupted AWS invocation. |
| Evidence-separated report contract | **PASS — Python and local PHP-container tests** | Current runtime requires cited `facts` and cited `hypotheses` separately from `missing_data`; evidence aliases are normalized to SHA-256 before persistence. Dashboard preserves legacy `unknowns` up to the prior limit of 20 while the new `missing_data` contract remains bounded to 4; PHP fixtures accept five legacy unknowns and reject 21. BBA runtime tests pass. `php:8.3-cli` container passed Dashboard PHP lint and `scripts/test-bba-dashboard.php`; PHP is not installed on the Windows host. Full CI remains required before merge. |
| Version-pinned S3 → QA dashboard import path | **BLOCKED — AWS CLI absent; registered host role has no S3 read grant** | Identity tracing confirms the SSH target is the `bakata-qa-2gb` Lightsail instance in authorized account `765761474007` (same public IP and private address). Its SSM hybrid managed-node registration is `mi-0a10430256ad6f22d`, assigned `BakataQaSSMRole`. Direct IMDSv2 credentials resolve to `AmazonLightsailInstanceRole` in `022499043430`; separately, the root shared-credentials file resolves by STS to `BakataQaSSMRole` in `765761474007`. The host has no AWS CLI, so `import-s3` would stop at its CLI prerequisite and its account guard has not been exercised. IAM simulation for `s3:GetObjectVersion` on the pinned result key with `BakataQaSSMRole` returns `implicitDeny`. Do not alter the account guard or infer S3 access from the IMDS role. No host S3 request/body download, import, IAM change or QA mutation occurred. The additional controlled-run object was uploaded/read from the authorized workstation; it was not imported. The dashboard's prior report remains `pending`. See `docs/evidence/bba-qa-identity-investigation-2026-12-05.json`, the preflight snapshot and `docs/evidence/bba-qa-controlled-run-2026-12-05.json`. |
| Automatic BIF → BBA ingestion / real observed evidence | **BLOCKED — producer, manifest and authorization gates remain** | BBA now has an offline consumer for the OC-3 proposed `bakata-bif-observed-page-v1`, but OC-5 has not published the producer/fixture or confirmed its hash/receipt semantics. No authorized producer write path or deployed `GetObjectVersion` path was verified; do not expand IAM or alter QA. Per-page validation cannot prove batch-wide pagination continuity or duplicate absence, and no commercial source/evidence is available. Only the shared synthetic contract fixture is present; it is never commercial evidence. |
| Controlled Bedrock QA run, cumulative inference ceiling USD 10 | **BLOCKED — authorized one-off returned PARTIAL; no rerun** | The prior user instruction authorized one synthetic manual test after identity validation, with a USD 10 budget ceiling and bounded calls/tokens/retries; this was that single test, not Scheduler delivery. Step Functions returned `SUCCEEDED`, but BBA returned `partial`: 11/12 agents, 26 requests, 74,766 input and 2,671 output tokens, 21 tool calls; `inventory` had `bedrock-ValidationException`, `usage_uncertain=true`, and no checkpoint. Do not retry the uncertain call; no further run is authorized. The modeled USD `3.663785` envelope is not a billing hard limit; exact charge is unknown and Cost Explorer's USD `0.16387021` is account/service-wide for 2026-12-05, not attributable to this run. The deployed Lambda package hash differs from the current worktree package, so this does not accept the PR runtime. Schedule remained `DISABLED`; zero executions remained running afterward. See `docs/evidence/bba-qa-controlled-run-2026-12-05.json`. |
| CI validation of this branch | **PASS — Full CI for code SHA `f8ffa18`** | Authoritative run [47587858737](https://github.com/donardi-1997/bakata/actions/runs/47587858737) passed all six required lanes and `checks` for exact SHA `f8ffa18ae69bbecbbefeb81c48819f1cb94c333d`. It followed PR run `47587166207`, which exposed one joint-acceptance mismatch: BIF required `run-v1` while the BBA adapter emitted screened `run-v2`. The corrected verifier accepts the exact v1/v2 envelopes and compares v2 screening to the fail-closed projection; its mutation regression passed. Independent Linux/Python 3.12 Docker checks also passed: BIF↔BBA 7/7 and BIF screening 4/4. `bci fast` passed 76 controls and static dependency/security/design checks but stopped because native Windows `node.exe` is absent; equivalent `node:24-alpine` and both Compose `config --quiet` checks passed. The subsequent change to this matrix is documentation-only. |
| EventBridge scheduling and cleanup | **PASS — bounded one-time / daily DISABLED (latest check 22:45Z)** | One-time schedules `055700Z`, `080000Z`, `083000Z` and `090000Z` dispatched with zero retries and auto-deleted; the 09:00 invocation count is 1. Read-only checks after the latest manual run confirmed `bakata-bba-qa-daily` remains `DISABLED` and there are zero running Step Functions executions. The latest execution was a manual start, not automatic Scheduler delivery. The schedule must remain disabled until automatic delivery, persistence/recovery, alerting and source gates pass. Its prior enabled interval had no verified automatic delivery. Scheduler trust remains limited to this schedule/account; target-error alarm was `OK`, dropped-invocation alarm `INSUFFICIENT_DATA`. See the prior live checkpoints and `docs/evidence/bba-qa-controlled-run-2026-12-05.json`. |
| One-time scheduled / post-hardening runtime | **PASS — distinct trigger evidence; recurring schedule BLOCKED** | The `schedule-20261205T090000Z` one-time schedule dispatch completed 12/12 with 12 DynamoDB checkpoints and exact fixture key/version/SHA match. The post-hardening 13:23 execution was a manual Step Functions start, not a Scheduler delivery. The recurring schedule's enabled interval has no verified automatic-delivery evidence and is now disabled. Earlier 05:57/08:00/08:30 one-time runs remain documented as partial. See `docs/evidence/bba-scheduled-acceptance-2026-12-05.json`, `docs/evidence/bba-post-hardening-runtime-acceptance-2026-12-05.json` and `docs/evidence/bba-schedule-gates-disabled-2026-12-05.json`. |
| Post-hardening runtime deployment and 12-agent smoke | **PASS — manual runtime smoke** | Change Set `bba-qa-daily-schedule-hardening-v2-20261205T130800Z` finished `UPDATE_COMPLETE` with artifact SHA `aaa24986…`, exact pinned S3 version and no replacements. A single manual Step Functions start using the scheduled payload completed 12/12, persisted 12 checkpoints and 29 real Bedrock requests; this is not misrepresented as an automatic Scheduler delivery. Full sanitized evidence, IAM/concurrency checks and token totals are in `docs/evidence/bba-post-hardening-runtime-acceptance-2026-12-05.json`. |
| WooCommerce QA integration | **PASS — read-only checkpoint** | The 05:30 and 09:00 reports plus the post-hardening 13:23 synthetic runtime report are imported with review `pending`; none is approved. Wrapper postflight shows `history_count=3`, `pending_report_count=3`, six review controls and 3 products from read-only WooCommerce CRUD; no IDs were stored or commerce writes made. A fresh read-only runtime check confirmed MariaDB `SELECT 1`, WordPress `7.1.5`, WooCommerce `11.3.1` and Bakatá Core active, with 68 tables; it did not query orders. Unauthenticated HTTPS still returns `401` with a Basic Auth challenge. QA PHP CLI is `8.3.37`; database container health is `healthy`. Backup `bba-qa-20261205T131253Z-5fb9f7d3cceb` preserved the QA candidate commit and its nine pre-existing dirty entries. This does not validate authenticated checkout, relay, worker or callback E2E. |
| Human approval boundary | **PASS** | Imported review is `pending`; all reports require human approval; `actions_taken=[]`, `execution_enabled=false`, and `commercial_authorized=false`. Review records do not execute commerce actions. |
| Synthetic 12-agent business cycle | **PASS** | BIF fixture → deterministic economics/CAC ceiling → agent recommendations → QA review panel. Input is explicitly synthetic; provider queries are zero and coverage is unverified. |
| Real commercial recommendation/cycle | **BLOCKED** | No authorized current catalog, product, supplier, market, fulfillment, customer-policy or demand source was verified. No products were published, prices changed, ads started, commercial email sent, orders created/charged, or dispatches made. |
| Monetary cost reconciliation | **BLOCKED — account/service total only** | Cost Explorer returned USD `0.16387021` unblended for Amazon Bedrock on 2026-12-05, account-wide. It is not attributed to BBA/model/run and may lag; no per-run charge evidence exists. The controlled run's `cost_usd` remains `null`; its modeled token-price envelope is indicative, not a hard billing cap. |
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
executions total 198 requests, 147 tool calls and 551,885 tokens; this includes
the ambiguous 08:30 attempt, the post-hardening smoke and the additional
controlled partial run (26 requests, 21 tools, 74,766 input and 2,671 output
tokens). Money cost remains `null` because no account/model billing evidence is
available; do not infer a per-token charge.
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
