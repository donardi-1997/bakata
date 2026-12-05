# BBA acceptance matrix

Snapshot: 2026-12-05. Statuses are `PASS`, `FAIL` or `BLOCKED`; synthetic
acceptance is not evidence of a real product, supplier, market or customer
source.

The BBA change reuses the BIF adapter from PR #157 and is therefore proposed as
a separate, stacked PR targeting that BIF branch; it does not modify PR #157.
Retarget BBA to `main` after BIF is merged.

| Acceptance criterion | Status | Evidence / remaining limit |
|---|---|---|
| Approved model access and real inference | **PASS** | AWS Bedrock Converse used only GPT-OSS 120B, GPT-OSS 20B and Nova 2 Lite; 29 requests with request IDs are in `docs/evidence/bba-live-acceptance-12-agents-2026-12-05.json`. |
| Twelve roles and selected routing | **PASS** | 8 roles used GPT-OSS 120B, 2 used GPT-OSS 20B and 2 used Nova 2 Lite; all 12 completed in pipeline order. |
| Bounded final-report contract across approved models | **PASS — probe** | GPT-OSS 120B/20B accepted Bedrock strict report-tool schemas; Nova 2 Lite rejected provider strict mode and passed the equivalent locally validated tool contract. Three real single-agent adapter runs and request/token counts are in `docs/evidence/bba-report-tool-live-probes-2026-12-05.json`; they used only the synthetic fixture and did not persist or mutate commerce. |
| Collaboration and bounded tool use | **PASS** | Shared read-only tools/reports let later roles and Director consume prior context; per role the runtime permits at most 2 read-only evidence calls plus one terminal report call within 3 turns. |
| Persistent memory and result evidence | **PASS** | 12 DynamoDB agent checkpoints; run/global locks completed; versioned S3 result hash is recorded in the AWS evidence. |
| Persistent-store recovery safeguards | **PASS** | DynamoDB PITR is `ENABLED`; QA memory-table deletion protection was enabled by a reviewed CloudFormation update that changed only `BbaMemoryTable.DeletionProtectionEnabled`. See `docs/evidence/bba-infrastructure-protection-2026-12-05.json`. |
| Real BIF adapter path with fixture | **PASS** | Linux run passed 25/25 BBA tests including both BIF adapter integration cases; BIF fixture generator produced a normalized synthetic input. See `docs/evidence/bba-linux-fixture-tests-2026-12-05.json` and `docs/evidence/bba-bif-linux-fixture-2026-12-05.json`. |
| EventBridge scheduling and cleanup | **PASS** | One-time schedules `055700Z`, `080000Z` and `083000Z` dispatched with zero retries and auto-deleted; the daily schedule remained `DISABLED`. See `docs/evidence/bba-scheduler-smoke-2026-12-05.json`, `docs/evidence/bba-tool-rejection-partial-2026-12-05.json` and `docs/evidence/bba-tool-recovery-partial-2026-12-05.json`. |
| Scheduled pipeline completing all 12 roles | **BLOCKED** | The full 05:30 run remains valid (12/12). Later fresh-ID attempts were partial: 05:57 (9/12), 08:00 (10/12; `inventory` disallowed tool, `director` mixed report batch), and 08:30 (11/12; `operations` returned `bedrock-ValidationException` on request 3, with only 2 response request IDs and `usage_uncertain=true`). Each run matched its selected synthetic input snapshot; the 08:00 and 08:30 runs matched the same key/version/SHA. Partials were not imported or replayed. Evidence omits raw model output; the 08:30 cause remains unconfirmed. The order-preservation fix passed CI and was deployed via a Lambda-only change set; see `docs/evidence/bba-qa-runtime-release-ad1b411-2026-12-05.json`. Fresh live acceptance is pending. |
| WooCommerce QA integration | **PASS** | The 05:30 AWS synthetic report remains imported under an isolated `manage_options` context; the read-only WooCommerce sample query counted 3 products, persisted no IDs and made no writes. The 08:00/08:30 partial reports were not imported. Basic Auth still challenges unauthenticated requests with HTTP 401. |
| Human approval boundary | **PASS** | Imported review is `pending`; all reports require human approval; `actions_taken=[]`, `execution_enabled=false`, and `commercial_authorized=false`. Review records do not execute commerce actions. |
| Synthetic 12-agent business cycle | **PASS** | BIF fixture → deterministic economics/CAC ceiling → agent recommendations → QA review panel. Input is explicitly synthetic; provider queries are zero and coverage is unverified. |
| Real commercial recommendation/cycle | **BLOCKED** | No authorized current catalog, product, supplier, market, fulfillment, customer-policy or demand source was verified. No products were published, prices changed, ads started, commercial email sent, orders created/charged, or dispatches made. |
| Monetary cost reconciliation | **BLOCKED** | Token usage and request IDs are recorded, but Cost Explorer returned no service lines yet. No unverified per-token rate is used; reconcile after the billing export settles. |
| Production deployment or merge | **BLOCKED by scope** | No production, Dev or DNS changes; no merge performed. PR remains separate and awaits CI/review. |

## AWS live-run usage

Full run `bba-synthetic-full-v3-20261205T053000Z`: 29 Converse requests, 17
tool calls, 70,888 input tokens and 5,480 output tokens (76,368 total).
Scheduled attempts `055700Z`, `080000Z` and `083000Z` used respectively
26/14/72,705, 25/18/71,137 and 28/21/79,763 requests/tool calls/total tokens.
The three-model report-tool probes used 10 requests, 10 tool calls and 16,185
tokens. These documented executions total 118 requests, 80 tool calls and
316,158 tokens; this includes the ambiguous 08:30 attempt noted above. Money
cost remains `null` because Cost Explorer returned no service lines; do not
infer a per-token charge. The daily schedule stays disabled.

## QA dashboard deployment

The BBA-only wrapper deployed plugin archive SHA-256
`319b452bb8694522a94d3eba4c8249fef9cb284f72c8129751e239290b5256b2` and
imported the validated AWS result into QA. Backup
`bba-qa-20261205T054857Z-319b452bb869` is private and scoped to BBA plugin,
activation and options state; it is not a customer-database dump. The dirty QA
candidate remained at `6f4768dbb7b7136e374341c9caf03c71d11a57f8` with its nine
pre-existing entries preserved. Full postflight details:
`docs/evidence/bba-qa-dashboard-integration-2026-12-05.json`.
